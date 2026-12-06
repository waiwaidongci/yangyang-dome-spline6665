"""Persistent workflow for the two concurrent edge retests."""
from src.database import pool
from src.domain import retest
from src.domain.numeric import number
from src.errors import Problem
from src.models import audit, datasets, retests


def _ensemble_payload(ensemble):
    return {
        "tolerance_cd_m2": number(ensemble["tolerance"]),
        "survivors": [
            {
                "interior_knots": spline["interior_knots"],
                "holdout_mae_cd_m2": spline["holdout_mae_cd_m2"],
                "coefficients": [number(value) for value in spline["coefficients"]],
                "knots": [number(value) for value in spline["knots"]],
            }
            for spline in ensemble["survivors"]
        ],
        "candidates": [
            {"interior_knots": spline["interior_knots"],
             "holdout_mae_cd_m2": spline["holdout_mae_cd_m2"],
             "passed": spline["passed"]}
            for spline in ensemble["candidates"]
        ],
    }


def create_plan(dataset_id, actor_id, shift, tolerance):
    with pool.connection() as conn:
        dataset = datasets.retrieve(conn, dataset_id)
        if dataset is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        rows = dataset["rows"]
    try:
        ensemble = retest.build_ensemble(rows, tolerance=tolerance)
        plan = retest.plan_retests(ensemble)
    except ValueError as error:
        raise Problem(422, "retest_not_plannable", str(error)) from None
    payload = {
        "dataset_id": dataset_id,
        "created_by": actor_id,
        "shift": shift,
        "state": "planned",
        "tolerance_cd_m2": number(ensemble["tolerance"]),
        "selected_angles": plan.snapshot()["selected_angles"],
        "dispatched": plan.snapshot()["dispatched"],
        "readings": [],
        "tolerance_mask": plan.tolerance_mask,
        "ensemble": _ensemble_payload(ensemble),
        "worst_case": {
            "baseline_disagreement_length_deg": number(plan.baseline_length),
            "worst_case_after_first_deg": number(plan.worst_case_after_first),
            "worst_case_after_both_deg": number(plan.worst_case_after_both),
        },
    }
    with pool.connection() as conn:
        record = retests.insert(conn, payload)
        audit.record(conn, actor_id, "retest.planned", record["id"],
                     {"dataset_id": str(dataset_id), "shift": shift})
    return record


def _load_plan(plan_id):
    with pool.connection() as conn:
        record = retests.retrieve(conn, plan_id)
    if record is None:
        raise Problem(404, "retest_plan_missing", "Retest plan was not found.")
    return record


def get_plan(plan_id):
    return _load_plan(plan_id)


def _rebuild_ensemble(record):
    stored = record["ensemble"]
    # Rebuild via the original batch so the deterministic holdout split and
    # candidate angles stay identical across processes.
    with pool.connection() as conn:
        dataset = datasets.retrieve(conn, record["dataset_id"])
    knot_counts = [item["interior_knots"] for item in stored["candidates"]]
    ensemble = retest.build_ensemble(
        dataset["rows"], knot_counts=knot_counts,
        tolerance=record["tolerance_cd_m2"],
    )
    expected = [item["interior_knots"] for item in ensemble["survivors"]]
    if expected != [item["interior_knots"] for item in stored["survivors"]]:
        raise Problem(500, "ensemble_mismatch",
                      "Stored spline ensemble cannot be reconstructed.")
    return ensemble


def add_reading(plan_id, actor_id, angle, luminance, reading_id, retry):
    record = _load_plan(plan_id)
    ensemble = _rebuild_ensemble(record)
    plan = retest.RetestPlan(
        ensemble=ensemble,
        selected=list(record["selected_angles"]),
        remaining_slots=0,
        dispatched=[dict(item) for item in record["dispatched"]],
        readings=[dict(item) for item in record["readings"]],
        tolerance_mask=record["tolerance_mask"],
    )
    try:
        plan.record_reading(angle, luminance, reading_id=reading_id, retry=retry)
    except ValueError as error:
        raise Problem(422, "invalid_retest_reading", str(error)) from None
    state = "reflagged" if plan.reflagged else "observing"
    updated = _persist(plan_id, plan, state)
    with pool.connection() as conn:
        audit.record(conn, actor_id, "retest.reading", plan_id,
                     {"angle_deg": angle, "retry": retry,
                      "reflagged": plan.reflagged})
    return updated


def _persist(plan_id, plan, state):
    snapshot = plan.snapshot()
    with pool.connection() as conn:
        return retests.update(conn, plan_id, {
            "state": state,
            "dispatched": snapshot["dispatched"],
            "readings": snapshot["readings"],
            "tolerance_mask": snapshot["tolerance_mask"],
        })


def close_plan(plan_id, actor_id):
    record = _load_plan(plan_id)
    state = "reflagged" if record["tolerance_mask"] == 0 else "closed"
    with pool.connection() as conn:
        updated = retests.update(conn, plan_id, {"state": state})
        audit.record(conn, actor_id, "retest.closed", plan_id, {"state": state})
    return updated


def readback(plan_id, shift):
    record = _load_plan(plan_id)
    ensemble = _rebuild_ensemble(record)
    plan = retest.RetestPlan(
        ensemble=ensemble,
        selected=list(record["selected_angles"]),
        remaining_slots=0,
        dispatched=[dict(item) for item in record["dispatched"]],
        readings=[dict(item) for item in record["readings"]],
        tolerance_mask=record["tolerance_mask"],
    )
    result = plan.current_segments(shift=shift or record["shift"])
    return {
        "plan_id": plan_id,
        "dataset_id": record["dataset_id"],
        "state": record["state"],
        "shift": result["shift"],
        "reflagged": result["reflagged"],
        "total_length_deg": result["total_length_deg"],
        "segments": result["segments"],
        "readings": list(record["readings"]),
        "dispatched": list(record["dispatched"]),
        "surviving_spline_count": int(bin(record["tolerance_mask"]).count("1")),
        "worst_case": record["worst_case"],
    }
