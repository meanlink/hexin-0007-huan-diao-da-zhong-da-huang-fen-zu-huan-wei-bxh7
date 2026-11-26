from __future__ import annotations

import json
import logging
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel

from . import moves
from .inventory import lock_tower
from .layout import inspect
from .resonance import latest

logger = logging.getLogger(__name__)

TEMP_SLOT = moves.TEMP_SLOT
RACK_SLOTS = moves.RACK_SLOTS
ALL_SLOTS = moves.SLOT_ORDER

_STATE_KEYS = (
    "actual_positions", "actualPlacements", "actual", "current_positions",
    "currentPositions", "current", "positions", "state", "start",
    "placements", "recheck", "report",
)


def payload_data(payload):
    if payload is None:
        return {}
    if isinstance(payload, BaseModel):
        return payload.model_dump(exclude_none=False)
    if isinstance(payload, dict):
        return payload
    return {}


def _nested_state(value):
    if isinstance(value, BaseModel):
        value = value.model_dump(exclude_none=False)
    if isinstance(value, dict):
        for key in _STATE_KEYS:
            nested = value.get(key)
            if nested is not None and nested is not value:
                return nested
    return value


def extract_state(payload):
    data = payload_data(payload)
    for key in _STATE_KEYS:
        value = data.get(key)
        if value is None:
            continue
        value = _nested_state(value)
        if value is None:
            continue
        state = moves.coerce_positions(value)
        if state and any(state.values()):
            return state
    # A raw mapping may itself be the slot -> serial report.  Ignore metadata
    # fields such as notes/idempotency keys and only accept known positions.
    ignored = set(_STATE_KEYS) | {
        "note", "confirmation_note", "confirmationNote", "idempotency_key",
        "idempotencyKey", "key", "request_id", "requestId", "client_token",
        "clientToken",
    }
    candidate = {
        key: value for key, value in data.items()
        if key not in ignored and moves.normalize_slot(key) in ALL_SLOTS
    }
    if candidate:
        try:
            state = moves.coerce_positions(candidate)
            if any(state.values()):
                return state
        except moves.InvalidPositionState:
            return {}
    return {}


def extract_key(payload, header_key=None):
    data = payload_data(payload)
    return (
        header_key
        or data.get("idempotency_key")
        or data.get("idempotencyKey")
        or data.get("key")
        or data.get("request_id")
        or data.get("requestId")
        or data.get("client_token")
        or data.get("clientToken")
        or None
    )


def extract_note(payload):
    data = payload_data(payload)
    note = data.get("note") or data.get("confirmation_note") or data.get("confirmationNote")
    if isinstance(note, str):
        note = note.strip()
        return note[:200]
    return ""


def detail(code, message, **extra):
    return {"code": code, "message": message, **extra}


class ApiError(HTTPException):
    """HTTP error with a stable machine code and string-compatible detail."""

    def __init__(self, status_code, code, message, **extra):
        super().__init__(
            status_code=status_code,
            detail=message,
            headers={"X-Error-Code": code},
        )
        self.error_code = code
        self.message = message
        self.extra = extra


def api_error(status_code, code, message, **extra):
    return ApiError(status_code, code, message, **extra)


class ReassemblyBlocked(ApiError):
    def __init__(self, tower, plan_code, reason):
        self.tower_code = tower
        self.plan_code = plan_code
        self.reason = reason
        super().__init__(
            409,
            "reassembly_blocked",
            "从复点位置到已审布置走不通，已报停。",
            reason=reason,
            blocked=True,
        )


def installed_actual(db, tower):
    plan = db.one(
        "SELECT code FROM rack_plans WHERE tower_code=%s AND status='installed' "
        "ORDER BY code LIMIT 1",
        (tower,),
    )
    if not plan:
        return {}, "empty"
    rows = db.all(
        "SELECT slot,chime_serial FROM rack_placements WHERE plan_code=%s ORDER BY slot",
        (plan["code"],),
    )
    return moves.coerce_positions(rows), "installed"


