"""Service-layer workflow tests backed by an in-memory fake (no PostgreSQL)."""
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.domain.fixture import sample_rows
from src.services import retests as service


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


DATASETS = {}
PLANS = {}


@pytest.fixture(autouse=True)
def patched(monkeypatch):
    DATASETS.clear()
    PLANS.clear()
    dataset_id = uuid.uuid4()
    DATASETS[dataset_id] = {"id": dataset_id, "rows": sample_rows()}

    class FakePool:
        def connection(self):
            return FakeConn()

    monkeypatch.setattr(service.pool, "connection", FakePool().connection)
    monkeypatch.setattr(service.datasets, "retrieve",
                        lambda conn, ds_id: DATASETS.get(ds_id))
    monkeypatch.setattr(service.audit, "record", lambda *a, **k: None)

    def fake_insert(conn, plan):
        record = {
            "id": uuid.uuid4(), "dataset_id": plan["dataset_id"],
            "shift": plan["shift"], "state": plan["state"],
            "tolerance_cd_m2": plan["tolerance_cd_m2"],
            "selected_angles": plan["selected_angles"],
            "dispatched": plan["dispatched"], "readings": plan["readings"],
            "tolerance_mask": plan["tolerance_mask"],
            "ensemble": plan["ensemble"], "worst_case": plan["worst_case"],
            "created_at": None, "updated_at": None,
        }
        PLANS[record["id"]] = record
        return record

    def fake_retrieve(conn, plan_id):
        return PLANS.get(plan_id)

    def fake_update(conn, plan_id, payload):
        PLANS[plan_id].update(payload)
        return PLANS[plan_id]

    monkeypatch.setattr(service.retests, "insert", fake_insert)
    monkeypatch.setattr(service.retests, "retrieve", fake_retrieve)
    monkeypatch.setattr(service.retests, "update", fake_update)
    yield


def test_full_workflow_plan_read_reflag_retry_readback():
    actor = uuid.uuid4()
    record = service.create_plan(next(iter(DATASETS)), actor, "day", 5.0)
    assert record["state"] == "planned"
    assert len(record["selected_angles"]) == 2
    plan_id = record["id"]

    # Late reading far outside every tolerance band reflags the batch.
    first = record["dispatched"][0]["angle_deg"]
    updated = service.add_reading(plan_id, actor, first, 0.5, "r1", False)
    assert updated["tolerance_mask"] == 0
    assert updated["state"] == "reflagged"

    readback = service.readback(plan_id, "night")
    assert readback["reflagged"] is True
    assert readback["total_length_deg"] == 88.0
    assert readback["segments"][0] == {
        "start_deg": 0.0, "end_deg": 88.0, "length_deg": 88.0,
    }

    # A corrected retry restores survivors without touching the slot count.
    from src.domain import retest
    stored = record["ensemble"]
    ensemble = retest.build_ensemble(
        DATASETS[record["dataset_id"]]["rows"],
        knot_counts=[s["interior_knots"] for s in stored["candidates"]],
        tolerance=5.0,
    )
    mean_pred = sum(s["spline"](first) for s in ensemble["survivors"]) / len(
        ensemble["survivors"]
    )
    fixed = service.add_reading(plan_id, actor, first, float(mean_pred),
                                "r1-good", True)
    assert fixed["tolerance_mask"] > 0
    assert fixed["state"] == "observing"
    assert len(fixed["readings"]) == 1
    assert fixed["readings"][0]["retry"] is True
    assert service.readback(plan_id, None)["reflagged"] is False


def test_reading_at_unknown_angle_is_rejected():
    actor = uuid.uuid4()
    record = service.create_plan(next(iter(DATASETS)), actor, "day", 5.0)
    with pytest.raises(service.Problem) as exc:
        service.add_reading(record["id"], actor, 77.77, 40.0, None, False)
    assert exc.value.code == "invalid_retest_reading"


def test_close_marks_plan_closed_or_reflagged():
    actor = uuid.uuid4()
    record = service.create_plan(next(iter(DATASETS)), actor, "day", 5.0)
    closed = service.close_plan(record["id"], actor)
    assert closed["state"] == "closed"


def test_missing_dataset_and_plan_raise_404():
    with pytest.raises(service.Problem) as exc:
        service.create_plan(uuid.uuid4(), uuid.uuid4(), "day", 5.0)
    assert exc.value.status == 404
    with pytest.raises(service.Problem) as exc:
        service.readback(uuid.uuid4(), None)
    assert exc.value.status == 404
