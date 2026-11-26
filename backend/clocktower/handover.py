from fastapi import HTTPException

from . import moves, reassembly
from .enums import PlanStatus
from .inventory import lock_tower
from .layout import inspect
from .resonance import latest, require_current

# Pure planning aliases for callers/tests that locate reassembly rules here.
TEMP_SLOT = moves.TEMP_SLOT
plan_moves = moves.plan_moves
minimum_moves = moves.minimum_moves
shortest_moves = moves.shortest_moves
calculate_steps = moves.calculate_steps

PLACEMENTS = """
SELECT p.slot,p.chime_serial,c.name,c.mass_g,m.frequency_group
FROM rack_placements p
JOIN rack_plans rp ON rp.code=p.plan_code
JOIN chimes c ON c.serial=p.chime_serial
LEFT JOIN resonance_members m ON m.signature=rp.signature AND m.chime_serial=c.serial
WHERE p.plan_code=%s ORDER BY p.slot
"""


def plan(db, code):
    data = db.one("SELECT * FROM rack_plans WHERE code=%s", (code,))
    if not data:
        raise HTTPException(404, "找不到换位案。")
    data["placements"] = db.all(PLACEMENTS, (code,))
    data["steps"] = reassembly.list_steps(db, code=code)
    data["move_steps"] = data["steps"]
    try:
        state = reassembly.reassembly_state(db, data["tower_code"], code)
        data["reassembly"] = state
        data["actual_positions"] = state["actual_positions"]
        data["actual_placements"] = [
            {"slot": slot, "chime_serial": serial}
            for slot, serial in state["actual_positions"].items()
        ]
    except HTTPException:
        raise
    except Exception:
        # Core plan reads must remain available if the optional shift tables
        # have not been populated in a lightweight test database.
        data["reassembly"] = None
    return data


def list_plans(db, tower):
    return [
        plan(db, row["code"])
        for row in db.all(
            """SELECT code FROM rack_plans WHERE tower_code=%s
            ORDER BY CASE status WHEN 'draft' THEN 0 WHEN 'approved' THEN 1 WHEN 'installed' THEN 2 ELSE 3 END,code""",
            (tower,),
        )
    ]


def start(db, tower, code):
    lock_tower(db, tower)
    fitted = latest(db, tower)
    if not fitted or not fitted["current"]:
        raise HTTPException(409, "换位案需基于当前测振分组。")
    changed = db.execute(
        """INSERT INTO rack_plans(code,tower_code,signature,status)
        VALUES (%s,%s,%s,'draft') ON CONFLICT DO NOTHING""",
        (code, tower, fitted["signature"]),
    )
    if not changed:
        raise HTTPException(409, "这个换位编号已使用。")
    return plan(db, code)


def locked_plan(db, code, required):
    existing = plan(db, code)
    lock_tower(db, existing["tower_code"])
    fresh = plan(db, code)
    if fresh["status"] != required:
        raise HTTPException(409, "当前换位状态不允许此操作。")
    return fresh


def arrange(db, code, arrangement):
    existing = locked_plan(db, code, PlanStatus.DRAFT)
    known = db.all("SELECT serial FROM chimes WHERE tower_code=%s", (existing["tower_code"],))
    allowed = {row["serial"] for row in known}
    if any(serial not in allowed for serial in arrangement.placements.values()):
        raise HTTPException(409, "挂位只能布置本塔资产。")
    db.execute("DELETE FROM rack_placements WHERE plan_code=%s", (code,))
    for slot, serial in arrangement.placements.items():
        db.execute(
            "INSERT INTO rack_placements(plan_code,slot,chime_serial) VALUES (%s,%s,%s)",
            (code, slot.value, serial),
        )
    return plan(db, code)


def assess(db, code):
    existing = plan(db, code)
    memberships = db.all(
        "SELECT chime_serial,frequency_group FROM resonance_members WHERE signature=%s", (existing["signature"],)
    )
    return inspect(existing["placements"], {row["chime_serial"]: row["frequency_group"] for row in memberships})


def approve(db, code):
    existing = locked_plan(db, code, PlanStatus.DRAFT)
    require_current(db, existing["tower_code"], existing["signature"])
    assessment = assess(db, code)
    if not assessment["complete"] or assessment["unmeasured"]:
        raise HTTPException(409, "六个挂位需要全部布置，并关联有效测振。")
    if assessment["conflicts"]:
        first = assessment["conflicts"][0]
        left_slot, right_slot = first["slots"]
        raise HTTPException(409, f"{left_slot} 与 {right_slot} 为同组相邻挂位，需改布置。")
    db.execute("UPDATE rack_plans SET status='approved' WHERE code=%s", (code,))
    return plan(db, code)


def install(db, code, details, idempotency_key=None):
    existing = plan(db, code)
    lock_tower(db, existing["tower_code"])
    fresh = plan(db, code)
    if fresh["status"] == PlanStatus.INSTALLED:
        # Retrying the final switch after a lost network response is safe.
        return fresh
    if fresh["status"] != PlanStatus.APPROVED:
        raise HTTPException(409, "当前换位状态不允许此操作。")

    key = idempotency_key or getattr(details, "idempotency_key", None)
    verification = reassembly.verify_installation(db, code, details, key)
    note = (getattr(details, "note", None) or "").strip()
    if not note and details is not None and hasattr(details, "model_dump"):
        data = details.model_dump()
        note = (data.get("inspection_note") or data.get("inspectionNote")
                or data.get("recheck_note") or data.get("confirmation_note") or "")
        note = note.strip() if isinstance(note, str) else ""
    note = note or "六支复点到位，通过当前分组检查后换在架案。"
    db.execute("UPDATE rack_plans SET status='retired' WHERE tower_code=%s AND status='installed'", (existing["tower_code"],))
    db.execute("UPDATE rack_plans SET status='installed',inspection_note=%s WHERE code=%s", (note[:200], code))
    db.execute(
        "UPDATE reassembly_orders SET status='completed', blocked_reason='', updated_at=CURRENT_TIMESTAMP "
        "WHERE tower_code=%s",
        (existing["tower_code"],),
    )
    result = plan(db, code)
    result["verification"] = verification
    return result
