from fastapi import APIRouter, Depends, Header, HTTPException

from infra.auth import access
from infra.db import tx
from infra.queue import enqueue

from clocktower import handover, inventory, reassembly, resonance
from clocktower.demo import seed
from clocktower.schemas import (
    ArrangementInput,
    ConfirmStepInput,
    InstallInput,
    NewPlan,
    RecheckInput,
    ReplanInput,
    SweepInput,
)

router = APIRouter()
JOBS = {"estimate-tower-resonance": resonance.job}
read = Depends(access())
write = Depends(access("operator", "admin"))
authorize = Depends(access("admin"))


@router.get("/towers", dependencies=[read])
def tower_list():
    with tx() as db:
        return db.all(inventory.TOWERS)


@router.get("/towers/{tower}/chimes", dependencies=[read])
def asset_list(tower: str):
    with tx() as db:
        return db.all(inventory.CHIMES, (tower,))


@router.get("/towers/{tower}/sweeps", dependencies=[read])
def current_sweeps(tower: str):
    with tx() as db:
        return db.all(inventory.LATEST_SWEEPS, (tower,))


@router.get("/chimes/{serial}/sweeps", dependencies=[read])
def previous_sweeps(serial: str):
    with tx() as db:
        return inventory.chime_sweeps(db, serial)


@router.post("/chimes/{serial}/sweeps", status_code=201, dependencies=[write])
def record_sweep(serial: str, values: SweepInput):
    with tx() as db:
        return inventory.add_sweep(db, serial, values)


@router.get("/towers/{tower}/resonance", dependencies=[read])
def latest_groups(tower: str):
    with tx() as db:
        return resonance.latest(db, tower)


@router.post("/towers/{tower}/resonance", status_code=202, dependencies=[write])
def compute_groups(tower: str):
    with tx() as db:
        if len(resonance.active_signals(db, tower)) < 6:
            raise HTTPException(409, "尚未收集至少六支音簧的测振响应。")
    return {"job_id": enqueue("estimate-tower-resonance", {"tower": tower})}


@router.get("/towers/{tower}/plans", dependencies=[read])
def rack_plans(tower: str):
    with tx() as db:
        return handover.list_plans(db, tower)


@router.post("/towers/{tower}/plans", status_code=201, dependencies=[write])
def create_plan(tower: str, values: NewPlan):
    with tx() as db:
        return handover.start(db, tower, values.code)


@router.put("/plans/{code}/placements", dependencies=[write])
def adjust_plan(code: str, values: ArrangementInput):
    with tx() as db:
        return handover.arrange(db, code, values)


@router.get("/plans/{code}/assessment", dependencies=[read])
def conflicts(code: str):
    with tx() as db:
        return handover.assess(db, code)


@router.post("/plans/{code}/approve", dependencies=[authorize])
def approve_arrangement(code: str):
    with tx() as db:
        return handover.approve(db, code)


@router.get("/towers/{tower}/reassembly", dependencies=[read])
def tower_reassembly(tower: str):
    with tx() as db:
        return reassembly.reassembly_state(db, tower)