def load_actual(db, tower):
    rows = db.all(
        "SELECT slot,chime_serial FROM actual_placements WHERE tower_code=%s ORDER BY slot",
        (tower,),
    )
    if rows:
        return moves.complete_state(rows), "reported"
    state, source = installed_actual(db, tower)
    if state:
        return moves.complete_state(state), source
    return {slot: None for slot in ALL_SLOTS}, "empty"


def save_actual(db, tower, state):
    try:
        normalized = moves.complete_state(state)
    except moves.MovePlanningError as exc:
        raise HTTPException(422, str(exc)) from exc
    allowed = {row["serial"] for row in db.all(
        "SELECT serial FROM chimes WHERE tower_code=%s", (tower,)
    )}
    serials = {serial for serial in normalized.values() if serial}
    if allowed and serials - allowed:
        raise HTTPException(409, "复点位置中包含不属于本塔的音簧。")
    for slot in ALL_SLOTS:
        serial = normalized.get(slot)
        db.execute(
            """INSERT INTO actual_placements(tower_code,slot,chime_serial,updated_at)
               VALUES (%s,%s,%s,CURRENT_TIMESTAMP)
               ON CONFLICT (tower_code,slot) DO UPDATE
               SET chime_serial=EXCLUDED.chime_serial, updated_at=CURRENT_TIMESTAMP""",
            (tower, slot, serial),
        )
    return normalized


def target_map(db, code):
    rows = db.all(
        "SELECT slot,chime_serial FROM rack_placements WHERE plan_code=%s ORDER BY slot",
        (code,),
    )
    return moves.complete_state(rows)


def current_groups(db, tower):
    run = latest(db, tower)
    if not run or not run.get("current"):
        raise api_error(
            409,
            "grouping_outdated",
            "已有新的测振记录。请先重算当前响应分组，再从复点位置接排。",
            grouping_required=True,
        )
    groups = {
        row["chime_serial"]: row["frequency_group"]
        for row in run.get("members", [])
    }
    return run, groups


def invalidate_pending(db, tower, reason="new_sweep"):
    """Invalidate unclaimed steps.  A claimed step is left for an actual report."""
    db.execute(
        "UPDATE reassembly_steps SET status='invalid', invalid_reason=%s "
        "WHERE tower_code=%s AND status='pending'",
        (reason[:200], tower),
    )
    claimed = db.one(
        "SELECT id FROM reassembly_steps WHERE tower_code=%s AND status='claimed' LIMIT 1",
        (tower,),
    )
    new_status = "report_actual" if claimed else "needs_replan"
    db.execute(
        "UPDATE reassembly_orders SET status=%s, updated_at=CURRENT_TIMESTAMP "
        "WHERE tower_code=%s AND status IN ('planning','ready','active','needs_replan')",
        (new_status, tower),
    )


def upsert_order(db, tower, code, status, generation=1, reason="", note=None, key=None):
    db.execute(
        """INSERT INTO reassembly_orders
               (tower_code,plan_code,generation,status,blocked_reason,recheck_note,idempotency_key)
           VALUES (%s,%s,%s,%s,%s,COALESCE(%s,''),COALESCE(%s,''))
           ON CONFLICT (tower_code) DO UPDATE SET
               plan_code=EXCLUDED.plan_code,
               generation=EXCLUDED.generation,
               status=EXCLUDED.status,
               blocked_reason=EXCLUDED.blocked_reason,
               recheck_note=CASE WHEN EXCLUDED.recheck_note='' THEN reassembly_orders.recheck_note
                                 ELSE EXCLUDED.recheck_note END,
               idempotency_key=CASE WHEN EXCLUDED.idempotency_key='' THEN reassembly_orders.idempotency_key
                                    ELSE EXCLUDED.idempotency_key END,
               updated_at=CURRENT_TIMESTAMP""",
        (tower, code, generation, status, reason[:300], note, key or ""),
    )


STEP_SELECT = """
SELECT s.*, c.name AS chime_name
FROM reassembly_steps s
LEFT JOIN chimes c ON c.serial=s.chime_serial
"""


