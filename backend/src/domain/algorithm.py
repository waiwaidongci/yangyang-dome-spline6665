"""Fit a fixed-boundary cubic B-spline for planetarium dome calibration."""
import numpy as np
from scipy.interpolate import BSpline

from src.domain.numeric import number


DOMAIN = (0.0, 88.0)
DEGREE = 3


def knot_vector(interior_count):
    left, right = DOMAIN
    return np.concatenate((
        np.repeat(left, DEGREE + 1),
        np.linspace(left, right, interior_count + 2)[1:-1],
        np.repeat(right, DEGREE + 1),
    ))


def holdout_split(rows, angle=None):
    """Deterministic train/holdout split shared by every knot-count fit."""
    if angle is None:
        angle = np.asarray([row["angle_deg"] for row in rows], dtype=float)
    rank_order = sorted(range(len(rows)),
                        key=lambda i: (angle[i], rows[i]["sector"], rows[i]["id"]))
    validate = np.asarray(rank_order[2::5], dtype=int)
    train = np.setdiff1d(np.arange(len(rows)), validate, assume_unique=True)
    return train, validate


def evaluate(rows, params):
    angle = np.asarray([row["angle_deg"] for row in rows], dtype=float)
    measured = np.asarray([row["luminance_cd_m2"] for row in rows], dtype=float)
    knots = knot_vector(params.knots)
    basis = BSpline.design_matrix(angle, knots, DEGREE, extrapolate=False).toarray()
    train, validate = holdout_split(rows, angle)
    coefficients, _, rank, _ = np.linalg.lstsq(basis[train], measured[train], rcond=None)
    if rank < basis.shape[1]:
        raise ValueError("The angle sweep does not cover the configured knot intervals.")
    fitted = np.sum(basis * coefficients, axis=1)
    differences = np.abs(fitted - measured)
    holdout_ids = set(validate)
    limits = (float(angle[train].min()), float(angle[train].max()))
    outside_observed = (angle < limits[0]) | (angle > limits[1])
    records = [
        {
            "id": row["id"],
            "sector": row["sector"],
            "angle_deg": number(angle[i]),
            "fitted_luminance_cd_m2": number(fitted[i]),
            "residual_cd_m2": number(differences[i]),
            "held_out": bool(i in holdout_ids),
            "beyond_training_sweep": bool(outside_observed[i]),
            "review": bool(outside_observed[i] or differences[i] > 5 or fitted[i] < 25),
        }
        for i, row in enumerate(rows)
    ]
    return {
        "metrics": {
            "holdout_mae_cd_m2": number(differences[validate].mean()),
            "max_partition_error": number(np.max(np.abs(basis.sum(axis=1) - 1))),
        },
        "diagnostics": {
            "degree": DEGREE,
            "calibrated_angle_span": [number(value) for value in limits],
            "knots": [number(value) for value in knots],
            "spline_coefficients": [number(value) for value in coefficients],
        },
        "records": records,
    }
