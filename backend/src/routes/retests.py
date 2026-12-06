from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.retests import (
    RetestPlanInput,
    RetestPlanItem,
    RetestReadback,
    RetestReadingInput,
)
from src.services import retests

router = APIRouter(prefix="/retest-plans", tags=["Edge retests"])


@router.post("", response_model=RetestPlanItem, status_code=201)
def create_plan(
    data: RetestPlanInput,
    user=Depends(require(Role.ANALYST)),
):
    # The two dispatches share one shift quota; planning claims both at once.
    if not write_allowed(f"retest:{user['id']}", 8):
        raise Problem(429, "retest_limited", "Retest planning quota reached.")
    return retests.create_plan(
        data.dataset_id, user["id"], data.shift, data.tolerance_cd_m2,
    )


@router.get("/{plan_id}", response_model=RetestPlanItem)
def get_plan(plan_id: UUID, _user=Depends(current_user)):
    return retests.get_plan(plan_id)


@router.post("/{plan_id}/readings", response_model=RetestPlanItem)
def add_reading(
    plan_id: UUID,
    data: RetestReadingInput,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"retest-reading:{user['id']}", 16):
        raise Problem(429, "retest_limited", "Retest reading quota reached.")
    return retests.add_reading(
        plan_id, user["id"], data.angle_deg, data.luminance_cd_m2,
        data.reading_id, data.retry,
    )


@router.post("/{plan_id}/close", response_model=RetestPlanItem)
def close_plan(plan_id: UUID, user=Depends(require(Role.REVIEWER))):
    return retests.close_plan(plan_id, user["id"])


@router.get("/{plan_id}/readback", response_model=RetestReadback)
def readback(
    plan_id: UUID,
    shift: Annotated[str | None, Query(min_length=1, max_length=40)] = None,
    _user=Depends(current_user),
):
    return retests.readback(plan_id, shift)