def step_out(row):
    if row is None:
        return None
    item = dict(row)
    for field in ("created_at", "claimed_at", "confirmed_at"):
        if item.get(field) is not None and hasattr(item[field], "isoformat"):
            item[field] = item[field].isoformat()
    item["completed_at"] = item.get("confirmed_at")
    status = item.get("status")
    item.update({
        "step_id": item["id"],
        "order": item["step_no"],
        "move_no": item["step_no"],
        "serial": item["chime_serial"],
        "name": item.get("chime_name"),
        "from": item["from_slot"],
        "source": item["from_slot"],
        "source_slot": item["from_slot"],
        "to": item["to_slot"],
        "destination": item["to_slot"],
        "target_slot": item["to_slot"],
        "destination_slot": item["to_slot"],
        "empty_slot": TEMP_SLOT,
        "temp_position": TEMP_SLOT,
        "buffer_slot": TEMP_SLOT,
        "state": status,
        "claimed": status == "claimed",
        "is_claimed": status == "claimed",
        "confirmed": status == "done",
        "is_confirmed": status == "done",
        "completed": status == "done",
        "is_completed": status == "done",
        "done": status == "done",
        "is_done": status == "done",
        "pending": status == "pending",
        "is_pending": status == "pending",
        "invalidated": status == "invalid",
        "is_invalid": status == "invalid",
        "temp_slot": TEMP_SLOT,
    })
    labels = {
        "pending": "待领取",
        "claimed": "已领取待确认",
        "done": "已确认",
        "invalid": "已失效",
        "blocked": "已报停",
        "stopped": "已停止",
    }
    item["status_label"] = labels.get(status, status)
    return item


def list_steps(db, code=None, tower=None, active_only=False):
    where = []
    params = []
    if code:
        where.append("s.plan_code=%s")
        params.append(code)
    if tower:
        where.append("s.tower_code=%s")
        params.append(tower)
    if active_only:
        where.append("s.status NOT IN ('invalid','stopped')")
    sql = STEP_SELECT
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY s.id"
    return [step_out(row) for row in db.all(sql, tuple(params))]


def find_step(db, step_ref, plan_code=None):
    ref = str(step_ref)
    row = None
    if ref.isdigit():
        row = db.one(STEP_SELECT + " WHERE s.id=%s", (int(ref),))
    if row is None and plan_code:
        # Nested routes use the step's ordinal within its generation.  Retry the
        # newest generation for convenience after a replan.
        row = db.one(
            STEP_SELECT + """
            WHERE s.plan_code=%s AND s.step_no=%s
            ORDER BY s.generation DESC, s.id DESC LIMIT 1
            """,
            (plan_code, int(ref) if ref.isdigit() else -1),
        )
    elif row is None and ref:
        row = db.one(STEP_SELECT + " WHERE s.claim_token=%s", (ref,))
    if row and plan_code and row["plan_code"] != plan_code:
        raise HTTPException(404, "这个步骤不属于该换位案。")
    return step_out(row)


def remember_response(db, key, scope, resource_id, value):
    if not key:
        return
    db.execute(
        """INSERT INTO idempotent_requests
               (idempotency_key,request_scope,resource_id,response_json,status_code)
           VALUES (%s,%s,%s,%s,200) ON CONFLICT (idempotency_key) DO NOTHING""",
        (key[:120], scope, str(resource_id)[:80], json.dumps(value, ensure_ascii=False, default=str)),
    )


def prior_response(db, key, expected_resource=None):
    if not key:
        return None
    row = db.one("SELECT * FROM idempotent_requests WHERE idempotency_key=%s", (key[:120],))
    if not row:
        return None
    if expected_resource and row["resource_id"] and row["resource_id"] != str(expected_resource):
        raise HTTPException(409, "幂等键已用于另一项操作。")
    return json.loads(row["response_json"])


def require_approved_plan(db, code):
    plan = db.one("SELECT * FROM rack_plans WHERE code=%s", (code,))
    if not plan:
        raise HTTPException(404, "找不到换位案。")
    lock_tower(db, plan["tower_code"])
    fresh = db.one("SELECT * FROM rack_plans WHERE code=%s", (code,))
    if fresh["status"] != "approved":
        raise HTTPException(409, "只有已审布置可以排回装步骤。")
    return fresh


