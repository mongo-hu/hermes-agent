from copy import deepcopy
import json
from pathlib import Path

from jsonschema import validate
import pytest

from tools.dfm.contracts import ArtifactRecord, PlanRecord
from tools.dfm.errors import DFMError
from tools.dfm.evidence import FieldEvidenceEngine
from tools.dfm.geometry.gap_regions import attach_gap_regions, gap_region_id, group_gap_issues
from tools.dfm.reporting.result_assembler import materialize_result_reports


def fixture(tmp_path):
    refs = [{"kind": "face", "index": i, "entity_id": f"face-{i}",
             "input_sha256": "a"*64, "topology_snapshot_id": "topology-1"} for i in [1, 2]]
    triangles = [{"primitive_id": f"face-{i}", "triangle_id": 0,
                  "render_mesh_snapshot_id": "mesh-1"} for i in [1, 2]]
    scene = {"scene_id": "scene-1", "input_sha256": "a"*64, "topology_snapshot_ref": "topology-1",
             "render_mesh_snapshot": {"render_mesh_snapshot_id": "mesh-1"},
             "primitives": [{"primitive_id": f"face-{i}", "render_mesh_snapshot_id": "mesh-1",
                             "vertices": [[x, 0, 0], [x, 2, 0], [x, 1, 8]], "triangles": [[0, 1, 2]]}
                            for i, x in [(1, 0), (2, .3)]]}
    topology = {"map_id": "map-1", "input_sha256": "a"*64, "render_mesh_snapshot_ref": "mesh-1",
                "topology_snapshot": {"topology_snapshot_id": "topology-1"},
                "faces": [{"geometry_ref": r, "triangle_refs": [t]} for r,t in zip(refs, triangles)]}
    row = {"result_id": "width", "feature_id": "wall", "geometric_id": "G_WALL_SPACING_WID",
           "status": "ok", "value": .3, "unit": "mm", "reason": None,
           "evidence": {"geometry_refs": refs, "field_refs": []},
           "quality": {"measurement_instance_id": "gap-1", "certified": False,
                       "gap_section": {"witness_a": [0, 1, 3], "witness_b": [.3, 1, 3], "draw_direction": [0, 0, 1]}},
           "provenance": {"source_snapshot_id": "snapshot-1"}}
    evaluation = {"evaluation_id": "evaluation-1", "check_id": "C_WALL_SPACING",
                  "geometric_id": row["geometric_id"], "measurement_ids": ["width"],
                  "outcome": "fail", "operator": ">=", "expected": 1.5, "actual": .3,
                  "actual_unit": "mm", "rule_id": "R_WALL_SPACING_002", "feature_refs": ["wall"]}
    height = deepcopy(row)
    height.update(result_id="height", geometric_id="G_WALL_SPACING_HEIGHT", value=8)
    payloads = {"render_scene": scene, "topology_map": topology,
                "geometric_results": {"run_id": "run-1", "input_sha256": "a"*64, "results": [row, height]},
                "evaluations": {"run_id": "run-1", "evaluations": [evaluation]}}
    output = tmp_path / "runs/run-1/artifacts"
    output.mkdir(parents=True)
    artifacts = []
    for kind, data in payloads.items():
        path = output / f"{kind}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        artifacts.append(ArtifactRecord(kind, kind, path.relative_to(tmp_path).as_posix(), "application/json", "now"))
    return row, artifacts, output


def test_material_bottom_does_not_replace_a_core_bottom_with_the_same_id():
    core = {
        "feature_id": "hole", "geometric_id": "G_HOLE_BOTTOM_THK", "status": "ok",
        "value": 1.0, "unit": "mm", "provenance": {"source_snapshot_id": "snapshot"},
        "quality": {"measurement_instance_id": "core", "core_region": {
            "region_id": "core_region_" + "a" * 24, "identity_version": "hole-core/1",
            "feature_kind": "round_hole", "face_indices": [1], "axis_direction": [0, 0, 1],
        }},
    }
    material = {**core, "context": {"measurement_mode": "material_bottom"}, "value": 2.0,
                "quality": {"measurement_instance_id": "core"}}
    issue = {"measurement_ids": ["core", "material"]}
    attach_gap_regions([issue], {"core": core, "material": material})
    assert issue["gap_measurements"]["bottom"]["value"] == 1.0
    assert gap_region_id(material) is None
    with pytest.raises(DFMError, match="Invalid Worker core region"):
        gap_region_id({**material, "context": {"measurement_mode": "hole_core"}})


