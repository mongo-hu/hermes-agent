"""Opt-in general hole metrics through the real Hermes stdio client."""

import hashlib
import math
import os
from pathlib import Path

import pytest

from tools.dfm.geometry.gap_regions import attach_gap_regions, gap_region_id
from tools.dfm.processes.occt_injection import geometry_binding_index
from tools.dfm.runtime.process import GeometrySession


def _discover(session, source, tmp_path):
    opened = session.call("snapshots.open", {
        "input_path": str(source), "input_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "artifact_dir": str(tmp_path / "geometry"), "lease_seconds": 900})
    job = session.call("features.discover", {"snapshot_id": opened["snapshot_id"],
        "feature_kinds": ["round_hole", "irregular_hole", "main_wall", "blend", "chamfer"], "context": {}})
    return session.wait_job(job["job_id"], timeout_seconds=120, poll_interval_seconds=.02)


@pytest.mark.skipif(not os.environ.get("DFM_GEOMETRY_E2E_EXECUTABLE"), reason="native Worker is not configured")
@pytest.mark.parametrize("through", [False, True])
def test_hole_axis_metrics_without_forming_direction_and_with_real_evidence(tmp_path, through):
    source = Path(__file__).resolve().parents[2] / "fixtures/dfm/step" / (
        "hole_core_round_through.step" if through else "hole_core_round_blind.step")
    session = GeometrySession(os.environ["DFM_GEOMETRY_E2E_EXECUTABLE"], request_timeout_seconds=30)
    try:
        bindings = geometry_binding_index(session.capability)
        if "G_HOLE_DRAFT" not in bindings:
            pytest.skip("Worker does not yet include the general hole metrics")
        ids = ["G_HOLE_BOTTOM_THK", "G_HOLE_DRAFT", "G_HOLE_WALL_REF_THK", "G_HOLE_SPACING_MIN", "G_HOLE_DIA"]
        for identity in ids:
            assert bindings[identity]["direction_modes"] == ["none"]
            assert set(bindings[identity]["applicable_feature_kinds"]) == {"round_hole", "irregular_hole"}
        snapshot = _discover(session, source, tmp_path)
        hole = next(f for f in snapshot["features"] if f["kind"] == "round_hole")
        request = {"snapshot_id": snapshot["snapshot_id"], "model_scan": False,
                   "items": [
                       {"feature_id": hole["feature_id"], "geometric_ids": ids[1:], "context": {}},
                       {"feature_id": hole["feature_id"], "geometric_ids": ["G_HOLE_BOTTOM_THK"],
                        "context": {"measurement_mode": "material_bottom"}}]}
        job = session.call("geometrics.compute", request)
        result = session.wait_job(job["job_id"], timeout_seconds=120, poll_interval_seconds=.02)
        measured = {row["geometric_id"]: row for row in result["results"]}
        assert set(measured) == set(ids)
        for row in measured.values():
            assert row["status"] == "ok", row
            assert math.isfinite(row["value"])
            assert row["provenance"]["source_snapshot_id"] == snapshot["snapshot_id"]
            assert row["evidence"]["geometry_refs"]
        assert measured["G_HOLE_BOTTOM_THK"]["value"] == pytest.approx(0 if through else 2)
        assert measured["G_HOLE_BOTTOM_THK"]["context"] == {"measurement_mode": "material_bottom"}
        assert "core_section" not in measured["G_HOLE_BOTTOM_THK"]["quality"]
        assert gap_region_id(measured["G_HOLE_BOTTOM_THK"]) is None
        assert measured["G_HOLE_DIA"]["value"] == pytest.approx(1.2 if through else .6)
        assert measured["G_HOLE_DRAFT"]["value"] == pytest.approx(0, abs=1e-6)
        assert measured["G_HOLE_DRAFT"]["unit"] == "degree"
        job = session.call("geometrics.compute", request)
        again = session.wait_job(job["job_id"], timeout_seconds=120, poll_interval_seconds=.02)
        assert again["diagnostics"]["model_import_count"] == 1
        assert {r["geometric_id"]: r["value"] for r in again["results"]} == {
            identity: row["value"] for identity, row in measured.items()}
    finally:
        session.close()


@pytest.mark.skipif(not os.environ.get("DFM_GEOMETRY_E2E_EXECUTABLE"), reason="native Worker is not configured")
@pytest.mark.parametrize("through", [False, True])
def test_slot_bottom_is_material_and_an_isolated_slot_has_no_neighbor(tmp_path, through):
    source = Path(__file__).resolve().parents[2] / "fixtures/dfm/step" / (
        "hole_core_slot_through.step" if through else "hole_core_slot_blind.step")
    session = GeometrySession(os.environ["DFM_GEOMETRY_E2E_EXECUTABLE"], request_timeout_seconds=30)
    try:
        if "G_HOLE_TO_HOLE_MIN" not in geometry_binding_index(session.capability):
            pytest.skip("Worker does not yet include the general hole metrics")
        snapshot = _discover(session, source, tmp_path)
        slot = next(f for f in snapshot["features"] if f["kind"] == "irregular_hole")
        job = session.call("geometrics.compute", {"snapshot_id": snapshot["snapshot_id"], "model_scan": False,
            "items": [{"feature_id": slot["feature_id"], "context": {},
                       "geometric_ids": ["G_HOLE_BOTTOM_THK", "G_HOLE_TO_HOLE_MIN"]}]})
        result = session.wait_job(job["job_id"], timeout_seconds=120, poll_interval_seconds=.02)
        rows = {row["geometric_id"]: row for row in result["results"]}
        bottom = rows["G_HOLE_BOTTOM_THK"]
        assert bottom["status"] == "ok"
        assert bottom["value"] == pytest.approx(0 if through else 2)
        issue = {"measurement_ids": ["bottom"]}
        attach_gap_regions([issue], {"bottom": bottom})
        assert "physical_region_id" not in issue
        neighbor = rows["G_HOLE_TO_HOLE_MIN"]
        assert neighbor["status"] == "not_applicable"
        assert neighbor["value"] is None
    finally:
        session.close()
