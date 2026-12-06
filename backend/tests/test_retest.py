import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.domain import retest
from src.domain.algorithm import evaluate, holdout_split
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows


def make_rows(n=120, seed=7, bump=True):
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        angle = 88 * i / (n - 1)
        lum = 80 - 0.75 * angle + rng.normal(0, 0.8)
        if bump and 55 <= angle <= 60:
            lum += 9 * np.exp(-((angle - 57.5) / 1.2) ** 2)
        rows.append({"id": f"x{i:03d}", "angle_deg": float(angle),
                     "luminance_cd_m2": float(max(lum, 0.5)),
                     "sector": i % 4})
    return rows


def test_holdout_split_matches_legacy_evaluate_order():
    rows = sample_rows()
    angle = np.array([row["angle_deg"] for row in rows], dtype=float)
    train, validate = holdout_split(rows, angle)
    rank_order = sorted(range(len(rows)),
                        key=lambda i: (angle[i], rows[i]["sector"], rows[i]["id"]))
    np.testing.assert_array_equal(validate, np.array(rank_order[2::5]))
    assert len(train) + len(validate) == len(rows)
    # evaluate() must still produce its documented metric and review flags.
    result = evaluate(rows, Parameters(knots=7))
    assert result["metrics"]["holdout_mae_cd_m2"] <= 4.5
    assert len(result["records"]) == len(rows)


def test_ensemble_keeps_only_error_compliant_splines():
    ensemble = retest.build_ensemble(sample_rows())
    knots = [item["interior_knots"] for item in ensemble["candidates"]]
    assert knots == list(range(4, 13))
    assert all(item["passed"] == (item["holdout_mae_cd_m2"] <= 4.5)
               for item in ensemble["candidates"])
    assert [item["interior_knots"] for item in ensemble["survivors"]] == [
        item["interior_knots"] for item in ensemble["candidates"] if item["passed"]
    ]


def test_ensemble_drops_rank_deficient_knot_counts():
    # Too few rows cannot support the widest knot vector.
    rows = sample_rows()[:10]
    ensemble = retest.build_ensemble(rows, knot_counts=range(4, 13))
    assert ensemble["candidates"]
    assert all(
        len(item["coefficients"]) <= len(rows) for item in ensemble["candidates"]
    )


def test_demo_batch_has_no_dark_disagreement():
    ensemble = retest.build_ensemble(sample_rows())
    full = (1 << len(ensemble["survivors"])) - 1
    assert retest.disagreement_segments(ensemble, full) == []
    assert retest.disagreement_length(ensemble, full) == 0.0


def test_disagreement_segments_locate_threshold_crossing():
    ensemble = retest.build_ensemble(make_rows())
    full = (1 << len(ensemble["survivors"])) - 1
    segments = retest.disagreement_segments(ensemble, full)
    assert segments
    for segment in segments:
        assert 0 <= segment["start_deg"] < segment["end_deg"] <= 88
        assert segment["length_deg"] == pytest.approx(
            segment["end_deg"] - segment["start_deg"]
        )
    # Every segment truly straddles the floor for at least two splines.
    for segment in segments:
        midpoint = (segment["start_deg"] + segment["end_deg"]) / 2
        labels = [
            spline["spline"](midpoint) < retest.LUMINANCE_FLOOR
            for spline in ensemble["survivors"]
        ]
        assert any(labels) and not all(labels)


def test_empty_mask_reflags_the_whole_domain():
    ensemble = retest.build_ensemble(make_rows())
    segments = retest.disagreement_segments(ensemble, 0)
    assert segments == [{"start_deg": 0.0, "end_deg": 88.0, "length_deg": 88.0}]
    assert retest.disagreement_length(ensemble, 0) == 88.0


def test_plan_dispatches_two_concurrent_angles_from_candidates():
    ensemble = retest.build_ensemble(sample_rows())
    plan = retest.plan_retests(ensemble)
    assert len(plan.selected) == retest.RETEST_SLOTS
    assert plan.remaining_slots == 0
    candidates = retest.candidate_angles(ensemble)
    assert all(angle in candidates for angle in plan.selected)
    assert len(set(plan.selected)) == 2
    assert all(item["status"] == "pending" for item in plan.dispatched)


def test_planner_is_exhaustively_optimal_when_distinguishable():
    ensemble = retest.build_ensemble(make_rows(), tolerance=0.4)
    plan = retest.plan_retests(ensemble)
    angles = retest.candidate_angles(ensemble)
    hypothesis = {a: retest.hypothesis_masks(ensemble, a) for a in angles}
    lengths = ensemble["lengths"]
    optimal = min(
        max(lengths[left & right]
            for first, second in zip(hypothesis[a], hypothesis[b])
            for left in first for right in second)
        for ia, a in enumerate(angles) for ib, b in enumerate(angles)
        if ia != ib
    )
    assert plan.worst_case_after_both == pytest.approx(optimal, abs=1e-9)
    assert plan.worst_case_after_both <= plan.baseline_length
    assert plan.worst_case_after_both <= plan.worst_case_after_first


