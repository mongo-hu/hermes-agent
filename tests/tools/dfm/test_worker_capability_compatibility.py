"""The bundled Worker must continue accepting the retained remote public API."""

import json
from pathlib import Path

from tools.dfm.geometry.capability_scope import geometric_feature_kinds
from tools.dfm.ontology.store import _resolve_operand_capability


ROOT = Path(__file__).resolve().parents[3]


def test_bundled_worker_retains_remote_capabilities():
    baseline = json.loads((ROOT / "tests/fixtures/dfm/remote_worker_capabilities.json").read_text(encoding="utf-8"))
    current = json.loads((ROOT / "dfm-geometry-exe/windows-x64/share/dfm-geometry/schemas/geometry_capability_v1.json").read_text(encoding="utf-8"))
    bindings = {item["geometric_id"]: item for item in current["geometrics"]}
    assert set(baseline["feature_kinds"]) <= set(current["feature_kinds"])
    for old in baseline["geometrics"]:
        new = bindings[old["geometric_id"]]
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
    current = json.loads((ROOT / "dfm-geometry-exe/windows-x64/share/dfm-geometry/schemas/geometry_capability_v1.json").read_text(encoding="utf-8"))
    bindings = {item["geometric_id"]: item for item in current["geometrics"]}
    legacy = "G_HOLLOW_BOSS_HOLE_BOTTOM_FILLET_R"
    assert _resolve_operand_capability(legacy, {}, bindings) == (legacy, {}, None)
    modern = "G_HOLLOW_BOSS_FILLET_BOTTOM_R"
    context = {"fillet_location": "hole_bottom"}
    assert _resolve_operand_capability(modern, {"measurement_context": context}, bindings) == (modern, context, None)