def ensure_actual_saved(db, tower):
    rows = db.all("SELECT COUNT(*) AS n FROM actual_placements WHERE tower_code=%s", (tower,))
    if rows[0]["n"]:
        actual, _source = load_actual(db, tower)
        return actual
    actual, source = load_actual(db, tower)
    if source != "empty":
        save_actual(db, tower, actual)
    return actual


def generate_steps(db, code, payload=None, header_key=None):
    plan = require_approved_plan(db, code)
    tower = plan["tower_code"]
    key = extract_key(payload, header_key)

    claimed = db.one(
        "SELECT id FROM reassembly_steps WHERE tower_code=%s AND status='claimed' LIMIT 1",
        (tower,),
    )
    if claimed:
        active = db.one(STEP_SELECT + " WHERE s.id=%s", (claimed["id"],))
        raise api_error(
            409,
            "claimed_step_open",
            "本塔已有一支已领步骤；请先确认并报清实况，再重新接排。",
            step=step_out(active),
        )

    reported_state = extract_state(payload)
    if reported_state:
        actual = save_actual(db, tower, reported_state)
    else:
        actual = ensure_actual_saved(db, tower)
    if not [serial for slot, serial in actual.items() if slot in RACK_SLOTS]:
        raise api_error(409, "actual_positions_missing", "缺少实挂位，无法排最少搬动步骤。")

    target = target_map(db, code)
    actual_serials = {serial for serial in actual.values() if serial}
    target_serials = {serial for serial in target.values() if serial}
    if actual_serials != target_serials:
        raise api_error(
            409,
            "actual_positions_incomplete",
            "实挂位中的六支音簧与已审布置不一致，不能接排。",
        )

    run, groups = current_groups(db, tower)
    try:
        path = moves.plan_moves(actual, target, groups)
    except moves.MovePlanningError as exc:
        # The route transaction rolls back through this HTTPException.  The
        # FastAPI handler for ReassemblyBlocked persists the stop after that
        # transaction/tower lock has been released.
        raise ReassemblyBlocked(tower, code, str(exc)) from exc

    db.execute(
        "UPDATE reassembly_steps SET status='invalid', invalid_reason='superseded_by_replan' "
        "WHERE tower_code=%s AND status='pending'",
        (tower,),
    )
    generation_row = db.one(
        "SELECT COALESCE(MAX(generation),0)+1 AS next_generation "
        "FROM reassembly_steps WHERE plan_code=%s",
        (code,),
    )
    generation = generation_row["next_generation"]
    for move in path:
        db.execute(
            """INSERT INTO reassembly_steps
                   (tower_code,plan_code,generation,step_no,chime_serial,from_slot,to_slot,
                    group_signature,status)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'pending')""",
            (tower, code, generation, move["step_no"], move["chime_serial"],
             move["from_slot"], move["to_slot"], run["signature"]),
        )
    upsert_order(
        db, tower, code, "ready" if not path else "active", generation,
        reason="" if path else "实挂位已与目标一致，等待六支复点确认。",
        key=key,
    )
    return reassembly_state(db, tower, code)


def _resolve_tower_plan(db, tower=None, code=None):
    if code:
        plan = db.one("SELECT * FROM rack_plans WHERE code=%s", (code,))
        if not plan:
            raise HTTPException(404, "找不到换位案。")
        return plan["tower_code"], plan
    if not tower:
        raise HTTPException(400, "缺少钟塔或换位案。")
    tower_row = lock_tower(db, tower)
    order = db.one("SELECT * FROM reassembly_orders WHERE tower_code=%s", (tower,))
    if order:
        plan = db.one("SELECT * FROM rack_plans WHERE code=%s", (order["plan_code"],))
        if plan:
            return tower, plan
    plan = db.one(
        """SELECT * FROM rack_plans WHERE tower_code=%s AND status='approved'
           ORDER BY code LIMIT 1""",
        (tower,),
    )
    if not plan:
        raise HTTPException(409, "这座钟塔没有可领取步骤的已审布置。")
    return tower, plan