def test_late_reading_culls_out_of_tolerance_splines():
    ensemble = retest.build_ensemble(sample_rows())
    plan = retest.plan_retests(ensemble)
    angle = plan.dispatched[0]["angle_deg"]
    predictions = [spline["spline"](angle) for spline in ensemble["survivors"]]
    reading = float(min(predictions))
    snapshot = plan.record_reading(angle, reading, reading_id="late-001")
    expected = sum(
        abs(prediction - reading) <= ensemble["tolerance"] + 1e-9
        for prediction in predictions
    )
    assert snapshot["surviving_spline_count"] == expected
    assert plan.dispatched[0]["status"] == "received"
    assert plan.readings[0]["id"] == "late-001"


def test_reading_outside_all_bands_reflags_batch():
    ensemble = retest.build_ensemble(sample_rows())
    plan = retest.plan_retests(ensemble)
    angle = plan.dispatched[1]["angle_deg"]
    predictions = [spline["spline"](angle) for spline in ensemble["survivors"]]
    plan.record_reading(angle, float(min(predictions)) - 20)
    assert plan.reflagged is True
    readback = plan.current_segments(shift="night")
    assert readback["reflagged"] is True
    assert readback["shift"] == "night"
    assert readback["total_length_deg"] == 88.0


def test_retry_replaces_reading_without_consuming_another_slot():
    ensemble = retest.build_ensemble(sample_rows())
    plan = retest.plan_retests(ensemble)
    angle = plan.dispatched[0]["angle_deg"]
    predictions = [spline["spline"](angle) for spline in ensemble["survivors"]]
    plan.record_reading(angle, float(min(predictions)) - 20, reading_id="bad")
    assert plan.reflagged is True
    assert plan.remaining_slots == 0
    # A corrected retry at the same angle restores compliant splines.
    plan.record_reading(angle, float(np.mean(predictions)),
                        reading_id="good", retry=True)
    assert plan.reflagged is False
    assert plan.remaining_slots == 0
    assert len(plan.readings) == 1
    assert plan.readings[0]["id"] == "good"
    assert plan.readings[0]["retry"] is True


def test_dispatched_angles_are_immutable_and_slots_are_shared():
    ensemble = retest.build_ensemble(sample_rows(), )
    plan = retest.plan_retests(ensemble)
    with pytest.raises(ValueError):
        plan.dispatch(plan.selected[0])
    with pytest.raises(ValueError):
        plan.dispatch(12.3)  # no slot remains
    plan.remaining_slots = 1
    plan.dispatch(12.3)
    assert plan.remaining_slots == 0
    with pytest.raises(ValueError):
        plan.record_reading(99.0, 50.0)  # angle was never dispatched


def test_two_distinct_readings_cumulatively_narrow_survivors():
    ensemble = retest.build_ensemble(sample_rows())
    plan = retest.plan_retests(ensemble)
    first = plan.dispatched[0]["angle_deg"]
    second = plan.dispatched[1]["angle_deg"]
    first_preds = [s["spline"](first) for s in ensemble["survivors"]]
    plan.record_reading(first, float(np.mean(first_preds)), reading_id="a")
    after_first = plan.tolerance_mask
    second_preds = [s["spline"](second) for s in ensemble["survivors"]]
    plan.record_reading(second, float(np.mean(second_preds)), reading_id="b")
    # The second culling can only remove more splines, never restore any.
    assert plan.tolerance_mask & after_first == plan.tolerance_mask
    assert bin(plan.tolerance_mask).count("1") <= bin(after_first).count("1")
    # Reconstructing the same plan from the two stored readings gives the mask.
    rebuilt = retest.RetestPlan(
        ensemble=ensemble, selected=list(plan.selected), remaining_slots=0,
    )
    for item in plan.readings:
        rebuilt.record_reading(item["angle_deg"], item["luminance_cd_m2"],
                               reading_id=item["id"], retry=item["retry"])
    assert rebuilt.tolerance_mask == plan.tolerance_mask


def test_single_survivor_never_disagrees_with_itself():
    ensemble = retest.build_ensemble(sample_rows(), knot_counts=[7])
    assert len(ensemble["survivors"]) == 1
    plan = retest.plan_retests(ensemble)
    full = 1
    assert retest.disagreement_length(ensemble, full) == 0.0
    assert plan.worst_case_after_both == 0.0
    assert len(plan.selected) == 2


def test_no_survivors_returns_empty_plan():
    ensemble = retest.build_ensemble(sample_rows(), knot_counts=[])
    plan = retest.plan_retests(ensemble)
    assert plan.selected == []
    assert plan.reflagged is True
    assert plan.current_segments()["total_length_deg"] == 88.0


def test_hypothesis_masks_always_keep_the_true_spline():
    ensemble = retest.build_ensemble(make_rows())
    for angle in retest.candidate_angles(ensemble)[:20]:
        per_hypothesis = retest.hypothesis_masks(ensemble, angle)
        for k, masks in enumerate(per_hypothesis):
            assert masks
            assert all(mask & (1 << k) for mask in masks)
