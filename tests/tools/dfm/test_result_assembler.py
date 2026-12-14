import json

import pytest

from tools.dfm.contracts import ArtifactRecord, EffectiveRule, PlanRecord
from tools.dfm.reporting import result_assembler


@pytest.mark.parametrize("include_records", [False, True])
def test_geometry_without_rendered_images_does_not_claim_complete_coverage(tmp_path, include_records):
    output = tmp_path / "runs/run_1/artifacts"
    output.mkdir(parents=True)
    payloads = {
        "measurements": {"measurements": []},
        "evaluations": {"evaluations": []},
        "evidence_geometry": {"failed_patches": [{"patch_id": "patch-1",
            "coverage_mode": "failed_samples", "sample_refs": ["sample-1", "sample-2"]}]},
    }
    if include_records:
        # Legacy records may omit the later coverage field; the same fallback applies.
        payloads["evidence_records"] = {"records": []}
    artifacts = []
    for kind, payload in payloads.items():
        path = output / f"{kind}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        artifacts.append(ArtifactRecord(kind, kind, path.relative_to(tmp_path).as_posix(),
                                        "application/json", "now"))
    result_assembler.materialize_result_reports(
        tmp_path, "run_1", PlanRecord("plan_1", "step", ["step"], "ready", "now"), artifacts)
    report = json.loads((output / "dfm_report.json").read_text(encoding="utf-8"))
    assert report["evidence_coverage"] == {
        "required_patch_count": 1, "covered_patch_count": 0, "coverage_ratio": 0.0,
        "covered_patch_ids": [], "uncovered_patch_ids": ["patch-1"],
        "required_sample_count": 2, "covered_sample_count": 0,
        "uncovered_sample_refs": ["sample-1", "sample-2"],
    }
    assert "0/1 patches" in (output / "dfm_report.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("quality", [{"backend": "pythonocc_demo", "certified": False}, None])
def test_shared_report_assembles_failed_evaluation_and_evidence(tmp_path, quality):
    run_id = "run_1"
    output = tmp_path / "runs" / run_id / "artifacts"
    output.mkdir(parents=True)
    payloads = {
        "measurements.json": {
            "input_sha256": "a" * 64,
            "measurements": [
                {
                    "measurement_id": "measurement-draft",
                    "algorithm_version": "pythonocc-objective-v4",
                    "quality": quality,
                }
            ],
        },
        "evaluations.json": {
            "evaluations": [
                {
                    "evaluation_id": "evaluation-draft",
                    "check_id": "check.main_wall_minimum_draft",
                    "metric_id": "injection.geometry.draft",
                    "measurement_ids": ["measurement-draft"],
                    "rule_id": "min_draft_deg",
                    "rule_version": "1.0.0",
                    "rule_hash": "b" * 64,
                    "operator": ">=",
                    "actual": 0.5,
                    "actual_unit": "degree",
                    "expected": 1.0,
                    "outcome": "fail",
                    "severity": "warning",
                    "severity_rationale": "Draft angle affects release.",
                    "criterion_results": [
                        {"criterion_id": "draft_min", "outcome": "fail"}
                    ],
                },
                {
                    "evaluation_id": "evaluation-wall",
                    "measurement_ids": [],
                    "outcome": "pass",
                },
                {
                    "evaluation_id": "evaluation-unknown",
                    "check_id": "check.boss_wall",
                    "rule_id": "R_BOSS_WALL",
                    "outcome": "indeterminate",
                    "criterion_results": [
                        {"criterion_id": "wall_ratio", "outcome": "indeterminate"}
                    ],
                },
            ]
        },
        "evidence_records.json": {
            "coverage": {
                "required_patch_count": 1,
                "covered_patch_count": 1,
                "coverage_ratio": 1.0,
                "covered_patch_ids": ["patch-1"],
                "uncovered_patch_ids": [],
                "required_sample_count": 2,
                "covered_sample_count": 2,
                "uncovered_sample_refs": [],
            },
            "records": [
                {
                    "evidence_id": "evidence-draft",
                    "evaluation_ids": ["evaluation-draft"],
                    "artifact_ref": "image-draft",
                }
            ],
        },
        "evidence_geometry.json": {
            "failed_patches": [
                {
                    "evaluation_id": "evaluation-draft",
                    "geometry_refs": [{"kind": "face", "index": 7}],
                    "triangle_refs": [
                        {
                            "primitive_id": "face-7",
                            "triangle_id": 0,
                            "render_mesh_snapshot_id": "mesh-1",
                        }
                    ],
                }
            ]
        },
        "result_manifest.json": {
            "run_id": run_id,
            "plan_id": "plan_1",
            "created_at": "now",
            "plan_fragments": [],
            "result_refs": ["measurement-draft"],
            "rule_refs": ["min_draft_deg"],
            "final_confirmation_refs": [],
            "coverage_gaps": [{"reason": "local_direction_pending"}],
            "incomplete_results": [],
            "incomplete_fragments": [
                {"fragment_id": "fragment-side-1", "status": "waiting_input"}
            ],
            "mesh_refs": ["scene", "topology"],
            "render_mesh_snapshot_id": "mesh-1",
            "topology_snapshot_id": "topology-1",
            "evidence_refs": ["evidence-draft"],
        },
    }
    artifacts = []
    for index, (name, payload) in enumerate(payloads.items()):
        path = output / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        kind = name.removesuffix(".json")
        artifacts.append(
            ArtifactRecord(
                f"artifact-{index}",
                kind,
                path.relative_to(tmp_path).as_posix(),
                "application/json",
                "now",
            )
        )
    image = output / "evidence_001.png"
    image.write_bytes(b"image")
    artifacts.append(
        ArtifactRecord(
            "image-draft",
            "evidence_image",
            image.relative_to(tmp_path).as_posix(),
            "image/png",
            "now",
        )
    )
    plan = PlanRecord(
        "plan_1",
        "step",
        ["step"],
        "ready",
        "now",
        process="injection",
        scope_id="injection.wall-draft",
        scope_version="1.0.0",
        rules={
            "min_draft_deg": EffectiveRule(
                value=1.0,
                unit="degree",
                source="ontology:test/min_draft_deg",
                name="主体壁－拔模角",
                recommendation_template="增加主体壁拔模角并复核出模方向。",
            )
        },
    )
    generated = result_assembler.materialize_result_reports(
        tmp_path, run_id, plan, artifacts
    )

    assert {item.kind for item in generated} == {"report_json", "report_markdown"}
    report = json.loads((output / "dfm_report.json").read_text(encoding="utf-8"))
    assert len(report["issues"]) == 1
    assert report["issues"][0]["images"] == ["evidence_001.png"]
    assert report["issues"][0]["metric"]["backend"] == (quality or {}).get("backend")
    assert report["issues"][0]["metric"]["actual_unit"] == "degree"
    assert report["issues"][0]["title"] == "主体壁－拔模角"
    assert report["issues"][0]["recommendation"] == "增加主体壁拔模角并复核出模方向。"
    assert report["issues"][0]["metric"]["certified"] is (quality or {}).get("certified")
    assert report["issues"][0]["severity"] == "warning"
    assert report["issues"][0]["severity_rationale"] == "Draft angle affects release."
    assert report["issues"][0]["localization"]["status"] == "precise"
    assert report["issues"][0]["localization"]["color"] == "red"
    assert report["issues"][0]["check_id"] == "check.main_wall_minimum_draft"
    assert report["issues"][0]["issue_type_id"] == "check.main_wall_minimum_draft"
    assert report["issues"][0]["issue_type_label"] == "拔模角问题"
    assert (
        report["issues"][0]["metric"]["criterion_results"][0]["criterion_id"]
        == "draft_min"
    )
    assert report["stats"]["issue_type_counts"] == [
        {
            "issue_type_id": "check.main_wall_minimum_draft",
            "label": "拔模角问题",
            "count": 1,
        }
    ]
    assert report["stats"]["indeterminate_count"] == 1
    assert report["indeterminate_checks"][0]["check_id"] == "check.boss_wall"
    assert report["evidence_coverage"]["coverage_ratio"] == 1.0
    assert report["analysis_coverage"]["status"] == "partial"
    assert report["analysis_coverage"]["coverage_gaps"] == [
        {"reason": "local_direction_pending"}
    ]
    assert report["result_manifest"]["artifact_id"] == "artifact-4"
    assert report["result_manifest"]["render_mesh_snapshot_id"] == "mesh-1"


def test_geometric_report_uses_g_identity_without_region_or_metric_routes(tmp_path):
    run_id = "run_v2"
    output = tmp_path / "runs" / run_id / "artifacts"
    output.mkdir(parents=True)
    (output / "geometric_results.json").write_text(
        json.dumps({
            "input_sha256": "d" * 64,
            "results": [
                {
                    "result_id": "result-wall",
                    "feature_id": "MAIN_WALL_0001",
                    "geometric_id": "G_WALL_THK_MIN",
                    "quality": {"backend": "occt", "certified": False},
                }
            ],
        }),
        encoding="utf-8",
    )
    (output / "evaluations.json").write_text(
        json.dumps({
            "evaluations": [
                {
                    "evaluation_id": "evaluation-wall",
                    "check_id": "C_WALL_MIN",
                    "geometric_id": "G_WALL_THK_MIN",
                    "measurement_ids": ["result-wall"],
                    "feature_refs": ["MAIN_WALL_0001"],
                    "rule_id": "R_WALL_MIN",
                    "rule_version": "2",
                    "rule_hash": "e" * 64,
                    "operator": ">=",
                    "actual": 0.7,
                    "actual_unit": "mm",
                    "expected": 1.0,
                    "outcome": "fail",
                    "severity": "warning",
                }
            ]
        }),
        encoding="utf-8",
    )
    artifacts = [
        ArtifactRecord(
            "g",
            "geometric_results",
            (output / "geometric_results.json").relative_to(tmp_path).as_posix(),
            "application/json",
            "now",
        ),
        ArtifactRecord(
            "e",
            "evaluations",
            (output / "evaluations.json").relative_to(tmp_path).as_posix(),
            "application/json",
            "now",
        ),
    ]
    plan = PlanRecord("plan_v2", "step", ["occt_cpp"], "ready", "now")

    result_assembler.materialize_result_reports(tmp_path, run_id, plan, artifacts)
    report = json.loads((output / "dfm_report.json").read_text(encoding="utf-8"))
    issue = report["issues"][0]

    assert report["producer_contract"] == "evaluated_geometric_result"
    assert report["stats"]["geometric_result_count"] == 1
    assert issue["code"] == "G_WALL_THK_MIN"
    assert issue["metric"]["geometric_id"] == "G_WALL_THK_MIN"
    assert "region_refs" not in issue

    def contains_key(value, key):
        if isinstance(value, dict):
            return key in value or any(
                contains_key(item, key) for item in value.values()
            )
        if isinstance(value, list):
            return any(contains_key(item, key) for item in value)
        return False

    assert not contains_key(report, "metric_id")


def test_sampling_coverage_does_not_downgrade_report(tmp_path):
    output = tmp_path / "runs" / "scan-run" / "artifacts"
    output.mkdir(parents=True)
    scan = {"feature_inventory_guaranteed": False, "unassigned_face_indices": [7],
            "fields": [{"field": "wall_thickness", "status": "partial"}]}
    documents = {
        "geometric_results": {"results": [{"result_id": "r", "feature_id": "wall",
            "geometric_id": "G_WALL_THK_MAX", "status": "ok", "value": 2.0,
            "quality": {"measurement_coverage": {"status": "partial"}}}],
            "model_scans": {"snapshot": scan}},
        "evaluations": {"evaluations": []},
    }
    artifacts = []
    for kind, payload in documents.items():
        path = output / (kind + ".json")
        path.write_text(json.dumps(payload), encoding="utf-8")
        artifacts.append(ArtifactRecord(kind, kind, path.relative_to(tmp_path).as_posix(),
                                        "application/json", "now"))
    plan = PlanRecord("plan", "step", ["occt_cpp"], "ready", "now")
    result_assembler.materialize_result_reports(tmp_path, "scan-run", plan, artifacts)
    report = json.loads((output / "dfm_report.json").read_text(encoding="utf-8"))
    assert report["model_scans"]["snapshot"] == scan
    assert report["analysis_coverage"]["status"] == "complete"
    assert report["analysis_coverage"]["feature_inventory_status"] == "not_proven"
    assert report["analysis_coverage"]["topology_attribution"]["status"] == "partial"
    assert report["analysis_coverage"]["topology_attribution"]["unassigned_face_indices"] == [7]
    assert "measurement_coverage_gaps" not in report["analysis_coverage"]
    assert report["issues"] == []


@pytest.mark.parametrize("deferred", [False, True], ids=["pending-assignment", "deferred-scan"])
def test_model_scan_reports_unresolved_forming_assignment(tmp_path, deferred):
    output = tmp_path / "runs" / "scan-run" / "artifacts"
    output.mkdir(parents=True)
    pending = {"forming_scope_id": "MAIN", "assignment": {
        "status": "pending_review", "pending_geometry_refs": [{"kind": "face", "index": 7}]}}
    scan = {"fields": [{"field": "draft", "status": "ready"}], "forming_assignments": [pending]}
    if deferred:
        scan = {"status": "deferred", "reason": "missing_context", "detail": "Confirm the forming plan."}
        pending = {"assignment": {"status": scan["reason"], "detail": scan["detail"]}}
    documents = {
        "geometric_results": {"results": [], "model_scans": {"snapshot": scan}},
        "evaluations": {"evaluations": []},
    }
    artifacts = []
    for kind, payload in documents.items():
        path = output / (kind + ".json")
        path.write_text(json.dumps(payload), encoding="utf-8")
        artifacts.append(ArtifactRecord(kind, kind, path.relative_to(tmp_path).as_posix(),
                                        "application/json", "now"))
    plan = PlanRecord("plan", "step", ["occt_cpp"], "ready", "now")
    result_assembler.materialize_result_reports(tmp_path, "scan-run", plan, artifacts)
    report = json.loads((output / "dfm_report.json").read_text(encoding="utf-8"))
    assert report["analysis_coverage"]["status"] == "partial"
    assert report["analysis_coverage"]["forming_assignment_gaps"] == [
        {"snapshot_id": "snapshot", **pending}]
    if deferred:
        assert report["analysis_coverage"]["topology_attribution"]["status"] == "not_proven"
    assert report["issues"] == []