def test_gap_without_scalar_field_generates_measured_segment_image_and_report_location(tmp_path):
    row, artifacts, output = fixture(tmp_path)
    generated = FieldEvidenceEngine().materialize(tmp_path, "run-1", artifacts)
    images = [a for a in generated if a.kind == "evidence_image"]
    assert images and all((tmp_path/a.relative_path).stat().st_size > 0 for a in images)
    geometry = json.loads((output/"evidence_geometry.json").read_text(encoding="utf-8"))
    schema = Path(__file__).resolve().parents[3]/"tools/dfm/schemas/evidence_geometry.schema.json"
    validate(geometry, json.loads(schema.read_text(encoding="utf-8")))
    patch = geometry["failed_patches"][0]
    assert patch["coverage_mode"] == "geometric_witness"
    assert patch["witness_kind"] == "gap_width"
    assert patch["field_ref"] is None and not patch["sample_refs"]
    assert patch["witness_segment"] == [[0, 1, 3], [.3, 1, 3]]
    plan = PlanRecord("plan", "step", ["occt_cpp"], "ready", "now", process="injection")
    materialize_result_reports(tmp_path, "run-1", plan, artifacts+generated)
    report = json.loads((output/"dfm_report.json").read_text(encoding="utf-8"))
    issue = report["issues"][0]
    assert issue["images"] and issue["localization"]["geometry_refs"] == row["evidence"]["geometry_refs"]
    assert issue["localization"]["status"] == "preliminary"  # Support faces are not failed field cells.
    assert report["stats"]["thin_steel_region_count"] == 1
    assert "薄钢" in issue["issue_type_label"]
    assert issue["gap_measurements"]["height"]["value"] == 8
    assert issue["metric"]["measurement_ids"] == ["width"]  # Context does not rewrite the verdict dependencies.


def test_report_retains_nested_gap_face_refs_even_without_screenshots(tmp_path):
    row, artifacts, output = fixture(tmp_path)
    plan = PlanRecord("plan", "step", ["occt_cpp"], "ready", "now", process="injection")
    materialize_result_reports(tmp_path, "run-1", plan, artifacts)
    issue = json.loads((output/"dfm_report.json").read_text(encoding="utf-8"))["issues"][0]
    assert issue["localization"]["geometry_refs"] == row["evidence"]["geometry_refs"]
    assert issue["localization"]["status"] == "preliminary"


