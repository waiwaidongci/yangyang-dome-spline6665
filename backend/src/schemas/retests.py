from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class RetestPlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    dataset_id: UUID
    shift: str = Field(min_length=1, max_length=40)
    tolerance_cd_m2: float = Field(default=5.0, gt=0, le=20)


class RetestReadingInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True,
                              allow_inf_nan=False)
    angle_deg: float = Field(ge=0, le=88)
    luminance_cd_m2: float = Field(ge=0, le=120)
    reading_id: str | None = Field(default=None, min_length=1, max_length=48,
                                   pattern=r"^[A-Za-z0-9._-]+$")
    retry: bool = False


class RetestPlanItem(BaseModel):
    id: UUID
    dataset_id: UUID
    shift: str
    state: str
    tolerance_cd_m2: float
    selected_angles: list[float]
    dispatched: list[dict[str, Any]]
    readings: list[dict[str, Any]]
    tolerance_mask: int
    worst_case: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class DisagreementSegment(BaseModel):
    start_deg: float
    end_deg: float
    length_deg: float


class RetestReadback(BaseModel):
    plan_id: UUID
    dataset_id: UUID
    state: str
    shift: str | None
    reflagged: bool
    total_length_deg: float
    segments: list[DisagreementSegment]
    readings: list[dict[str, Any]]
    dispatched: list[dict[str, Any]]
    surviving_spline_count: int
    worst_case: dict[str, Any]
