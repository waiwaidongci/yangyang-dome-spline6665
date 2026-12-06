"""Multi-knot spline ensemble and two-shot retest planning.

The calibration batch is fit with cubic B-splines for every allowed interior
knot count.  Splines whose holdout error meets the handoff threshold are kept.
Two retest angles are dispatched together: waiting for the first reading
before choosing the second would miss the shift.  The chosen pair minimizes the
worst-case total length of the angular segments on which the surviving splines
still disagree about whether luminance is below ``LUMINANCE_FLOOR``.

Retest readings are accepted even when they arrive late.  A spline whose
prediction differs from an accepted reading by more than the instrument
tolerance is removed.  When every spline is removed the batch is re-flagged and
the whole domain counts as unresolved.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.interpolate import BSpline
from scipy.optimize import brentq

from src.domain.algorithm import DEGREE, DOMAIN, holdout_split, knot_vector
from src.domain.contract import Parameters
from src.domain.numeric import number
from src.domain import decision

#: Brightness decision boundary used by the dark-segment disagreement.
LUMINANCE_FLOOR = 25.0
#: A reading farther than this from a spline prediction invalidates that spline.
INSTRUMENT_TOLERANCE_CD_M2 = 5.0
#: Dense sampling grid for locating disagreement regions before refinement.
GRID_STEPS = 4001
#: Retests that can still be dispatched before end of shift.
RETEST_SLOTS = 2


def _fit_one(angle, measured, interior_count, train, validate):
    knots = knot_vector(interior_count)
    basis = BSpline.design_matrix(angle, knots, DEGREE, extrapolate=False).toarray()
    coefficients, _, rank, _ = np.linalg.lstsq(
        basis[train], measured[train], rcond=None,
    )
    if rank < basis.shape[1]:
        return None
    fitted = basis @ coefficients
    holdout_mae = float(np.abs(fitted[validate] - measured[validate]).mean())
    return {
        "interior_knots": interior_count,
        "knots": knots,
        "coefficients": coefficients,
        "spline": BSpline(knots, coefficients, DEGREE, extrapolate=False),
        "holdout_mae_cd_m2": number(holdout_mae),
        "passed": bool(holdout_mae <= decision.RULE["threshold"]),
    }


def build_ensemble(rows, knot_counts=None, tolerance=INSTRUMENT_TOLERANCE_CD_M2):
    """Fit every allowed knot count and keep only error-compliant splines."""
    angle = np.asarray([row["angle_deg"] for row in rows], dtype=float)
    measured = np.asarray([row["luminance_cd_m2"] for row in rows], dtype=float)
    train, validate = holdout_split(rows, angle)
    if knot_counts is None:
        constraints = Parameters.model_fields["knots"].metadata
        lower = next(item.ge for item in constraints if hasattr(item, "ge"))
        upper = next(item.le for item in constraints if hasattr(item, "le"))
        knot_counts = range(lower, upper + 1)
    candidates = [
        fitted
        for interior in knot_counts
        if (fitted := _fit_one(angle, measured, interior, train, validate))
        is not None
    ]
    survivors = [candidate for candidate in candidates if candidate["passed"]]
    grid = np.linspace(DOMAIN[0], DOMAIN[1], GRID_STEPS)
    return {
        "rows": list(rows),
        "angle": angle,
        "measured": measured,
        "candidates": candidates,
        "survivors": survivors,
        "tolerance": float(tolerance),
        "grid": grid,
        "grid_values": np.vstack([spline["spline"](grid) for spline in survivors])
        if survivors else np.empty((0, grid.size)),
        "crossings": _threshold_crossings(survivors, grid),
        "lengths": {},
    }


def _threshold_crossings(survivors, grid):
    """All angles where any surviving spline crosses the luminance floor."""
    roots = []
    for spline in survivors:
        curve = spline["spline"](grid)
        for j in range(grid.size - 1):
            low, high = curve[j] - LUMINANCE_FLOOR, curve[j + 1] - LUMINANCE_FLOOR
            if low == 0:
                roots.append(grid[j])
            elif low * high < 0:
                roots.append(float(brentq(
                    lambda x, fn=spline["spline"]: fn(x) - LUMINANCE_FLOOR,
                    grid[j], grid[j + 1], xtol=1e-12,
                )))
    return sorted({round(root, 9) for root in roots})


def candidate_angles(ensemble):
    """Unique measured angles, sorted, that can receive a retest dispatch."""
    return np.unique(ensemble["angle"]).tolist()


def disagreement_segments(ensemble, mask):
    """Angular segments where active splines disagree on ``value < floor``."""
    survivors = ensemble["survivors"]
    active = [i for i in range(len(survivors)) if mask & (1 << i)]
    if not active:
        # Re-flagged: nothing is trusted, so the whole domain stays unresolved.
        return [{"start_deg": number(DOMAIN[0]), "end_deg": number(DOMAIN[1]),
                 "length_deg": number(DOMAIN[1] - DOMAIN[0])}]
    values = ensemble["grid_values"][active]
    below = values < LUMINANCE_FLOOR
    disagree = below.any(axis=0) & ~below.all(axis=0)
    if not disagree.any():
        return []

    # Between consecutive threshold crossings every spline keeps one label.
    breaks = [DOMAIN[0], *ensemble["crossings"], DOMAIN[1]]
    segments = []
    start = None
    for left, right in zip(breaks[:-1], breaks[1:]):
        if right <= left:
            continue
        midpoint = np.array([survivors[i]["spline"]((left + right) / 2)
                             for i in active])
        labels = midpoint < LUMINANCE_FLOOR
        in_disagreement = labels.any() and not labels.all()
        if in_disagreement and start is None:
            start = left
        if not in_disagreement and start is not None:
            segments.append((start, left))
            start = None
    if start is not None:
        segments.append((start, breaks[-1]))
    return [{"start_deg": number(left), "end_deg": number(right),
             "length_deg": number(right - left)} for left, right in segments]


def disagreement_length(ensemble, mask):
    if mask not in ensemble["lengths"]:
        ensemble["lengths"][mask] = sum(
            item["length_deg"] for item in disagreement_segments(ensemble, mask)
        )
    return ensemble["lengths"][mask]


def _mask_for_reading(predictions, reading, tolerance):
    mask = 0
    epsilon = 1e-9
    for i, prediction in enumerate(predictions):
        if abs(prediction - reading) <= tolerance + epsilon:
            mask |= 1 << i
    return mask


def hypothesis_masks(ensemble, angle):
    """Reachable survivor masks per true-spline hypothesis at ``angle``.

    Under hypothesis ``k`` the retest reading stays within the instrument
    tolerance band of spline ``k``'s prediction, so spline ``k`` always
    survives its own reading.  Membership only changes at ``prediction ± t``,
    hence interval endpoints and one interior sample cover every distinct mask.
    """
    survivors = ensemble["survivors"]
    predictions = np.array([spline["spline"](angle) for spline in survivors])
    tolerance = ensemble["tolerance"]
    breakpoints = sorted({
        float(np.clip(value, 0.0, 120.0))
        for prediction in predictions
        for value in (prediction - tolerance, prediction + tolerance)
    })
    per_hypothesis = []
    for k, prediction in enumerate(predictions):
        low = float(np.clip(prediction - tolerance, 0.0, 120.0))
        high = float(np.clip(prediction + tolerance, 0.0, 120.0))
        samples = [low, high]
        samples += [
            min(high, max(low, 0.5 * (left + right)))
            for left, right in zip(breakpoints[:-1], breakpoints[1:])
            if right > left
        ]
        masks = {
            _mask_for_reading(predictions, reading, tolerance)
            for reading in samples
            if low <= reading <= high
        }
        assert masks and all(mask & (1 << k) for mask in masks)
        per_hypothesis.append(masks)
    return per_hypothesis


def plan_retests(ensemble, slots=RETEST_SLOTS):
    """Pick the dispatched angles minimizing worst-case disagreement length.

    The worst case runs over which surviving spline is the true one and over
    readings within its tolerance band.  A reading that culls every spline is
    a runtime instrument fault (handled by re-flagging), not a planning case.
    """
    angles = candidate_angles(ensemble)
    full = (1 << len(ensemble["survivors"])) - 1
    if not ensemble["survivors"] or slots <= 0 or not angles:
        return RetestPlan(ensemble=ensemble, selected=[], remaining_slots=0)

    # Represent each hypothesis' reachable masks as arrays so the pairwise
    # intersections vectorize instead of running millions of Python loops.
    hypothesis_arrays = {
        angle: [np.array(sorted(masks), dtype=np.int64)
                for masks in hypothesis_masks(ensemble, angle)]
        for angle in angles
    }
    baseline = disagreement_length(ensemble, full)
    # Memoize every possible survivor subset once; planning then does lookups.
    length_by_mask = np.array([
        disagreement_length(ensemble, mask) for mask in range(max(full, 0) + 1)
    ])
    pair_worst = {}
    single_worst = {}
    for first_angle in angles:
        first_sets = hypothesis_arrays[first_angle]
        # Worst case after a single reading at this angle.
        single_worst[first_angle] = max(
            float(length_by_mask[masks].max()) for masks in first_sets
        )
        for second_angle in angles:
            second_sets = hypothesis_arrays[second_angle]
            worst = 0.0
            for first_masks, second_masks in zip(first_sets, second_sets):
                intersections = (
                    first_masks[:, None] & second_masks[None, :]
                ).ravel()
                worst = max(worst, float(length_by_mask[intersections].max()))
            pair_worst[(first_angle, second_angle)] = worst

    if len(ensemble["survivors"]) == 1:
        chosen = angles[: min(slots, len(angles))]
        plan = RetestPlan(ensemble=ensemble, selected=chosen,
                          remaining_slots=max(0, slots - len(chosen)))
        plan.baseline_length = baseline
        plan.worst_case_after_first = single_worst[chosen[0]]
        plan.worst_case_after_both = plan.worst_case_after_first
        return plan

    best = None
    for first_index, first_angle in enumerate(angles):
        worst_first = single_worst[first_angle]
        for second_index, second_angle in enumerate(angles):
            if second_index == first_index and len(angles) > 1:
                continue
            worst = pair_worst[(first_angle, second_angle)]
            key = (round(worst, 9), first_angle, second_angle)
            if best is None or key < best[0]:
                best = (key, first_angle, second_angle, worst_first)

    _, first_angle, second_angle, worst_first = best
    selected = [first_angle] + ([second_angle] if slots >= 2 else [])
    plan = RetestPlan(ensemble=ensemble, selected=selected,
                      remaining_slots=max(0, slots - len(selected)))
    plan.baseline_length = baseline
    plan.worst_case_after_first = worst_first
    plan.worst_case_after_both = best[0][0]
    return plan


@dataclass
class RetestPlan:
    """Stateful record of the concurrent retest dispatches."""

    ensemble: dict
    selected: list
    remaining_slots: int
    dispatched: list = field(default_factory=list)
    readings: list = field(default_factory=list)
    tolerance_mask: int | None = None
    baseline_length: float = 0.0
    worst_case_after_first: float = 0.0
    worst_case_after_both: float = 0.0

    def __post_init__(self):
        if self.tolerance_mask is None:
            self.tolerance_mask = self.full_mask
        for angle in self.selected:
            self.dispatched.append({"angle_deg": number(angle), "status": "pending"})

    @property
    def full_mask(self):
        return (1 << len(self.ensemble["survivors"])) - 1

    @property
    def reflagged(self):
        return self.tolerance_mask == 0

    def dispatch(self, angle):
        """Claim one of the shared retest slots; dispatched angles never change."""
        if self.remaining_slots <= 0:
            raise ValueError("No retest slots remain for this shift.")
        if any(abs(record["angle_deg"] - angle) < 1e-9
               for record in self.dispatched):
            raise ValueError("That angle is already dispatched.")
        self.dispatched.append({"angle_deg": number(angle), "status": "pending"})
        self.selected.append(angle)
        self.remaining_slots -= 1

    def record_reading(self, angle, luminance, reading_id=None, retry=False):
        """Accept a (possibly late) retest and cull out-of-tolerance splines."""
        match = next((record for record in self.dispatched
                      if abs(record["angle_deg"] - angle) < 1e-9), None)
        if match is None:
            raise ValueError("Retest reading does not match a dispatched angle.")
        reading = {
            "id": reading_id or f"retest-{len(self.readings) + 1:02d}",
            "angle_deg": number(angle),
            "luminance_cd_m2": number(luminance),
            "retry": bool(retry),
        }
        # A retry replaces the earlier record at the same angle but never frees
        # or re-occupies a slot.
        self.readings = [item for item in self.readings
                         if abs(item["angle_deg"] - angle) >= 1e-9]
        self.readings.append(reading)
        match["status"] = "received"
        # Recompute from every current reading so a corrected retry can restore
        # splines that an earlier bad reading had removed (retries do not use a
        # slot, but a replaced reading no longer participates in culling).
        mask = self.full_mask
        for item in self.readings:
            per_reading = 0
            for index, spline in enumerate(self.ensemble["survivors"]):
                if abs(float(spline["spline"](item["angle_deg"]))
                       - item["luminance_cd_m2"]) \
                        <= self.ensemble["tolerance"] + 1e-9:
                    per_reading |= 1 << index
            mask &= per_reading
        self.tolerance_mask = mask
        return self.snapshot()

    def current_segments(self, shift=None):
        """Shift readback of the angular segments still in disagreement."""
        segments = disagreement_segments(self.ensemble, self.tolerance_mask)
        return {
            "shift": shift,
            "reflagged": self.reflagged,
            "total_length_deg": number(sum(item["length_deg"]
                                           for item in segments)),
            "segments": segments,
        }

    def snapshot(self):
        return {
            "selected_angles": [number(angle) for angle in self.selected],
            "remaining_slots": self.remaining_slots,
            "dispatched": list(self.dispatched),
            "readings": list(self.readings),
            "tolerance_mask": self.tolerance_mask,
            "surviving_spline_count": int(bin(self.tolerance_mask).count("1")),
            "reflagged": self.reflagged,
            "baseline_disagreement_length_deg": number(self.baseline_length),
            "worst_case_after_first_deg": number(self.worst_case_after_first),
            "worst_case_after_both_deg": number(self.worst_case_after_both),
        }