@pytest.mark.parametrize("mismatch", ["model", "face", "mesh", "primitive"])
def test_gap_evidence_rejects_cross_snapshot_supports(tmp_path, mismatch):
    _, artifacts, output = fixture(tmp_path)
    path = output / ("geometric_results.json" if mismatch == "face" else "render_scene.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    if mismatch == "model": data["input_sha256"] = "b"*64
    elif mismatch == "mesh": data["render_mesh_snapshot"]["render_mesh_snapshot_id"] = "other-mesh"
    elif mismatch == "primitive": data["primitives"][0]["render_mesh_snapshot_id"] = "other-mesh"
    else: data["results"][0]["evidence"]["geometry_refs"][0]["index"] = 99
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(DFMError, match="Gap"):
        FieldEvidenceEngine().materialize(tmp_path, "run-1", artifacts)


def test_gap_grouping_preserves_verdicts_and_separates_equal_widths_at_different_positions(tmp_path):
    row, _, _ = fixture(tmp_path)
    seam = deepcopy(row)
    seam.update(result_id="seam", feature_id="boss", geometric_id="G_HOLLOW_BOSS_SPACING_WID")
    seam["quality"]["measurement_instance_id"] = "other-face-pair"
    assert gap_region_id(seam) == gap_region_id(row)
    elsewhere = deepcopy(row)
    elsewhere["result_id"] = "elsewhere"
    for key in ["witness_a", "witness_b"]: elsewhere["quality"]["gap_section"][key][1] += 5
    assert gap_region_id(elsewhere) != gap_region_id(row)
    revised = deepcopy(row)
    revised["provenance"]["source_snapshot_id"] = "revised"
    assert gap_region_id(revised) != gap_region_id(row)
    issues = [{"id": key, "metric": {"measurement_ids": [key]}, "check_id": key} for key in ["width", "seam", "elsewhere"]]
    attach_gap_regions(issues, {r["result_id"]: r for r in [row, seam, elsewhere]})
    displayed = group_gap_issues(issues)
    assert len(issues) == 3 and len(displayed) == 2
    assert [r["id"] for r in displayed[0]["related_issues"]] == ["width", "seam"]


def test_html_groups_gap_pages_but_preserves_every_check_trace(tmp_path):
    from tests.tools.dfm.test_reporting_html import _html_contract_fixture
    from tools.dfm.reporting.html.template import generate_html
    llm_path, runtime_path = _html_contract_fixture(tmp_path)
    runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
    llm = json.loads(llm_path.read_text(encoding="utf-8"))
    sample = runtime["report"]["issues"][0]
    issues = []
    for identity, region, check in [("wall", "region-1", "C_WALL_SPACING"),
                                    ("boss", "region-1", "C_HOLLOW_BOSS_SPACING"),
                                    ("rib", "region-2", "C_RIB_SPACING")]:
        issue = deepcopy(sample)
        issue.update(id=identity, physical_region_id=region, check_id=check, code=check,
                     issue_type_label=check, title=check)
        issues.append(issue)
    runtime["report"]["issues"] = issues
    runtime["report"]["stats"].update(failed_count=3, evaluation_count=3)
    llm["issues"] = [{"issue_id": r["id"], "title": r["title"], "description": "Measured gap failed."} for r in group_gap_issues(issues)]
    runtime_path.write_text(json.dumps(runtime), encoding="utf-8")
    llm_path.write_text(json.dumps(llm), encoding="utf-8")
    html_path = tmp_path/"grouped.html"
    generate_html(llm_path, runtime_path, html_path)
    html = html_path.read_text(encoding="utf-8")
    assert html.count('class="slide finding-slide"') == 2
    assert '"boss": "wall"' in html  # A hidden sibling's evidence link resolves to its region page.
    assert '"id": "boss"' in html and '"id": "wall"' in html
    assert "关联检查：2 项 · 原始判定 2 条" in html
    assert "薄钢问题" in html and "--summary-stat-columns:3" in html
    conclusion = html.split('id="report-conclusion"', 1)[1].split('<!-- NO EVIDENCE', 1)[0]
    assert conclusion.count('<strong>薄钢区域 1</strong>') == 2  # Once in risks, once in actions.
    assert conclusion.count('<strong>薄钢区域 2</strong>') == 2


def native_region(row, identity="gap_region_" + "c"*24):
    row["quality"]["gap_region"] = {
        "region_id": identity, "identity_version": "topology-channel/1",
        "side_face_indices": [[1], [2]], "floor_face_indices": [],
        "forming_scope_ids": ["MAIN"], "draw_direction": [0,0,1],
        "source_component_ids": [row["quality"]["measurement_instance_id"]],
    }
    return row


def test_nearby_failed_gaps_merge_on_shared_side_after_rules_and_keep_paired_evidence(tmp_path):
    base, _, _ = fixture(tmp_path)
    rows, issues = {}, []
    # The shared face can occur on either side. Locations 0, 10 and 19 must
    # not form one chain. The 10 mm point is suppressed, never a new anchor.
    for idx, (name, side, y, width, height) in enumerate([
            ("near", 1, 10., .7, 9.), ("worst", 1, 0., .3, 4.),
            ("far", 1, 19., .8, 7.), ("other", 99, 2., .5, 5.)]):
        row = deepcopy(base)
        row["quality"]["measurement_instance_id"] = name
        native_region(row, "gap_region_" + str(idx)*24)
        row["value"] = width
        faces, points = [side, 20+idx], [[0, y, 3], [width, y, 3]]
        if idx == 0:
            faces.reverse()
            points.reverse()
        row["quality"]["gap_region"]["side_face_indices"] = [[face] for face in faces]
        row["quality"]["gap_section"].update(side_a_face_index=faces[0], side_b_face_index=faces[1],
                                             witness_a=points[0], witness_b=points[1])
        row["result_id"] = name
        rows[name] = row
        rows[name + "_h"] = dict(row, result_id=name + "_h", value=height, geometric_id="G_WALL_SPACING_HEIGHT")
        issues.append({"id": name, "check_id": "C_WALL_SPACING", "measurement_ids": [name],
                       "images": [name], "feature_refs": [name]})
    attach_gap_regions(issues, rows)
    before = deepcopy(issues)
    displayed = group_gap_issues(issues)
    assert issues == before
    assert [i["id"] for i in displayed] == ["worst", "far", "other"]
    worst = displayed[0]
    assert worst["gap_measurements"]["height"]["value"] == 4.
    assert worst["images"] == ["worst"]
    assert set(worst["source_evaluation_ids"]) == {"worst", "near"}
    assert worst["feature_refs"] == ["near", "worst"]
    for field, value in [("scopes", ["SIDE"]), ("direction", [1,0,0])]:
        separate = deepcopy(issues)
        separate[0]["gap_location"][field] = value
        assert len(group_gap_issues(separate)) == 4
    revised = deepcopy(issues)
    revised[0]["source_snapshot_id"] = "new"
    assert len(group_gap_issues(revised)) == 4


def test_worker_region_is_stable_when_the_extreme_witness_moves_and_snapshots_remain_isolated(tmp_path):
    row, _, _ = fixture(tmp_path)
    native_region(row)
    shifted = deepcopy(row)
    shifted.update(result_id="shifted", feature_id="boss", geometric_id="G_HOLLOW_BOSS_SPACING_WID")
    shifted["quality"]["gap_section"]["witness_a"][1] += 2
    assert gap_region_id(shifted) == gap_region_id(row)
    revised = deepcopy(row)
    revised.update(result_id="revised")
    revised["provenance"]["source_snapshot_id"] = "new-snapshot"
    measurements = {r["result_id"]: r for r in [row, shifted, revised]}
    issues = [{"id": key, "metric": {"measurement_ids": [key]}, "check_id": "C_WALL_SPACING"} for key in measurements]
    attach_gap_regions(issues, measurements)
    groups = group_gap_issues(issues)
    assert len(groups) == 2
    assert len(groups[0]["related_issues"]) == 2


def test_region_presentation_unions_supports_and_folds_duplicate_check_sources():
    issues = []
    for identity, check, face in [("w1", "C_WALL_SPACING", 19), ("w2", "C_WALL_SPACING", 20),
                                  ("b1", "C_HOLLOW_BOSS_SPACING", 19), ("b2", "C_HOLLOW_BOSS_SPACING", 20)]:
        issues.append({"id": identity, "physical_region_id": "region", "source_snapshot_id": "snapshot",
            "check_id": check, "issue_type_label": check, "metric": {"rule_id": check, "actual": .3, "expected": 1.5},
            "localization": {"geometry_refs": [{"kind": "face", "index": face}], "triangle_refs": []},
            "gap_measurements": {"width": {"value": .3, "status": "ok"}, "height": {"value": 8, "status": "ok"}}})
    group = group_gap_issues(issues)[0]
    assert len(group["related_issues"]) == 4
    assert len(group["related_checks"]) == 2
    assert all(len(check["rules"]) == 1 and len(check["rules"][0]["evaluation_ids"]) == 2 for check in group["related_checks"])
    assert {r["index"] for r in group["geometry_refs"]} == {19, 20}
    assert len(issues) == 4


def test_report_editor_requests_one_copy_per_region_and_retains_all_rule_verdicts():
    from tools.dfm.reporting.html.editor_context import editor_runtime
    from tools.dfm.service import DFMService
    issues = [{"id": identity, "physical_region_id": "region", "check_id": check,
               "metric": {"rule_id": check, "actual": value, "expected": 1.5}}
              for identity, check, value in [("w1", "C_WALL_SPACING", .3), ("w2", "C_WALL_SPACING", .4),
                                              ("b1", "C_HOLLOW_BOSS_SPACING", .3)]]
    runtime = {"report": {"issues": issues, "display_issues": group_gap_issues(issues)}}
    before = deepcopy(runtime)
    ids = DFMService._report_issue_ids(runtime)
    projected = editor_runtime(runtime)["report"]
    assert len(ids) == 1 and ids == [projected["issues"][0]["id"]]
    assert "display_issues" not in projected
    group = projected["issues"][0]
    assert len(group["related_checks"]) == 2 and "related_issues" not in group
    assert len(group["related_checks"][0]["rules"]) == 2  # Distinct actual values stay visible.
    assert group["source_evaluation_ids"] == ["w1", "w2", "b1"]
    assert runtime == before


@pytest.mark.parametrize("field,value", [("source_component_ids", None), ("forming_scope_ids", "MAIN"),
                                         ("draw_direction", [0, float("nan"), 1])])
def test_malformed_worker_region_never_falls_back_to_witness_grouping(tmp_path, field, value):
    row, _, _ = fixture(tmp_path)
    native_region(row)["quality"]["gap_region"][field] = value
    with pytest.raises(DFMError, match="Invalid Worker gap region"):
        gap_region_id(row)


@pytest.mark.parametrize("change", ["external_g", "wrong_kind", "missing_core", "both_identities", "zero_axis"])
def test_core_identity_cannot_be_used_for_external_spacing_or_a_different_hole_class(tmp_path, change):
    row, _, _ = fixture(tmp_path)
    row["geometric_id"] = "G_HOLE_DIA_MIN"
    row["quality"]["core_region"] = {
        "region_id": "core_region_" + "c"*24, "identity_version": "hole-core/1",
        "feature_kind": "round_hole", "face_indices": [1, 2], "axis_direction": [0,0,1],
    }
    assert gap_region_id(row) == row["quality"]["core_region"]["region_id"]
    if change == "external_g": row["geometric_id"] = "G_WALL_SPACING_WID"
    elif change == "wrong_kind": row["quality"]["core_region"]["feature_kind"] = "irregular_hole"
    elif change == "missing_core": row["quality"].pop("core_region")
    elif change == "both_identities": native_region(row)
    else: row["quality"]["core_region"]["axis_direction"] = [0,0,0]
    with pytest.raises(DFMError, match="Invalid Worker core region"):
        gap_region_id(row)
