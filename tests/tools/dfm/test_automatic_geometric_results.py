from copy import deepcopy

import pytest

from tools.dfm.errors import DFMError
from tools.dfm.geometry.automatic_results import validate_automatic_results


def rows(prefix="WALL", feature="F1", instance="GAP1"):
    return [{"feature_id": feature, "geometric_id": geometric, "context": {}, "status": "ok",
             "value": value, "unit": "mm", "reason": None,
             "quality": {"measurement_instance_id": instance},
             "evidence": {"geometry_refs": [{"kind": "face", "index": 1,
                 "input_sha256": "a" * 64, "topology_snapshot_id": "topology1", "entity_id": "face1"}],
                 "field_refs": []},
             "provenance": {"source_snapshot_id": "snapshot1", "source_result_ref": instance,
                            "dependency_fingerprint": "b" * 64}}
            for geometric, value in [(f"G_{prefix}_SPACING_WID", .8), (f"G_{prefix}_SPACING_HEIGHT", 8)]]


def validate(data):
    return validate_automatic_results(data, snapshot_id="snapshot1", input_sha256="a" * 64)


def test_automatic_gap_and_height_keep_physical_pairing_without_rule_bindings():
    original = rows()
    assert validate(original) == original
    missing_height = deepcopy(original)
    missing_height[1].update(status="missing_context", value=None, unit=None, reason="floor_unresolved")
    assert validate(missing_height) == missing_height
    assert validate([]) == []


@pytest.mark.parametrize("change", [
    lambda r: r.pop(),
    lambda r: r.append(deepcopy(r[0])),
    lambda r: r[0].update(geometric_id="G_UNREQUESTED_WALL_THICKNESS"),
    lambda r: r[0].update(geometric_id="G_THIN_STEEL_GAP_MIN"),
    lambda r: r[0].update(geometric_id=[]),
    lambda r: r[0].update(value=10),
    lambda r: r[0].update(value=float("nan")),
    lambda r: r[0]["provenance"].update(source_snapshot_id="another_snapshot"),
    lambda r: r[0]["evidence"]["geometry_refs"][0].update(input_sha256="c" * 64),
    lambda r: r[1]["quality"].update(measurement_instance_id="another_gap"),
])
def test_automatic_results_reject_unpaired_or_foreign_measurements(change):
    data = rows()
    change(data)
    with pytest.raises(DFMError):
        validate(data)


@pytest.mark.parametrize("prefix", ["WALL", "RIB", "HOLLOW_BOSS"])
def test_catalog_families_pair_per_feature_and_gap_and_only_width_has_a_10mm_bound(prefix):
    data = rows(prefix, "F1", "GAP1") + rows(prefix, "F1", "GAP2") + rows("RIB", "F2", "GAP1")
    data[1]["value"] = 18
    data[2]["value"] = 9.999
    assert validate(data) == data
    data[2]["value"] = 10
    with pytest.raises(DFMError):
        validate(data)


@pytest.mark.parametrize("prefix", ["RIB", "HOLLOW_BOSS", "PAD", "PILLAR", "HOOK", "EXTRA_ADD", "THIN_STEEL"])
def test_mixed_or_unpublished_families_do_not_pair_with_a_wall_width(prefix):
    data = rows()
    data[1]["geometric_id"] = f"G_{prefix}_SPACING_HEIGHT"
    with pytest.raises(DFMError):
        validate(data)


def test_automatic_measurements_must_be_published_for_their_feature_kind():
    data = rows()
    bindings = {row["geometric_id"]: {"support_status": "supported", "feature_kind": "main_wall",
                "dimension": "length", "canonical_unit": "mm"} for row in data}
    assert validate_automatic_results(data, snapshot_id="snapshot1", input_sha256="a"*64,
                                      geometric_bindings=bindings) == data
    for override in ({"feature_kind": "rib"}, {"canonical_unit": "degree"}, {"support_status": "unsupported"}):
        wrong = deepcopy(bindings)
        wrong[data[0]["geometric_id"]].update(override)
        with pytest.raises(DFMError):
            validate_automatic_results(data, snapshot_id="snapshot1", input_sha256="a"*64,
                                       geometric_bindings=wrong)
    with pytest.raises(DFMError):
        validate_automatic_results(data, snapshot_id="snapshot1", input_sha256="a"*64, geometric_bindings={})