def claim_next(db, code=None, tower=None, payload=None, header_key=None):
    tower, plan = _resolve_tower_plan(db, tower, code)
    lock_tower(db, tower)
    code = plan["code"]

    claimed = db.one(
        "SELECT id FROM reassembly_steps WHERE tower_code=%s AND status='claimed' LIMIT 1",
        (tower,),
    )
    if claimed:
        row = db.one(STEP_SELECT + " WHERE s.id=%s", (claimed["id"],))
        raise api_error(
            409,
            "step_already_claimed",
            "每塔一次只能领一支步骤；请先确认当前步骤或报清实况。",
            step=step_out(row),
        )

    pending = db.one(
        """SELECT id FROM reassembly_steps
           WHERE tower_code=%s AND status='pending'
           ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED""",
        (tower,),
    )
    if not pending and code:
        generate_steps(db, code, payload, header_key)
        pending = db.one(
            """SELECT id FROM reassembly_steps
               WHERE tower_code=%s AND status='pending'
               ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED""",
            (tower,),
        )
    if not pending:
        done = db.one(
            "SELECT COUNT(*) AS n FROM reassembly_steps WHERE tower_code=%s AND status='done'",
            (tower,),
        )
        raise api_error(
            409,
            "no_pending_steps",
            "没有可领的未领步骤；可能已全部领完，或分组更新后需要接排。",
            done_count=done["n"] if done else 0,
        )

    token = uuid4().hex
    changed = db.execute(
        """UPDATE reassembly_steps
           SET status='claimed', claim_token=%s, claimed_at=CURRENT_TIMESTAMP
           WHERE id=%s AND status='pending'""",
        (token, pending["id"]),
    )
    if not changed:
        raise HTTPException(409, "步骤刚被另一值班员领取，请刷新。")
    upsert_order(db, tower, code, "active")
    row = db.one(STEP_SELECT + " WHERE s.id=%s", (pending["id"],))
    return step_out(row)


def claim_step(db, step_ref, plan_code=None):
    """Claim a specific pending step, enforcing one open claim per tower."""
    candidate = find_step(db, step_ref, plan_code)
    if candidate is None:
        raise HTTPException(404, "找不到搬动步骤。")
    tower = candidate["tower_code"]
    lock_tower(db, tower)
    step = find_step(db, step_ref, plan_code)

    existing = db.one(
        "SELECT id FROM reassembly_steps WHERE tower_code=%s AND status='claimed' LIMIT 1",
        (tower,),
    )
    if existing:
        if step["status"] == "claimed" and str(existing["id"]) == str(step["id"]):
            return step_out(db.one(STEP_SELECT + " WHERE s.id=%s", (step["id"],)))
        active = step_out(db.one(STEP_SELECT + " WHERE s.id=%s", (existing["id"],)))
        raise api_error(
            409,
            "step_already_claimed",
            "每塔一次只能领一支步骤；请先确认当前步骤或报清实况。",
            step=active,
        )

    if step["status"] != "pending":
        raise api_error(
            409,
            "step_not_claimable",
            "只有未领的待办步骤可以领取。",
            step=step,
        )
    first = db.one(
        "SELECT id FROM reassembly_steps WHERE tower_code=%s AND status='pending' ORDER BY id LIMIT 1",
        (tower,),
    )
    if first and str(first["id"]) != str(step["id"]):
        raise api_error(
            409,
            "step_order_required",
            "请先领取排在前面的步骤。",
            next_step=step_out(db.one(STEP_SELECT + " WHERE s.id=%s", (first["id"],))),
        )

    token = uuid4().hex
    changed = db.execute(
        """UPDATE reassembly_steps SET status='claimed', claim_token=%s, claimed_at=CURRENT_TIMESTAMP
           WHERE id=%s AND status='pending'""",
        (token, step["id"]),
    )
    if not changed:
        raise HTTPException(409, "步骤刚被另一值班员领取，请刷新。")
    upsert_order(db, tower, step["plan_code"], "active", step["generation"])
    return step_out(db.one(STEP_SELECT + " WHERE s.id=%s", (step["id"],)))


