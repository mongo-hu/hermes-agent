"""Public evidence uses immutable geometry without overstating precision."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import math
from types import SimpleNamespace

import pytest
from PIL import Image

from tools.dfm.contracts import ArtifactRecord
from tools.dfm.errors import DFMError
from tools.dfm.reporting.fact_evidence import populate_fact_evidence


def _assert_clear_public_markers(markers):
    """Audit real circles/segments independently of the placement search.

    Under Rev-7 §3.2/§3.3, markers sharing an anchor share ONE leader line
    (leader=True on the first member, leader=False on followers) and sit in
    a compact group at the leader endpoint. Distinct groups must never cross
    leaders or overlap boxes.
    """
    def distance(point, start, end):
        vector = [end[k]-start[k] for k in (0,1)]
        denom = sum(x*x for x in vector)
        if denom <= 1e-12:
            return math.dist(point, start)
        t = max(0,min(1,sum((point[k]-start[k])*vector[k] for k in (0,1))/denom))
        return math.dist(point,[start[k]+t*vector[k] for k in (0,1)])
    leaders = [m for m in markers if m.get("leader", True)]
    for i, marker in enumerate(markers):
        label = marker["label"]
        assert 40 <= label[0] <= 1600-40 and 40 <= label[1] <= 1067-40
        for other in markers[i+1:]:
            same_group = (marker.get("group_id") is not None and marker.get("group_id") == other.get("group_id"))
            if same_group:
                assert math.dist(label, other["label"]) >= 100
            else:
                assert math.dist(label, other["label"]) >= 110
    for i, marker in enumerate(leaders):
        a, b = marker["anchor"], marker.get("leader_end", marker["label"])
        for other in leaders[i+1:]:
            c, d = other["anchor"], other.get("leader_end", other["label"])
            denominator = (b[0]-a[0])*(d[1]-c[1])-(b[1]-a[1])*(d[0]-c[0])
            if abs(denominator) > 1e-7:
                t = ((c[0]-a[0])*(d[1]-c[1])-(c[1]-a[1])*(d[0]-c[0]))/denominator
                u = ((c[0]-a[0])*(b[1]-a[1])-(c[1]-a[1])*(b[0]-a[0]))/denominator
                assert not (0 <= t <= 1 and 0 <= u <= 1) or (abs(t)<1e-7 and abs(u)<1e-7)
            elif math.dist(a,c) < 1e-7:
                assert sum((b[k]-a[k])*(d[k]-c[k]) for k in (0,1)) <= 0
        for other in markers:
            if other is marker or (marker.get("group_id") is not None and other.get("group_id") == marker.get("group_id")):
                continue
            assert distance(other["label"], a, b) >= 58
            assert distance(other["anchor"], a, b) >= 24


@pytest.mark.parametrize("anchors", [
    [(800,500)]*5,
    [(780,490),(790,500),(800,500),(810,510),(820,500)],
    [(65,65),(1535,65),(1535,1002),(65,1002),(800,500)],
    [(700,500),(900,500),(800,400),(800,600),(800,500)],
    [(800,500)],
    [(800,500),(910,390),(1020,280),(800,450),(850,530)],
    [(800,500)]*30,
])
def test_public_marker_layout_keeps_anchors_and_separates_all_circles_and_leaders(anchors):
    from tools.dfm.reporting.fact_evidence import _layout_markers
    source = [{"number":index+1,"kind":"range","anchor":list(anchor)} for index,anchor in enumerate(anchors)]
    before = deepcopy(source)
    result = _layout_markers(source,1600,1067)
    assert source == before
    assert len(result) == len(source)
    assert [{k:m[k] for k in ("number","kind")} for m in result] == [{k:m[k] for k in ("number","kind")} for m in source]
    for m, s in zip(result, source):
        assert math.dist(m["anchor"], s["anchor"]) <= 28.0
    assert result == _layout_markers(source,1600,1067)
    _assert_clear_public_markers(result)


@pytest.mark.parametrize("segments, crosses", [
    (((0,0),(10,10),(0,10),(10,0)),True),
    (((0,0),(10,0),(10,0),(20,0)),True),
    (((0,0),(10,0),(5,0),(15,0)),True),
    (((0,0),(10,0),(0,0),(5,0)),True),
    (((0,0),(10,0),(0,0),(0,10)),False),
    (((0,0),(10,0),(0,0),(-10,0)),False),
    (((0,0),(10,0),(0,2),(10,2)),False),
])
def test_marker_leaders_detect_crossing_touching_and_collinear_overlap(segments,crosses):
    from tools.dfm.reporting.fact_evidence import _leaders_cross
    assert _leaders_cross(*segments) is crosses


def test_over_thirty_markers_preserve_positions_without_numbering():
    from tools.dfm.reporting.fact_evidence import _layout_markers
    source = [{"number":i+1,"kind":"range","anchor":[800,500]} for i in range(31)]
    before = deepcopy(source)
    assert _layout_markers(source,1600,1067) == []
    assert source == before


def test_anchor_conflict_repair_keeps_clear_nearby_and_unrelated_labels_in_place():
    from tools.dfm.reporting.fact_evidence import _layout_markers

    anchors = [(400, 500), (380, 560), (1200, 800)]
    source = [{"number": i + 1, "kind": "range", "anchor": list(a)} for i, a in enumerate(anchors)]
    result = _layout_markers(source, 1600, 1067)
    _assert_clear_public_markers(result)
    # The second anchor obstructs the first label's established south-west leader.
    # Repair that conflict locally; labels with clear leaders retain exactly
    # the same placement as when shown alone.
    for index in (1, 2):
        isolated = _layout_markers([source[index]], 1600, 1067)[0]
        assert result[index]["label"] == isolated["label"]
    original = _layout_markers([source[0]], 1600, 1067)[0]
    assert result[0]["label"] != original["label"]
    assert math.dist(result[0]["anchor"], result[0]["label"]) < 100


def test_rounded_overview_anchor_conflicts_do_not_send_clear_groups_to_perimeter():
    from tools.dfm.reporting.fact_evidence import _layout_markers

    # Frozen overview anchor positions reproduce the Rev-9 global perimeter
    # retry. Public coordinates only: no source IDs or geometric recalculation.
    anchors = {
        1: (580.0375834853454, 462.1261885642677),
        2: (581.0685435706267, 350.5255592357352),
        3: (632.2569748629608, 339.5172852973697),
        4: (1321.4918414918413, 656.5346325116782),
        5: (709.6503496503495, 745.7393626469783),
        6: (437.01631701631703, 323.8317583325896),
        7: (1185.1748251748252, 470.7049866589316),
        8: (580.8941873316184, 428.73956656001565),
        9: (585.7028829269934, 275.95025721643657),
        13: (890.3496503496503, 343.05459106293694),
        16: (868.1585081585081, 670.8106748539279),
        18: (731.8414918414919, 468.2315914648828),
    }
    for number, base in ((10, 3), (11, 4), (12, 5), (14, 3), (15, 5),
                         (17, 4), (19, 3), (20, 13), (21, 3)):
        anchors[number] = anchors[base]
    source = [{"number": number, "kind": "range", "anchor": list(anchors[number])}
              for number in sorted(anchors, key=str)]
    before = deepcopy(source)
    result = _layout_markers(source, 1600, 1067)
    assert source == before
    assert len(result) == len(source)
    _assert_clear_public_markers(result)
    by_number = {m["number"]: m for m in result}
    # These isolated groups are unaffected by the collision on the other side
    # of the part and retain their established local slots, not the frame edge.
    assert by_number[6]["label"] == [348.125, 456.867]
    assert by_number[7]["label"] == [1246.404, 618.526]
    assert by_number[16]["label"] == [1015.979, 732.04]
    assert math.dist(by_number[18]["anchor"], by_number[18]["label"]) < 200
    assert max(math.dist(m["anchor"], m["label"]) for m in result) < 500


@pytest.fixture
def evidence_case(tmp_path):
    triangle = {"render_mesh_snapshot_id": "mesh.private", "primitive_id": "primitive.private", "triangle_id": 0}
    geometry = {"entity_id": "face.private", "topology_snapshot_id": "topology.private", "input_sha256": "a"*64}
    scene = {"scene_id": "scene.worker", "primitives": [{"primitive_id": "primitive.private",
        "render_mesh_snapshot_id": "mesh.private", "vertices": [[0,0,0],[3,0,0],[0,2,0],[3,2,0]],
        "triangles": [[0,1,2],[1,3,2]]}]}
    topology = {"map_id": "map.worker", "scene_ref": "scene.worker", "faces": [
        {"geometry_ref": geometry, "triangle_refs": [triangle, {**triangle, "triangle_id": 1}]}]}
    result = {"result_id": "result.private", "input_sha256": "a"*64, "snapshot_id": "snapshot.private",
        "feature_id": "feature.private", "geometric_id": "G_PRIVATE", "context": {}, "unit":"mm",
        "evidence": {"geometry_refs": [geometry], "field_refs": ["field.private"]}}
    field = {**{k: result[k] for k in ("input_sha256", "snapshot_id", "feature_id", "context")},
        "contract_version":"dfm.geometry/v2", "field_id":"field.private", "unit":"mm",
        "geometric_ids": ["G_PRIVATE"], "scene_ref": "scene.worker",
        "samples": [{"sample_id": "sample.private", "value":2}], "cells": [{"triangle_ref": triangle, "sample_ids":["sample.private"]}]}
    patch = {"patch_id": "patch.private", "evaluation_id": "evaluation.private",
        "measurement_ids": ["result.private"], "scene_ref": "scene.worker", "field_ref": "field.private",
        "coverage_mode": "failed_samples", "sample_ids": ["sample.private"], "triangle_refs": [triangle],
        "focus_point": [1,1,0], "surface_normal": [0,0,1],
        "bounds": {"minimum": [0,0,0], "maximum": [3,2,0]}}
    docs = {"scene.hermes": ("render_scene", scene), "map.hermes": ("topology_map", topology),
            "field.private": ("scalar_field", field), "evidence.private": ("evidence_geometry", {"failed_patches": [patch]})}
    payload = {"sources": [], "content_sha256": "b"*64,
        "result_manifest": {"mesh_refs": ["scene.hermes", "map.hermes"]},
        "evaluations": {"evaluations": [{"evaluation_id": "evaluation.private", "outcome": "fail", "measurement_ids": ["result.private"],
            "expression":{"operand":"wall"}, "operator":">=", "expected":3,"actual":2,"actual_unit":"mm",
            "operand_values":{"wall":{"value":2,"unit":"mm","measurement_ids":["result.private"]}},
            "criterion_results":[{"criterion_id":"criterion.private","group_index":0,"outcome":"fail",
                "expression":{"operand":"wall"},"operator":">=","expected":3,"unit":"mm","actual":2,"measurement_ids":["result.private"]}]}]},
        "geometric_results": {"results": [result]}}
    projection = SimpleNamespace(document={"report": {}, "categories": [{"number": 1}], "issues": [{"number": 1}]},
                                 issue_sources={1: "evaluation.private"})

    def seal():
        payload["sources"] = []
        for key, (kind, doc) in docs.items():
            path = tmp_path / (key+".json")
            data = json.dumps(doc).encode()
            path.write_bytes(data)
            payload["sources"].append(ArtifactRecord(key,kind,path.name,"application/json","2026-11-26T00:00:00Z",
                run_id="run.private",size_bytes=len(data),sha256=hashlib.sha256(data).hexdigest()).to_dict())
        return payload
    output = tmp_path / "derived"
    output.mkdir()
    return tmp_path, output, payload, projection, docs, patch, seal


@pytest.mark.parametrize("first", [0, 1])
def test_map_and_local_card_break_equidistant_anchor_ties_by_sealed_order(evidence_case, first):
    from tools.dfm.reporting.fact_evidence import _compute_local_anchor_uv, _draw, prepare_scene

    _, output, _, _, docs, patch, _ = evidence_case
    scene = docs["scene.hermes"][1]
    scene["primitives"][0].update(
        vertices=[[-3, 0, 0], [0, -1, 0], [0, 1, 0], [3, 0, 0]],
        triangles=[[0, 1, 2], [1, 3, 2]],
    )
    prepared = prepare_scene(scene)
    view = {"basis_u": [1, 0, 0], "basis_v": [0, 1, 0], "basis_d": [0, 0, 1]}
    ref = patch["triangle_refs"][0]
    patch["triangle_refs"] = [dict(ref, triangle_id=i) for i in (first, 1 - first, 1 - first)]
    u, v = _compute_local_anchor_uv(prepared, view, [patch], 1, [], {})
    camera, [marker] = _draw(prepared, view, [patch], output / "local.png", 1)
    assert u == pytest.approx(-1 if first == 0 else 1)
    assert v == pytest.approx(0)
    assert marker["anchor"] == pytest.approx([800 + u * camera["scale"], 533.5])


def test_exact_cells_are_red_and_geometry_aliases_resolve_without_leaking_ids(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    before = deepcopy(projection.document)
    document, files = populate_fact_evidence(root, seal(), projection, output)
    assert projection.document == before
    assert document["issues"][0]["location"]["kind"] == "exact"
    # Spec Rev-5 §4: single unoccluded front face does not use penetrating drawing, so no "穿透显示" note.
    assert "红色" in document["evidence"][1]["caption"]
    assert document["evidence"][1]["display_note"] == ""
    assert "private" not in json.dumps(document)
    assert len(files) == len(document["evidence"]) + 1
    image = Image.open(output/"view-2.png")
    assert image.mode == "RGBA" and image.getextrema()[3][0] == 0
    assert any(r > g * 1.5 and r > b * 1.4 for r,g,b,a in image.getdata() if a)
    assert "scene.hermes" in (output/"evidence-provenance.json").read_text()


@pytest.fixture
def witness_case(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    scene, topology = docs["scene.hermes"][1], docs["map.hermes"][1]
    scene.update(input_sha256="a" * 64, topology_snapshot_ref="topology.private",
                 render_mesh_snapshot={"render_mesh_snapshot_id": "mesh.private"})
    topology.update(input_sha256="a" * 64, render_mesh_snapshot_ref="mesh.private",
                    topology_snapshot={"topology_snapshot_id": "topology.private"})
    geometry = topology["faces"][0]["geometry_ref"]
    geometry.update(kind="face", index=1)
    patch.update(coverage_mode="geometric_witness", field_ref=None,
                 topology_map_ref="map.worker", topology_snapshot_ref="topology.private",
                 render_mesh_snapshot_ref="mesh.private", geometry_refs=[deepcopy(geometry)],
                 witness_segment=[[0, 1, 0], [2, 1, 0]], sample_ids=[])
    payload["geometric_results"]["results"][0]["evidence"]["field_refs"] = []
    del docs["field.private"]
    return evidence_case


@pytest.mark.parametrize("include_viewer", [False, True])
@pytest.mark.parametrize("topology_scene_ref", [False, True])
def test_geometric_witness_uses_only_verified_triangles_as_yellow_without_scalar_field(
        witness_case, include_viewer, topology_scene_ref):
    root, output, payload, projection, docs, patch, seal = witness_case
    if not topology_scene_ref:
        del docs["map.hermes"][1]["scene_ref"]  # Actual team producer permits this.
        patch["surface_normal"] = None  # A finite segment need not yield a normal.
    sealed = deepcopy(seal())
    before = deepcopy((projection.document, docs, projection.issue_sources))
    source_bytes = {row["relative_path"]: (root / row["relative_path"]).read_bytes()
                    for row in payload["sources"]}
    document, _ = populate_fact_evidence(root, payload, projection, output, include_viewer=include_viewer)
    assert (projection.document, docs, projection.issue_sources) == before
    assert payload == sealed
    assert all((root / name).read_bytes() == raw for name, raw in source_bytes.items())
    assert document["issues"][0]["location"]["kind"] == "range"
    local = document["evidence"][document["issues"][0]["image_index"]]
    assert "黄色" in local["caption"] and "红色" not in local["caption"]
    image = Image.open(output / "view-2.png")
    assert not any(r > 200 and g < 80 and b < 80 for r, g, b, a in image.getdata() if a)
    if include_viewer:
        model = document["viewer"]["models"][0]
        assert model["highlights"] == [{"issue_number": 1, "kind": "range", "triangles": [0]}]
        assert model["fields"] == []
        assert all(region["kind"] == "range" for evidence in document["evidence"]
                   for region in evidence["regions"])
    public = json.dumps(document)
    for hidden in ("private", "witness_segment", "geometric_witness", "topology_map_ref"):
        assert hidden not in public


@pytest.mark.parametrize("include_viewer", [False, True])
@pytest.mark.parametrize("coincident", [False, True])
def test_point_or_segment_witness_never_falls_back_to_available_measurement_faces(
        witness_case, include_viewer, coincident):
    root, output, payload, projection, docs, patch, seal = witness_case
    patch["triangle_refs"] = []
    if coincident:
        patch["witness_segment"] = [[1, 1, 0], [1, 1, 0]]
    # Keep BOTH linked measurement geometry and a topology face with two
    # triangles. The old generic fallback would otherwise paint that face.
    assert payload["geometric_results"]["results"][0]["evidence"]["geometry_refs"]
    assert len(docs["map.hermes"][1]["faces"][0]["triangle_refs"]) == 2
    document, _ = populate_fact_evidence(root, seal(), projection, output, include_viewer=include_viewer)
    assert document["issues"][0]["location"] == {
        "kind": "unmarked", "text": "未标出：没有可验证的局部定位。"}
    assert len(document["evidence"]) == 1
    assert "image_index" not in document["issues"][0]
    if include_viewer:
        assert document["viewer"]["models"][0]["highlights"] == []
        assert all(not evidence["regions"] for evidence in document["evidence"])


@pytest.mark.parametrize("damage", [
    "segment_missing", "segment_one", "segment_three", "endpoint_short", "endpoint_bool",
    "endpoint_string", "endpoint_nan", "endpoint_inf", "focus_null", "normal_nan",
    "minimum_missing", "maximum_inf", "bounds_reversed", "field_missing", "field_nonnull",
    "measurement_empty", "measurement_duplicate", "measurement_unknown", "measurement_unrelated",
    "evaluation_unknown", "evaluation_pass", "topology_unpinned", "topology_wrong_kind",
    "topology_id", "scene_topology_id", "mesh_id", "scene_mesh_id", "topology_scene",
    "scene_input", "topology_input", "second_measurement_input", "support_foreign",
    "support_full_ref", "support_topology", "support_ambiguous", "outside_support",
    "triangle_mesh", "triangle_primitive", "triangle_index", "triangle_bool", "topology_bytes",
])
def test_geometric_witness_rejects_invalid_coordinates_and_source_association(witness_case, damage):
    root, output, payload, projection, docs, patch, seal = witness_case
    topology, scene = docs["map.hermes"][1], docs["scene.hermes"][1]
    result = payload["geometric_results"]["results"][0]
    evaluation = payload["evaluations"]["evaluations"][0]
    if damage == "segment_missing": del patch["witness_segment"]
    if damage == "segment_one": patch["witness_segment"].pop()
    if damage == "segment_three": patch["witness_segment"].append([0, 0, 0])
    if damage == "endpoint_short": patch["witness_segment"][0] = [0, 0]
    if damage == "endpoint_bool": patch["witness_segment"][0][0] = True
    if damage == "endpoint_string": patch["witness_segment"][0][0] = "0"
    if damage == "endpoint_nan": patch["witness_segment"][0][0] = float("nan")
    if damage == "endpoint_inf": patch["witness_segment"][1][0] = float("inf")
    if damage == "focus_null": patch["focus_point"] = None
    if damage == "normal_nan": patch["surface_normal"][0] = float("nan")
    if damage == "minimum_missing": del patch["bounds"]["minimum"]
    if damage == "maximum_inf": patch["bounds"]["maximum"][0] = float("inf")
    if damage == "bounds_reversed": patch["bounds"]["minimum"][0] = 4
    if damage == "field_missing": del patch["field_ref"]
    if damage == "field_nonnull": patch["field_ref"] = "invented.field"
    if damage == "measurement_empty": patch["measurement_ids"] = []
    if damage == "measurement_duplicate": patch["measurement_ids"] *= 2
    if damage == "measurement_unknown": payload["geometric_results"]["results"] = []
    if damage == "measurement_unrelated": evaluation["measurement_ids"] = []
    if damage == "evaluation_unknown": patch["evaluation_id"] = "unknown"
    if damage == "evaluation_pass": evaluation["outcome"] = "pass"
    if damage == "topology_unpinned": payload["result_manifest"]["mesh_refs"].remove("map.hermes")
    if damage == "topology_wrong_kind": docs["map.hermes"] = ("scalar_field", topology)
    if damage == "topology_id": topology["topology_snapshot"]["topology_snapshot_id"] = "other"
    if damage == "scene_topology_id": scene["topology_snapshot_ref"] = "other"
    if damage == "mesh_id": topology["render_mesh_snapshot_ref"] = "other"
    if damage == "scene_mesh_id": scene["render_mesh_snapshot"]["render_mesh_snapshot_id"] = "other"
    if damage == "topology_scene": topology["scene_ref"] = "other"
    if damage == "scene_input": scene["input_sha256"] = "c" * 64
    if damage == "topology_input": topology["input_sha256"] = "c" * 64
    if damage == "second_measurement_input":
        second = deepcopy(result)
        second.update(result_id="result.second", input_sha256="c" * 64)
        payload["geometric_results"]["results"].append(second)
        evaluation["measurement_ids"].append("result.second")
        patch["measurement_ids"].append("result.second")
    if damage == "support_foreign": result["evidence"]["geometry_refs"] = []
    if damage == "support_full_ref": patch["geometry_refs"][0]["index"] = 99
    if damage == "support_topology": topology["faces"][0]["geometry_ref"]["index"] = 99
    if damage == "support_ambiguous": topology["faces"].append(deepcopy(topology["faces"][0]))
    if damage == "outside_support":
        topology["faces"][0]["triangle_refs"] = [
            {**patch["triangle_refs"][0], "triangle_id": 1}]
    if damage in {"triangle_mesh", "triangle_primitive", "triangle_index", "triangle_bool"}:
        key, value = {"triangle_mesh": ("render_mesh_snapshot_id", "other"),
                      "triangle_primitive": ("primitive_id", "other"),
                      "triangle_index": ("triangle_id", 99),
                      "triangle_bool": ("triangle_id", True)}[damage]
        patch["triangle_refs"] = [{**patch["triangle_refs"][0], key: value}]
    seal()
    if damage == "topology_bytes": (root / "map.hermes.json").write_text("{}")
    with pytest.raises(DFMError):
        populate_fact_evidence(root, payload, projection, output)


def test_empty_witness_still_validates_topology_identity(witness_case):
    root, output, payload, projection, docs, patch, seal = witness_case
    patch["triangle_refs"] = []
    docs["map.hermes"][1]["render_mesh_snapshot_ref"] = "foreign"
    with pytest.raises(DFMError):
        populate_fact_evidence(root, seal(), projection, output)


@pytest.mark.parametrize("mode", ["failed_samples", "contributing_regions"])
def test_old_coverage_modes_still_require_linked_scalar_fields(evidence_case, mode):
    root, output, payload, projection, docs, patch, seal = evidence_case
    patch["coverage_mode"] = mode
    patch["field_ref"] = None
    with pytest.raises(DFMError, match="field is not linked"):
        populate_fact_evidence(root, seal(), projection, output)


def test_geometric_witness_can_coexist_with_valid_precise_cells_without_recounting(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    precise = deepcopy(patch)
    # Reuse the witness fixture's identity setup without removing the real field.
    scene, topology = docs["scene.hermes"][1], docs["map.hermes"][1]
    scene.update(input_sha256="a" * 64, topology_snapshot_ref="topology.private",
                 render_mesh_snapshot={"render_mesh_snapshot_id": "mesh.private"})
    topology.update(input_sha256="a" * 64, render_mesh_snapshot_ref="mesh.private",
                    topology_snapshot={"topology_snapshot_id": "topology.private"})
    topology["faces"][0]["geometry_ref"].update(kind="face", index=1)
    patch.update(patch_id="witness.private", coverage_mode="geometric_witness", field_ref=None,
                 topology_map_ref="map.hermes", topology_snapshot_ref="topology.private",
                 render_mesh_snapshot_ref="mesh.private", geometry_refs=[deepcopy(topology["faces"][0]["geometry_ref"])],
                 witness_segment=[[0, 1, 0], [2, 1, 0]], sample_ids=[],
                 triangle_refs=[{**patch["triangle_refs"][0], "triangle_id": 1}])
    docs["evidence.private"][1]["failed_patches"].append(precise)
    document, _ = populate_fact_evidence(root, seal(), projection, output, include_viewer=True)
    assert len(document["issues"]) == 1
    assert document["viewer"]["models"][0]["highlights"] == [
        {"issue_number": 1, "kind": "exact", "triangles": [0]},
        {"issue_number": 1, "kind": "range", "triangles": [1]}]
    assert projection.issue_sources == {1: "evaluation.private"}


def test_same_witness_support_does_not_merge_two_failed_evaluations(witness_case):
    root, output, payload, projection, docs, patch, seal = witness_case
    second = deepcopy(payload["evaluations"]["evaluations"][0])
    second["evaluation_id"] = "evaluation.second"
    payload["evaluations"]["evaluations"].append(second)
    docs["evidence.private"][1]["failed_patches"].append(
        {**deepcopy(patch), "patch_id": "patch.second", "evaluation_id": "evaluation.second"})
    projection.document["issues"].append({"number": 2})
    projection.issue_sources[2] = "evaluation.second"
    document, _ = populate_fact_evidence(root, seal(), projection, output, include_viewer=True)
    assert [issue["number"] for issue in document["issues"]] == [1, 2]
    assert document["viewer"]["models"][0]["highlights"] == [
        {"issue_number": 1, "kind": "range", "triangles": [0]},
        {"issue_number": 2, "kind": "range", "triangles": [0]}]


def test_optional_viewer_uses_the_same_verified_cells_and_static_camera(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    document, files = populate_fact_evidence(root, seal(), projection, output, include_viewer=True)
    model = document["viewer"]["models"][0]
    assert model["highlights"] == [{"issue_number":1,"kind":"exact","triangles":[0]}]
    assert model["fields"][0]["values"] == [{"triangle":0,"value":2}]
    assert {v["evidence_index"] for v in model["views"]} == set(range(len(document["evidence"])))
    assert document["evidence"][1]["regions"][0]["issue_number"] == 1
    assert "private" not in json.dumps(document)
    assert len(files)==len(document["evidence"])+1


def test_optional_viewer_never_turns_a_point_only_patch_into_a_highlight(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    patch["triangle_refs"]=[]
    docs["map.hermes"][1]["faces"]=[]
    document, _ = populate_fact_evidence(root, seal(), projection, output, include_viewer=True)
    assert document["viewer"]["models"][0]["highlights"] == []
    assert all(not e["regions"] for e in document["evidence"])
    assert document["issues"][0]["location"]["kind"] == "unmarked"


@pytest.mark.parametrize("mode", ["contributing_regions", "no_sample_patch"])
def test_composite_and_measurement_faces_are_only_yellow_ranges(evidence_case, mode):
    root, output, payload, projection, docs, patch, seal = evidence_case
    if mode == "contributing_regions":
        patch["coverage_mode"] = mode
    else:
        docs["evidence.private"][1]["failed_patches"] = []
    document, _ = populate_fact_evidence(root, seal(), projection, output)
    assert document["issues"][0]["location"]["kind"] == "range"
    image = Image.open(output/"view-2.png")
    assert not any(r > 200 and g < 80 and b < 80 for r,g,b,a in image.getdata() if a)


def test_range_preserves_first_geometry_reference_order(evidence_case, monkeypatch):
    from tools.dfm.reporting import fact_evidence

    root, output, payload, projection, docs, _, seal = evidence_case
    docs["evidence.private"][1]["failed_patches"] = []
    faces = docs["map.hermes"][1]["faces"]
    original = faces[0]["geometry_ref"]
    other = {**original, "entity_id": "other.private"}
    first, second = faces[0]["triangle_refs"]
    faces[0]["triangle_refs"] = [first]
    faces.append({"geometry_ref": other, "triangle_refs": [second]})
    refs = payload["geometric_results"]["results"][0]["evidence"]["geometry_refs"]
    refs[:] = [other, original, dict(reversed(list(other.items())))]
    observed = []
    draw = fact_evidence._draw

    def capture(prepared, view, patches, *args, **kwargs):
        for patch in patches:
            if patch["coverage_mode"] == "contributing_regions":
                observed.append([ref["triangle_id"] for ref in patch["triangle_refs"]])
        return draw(prepared, view, patches, *args, **kwargs)

    monkeypatch.setattr(fact_evidence, "_draw", capture)
    populate_fact_evidence(root, seal(), projection, output)
    assert observed and all(order == [1, 0] for order in observed)


def test_isolated_point_without_participating_face_does_not_expand_to_face(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    patch["triangle_refs"] = []
    payload["geometric_results"]["results"][0]["evidence"]["geometry_refs"] = []
    document, _ = populate_fact_evidence(root, seal(), projection, output)
    assert document["issues"][0]["location"]["kind"] == "unmarked"
    assert len(document["evidence"]) == 1


@pytest.mark.parametrize("damage", ["bytes", "foreign_evaluation", "foreign_measurement", "foreign_scene", "foreign_triangle", "unsampled_triangle", "foreign_context"])
def test_wrong_or_damaged_evidence_is_rejected_not_treated_as_missing(evidence_case, damage):
    root, output, payload, projection, docs, patch, seal = evidence_case
    if damage == "foreign_evaluation": patch["evaluation_id"] = "another"
    if damage == "foreign_measurement": patch["measurement_ids"] = ["another"]
    if damage == "foreign_scene": patch["scene_ref"] = "another"
    if damage == "foreign_triangle": patch["triangle_refs"][0]["triangle_id"] = 42
    if damage == "unsampled_triangle": patch["triangle_refs"] = [{**patch["triangle_refs"][0], "triangle_id": 1}]
    if damage == "foreign_context": docs["field.private"][1]["context"] = {"side": "another"}
    seal()
    if damage == "bytes": (root/"scene.hermes.json").write_text("{}")
    with pytest.raises(DFMError):
        populate_fact_evidence(root, payload, projection, output)


def test_absent_geometry_is_disclosed_but_does_not_destroy_facts(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    docs.clear()
    payload["result_manifest"]["mesh_refs"] = []
    document, _ = populate_fact_evidence(root, seal(), projection, output)
    assert document["issues"][0]["location"]["kind"] == "unmarked"
    assert document["report"]["disclosures"]


@pytest.mark.parametrize("ambiguity", ["multi_criterion", "no_criterion", "criterion_pass", "composite", "operand", "measurement", "operator", "threshold", "actual", "operand_value", "unit", "field_unit", "sample_pass", "unrelated_cell", "empty_samples"])
def test_unproven_representative_threshold_is_yellow_not_precise_red(evidence_case, ambiguity):
    root, output, payload, projection, docs, patch, seal = evidence_case
    evaluation = payload["evaluations"]["evaluations"][0]
    criterion = evaluation["criterion_results"][0]
    field = docs["field.private"][1]
    if ambiguity == "multi_criterion": evaluation["criterion_results"].append({**deepcopy(criterion),"group_index":1})
    if ambiguity == "no_criterion": evaluation["criterion_results"] = []
    if ambiguity == "criterion_pass": criterion["outcome"] = "pass"
    if ambiguity == "composite": criterion["expression"] = {"op":"divide","args":[{"operand":"wall"},{"constant":2}]}
    if ambiguity == "operand": evaluation["operand_values"] = {}
    if ambiguity == "measurement": criterion["measurement_ids"] = ["other"]
    if ambiguity == "operator": criterion["operator"] = "<="
    if ambiguity == "threshold": criterion["expected"] = 0
    if ambiguity == "actual": criterion["actual"] = 4
    if ambiguity == "operand_value": evaluation["operand_values"]["wall"]["value"] = 4
    if ambiguity == "unit": criterion["unit"] = "deg"
    if ambiguity == "field_unit": field["unit"] = "deg"
    if ambiguity == "sample_pass": field["samples"][0]["value"] = 4
    if ambiguity == "unrelated_cell": field["cells"][0]["sample_ids"] = []
    if ambiguity == "empty_samples": patch["sample_ids"] = []
    before = deepcopy(evaluation)
    document, _ = populate_fact_evidence(root, seal(), projection, output)
    assert evaluation == before
    assert document["issues"][0]["location"]["kind"] == "range"
    assert "不能唯一对应" in document["evidence"][1]["caption"]
    image = Image.open(output/"view-2.png")
    assert not any(r > 200 and g < 80 and b < 80 for r,g,b,a in image.getdata() if a)


def test_actual_zero_sample_stays_zero_and_can_be_precise(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    evaluation = payload["evaluations"]["evaluations"][0]
    evaluation.update(operator=">",expected=0,actual=0)
    evaluation["criterion_results"][0].update(operator=">",expected=0,actual=0)
    evaluation["operand_values"]["wall"]["value"] = 0
    docs["field.private"][1]["samples"][0]["value"] = 0
    document, _ = populate_fact_evidence(root, seal(), projection, output)
    assert document["issues"][0]["location"]["kind"] == "exact"


def test_nearest_filled_display_cells_do_not_claim_exact_failure_area(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    docs["field.private"][1]["quality"] = {"nearest_fill_triangle_count": 1,
                                             "direct_render_triangle_sample_count": 1}
    document, _ = populate_fact_evidence(root,seal(),projection,output)
    assert document["issues"][0]["location"]["kind"] == "range"
    assert document["evidence"][document["issues"][0]["image_index"]]["markers"][0]["kind"] == "range"


@pytest.mark.parametrize("foreign_context", [False,True])
def test_other_scene_field_does_not_contaminate_patch_scene(evidence_case,foreign_context):
    root, output, payload, projection, docs, patch, seal = evidence_case
    scene = deepcopy(docs["scene.hermes"][1])
    scene["scene_id"] = "scene.other.worker"
    field = deepcopy(docs["field.private"][1])
    field.update(field_id="field.other",scene_ref="scene.other.worker")
    if foreign_context:
        field["context"] = {"foreign":True}
    docs.update({"scene.other.hermes":("render_scene",scene), "field.other":("scalar_field",field)})
    payload["result_manifest"]["mesh_refs"].append("scene.other.hermes")
    payload["geometric_results"]["results"][0]["evidence"]["field_refs"].append("field.other")
    if foreign_context:
        with pytest.raises(DFMError):
            populate_fact_evidence(root, seal(), projection, output)
        return
    document, _ = populate_fact_evidence(root, seal(), projection, output)
    assert document["issues"][0]["location"]["kind"] == "exact"
    assert document["evidence"][document["issues"][0]["image_index"]]["issue_numbers"] == [1]


def test_foreign_primary_field_scene_and_alias_collision_remain_errors(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    scene = deepcopy(docs["scene.hermes"][1])
    docs["scene.duplicate"] = ("render_scene",scene)
    payload["result_manifest"]["mesh_refs"].append("scene.duplicate")
    with pytest.raises(DFMError):
        populate_fact_evidence(root, seal(), projection, output)


def test_same_view_mixed_precision_caption_explains_both_colors(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    second = deepcopy(patch)
    second.update(patch_id="patch.range",coverage_mode="contributing_regions",sample_ids=[])
    second["triangle_refs"] = [{**patch["triangle_refs"][0],"triangle_id":1}]
    docs["field.private"][1]["cells"].append({"triangle_ref":second["triangle_refs"][0],"sample_ids":[]})
    docs["evidence.private"][1]["failed_patches"].append(second)
    document, _ = populate_fact_evidence(root, seal(), projection, output)
    captions = [image["caption"] for image in document["evidence"] if image["issue_numbers"]]
    assert any("红色" in caption and "黄色" in caption for caption in captions)
    assert document["issues"][0]["location"]["kind"] == "range"


def test_unknown_sample_in_claimed_field_is_integrity_failure(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    patch["sample_ids"] = ["foreign.sample"]
    with pytest.raises(DFMError):
        populate_fact_evidence(root, seal(), projection, output)


def test_local_images_keep_three_to_two_ratio_and_labels_are_svg_data(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    document, _ = populate_fact_evidence(root, seal(), projection, output)
    local = document["evidence"][document["issues"][0]["image_index"]]
    assert local["viewport"][0] == 1600
    assert abs(local["viewport"][0] / local["viewport"][1] - 1.5) < .001
    assert [marker["number"] for marker in local["markers"]] == [1]
    # Spec Rev-5 §4: unoccluded synthetic single-face fixture omits "穿透显示" on local, cover & overview.
    assert local["display_note"] == ""
    assert document["evidence"][document["report"]["cover_image_index"]]["display_note"] == ""
    assert document["evidence"][document["report"]["overview_image_index"]]["display_note"] == ""
    for marker in local["markers"]:
        for point in (marker["anchor"],marker["label"]):
            assert 0 <= point[0] <= local["viewport"][0]
            assert 0 <= point[1] <= local["viewport"][1]
    provenance = json.loads((output/"evidence-provenance.json").read_text())
    assert all(row["raster_texts"] == [] for row in provenance["images"])
    assert document["report"]["cover_image_index"] != document["report"]["overview_image_index"]
    assert document["evidence"][document["report"]["cover_image_index"]]["markers"] == []


def test_overview_and_category_highlights_are_scoped_to_public_problems(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    second = deepcopy(payload["evaluations"]["evaluations"][0])
    second["evaluation_id"] = "evaluation.second"
    payload["evaluations"]["evaluations"].append(second)
    second_patch = deepcopy(patch)
    second_patch.update(patch_id="patch.second",evaluation_id="evaluation.second")
    docs["evidence.private"][1]["failed_patches"].append(second_patch)
    projection.document["issues"].append({"number":2})
    projection.issue_sources[2] = "evaluation.second"
    projection.document["categories"] = [{"number":1,"issue_numbers":[1]},
                                         {"number":2,"issue_numbers":[2]},
                                         {"number":3,"issue_numbers":[]}]
    document, _ = populate_fact_evidence(root,seal(),projection,output)
    evidence = document["evidence"]
    assert evidence[document["report"]["overview_image_index"]]["issue_numbers"] == [1,2]
    for category in document["categories"]:
        image = evidence[category["overview_image_index"]]
        assert image["issue_numbers"] == category["issue_numbers"]
        assert [marker["number"] for marker in image["markers"]] == category["issue_numbers"]
    assert all(row["camera"]["framing"] == "whole_model" for row in
        json.loads((output/"evidence-provenance.json").read_text())["images"]
        if len(row["public_issue_numbers"]) == 2)


def test_five_coincident_problems_get_clear_overview_and_category_labels_without_changing_raster(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    projection.document["categories"][0]["issue_numbers"] = [1]
    one, _ = populate_fact_evidence(root,seal(),projection,output)
    single_view = one["evidence"][one["report"]["overview_image_index"]]
    original_anchor = single_view["markers"][0]["anchor"]
    original_camera = json.loads((output/"evidence-provenance.json").read_text())["images"][one["report"]["overview_image_index"]]["camera"]
    for number in range(2,6):
        evaluation = deepcopy(payload["evaluations"]["evaluations"][0])
        evaluation["evaluation_id"] = f"evaluation.{number}"
        payload["evaluations"]["evaluations"].append(evaluation)
        copy_patch = {**deepcopy(patch),"patch_id":f"patch.{number}","evaluation_id":evaluation["evaluation_id"]}
        docs["evidence.private"][1]["failed_patches"].append(copy_patch)
        projection.document["issues"].append({"number":number})
        projection.issue_sources[number] = evaluation["evaluation_id"]
    projection.document["categories"][0]["issue_numbers"] = list(range(1,6))
    before_payload, before_document = deepcopy(seal()), deepcopy(projection.document)
    second_output = root/"five-derived"
    second_output.mkdir()
    five, _ = populate_fact_evidence(root,before_payload,projection,second_output)
    assert payload == before_payload and projection.document == before_document
    metadata = json.loads((second_output/"evidence-provenance.json").read_text())["images"]
    for index in (five["report"]["overview_image_index"],five["categories"][0]["overview_image_index"]):
        view = five["evidence"][index]
        assert view["issue_numbers"] == [1,2,3,4,5]
        assert [m["number"] for m in view["markers"]] == [1,2,3,4,5]
        assert all(m["anchor"] == original_anchor for m in view["markers"])
        assert view["data_uri"] == single_view["data_uri"]
        assert not view["annotation_note"]
        _assert_clear_public_markers(view["markers"])
        camera = metadata[index]["camera"]
        assert {k:v for k,v in camera.items() if k!="marker_layout"} == {k:v for k,v in original_camera.items() if k!="marker_layout"}
        assert camera["marker_layout"] == {"status":"complete","requested":5,"displayed":5}


def test_near_geometry_occludes_far_geometry_instead_of_reversing_model(tmp_path):
    from tools.dfm.evidence.planner import prepare_scene
    from tools.dfm.reporting.fact_evidence import _draw
    # An overlapping small front face must occlude the larger back face.
    scene = prepare_scene({"primitives":[{"primitive_id":"far","render_mesh_snapshot_id":"m",
        "vertices":[[-2,-2,0],[2,-2,0],[-2,2,0]],"triangles":[[0,1,2]]},
        {"primitive_id":"near","render_mesh_snapshot_id":"m",
        "vertices":[[-1,-1,1],[1,-1,1],[-1,1,1]],"triangles":[[0,1,2]]}]})
    view = {"basis_u":[1,0,0],"basis_v":[0,1,0],"basis_d":[0,0,1]}
    target = tmp_path/"depth.png"
    camera, _ = _draw(scene,view,[],target,whole_model=True)
    image = Image.open(target)
    # Front triangle's visible boundary lies within the rear triangle. If the
    # painter order is reversed, the rear fill erases this entire boundary.
    point = (round(800-.5*camera["scale"]), round(1067/2+camera["scale"]))
    assert image.getpixel(point)[:3] == (104,119,136)


@pytest.mark.parametrize("feature_mode", ["fixed", "missing", "foreign_input", "unknown_face", "ambiguous"])
def test_local_camera_uses_only_fixed_feature_and_whole_model_range_is_unchanged(evidence_case, feature_mode):
    root, output, payload, projection, docs, patch, seal = evidence_case
    scene, topology = docs["scene.hermes"][1], docs["map.hermes"][1]
    far = {"render_mesh_snapshot_id":"mesh.private","primitive_id":"plate.private","triangle_id":0}
    scene["primitives"].append({"primitive_id":"plate.private","render_mesh_snapshot_id":"mesh.private",
        "vertices":[[-30,-20,-1],[60,-20,-1],[-30,60,-1]],"triangles":[[0,1,2]]})
    patch["coverage_mode"] = "contributing_regions"
    patch["triangle_refs"].append(far)
    docs["field.private"][1]["cells"].append({"triangle_ref":far,"sample_ids":[]})
    projection.document["categories"][0]["issue_numbers"] = [1]
    baseline, _ = populate_fact_evidence(root,seal(),projection,output)
    prior = json.loads((output/"evidence-provenance.json").read_text())
    feature = {"feature_id":"feature.private","input_sha256":"a"*64,
               "geometry_refs":[deepcopy(topology["faces"][0]["geometry_ref"])]}
    payload["discovery"] = {"snapshots":[{"snapshot":{"feature_refs":["feature.private"],
        "input_hashes":{"input":"a"*64}},"geometry_features":[feature]}]}
    if feature_mode == "missing":
        payload["discovery"]["snapshots"] = []
    if feature_mode == "foreign_input":
        feature["input_sha256"] = "c"*64
    if feature_mode == "unknown_face":
        feature["geometry_refs"][0]["entity_id"] = "unknown"
    if feature_mode == "ambiguous":
        other = deepcopy(feature)
        other["geometry_refs"][0]["entity_id"] = "another"
        payload["discovery"]["snapshots"][0]["geometry_features"].append(other)
    before = deepcopy(payload)
    target = root/"focused"
    target.mkdir()
    document, _ = populate_fact_evidence(root,payload,projection,target)
    after = json.loads((target/"evidence-provenance.json").read_text())
    assert payload == before
    local = after["images"][document["issues"][0]["image_index"]]
    old_local = prior["images"][baseline["issues"][0]["image_index"]]
    assert document["issues"][0]["location"]["kind"] == "range"
    assert local["patch_ids"] == old_local["patch_ids"]
    if feature_mode == "fixed":
        assert local["camera"]["frame_basis"] == "fixed_feature"
        assert local["camera"]["scale"] > old_local["camera"]["scale"] * 3
        marker = local["public_overlay_markers"][0]
        assert marker["kind"] == "range"
        assert 64 < marker["anchor"][0] < 1536
        assert 64 < marker["anchor"][1] < 1003
    else:
        assert local["camera"]["frame_basis"] == "measurement_range"
        assert local["camera"] == old_local["camera"]
        assert local["sha256"] == old_local["sha256"]
    for key in ("cover_image_index","overview_image_index"):
        assert after["images"][document["report"][key]] == prior["images"][baseline["report"][key]]
    category = document["categories"][0]["overview_image_index"]
    assert after["images"][category]["camera"]["frame_basis"] == "whole_model"


def test_local_marker_anchors_on_visible_part_of_large_participating_triangle(tmp_path):
    from tools.dfm.evidence.planner import prepare_scene
    from tools.dfm.reporting.fact_evidence import _draw
    scene = prepare_scene({"primitives":[
        {"primitive_id":"plate","render_mesh_snapshot_id":"m","vertices":[[-100,-100,0],[200,-100,0],[-100,200,0]],"triangles":[[0,1,2]]},
        {"primitive_id":"feature","render_mesh_snapshot_id":"m","vertices":[[40,40,1],[45,40,1],[40,45,1]],"triangles":[[0,1,2]]}]})
    view = {"basis_u":[1,0,0],"basis_v":[0,1,0],"basis_d":[0,0,1]}
    patch = {"coverage_mode":"contributing_regions","triangle_refs":[
        {"render_mesh_snapshot_id":"m","primitive_id":"plate","triangle_id":0}]}
    camera, markers = _draw(scene,view,[patch],tmp_path/"cropped.png",1,frame_triangles={("m","feature",0)})
    assert camera["frame_basis"] == "fixed_feature"
    x,y = markers[0]["anchor"]
    assert 64 < x < 1536 and 64 < y < 1003
    world_x = (x-800)/camera["scale"] + camera["projected_center"][0]
    world_y = (1067/2-y)/camera["scale"] + camera["projected_center"][1]
    assert world_x >= -100 and world_y >= -100 and world_x+world_y <= 100


def test_occluded_internal_feature_uses_full_concentration_xray_and_note(tmp_path):
    """Spec Rev-5 §1.8 & §4: occluded internal features paint full-concentration x-ray
    on local views and use penetrating drawing + '穿透显示' on whole-model views;
    unoccluded front-only views omit '穿透显示'."""
    from tools.dfm.evidence.planner import prepare_scene
    from tools.dfm.reporting.fact_evidence import _draw

    # Build a 24-triangle occluded internal disc at z=0 behind a larger front cover at z=10.
    import math
    inner_verts = [[0.0, 0.0, 0.0]] + [[4.0 * math.cos(i * math.tau / 24), 4.0 * math.sin(i * math.tau / 24), 0.0] for i in range(24)]
    inner_tris = [[0, 1 + i, 1 + ((i + 1) % 24)] for i in range(24)]
    front_verts = [[-10.0, -10.0, 10.0], [10.0, -10.0, 10.0], [10.0, 10.0, 10.0], [-10.0, 10.0, 10.0]]
    front_tris = [[0, 1, 2], [0, 2, 3]]
    scene = prepare_scene({"primitives": [
        {"primitive_id": "front_wall", "render_mesh_snapshot_id": "m", "vertices": front_verts, "triangles": front_tris},
        {"primitive_id": "hole_bottom", "render_mesh_snapshot_id": "m", "vertices": inner_verts, "triangles": inner_tris},
    ]})
    view = {"basis_u": [1, 0, 0], "basis_v": [0, 1, 0], "basis_d": [0, 0, 1]}
    occ_patch = {"public_issue_number": 1, "coverage_mode": "contributing_regions",
                 "triangle_refs": [{"render_mesh_snapshot_id": "m", "primitive_id": "hole_bottom", "triangle_id": i} for i in range(24)]}
    front_patch = {"public_issue_number": 2, "coverage_mode": "contributing_regions",
                   "triangle_refs": [{"render_mesh_snapshot_id": "m", "primitive_id": "front_wall", "triangle_id": i} for i in range(2)]}

    # 1) Local view of occluded hole_bottom: full-concentration yellow (NOT half concentration) + used_xray=True.
    cam_local, _ = _draw(scene, view, [occ_patch], tmp_path / "local_occ.png", 1, whole_model=False)
    assert cam_local["used_xray"] is True
    img_local = Image.open(tmp_path / "local_occ.png")
    cx, cy = img_local.width // 2, img_local.height // 2
    r, g, b, a = img_local.getpixel((cx, cy))
    assert a == 255 and r > 210 and g > 175 and b < 130, f"Expected full-concentration yellow, got {(r, g, b, a)}"

    # 2) Whole-model view with occluded hole_bottom: penetrating drawing active + used_xray=True.
    cam_whole_occ, _ = _draw(scene, view, [occ_patch], tmp_path / "whole_occ.png", 1, whole_model=True)
    assert cam_whole_occ["used_xray"] is True
    img_whole = Image.open(tmp_path / "whole_occ.png")
    r2, g2, b2, a2 = img_whole.getpixel((cx, cy))
    assert a2 == 255 and r2 > 205 and b2 < 155, f"Expected occluded hole visible in whole view, got {(r2, g2, b2, a2)}"

    # 3) Whole-model view with unoccluded front_wall only: used_xray=False (no misleading '穿透显示' note).
    cam_front, _ = _draw(scene, view, [front_patch], tmp_path / "whole_front.png", 2, whole_model=True)
    assert cam_front["used_xray"] is False

    # 4) Spec Rev-6 §4: penetrating whole-model view (<50% yellow total) with BOTH visible front issue and occluded inner issue:
    #    - visible highlight MUST be full concentration (never dimmer than occluded);
    #    - occluded highlight MUST remain pure legend yellow hue (~43°), NEVER shifted to orange/amber (~37°).
    import colorsys
    small_front_verts = [[4.0, -10.0, 10.0], [10.0, -10.0, 10.0], [10.0, 10.0, 10.0], [4.0, 10.0, 10.0]]
    left_cover_verts = [[-10.0, -10.0, 10.0], [4.0, -10.0, 10.0], [4.0, 10.0, 10.0], [-10.0, 10.0, 10.0]]
    scene2 = prepare_scene({"primitives": [
        {"primitive_id": "left_cover", "render_mesh_snapshot_id": "m", "vertices": left_cover_verts, "triangles": front_tris},
        {"primitive_id": "front_issue", "render_mesh_snapshot_id": "m", "vertices": small_front_verts, "triangles": front_tris},
        {"primitive_id": "hole_bottom", "render_mesh_snapshot_id": "m", "vertices": inner_verts, "triangles": inner_tris},
    ]})
    vis_patch = {"public_issue_number": 2, "coverage_mode": "contributing_regions",
                 "triangle_refs": [{"render_mesh_snapshot_id": "m", "primitive_id": "front_issue", "triangle_id": i} for i in range(2)]}
    cam_both, _ = _draw(scene2, view, [occ_patch, vis_patch], tmp_path / "whole_both.png", None, whole_model=True)
    assert cam_both["used_xray"] is True
    img_both = Image.open(tmp_path / "whole_both.png")
    # Sample occluded inner disc on the left (x=-2, y=0) vs visible front issue on the right (x=+7, y=0).
    s = cam_both["scale"]
    cx0, cy0 = cam_both["projected_center"]
    occ_px = img_both.getpixel((int(800 + (-2.0 - cx0) * s), int(1067 / 2 - (0.0 - cy0) * s)))
    vis_px = img_both.getpixel((int(800 + (7.0 - cx0) * s), int(1067 / 2 - (0.0 - cy0) * s)))
    h_occ, sat_occ, _ = colorsys.rgb_to_hsv(occ_px[0] / 255, occ_px[1] / 255, occ_px[2] / 255)
    h_vis, sat_vis, _ = colorsys.rgb_to_hsv(vis_px[0] / 255, vis_px[1] / 255, vis_px[2] / 255)
    assert sat_vis > sat_occ > 0.25, f"Visible highlight must be stronger than occluded: vis={vis_px} occ={occ_px}"
    assert 41.0 <= h_occ * 360 <= 46.5, f"Occluded yellow hue drifted to amber/orange: {h_occ*360:.1f}deg rgb={occ_px}"
    assert 41.0 <= h_vis * 360 <= 46.5, f"Visible yellow hue drifted: {h_vis*360:.1f}deg rgb={vis_px}"


def test_evidence_counts_are_a_side_channel_only(evidence_case):
    root, output, payload, projection, docs, patch, seal = evidence_case
    counts = []
    doc, _ = populate_fact_evidence(root, seal(), projection, output,
                                    on_detail=lambda pct, text: counts.append((pct, text)))
    total = len(doc["evidence"])
    assert counts[0][0] == 92 and "生成局部图" in counts[0][1]
    assert all(f"/{total} 张" in text for _, text in counts)
    assert all("悬浮层" not in text and "定位页" not in text for _, text in counts)
    assert any(pct == 94 and "整件视图" in text for pct, text in counts)
    assert counts[-1][0] == 95
    assert f"证据图 {total}/{total} 张" in counts[-1][1]
    assert "定位图已完成" not in json.dumps(doc, ensure_ascii=False)


def test_map_layout_start_is_visible_even_after_a_recent_update(evidence_case, monkeypatch):
    from types import SimpleNamespace
    from tools.dfm.reporting import fact_evidence

    root, output, _, projection, _, _, seal = evidence_case
    counts = []
    monkeypatch.setattr(fact_evidence, "time", SimpleNamespace(monotonic=lambda: 10.0))
    monkeypatch.setattr(fact_evidence, "eligible_issue_map_blocks", lambda doc: [
        {"issue_numbers": [doc["issues"][0]["number"]], "category_index": 0, "check_index": 0, "check_name": "test"},
    ])
    layout = fact_evidence.partition_issue_map_block
    calls = []

    def planned(entries):
        calls.append(len(entries))
        return layout(entries)

    monkeypatch.setattr(fact_evidence, "partition_issue_map_block", planned)
    doc, _ = populate_fact_evidence(root, seal(), projection, output, on_detail=lambda pct, text: counts.append((pct, text)))
    assert calls == [1]
    assert any(pct == 92 and "排列本组 1 个标记" in text and "定位页" not in text for pct, text in counts)
    total = len(doc["evidence"])
    assert any(f"/{total} 张" in text and "定位页 0/1 页" in text for _, text in counts)
    assert f"证据图 {total}/{total} 张 · 定位页 1/1 页" in counts[-1][1]
    assert all("本组第" not in text and not text.endswith(" · ") for _, text in counts)


def test_duplicate_categories_share_one_counted_image(evidence_case):
    root, output, _, projection, _, _, seal = evidence_case
    projection.document["categories"][0]["issue_numbers"] = [1]
    projection.document["categories"].append(deepcopy(projection.document["categories"][0]))
    reports = []
    doc, _ = populate_fact_evidence(root, seal(), projection, output, on_detail=lambda pct, text: reports.append(text))
    total = len(doc["evidence"])
    assert f"证据图 {total}/{total} 张" in reports[-1]
    assert doc["categories"][0]["overview_image_indices"] == doc["categories"][-1]["overview_image_indices"]
