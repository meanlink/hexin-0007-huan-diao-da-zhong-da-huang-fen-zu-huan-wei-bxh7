from enum import StrEnum


class PlanStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    INSTALLED = "installed"
    RETIRED = "retired"


class Slot(StrEnum):
    A1 = "A1"
    A2 = "A2"
    A3 = "A3"
    B1 = "B1"
    B2 = "B2"
    B3 = "B3"


TEMP_SLOT = "TEMP"


class StepStatus(StrEnum):
    PENDING = "pending"
    UNCLAIMED = "pending"
    CLAIMED = "claimed"
    DONE = "done"
    CONFIRMED = "done"
    COMPLETED = "done"
    INVALID = "invalid"
    EXPIRED = "invalid"
    BLOCKED = "blocked"
    STOPPED = "stopped"


class ReassemblyStatus(StrEnum):
    PLANNING = "planning"
    READY = "ready"
    ACTIVE = "active"
    REPORT_ACTUAL = "report_actual"
    NEEDS_REPLAN = "needs_replan"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    STOPPED = "stopped"
