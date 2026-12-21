"""Published operands must still resolve against the bundled Worker."""

import json
from pathlib import Path
import sys

import pytest

from tools.dfm.geometry.capability_scope import geometric_feature_kinds
from tools.dfm.ontology.store import _resolve_operand_capability
from tools.dfm.reporting.fact_runtime import read_worker_support


ROOT = Path(__file__).resolve().parents[3]
WORKER = ROOT / "dfm-geometry-exe/windows-x64"
LEGACY = "G_HOLLOW_BOSS_HOLE_BOTTOM_FILLET_R"
RADIUS = "G_HOLLOW_BOSS_FILLET_BOTTOM_R"
HOLE_BOTTOM = {"fillet_location": "hole_bottom"}


def _declaration():
    return json.loads((WORKER / "share/dfm-geometry/schemas/geometry_capability_v1.json").read_text(encoding="utf-8"))


@pytest.mark.skipif(sys.platform != "win32", reason="bundled Worker targets Windows")
def test_bundled_worker_matches_its_report_declaration():
    from tools.dfm.runtime.process import GeometrySession, geometry_capability_identity

    executable = str(WORKER / "dfm-geometry.exe")
    session = GeometrySession(executable, request_timeout_seconds=30)
    try:
        live = session.capability
        assert live == _declaration()
        assert live["review_approvals"] is True
        kinds, measurements = read_worker_support(executable, [geometry_capability_identity(live)])
        assert set(live["feature_kinds"]) == kinds
        assert {row["geometric_id"] for row in live["geometrics"]
                if row["support_status"] == "supported"} <= measurements
    finally:
        session.close()


def test_bundled_worker_retains_remote_capabilities():
    baseline = json.loads((ROOT / "tests/fixtures/dfm/remote_worker_capabilities.json").read_text(encoding="utf-8"))
    current = _declaration()
    bindings = {item["geometric_id"]: item for item in current["geometrics"]}
    _, report_ids = read_worker_support(str(WORKER / "dfm-geometry.exe"))
    assert set(baseline["feature_kinds"]) <= set(current["feature_kinds"])
    for old in baseline["geometrics"]:
        gid = old["geometric_id"]
        assert gid in report_ids
        resolved, context, error = _resolve_operand_capability(gid, {}, bindings)
        assert error is None
        if gid == LEGACY and gid not in bindings:
            assert (resolved, context) == (RADIUS, HOLE_BOTTOM)
        else:
            assert (resolved, context) == (gid, {})
        new = bindings[resolved]
        assert new["support_status"] == "supported"
        assert new["dimension"] == old["dimension"]
        assert new["canonical_unit"] == old["canonical_unit"]
        kinds = geometric_feature_kinds(new)
        if old["feature_kind"] != "*":
            assert kinds is None or old["feature_kind"] in kinds
        assert set(old["scope_modes"]) <= set(new["scope_modes"])
        old_context, new_context = old["context_schema"], new["context_schema"]
        assert set(new_context.get("required", [])) <= set(old_context.get("required", []))
        for name, schema in old_context.get("properties", {}).items():
            assert new_context["properties"][name] == schema


def test_legacy_and_context_fillet_bindings_both_resolve():
    bindings = {item["geometric_id"]: item for item in _declaration()["geometrics"]}
    contextual = {RADIUS: bindings[RADIUS]}
    assert _resolve_operand_capability(LEGACY, {}, contextual) == (RADIUS, HOLE_BOTTOM, None)
    assert _resolve_operand_capability(RADIUS, {"measurement_context": HOLE_BOTTOM}, bindings) == (RADIUS, HOLE_BOTTOM, None)
    assert _resolve_operand_capability(LEGACY, {}, {**bindings, LEGACY: {}}) == (LEGACY, {}, None)


def test_legacy_fillet_never_falls_back_to_the_outer_root():
    bindings = {RADIUS: {"context_schema": {"properties": {"fillet_location": {"enum": ["outer_root"]}}}}}
    assert _resolve_operand_capability(LEGACY, {}, bindings)[0] is None