def next_step(db, tower=None, code=None):
    """Return the open claim if present, otherwise the first pending step."""
    where = []
    params = []
    if tower:
        where.append("s.tower_code=%s")
        params.append(tower)
    if code:
        where.append("s.plan_code=%s")
        params.append(code)
    sql = STEP_SELECT
    condition = " WHERE " + " AND ".join(where) if where else " WHERE 1=1"
    claimed = db.one(sql + condition + " AND s.status='claimed' LIMIT 1", tuple(params))
    if claimed:
        return step_out(claimed)
    return step_out(db.one(sql + condition + " AND s.status='pending' ORDER BY s.id LIMIT 1", tuple(params)))


def _apply_expected(actual, step):
    expected = dict(actual)
    if expected.get(step["from_slot"]) != step["chime_serial"]:
        raise api_error(
            409,
            "actual_does_not_match_step",
            "复点位置与已领步骤的起点不一致，请直接报清当前实况后接排。",
        )
    if expected.get(step["to_slot"]):
        raise api_error(
            409,
            "destination_not_empty",
            "这一步的目标位置不是空位；请报清当前实况后接排。",
        )
    expected[step["to_slot"]] = step["chime_serial"]
    expected[step["from_slot"]] = None
    return moves.complete_state(expected)


def confirm_step(db, step_ref, payload=None, header_key=None, plan_code=None):
    data = payload_data(payload)
    key = extract_key(payload, header_key)
    prior = prior_response(db, key, step_ref)
    if prior is not None:
        return prior

    raw = find_step(db, step_ref, plan_code)
    if raw is None:
        raise HTTPException(404, "找不到搬动步骤。")
    tower = raw["tower_code"]
    lock_tower(db, tower)
    step = find_step(db, step_ref, plan_code)

    if step["status"] == "done":
        remember_response(db, key, "confirm_step", step["id"], step)
        return step
    if step["status"] != "claimed":
        raise api_error(
            409,
            "step_not_claimed",
            "只有已领取的步骤可以确认。",
            step=step,
        )

    before, _source = load_actual(db, tower)
    expected_after = _apply_expected(before, step)
    reported = extract_state(payload)
    divergence = False
    if reported:
        after = save_actual(db, tower, reported)
        divergence = after != expected_after
    else:
        save_actual(db, tower, expected_after)
        after = expected_after

    note = extract_note(payload)
    db.execute(
        """UPDATE reassembly_steps
           SET status='done', confirmed_at=CURRENT_TIMESTAMP,
               confirmation_note=%s, idempotency_key=COALESCE(NULLIF(%s,''), idempotency_key)
           WHERE id=%s AND status='claimed'""",
        (note, key or "", step["id"]),
    )
    if divergence:
        db.execute(
            "UPDATE reassembly_steps SET status='invalid', invalid_reason='actual_position_changed' "
            "WHERE tower_code=%s AND status='pending'",
            (tower,),
        )
        upsert_order(db, tower, step["plan_code"], "needs_replan", step["generation"])
    else:
        remaining = db.one(
            "SELECT COUNT(*) AS n FROM reassembly_steps WHERE tower_code=%s AND status IN ('pending','claimed')",
            (tower,),
        )
        status = "ready" if remaining and remaining["n"] == 0 else "active"
        upsert_order(db, tower, step["plan_code"], status, step["generation"])

    result = find_step(db, step["id"])
    result["diverged_from_planned"] = divergence
    result["actual_positions"] = after
    remember_response(db, key, "confirm_step", step["id"], result)
    return result