@router.post("/towers/{tower}/recheck", dependencies=[write])
def tower_recheck(
    tower: str,
    values: RecheckInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return reassembly.report_actual(db, tower, values, idempotency_key)


@router.put("/towers/{tower}/actual-placements", dependencies=[write])
def put_actual_placements(
    tower: str,
    values: RecheckInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return reassembly.report_actual(db, tower, values, idempotency_key)


@router.get("/towers/{tower}/steps/next", dependencies=[read])
def read_tower_next_step(tower: str):
    with tx() as db:
        step = reassembly.next_step(db, tower=tower)
        if not step:
            raise HTTPException(404, "没有待领取或已领取的步骤。")
        return step


@router.get("/plans/{code}/steps/next", dependencies=[read])
def read_plan_next_step(code: str):
    with tx() as db:
        step = reassembly.next_step(db, code=code)
        if not step:
            raise HTTPException(404, "没有待领取或已领取的步骤。")
        return step


@router.post("/towers/{tower}/steps/claim", dependencies=[write])
def claim_tower_step(
    tower: str,
    values: ReplanInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return reassembly.claim_next(db, tower=tower, payload=values, header_key=idempotency_key)


@router.get("/towers/{tower}/steps", dependencies=[read])
def tower_steps(tower: str, active: bool = False):
    with tx() as db:
        return reassembly.list_steps(db, tower=tower, active_only=active)


@router.post("/towers/{tower}/reassembly/stop", dependencies=[write])
def stop_tower_reassembly(tower: str, values: RecheckInput | None = None):
    with tx() as db:
        return reassembly.stop(db, tower=tower, payload=values)


@router.get("/plans/{code}/reassembly", dependencies=[read])
def plan_reassembly(code: str):
    with tx() as db:
        plan = handover.plan(db, code)
        return reassembly.reassembly_state(db, plan["tower_code"], code)


@router.post("/plans/{code}/reassembly", dependencies=[write])
def plan_reassembly_generate(
    code: str,
    values: ReplanInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return reassembly.generate_steps(db, code, values, idempotency_key)


@router.post("/plans/{code}/reassembly/plan", dependencies=[write])
def plan_reassembly_alias(
    code: str,
    values: ReplanInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return reassembly.generate_steps(db, code, values, idempotency_key)


@router.post("/plans/{code}/reassembly/stop", dependencies=[write])
def stop_plan_reassembly(code: str, values: RecheckInput | None = None):
    with tx() as db:
        return reassembly.stop(db, code=code, payload=values)


@router.get("/plans/{code}/steps", dependencies=[read])
def plan_steps(code: str, active: bool = False):
    with tx() as db:
        return reassembly.list_steps(db, code=code, active_only=active)


@router.post("/plans/{code}/steps", dependencies=[write])
def create_plan_steps(
    code: str,
    values: ReplanInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        state = reassembly.generate_steps(db, code, values, idempotency_key)
        return state["steps"]


@router.post("/plans/{code}/steps/plan", dependencies=[write])
def plan_plan_steps(
    code: str,
    values: ReplanInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return reassembly.generate_steps(db, code, values, idempotency_key)


@router.post("/plans/{code}/steps/claim", dependencies=[write])
def claim_plan_step(
    code: str,
    values: ReplanInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return reassembly.claim_next(db, code=code, payload=values, header_key=idempotency_key)


@router.post("/plans/{code}/steps/{step_ref}/claim", dependencies=[write])
def claim_named_plan_step(code: str, step_ref: str):
    with tx() as db:
        return reassembly.claim_step(db, step_ref, code)


@router.post("/steps/{step_ref}/claim", dependencies=[write])
def claim_named_step(step_ref: str):
    with tx() as db:
        return reassembly.claim_step(db, step_ref)


@router.post("/plans/{code}/steps/{step_ref}/confirm", dependencies=[write])
def confirm_plan_step(
    code: str,
    step_ref: str,
    values: ConfirmStepInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return reassembly.confirm_step(db, step_ref, values, idempotency_key, code)


@router.post("/plans/{code}/steps/{step_ref}/report", dependencies=[write])
def report_plan_step(
    code: str,
    step_ref: str,
    values: ConfirmStepInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return reassembly.confirm_step(db, step_ref, values, idempotency_key, code)


@router.post("/steps/confirm", dependencies=[write])
def confirm_step_by_body(
    values: ConfirmStepInput,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    data = values.model_dump()
    step_ref = data.get("step_id") or data.get("id") or data.get("step") or data.get("step_ref")
    if not step_ref:
        raise HTTPException(422, "请提供要确认的步骤编号。")
    with tx() as db:
        return reassembly.confirm_step(db, str(step_ref), values, idempotency_key)


@router.post("/towers/{tower}/steps/confirm", dependencies=[write])
def confirm_tower_step_by_body(
    tower: str,
    values: ConfirmStepInput,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    data = values.model_dump()
    step_ref = data.get("step_id") or data.get("id") or data.get("step") or data.get("step_ref")
    if not step_ref:
        active = None
        with tx() as db:
            state = reassembly.reassembly_state(db, tower)
            active = state.get("active_step")
        if not active:
            raise HTTPException(409, "这座钟塔没有已领取、待确认的步骤。")
        step_ref = active["id"]
    with tx() as db:
        step = reassembly.find_step(db, str(step_ref))
        if not step or step["tower_code"] != tower:
            raise HTTPException(404, "这座钟塔下找不到该步骤。")
        return reassembly.confirm_step(db, str(step_ref), values, idempotency_key)


@router.post("/steps/{step_ref}/confirm", dependencies=[write])
def confirm_step(
    step_ref: str,
    values: ConfirmStepInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return reassembly.confirm_step(db, step_ref, values, idempotency_key)


@router.post("/steps/{step_ref}/report", dependencies=[write])
def report_step(
    step_ref: str,
    values: ConfirmStepInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return reassembly.confirm_step(db, step_ref, values, idempotency_key)


@router.post("/steps/{step_ref}/stop", dependencies=[write])
def stop_step(step_ref: str, values: RecheckInput | None = None):
    with tx() as db:
        step = reassembly.find_step(db, step_ref)
        if not step:
            raise HTTPException(404, "找不到搬动步骤。")
        return reassembly.stop(db, tower=step["tower_code"], code=step["plan_code"], payload=values)


@router.post("/plans/{code}/install", dependencies=[write])
def install_arrangement(
    code: str,
    values: InstallInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        return handover.install(db, code, values, idempotency_key)


@router.post("/plans/{code}/recheck", dependencies=[write])
def plan_recheck(
    code: str,
    values: RecheckInput | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    with tx() as db:
        plan = handover.plan(db, code)
        return reassembly.report_actual(db, plan["tower_code"], values, idempotency_key)


# Vocabulary-tolerant aliases.  The canonical UI uses /steps and /reassembly,
# while integrations often call these resources /moves or /move-steps.
_post_aliases = {
    "/plans/{code}/move-plan": plan_reassembly_generate,
    "/plans/{code}/moves/plan": plan_plan_steps,
    "/plans/{code}/move-steps/plan": plan_plan_steps,
    "/plans/{code}/moves": create_plan_steps,
    "/plans/{code}/move-steps": create_plan_steps,
    "/plans/{code}/moves/claim": claim_plan_step,
    "/plans/{code}/move-steps/claim": claim_plan_step,
    "/steps/{step_ref}/claim": claim_named_step,
    "/move-steps/{step_ref}/claim": claim_named_step,
    "/moves/{step_ref}/claim": claim_named_step,
    "/plans/{code}/steps/{step_ref}/claim": claim_named_plan_step,
    "/plans/{code}/move-steps/{step_ref}/claim": claim_named_plan_step,
    "/plans/{code}/moves/{step_ref}/claim": claim_named_plan_step,
    "/plans/{code}/steps/next": claim_plan_step,
    "/plans/{code}/next-step": claim_plan_step,
    "/towers/{tower}/steps/next": claim_tower_step,
    "/towers/{tower}/next-step": claim_tower_step,
    "/towers/{tower}/claim-next-step": claim_tower_step,
    "/towers/{tower}/steps/claim-next": claim_tower_step,
    "/towers/{tower}/claim-step": claim_tower_step,
    "/towers/{tower}/move-steps/claim": claim_tower_step,
    "/towers/{tower}/moves/claim": claim_tower_step,
    "/towers/{tower}/reassembly/claim": claim_tower_step,
    "/towers/{tower}/actual": tower_recheck,
    "/towers/{tower}/actual-position": tower_recheck,
    "/towers/{tower}/actual-positions/report": tower_recheck,
    "/move-steps/{step_ref}/confirm": confirm_step,
    "/moves/{step_ref}/confirm": confirm_step,
    "/steps/{step_ref}/complete": confirm_step,
    "/steps/{step_ref}/done": confirm_step,
    "/move-steps/{step_ref}/complete": confirm_step,
    "/moves/{step_ref}/complete": confirm_step,
    "/plans/{code}/steps/{step_ref}/complete": confirm_plan_step,
    "/plans/{code}/steps/{step_ref}/done": confirm_plan_step,
}
for path, endpoint in _post_aliases.items():
    router.add_api_route(path, endpoint, methods=["POST"], dependencies=[write])

for path, endpoint in {
    "/plans/{code}/moves": plan_steps,
    "/plans/{code}/move-steps": plan_steps,
}.items():
    router.add_api_route(path, endpoint, methods=["GET"], dependencies=[read])

router.add_api_route("/plans/{code}/move-plan", plan_reassembly, methods=["GET"], dependencies=[read])
router.add_api_route("/plans/{code}/handover", plan_reassembly, methods=["GET"], dependencies=[read])
router.add_api_route("/plans/{code}/reassignment", plan_reassembly, methods=["GET"], dependencies=[read])
router.add_api_route("/plans/{code}/reassignment", plan_reassembly_generate, methods=["POST"], dependencies=[write])
router.add_api_route("/plans/{code}/move", plan_plan_steps, methods=["POST"], dependencies=[write])
router.add_api_route("/plans/{code}/next-step", read_plan_next_step, methods=["GET"], dependencies=[read])
router.add_api_route("/towers/{tower}/handover", tower_reassembly, methods=["GET"], dependencies=[read])
router.add_api_route("/towers/{tower}/reassignment", tower_reassembly, methods=["GET"], dependencies=[read])
router.add_api_route("/towers/{tower}/next-step", read_tower_next_step, methods=["GET"], dependencies=[read])
router.add_api_route("/towers/{tower}/handover/claim", claim_tower_step, methods=["POST"], dependencies=[write])
router.add_api_route("/towers/{tower}/handover/recheck", tower_recheck, methods=["POST"], dependencies=[write])
router.add_api_route("/towers/{tower}/steps", claim_tower_step, methods=["POST"], dependencies=[write])
router.add_api_route("/steps/{step_ref}", confirm_step, methods=["PATCH", "PUT"], dependencies=[write])
