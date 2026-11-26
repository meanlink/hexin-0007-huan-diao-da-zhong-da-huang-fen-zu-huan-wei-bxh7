from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .enums import Slot


class SweepInput(BaseModel):
    tested_at: datetime
    fundamental_hz: float = Field(ge=100, le=4000)
    second_hz: float = Field(gt=100, le=8000)
    third_hz: float = Field(gt=100, le=12000)
    decay_ms: float = Field(ge=100, le=10000)
    operator_note: str = Field(min_length=2, max_length=180)

    @field_validator("tested_at")
    @classmethod
    def desktop_time(cls, value):
        if value.tzinfo is not None:
            raise ValueError("使用钟楼当地时间。")
        return value

    @model_validator(mode="after")
    def bands_in_order(self):
        if not self.fundamental_hz < self.second_hz < self.third_hz:
            raise ValueError("主频与二、三响应峰须按频率递增。")
        return self


class NewPlan(BaseModel):
    code: str = Field(pattern=r"^[A-Z0-9-]{3,24}$")


class ArrangementInput(BaseModel):
    placements: dict[Slot, str]

    @field_validator("placements")
    @classmethod
    def one_per_slot(cls, values):
        if len(set(values.values())) != len(values):
            raise ValueError("同一音簧只能占一个挂位。")
        return values


class InstallInput(BaseModel):
    model_config = ConfigDict(extra="allow")

    note: str | None = Field(default=None, min_length=8, max_length=200)
    placements: dict[str, str | None] | list[dict[str, Any]] | None = None
    actual: Any = None
    actual_positions: Any = None
    current: Any = None
    current_positions: Any = None
    positions: Any = None
    recheck: Any = None
    idempotency_key: str | None = Field(default=None, max_length=120)

    @field_validator("note", mode="before")
    @classmethod
    def strip_note(cls, value):
        return value.strip() if isinstance(value, str) else value


class ReplanInput(BaseModel):
    model_config = ConfigDict(extra="allow")

    actual: Any = None
    actual_positions: Any = None
    current: Any = None
    current_positions: Any = None
    positions: Any = None
    start: Any = None
    placements: Any = None
    idempotency_key: str | None = Field(default=None, max_length=120)


class ConfirmStepInput(BaseModel):
    model_config = ConfigDict(extra="allow")

    idempotency_key: str | None = Field(default=None, max_length=120)
    key: str | None = Field(default=None, max_length=120)
    request_id: str | None = Field(default=None, max_length=120)
    client_token: str | None = Field(default=None, max_length=120)
    note: str | None = Field(default=None, max_length=200)
    confirmation_note: str | None = Field(default=None, max_length=200)
    actual: Any = None
    actual_positions: Any = None
    current: Any = None
    current_positions: Any = None
    positions: Any = None
    placements: Any = None
    report: Any = None
    recheck: Any = None


class RecheckInput(BaseModel):
    model_config = ConfigDict(extra="allow")

    placements: Any = None
    actual: Any = None
    actual_positions: Any = None
    current: Any = None
    positions: Any = None
    state: Any = None
    note: str | None = Field(default=None, max_length=200)
    idempotency_key: str | None = Field(default=None, max_length=120)