def report_actual(db, tower, payload=None, header_key=None):
    lock_tower(db, tower)
    key = extract_key(payload, header_key)
    prior = prior_response(db, key, tower)
    if prior is not None:
        return prior
    state = extract_state(payload)
    if not state:
        raise HTTPException(422, "请报清六个挂位和临时位的当前实况。")
    saved = save_actual(db, tower, state)
    note = extract_note(payload)

    claimed_row = db.one(
        "SELECT id FROM reassembly_steps WHERE tower_code=%s AND status='claimed' LIMIT 1",
        (tower,),
    )
    if claimed_row:
        step = find_step(db, claimed_row["id"])
        before = _before_from_saved(db, tower, step)
        expected_after = _apply_expected(before, step) if before is not None else None
        # The report is authoritative; when the previous truth cannot be
        # reconstructed as this exact move, force a replan from the report.
        divergence = expected_after is None or saved != expected_after
        db.execute(
            """UPDATE reassembly_steps SET status='done', confirmed_at=CURRENT_TIMESTAMP,
                   confirmation_note=%s, idempotency_key=COALESCE(NULLIF(%s,''), idempotency_key)
               WHERE id=%s AND status='claimed'""",
            (note, key or "", claimed_row["id"]),
        )
        if divergence:
            db.execute(
                "UPDATE reassembly_steps SET status='invalid', invalid_reason='actual_report_diverged' "
                "WHERE tower_code=%s AND status='pending'",
                (tower,),
            )
        order = db.one("SELECT * FROM reassembly_orders WHERE tower_code=%s", (tower,))
        if order:
            upsert_order(db, tower, order["plan_code"], "needs_replan", order["generation"], note=note, key=key)
    else:
        invalidate_pending(db, tower, "manual_actual_report")
        order = db.one("SELECT * FROM reassembly_orders WHERE tower_code=%s", (tower,))
        if order and note:
            upsert_order(db, tower, order["plan_code"], "needs_replan", order["generation"], note=note)

    result = reassembly_state(db, tower)
    remember_response(db, key, "report_actual", tower, result)
    return result


def _before_from_saved(db, tower, step):
    # save_actual has already replaced "before"; reconstruct expected before by
    # reversing the claimed move when the saved report is its expected after.
    current, _ = load_actual(db, tower)
    reversed_state = dict(current)
    if reversed_state.get(step["to_slot"]) == step["chime_serial"] and not reversed_state.get(step["from_slot"]):
        reversed_state[step["from_slot"]] = step["chime_serial"]
        reversed_state[step["to_slot"]] = None
        try:
            return moves.complete_state(reversed_state)
        except moves.MovePlanningError:
            return None
    return None


def stop(db, tower=None, code=None, payload=None):
    tower, plan = _resolve_tower_plan(db, tower, code)
    data = payload_data(payload)
    reason = (data.get("reason") or data.get("blocked_reason") or "现场报告走不通，已报停。")
    reason = str(reason)[:300]
    db.execute(
        "UPDATE reassembly_steps SET status='stopped' WHERE tower_code=%s AND status IN ('pending','claimed')",
        (tower,),
    )
    upsert_order(db, tower, plan["code"], "blocked", reason=reason)
    return reassembly_state(db, tower, plan["code"])


