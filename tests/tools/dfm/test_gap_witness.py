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
    llm["issues"] = [{"issue_id": r["id"], "title": r["title"], "description": "Measured gap failed."} for r in issues]
    runtime_path.write_text(json.dumps(runtime), encoding="utf-8")
    llm_path.write_text(json.dumps(llm), encoding="utf-8")
    html_path = tmp_path/"grouped.html"
    generate_html(llm_path, runtime_path, html_path)
    html = html_path.read_text(encoding="utf-8")
    assert html.count('class="slide finding-slide"') == 2
    assert '"boss": "wall"' in html  # A hidden sibling's evidence link resolves to its region page.
    assert '"id": "boss"' in html and '"id": "wall"' in html
    assert "关联规则：2 条独立判定" in html
    assert "薄钢风险区域" in html and "--summary-stat-columns:4" in html