def verify_installation(db, code, payload=None, header_key=None):
    """Persist an optional final recount and enforce six-slot current grouping."""
    plan = db.one("SELECT * FROM rack_plans WHERE code=%s", (code,))
    if not plan:
        raise HTTPException(404, "找不到换位案。")
    tower = plan["tower_code"]
    lock_tower(db, tower)

    reported = extract_state(payload)
    if reported:
        save_actual(db, tower, reported)

    actual, source = load_actual(db, tower)
    target = target_map(db, code)
    missing = [slot for slot in RACK_SLOTS if not actual.get(slot)]
    temp_occupied = bool(actual.get(TEMP_SLOT))
    if missing or temp_occupied:
        raise api_error(
            409,
            "recheck_incomplete",
            "六支音簧尚未全部复点到位，或临时位仍有音簧。",
            missing_slots=missing,
            temp_occupied=temp_occupied,
        )
    mismatches = [
        {"slot": slot, "actual": actual.get(slot), "target": target.get(slot)}
        for slot in RACK_SLOTS if actual.get(slot) != target.get(slot)
    ]
    if mismatches:
        raise api_error(
            409,
            "positions_mismatch",
            "复点位置与已审布置不一致，不能换在架案。",
            mismatches=mismatches,
        )

    run, groups = current_groups(db, tower)
    assessment = inspect(
        [{"slot": slot, "chime_serial": actual[slot]} for slot in RACK_SLOTS],
        groups,
    )
    if not assessment["complete"] or assessment["unmeasured"] or assessment["conflicts"]:
        raise api_error(
            409,
            "current_group_check_failed",
            "六支复点位置未通过当前测振分组检查，不能换在架案。",
            assessment=assessment,
        )

    # Final recount supersedes any unconfirmed bookkeeping steps.
    db.execute(
        "UPDATE reassembly_steps SET status='done', confirmed_at=COALESCE(confirmed_at,CURRENT_TIMESTAMP) "
        "WHERE tower_code=%s AND status='claimed'",
        (tower,),
    )
    db.execute(
        "UPDATE reassembly_steps SET status='invalid', invalid_reason='final_recount_confirmed' "
        "WHERE tower_code=%s AND status='pending'",
        (tower,),
    )
    return {
        "actual": actual,
        "assessment": assessment,
        "signature": run["signature"],
        "fingerprint_current": plan["signature"] == run["signature"],
        "source": source,
    }


def reassembly_state(db, tower, code=None):
    order = db.one("SELECT * FROM reassembly_orders WHERE tower_code=%s", (tower,))
    if code is None and order:
        code = order["plan_code"]
    plan = db.one("SELECT * FROM rack_plans WHERE code=%s", (code,)) if code else None
    if code and not plan:
        raise HTTPException(404, "找不到换位案。")

    actual, source = load_actual(db, tower)
    target = {slot: None for slot in ALL_SLOTS}
    if code:
        target_rows = db.all(
            "SELECT slot,chime_serial FROM rack_placements WHERE plan_code=%s ORDER BY slot",
            (code,),
        )
        target.update(moves.coerce_positions(target_rows))
    steps = list_steps(db, code=code, tower=tower) if code else list_steps(db, tower=tower)
    active_step = next((step for step in steps if step["status"] == "claimed"), None)

    run = latest(db, tower)
    groups = {row["chime_serial"]: row["frequency_group"] for row in run["members"]} if run else {}
    actual_report = inspect(
        [{"slot": slot, "chime_serial": serial} for slot, serial in actual.items()
         if slot in RACK_SLOTS and serial],
        groups,
    ) if groups else None
    six_in_place = (
        all(actual.get(slot) for slot in RACK_SLOTS)
        and not actual.get(TEMP_SLOT)
        and all(actual.get(slot) == target.get(slot) for slot in RACK_SLOTS)
    ) if target else False
    group_ok = bool(
        run and run.get("current") and actual_report
        and actual_report["complete"] and not actual_report["unmeasured"]
        and not actual_report["conflicts"]
    )
    status = order["status"] if order else ("ready" if six_in_place else "planning")
    return {
        "tower_code": tower,
        "plan_code": code,
        "temp_slot": TEMP_SLOT,
        "slot_order": list(ALL_SLOTS),
        "actual_positions": actual,
        "actual_source": source,
        "target_positions": target,
        "steps": steps,
        "active_step": active_step,
        "claimed_step": active_step,
        "current_step": active_step,
        "order": dict(order) if order else None,
        "status": status,
        "blocked": status == "blocked",
        "blocked_reason": order["blocked_reason"] if order else "",
        "grouping_current": bool(run and run.get("current")),
        "current_signature": run["signature"] if run else None,
        "six_in_place": six_in_place,
        "group_check_passed": group_ok and six_in_place,
        "can_install": six_in_place and group_ok,
        "actual_assessment": actual_report,
        "counts": {
            "total": len(steps),
            "pending": sum(step["status"] == "pending" for step in steps),
            "claimed": sum(step["status"] == "claimed" for step in steps),
            "done": sum(step["status"] == "done" for step in steps),
            "invalid": sum(step["status"] == "invalid" for step in steps),
        },
    }
