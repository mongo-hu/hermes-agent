"""Real STEP -> recognized hole -> published core Gs -> rules and located report."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import os
import math
from pathlib import Path
import shutil

import pytest

from tests.tools.dfm.test_catalog_alignment import gated_payload, plan as catalog_plan, rehash
from tools.dfm.analyzers.base import AnalyzerContext, CancellationToken
from tools.dfm.analyzers.occt import OcctAnalyzer
from tools.dfm.contracts import FeatureRecord, InputRecord
from tools.dfm.evaluation import EvaluationEngine
from tools.dfm.geometry.capability_scope import geometric_feature_kinds
from tools.dfm.evidence import FieldEvidenceEngine
from tools.dfm.feature_recognition.occt_cpp import OCCTCppFeatureRecognitionProvider
from tools.dfm.ontology import LocalOntologyStore
from tools.dfm.reporting.result_assembler import materialize_result_reports
from tools.dfm.reporting.html import materialize_html_runtime
from tools.dfm.reporting.html.template import generate_html
from tools.dfm.runtime.process import GeometrySessionPool, geometry_capability_identity
from tools.dfm.runtime.result_documents import read_result_document
from tools.dfm.viewer import materialize_viewer_manifest

EXECUTABLE = os.environ.get("DFM_GEOMETRY_E2E_EXECUTABLE", "")


def core_publication(family):
    """The released 0.8 mm minimum and 2/3/4/6 core slenderness branches."""
    publication = gated_payload()
    old_check = publication["rules"][0]["check_id"]
    check = f"C_{family}_THIN_STEEL"
    width = "G_HOLE_DIA_MIN" if family == "HOLE" else "G_SLOT_WID_MIN"
    height, bottom = f"G_{family}_HEIGHT", f"G_{family}_BOTTOM_THK"
    replacements = {old_check: check, "G_WALL_THK_MIN": width}
    for concept in publication["concepts"]:
        concept["concept_id"] = replacements.get(concept["concept_id"], concept["concept_id"])
        if concept["concept_type"] == "feature_type":
            concept["properties_json"] = {"feature_kind": "hole" if family == "HOLE" else "slot"}
    for relation in publication["relations"]:
        for key in ("subject_id", "object_id"):
            relation[key] = replacements.get(relation[key], relation[key])
    other_checks = {c["concept_id"] for c in publication["concepts"]
                    if c["concept_type"] == "check" and c["concept_id"] != check}
    publication["relations"] = [r for r in publication["relations"]
                                if r["subject_id"] not in other_checks and r["object_id"] not in other_checks]
    width_concept = next(c for c in publication["concepts"] if c["concept_id"] == width)
    operand = next(r for r in publication["relations"] if r["subject_id"] == check and r["predicate"] == "USES_OPERAND")
    operand["qualifiers_json"].update(alias=width, aggregation="identity")
    for index, identity in enumerate((height, bottom)):
        concept = deepcopy(width_concept)
        concept["concept_id"] = identity
        publication["concepts"].append(concept)
        relation = deepcopy(operand)
        relation.update(relation_id=f"rel.core.{index}", object_id=identity, sort_order=21+index)
        relation["qualifiers_json"]["alias"] = identity
        publication["relations"].append(relation)

    def criterion(identity, expression, comparator, threshold, unit):
        return {"criterion_id": identity, "expression": expression, "comparator": comparator,
                "threshold": threshold, "result_unit": unit}

    rule = publication["rules"][0]
    rule.update(check_id=check, rule_id=f"R_{family}_THIN_STEEL_001", evaluation_gate_json=None,
                comparison_operand_alias=width,
                acceptance_criteria_json=[[criterion("minimum", {"operand": width}, "GTE", .8, "mm")]])
    ratio = deepcopy(rule)
    ratio.update(rule_id=f"R_{family}_THIN_STEEL_002", rule_version_id=f"rule.core.{family}.ratio",
                 comparison_operand_alias=height)
    groups = []
    for index, (wide, through, limit) in enumerate(((False, False, 2), (True, False, 3), (False, True, 4), (True, True, 6))):
        groups.append([
            criterion(f"width_{index}", {"operand": width}, "GTE" if wide else "LT", 5, "mm"),
            criterion(f"bottom_{index}", {"operand": bottom}, "EQ" if through else "GT", 0, "mm"),
            criterion(f"ratio_{index}", {"op": "divide", "args": [{"operand": height}, {"operand": width}]}, "LTE", limit, "ratio"),
        ])
    ratio["acceptance_criteria_json"] = groups
    publication["rules"] = [rule, ratio]
    return rehash(publication)


@pytest.mark.skipif(not EXECUTABLE, reason="DFM_GEOMETRY_E2E_EXECUTABLE is unset")
@pytest.mark.parametrize("kind,through", [("round", False), ("round", True), ("slot", False), ("slot", True)])
def test_native_hole_core_rules_and_report_are_paired_cached_and_grouped(tmp_path, kind, through):
    project = tmp_path / "hole-core"
    project.mkdir()
    name = f"hole_core_{kind}_{'through' if through else 'blind'}.step"
    source = Path(__file__).resolve().parents[2] / "fixtures/dfm/step" / name
    model = project / "model.step"
    shutil.copy2(source, model)
    sha = hashlib.sha256(model.read_bytes()).hexdigest()
    record = InputRecord("input", "step", model.name, model.name, model.stat().st_size, sha, "now")
    family = "HOLE" if kind == "round" else "SLOT"
    native_kind = "round_hole" if kind == "round" else "irregular_hole"
    pool = GeometrySessionPool(EXECUTABLE, request_timeout_seconds=30, job_timeout_seconds=180,
                               poll_interval_seconds=.02, idle_timeout_seconds=300, max_sessions=1, memory_budget_mb=4096)
    submitted, completed = [], []
    original_call, original_wait = pool._call, pool.wait_job
    # Both direct RPCs and cancellable measurement_batch submissions pass here.
    def call(owned, method, params, **options):
        if method == "geometrics.compute": submitted.append(params)
        return original_call(owned, method, params, **options)
    def wait(project_id, job_id, **kwargs):
        result = original_wait(project_id, job_id, **kwargs)
        if "automatic_results" in result: completed.append(result)
        return result
    pool._call, pool.wait_job = call, wait
    try:
        discovery = OCCTCppFeatureRecognitionProvider(EXECUTABLE, session_pool=pool).recognize(
            record, process="injection", facts={"pull_dir": [0,0,1]}, project_dir=project)
        snapshot = pool.call(project.name, "snapshots.get", {"snapshot_id": discovery.worker_snapshot_id})
        all_refs = list({ref["entity_id"]: ref for f in snapshot["features"] for ref in f["geometry_refs"]}.values())
        opened = pool.acquire(project.name).snapshots_by_input_sha256[sha]
        snapshot = pool.call(project.name, "forming_scopes.revise", {"snapshot_id": snapshot["snapshot_id"], "scopes": [{
            "forming_scope_id": "MAIN", "kind": "main_forming", "mode": "main", "geometry_refs": all_refs,
            "draw_direction": [0,0,1], "coordinate_system": "model", "direction_source": "user_confirmed"}]})
        snapshot = pool.update_snapshot(project.name, sha, opened, snapshot)
        feature = next(f for f in snapshot["features"] if f["kind"] == native_kind)
        capability = pool.acquire(project.name).session.capability
        store = LocalOntologyStore(tmp_path / "catalog.sqlite3")
        store.install_package(core_publication(family))
        store.configure_geometric_bindings({g["geometric_id"]: g for g in capability["geometrics"]})
        capabilities = {g["geometric_id"]: g for g in capability["geometrics"]}
        scopes = store.geometric_scope_specs("injection")
        assert scopes
        for spec in scopes:
            assert set(spec["feature_kinds"]) == {native_kind}
            allowed = geometric_feature_kinds(capabilities[spec["geometric_id"]])
            assert allowed is not None and native_kind in allowed
        plan = catalog_plan(store.compile("injection", {"material": "ABS"}, []))
        context = {} if kind == "round" else {"forming_scope_id": "MAIN", "draw_direction": [0,0,1],
                   "coordinate_system": "model", "direction_source": "user_confirmed"}
        bindings = [replace(binding, feature_refs=[feature["feature_id"]], context=context,
                    additional_operands=[replace(op, feature_refs=[feature["feature_id"]], context=context)
                                         for op in binding.additional_operands]) for binding in plan.rule_bindings]
        fragment = replace(plan.plan_fragments[0], snapshot_id=snapshot["snapshot_id"],
            capability_version=geometry_capability_identity(capability),
            items=[replace(item, feature_id=feature["feature_id"], context=context) for item in plan.plan_fragments[0].items])
        plan = replace(plan, rule_bindings=bindings, plan_fragments=[fragment])
        artifacts = OcctAnalyzer(EXECUTABLE, session_pool=pool).run(
            AnalyzerContext(project.name, project, "step", [record], "run", plan), CancellationToken())
        objective = next(a for a in artifacts if a.kind == "geometric_results")
        data = read_result_document(project / objective.relative_path, "geometric_results")
        measured = {r["geometric_id"]: r for r in data["results"]}
        width = "G_HOLE_DIA_MIN" if kind == "round" else "G_SLOT_WID_MIN"
        assert measured[width]["value"] == pytest.approx(.6 if kind == "round" and not through else 1.2)
        assert measured[f"G_{family}_HEIGHT"]["value"] == pytest.approx(4 if through else 6 if kind == "round" else 8)
        assert measured[f"G_{family}_BOTTOM_THK"]["value"] == pytest.approx(0 if through else 2)
        assert len({r["quality"]["measurement_instance_id"] for r in measured.values()}) == 1
        assert all(r["quality"]["core_region"]["feature_kind"] == native_kind for r in measured.values())
        assert len(submitted) == 1 and completed[0]["diagnostics"]["model_import_count"] == 1
        automatic = data["automatic_results"][snapshot["snapshot_id"]]
        assert set(measured).issubset({r["geometric_id"] for r in automatic if r["feature_id"] == feature["feature_id"]})
        artifacts.append(EvaluationEngine().materialize(project, "run", plan, artifacts))
        artifacts.extend(FieldEvidenceEngine().materialize(project, "run", artifacts))
        artifacts.extend(materialize_result_reports(project, "run", plan, artifacts))
        viewer = materialize_viewer_manifest(project, "run", plan, artifacts, features=[
            FeatureRecord(feature_id=feature["feature_id"], kind=native_kind, source_refs=[record.input_id], confidence=1,
                          properties={"geometry_refs": feature["geometry_refs"]})])
        report = json.loads((project / "runs/run/artifacts/dfm_report.json").read_text(encoding="utf-8"))
        assert report["stats"]["evaluation_count"] == 2
        assert data["postprocessing"][snapshot["snapshot_id"]]["hole_core"]["status"] == "completed"
        assert report["stats"]["failed_count"] == (0 if through else 2 if kind == "round" else 1)
        assert report["stats"]["thin_steel_region_count"] == (0 if through else 1)
        if not through:
            issue = report["display_issues"][0]
            assert issue["thin_steel_kind"] == native_kind
            assert issue["images"] and issue["geometry_refs"]
            assert issue["gap_measurements"]["bottom"]["value"] == 2
            assert len(issue["related_checks"]) == 1
            assert viewer is not None
            assert json.loads((project/viewer.relative_path).read_text(encoding="utf-8"))["issue_count"] == 1
            runtime = materialize_html_runtime(project, "run", plan, [record], artifacts)
            output = project / "runs/run/artifacts"
            evidence = json.loads((output / "evidence_geometry.json").read_text(encoding="utf-8"))
            assert evidence["failed_patches"] and all(p["witness_kind"] == "core_width" for p in evidence["failed_patches"])
            narrative = {"schema_version": "dfm-html-llm/v1",
                "part": {"name": "Hole core fixture", "general_tolerance": "Unspecified", "technical_note": "Native regression"},
                "issues": [{"issue_id": row["id"], "title": row["title"], "description": row["message"]}
                           for row in report["display_issues"]],
                "conclusion": {"assessment_level": "Review", "summary": "Core geometry requires review.",
                               "risks": [], "actions": []}}
            llm = output / "llm_content.jsonl"
            llm.write_text(json.dumps(narrative), encoding="utf-8")
            html_path = output / "report.html"
            generate_html(llm, project/runtime.relative_path, html_path)
            html = html_path.read_text(encoding="utf-8")
            assert html.count('class="slide finding-slide"') == 1
            assert ("最小孔径" if kind == "round" else "最小槽宽") in html
            assert "底厚 2 mm" in html
        again = pool.call(project.name, "geometrics.compute", submitted[0])
        again = pool.wait_job(project.name, again["job_id"])
        assert again["diagnostics"]["model_import_count"] == 1
        assert again["diagnostics"]["hole_core"]["cache_reused_feature_count"] >= 1
    finally:
        pool.close()


@pytest.mark.skipif(not EXECUTABLE, reason="DFM_GEOMETRY_E2E_EXECUTABLE is unset")
@pytest.mark.parametrize("shape,minimum", [
    ("hexagon", 5*math.sqrt(3)), ("star", None), ("l_shape", 1.2),
    ("draft", 1.), ("reverse_draft", .6), ("ellipse",None),
])
def test_general_slot_sections_reach_rules_and_one_core_report(tmp_path, shape, minimum):
    project = tmp_path / f"slot-{shape}"
    project.mkdir()
    model = project / "model.step"
    shutil.copy2(Path(__file__).resolve().parents[2] / "fixtures/dfm/step" / f"hole_core_{shape}.step", model)
    sha = hashlib.sha256(model.read_bytes()).hexdigest()
    record = InputRecord("input", "step", model.name, model.name, model.stat().st_size, sha, "now")
    pool = GeometrySessionPool(EXECUTABLE, request_timeout_seconds=30, job_timeout_seconds=180,
                               poll_interval_seconds=.02, idle_timeout_seconds=300, max_sessions=1, memory_budget_mb=4096)
    try:
        discovery = OCCTCppFeatureRecognitionProvider(EXECUTABLE, session_pool=pool).recognize(
            record, process="injection", facts={"pull_dir": [0,0,1]}, project_dir=project)
        snapshot = pool.call(project.name, "snapshots.get", {"snapshot_id": discovery.worker_snapshot_id})
        refs = list({r["entity_id"]: r for f in snapshot["features"] for r in f["geometry_refs"]}.values())
        opened = pool.acquire(project.name).snapshots_by_input_sha256[sha]
        # 本组样件按用户明确选择的主方向分析，反拔模保留为几何问题，取消自动局部机构建议。
        retire = [s["forming_scope_id"] for s in snapshot["forming_scopes"] if s["kind"] != "main_forming"]
        snapshot = pool.call(project.name, "forming_scopes.revise", {"snapshot_id": snapshot["snapshot_id"],
            "retire_scope_ids": retire, "scopes": [{
            "forming_scope_id": "MAIN", "kind": "main_forming", "mode": "main", "geometry_refs": refs,
            "draw_direction": [0,0,1], "coordinate_system": "model", "direction_source": "user_confirmed"}]})
        snapshot = pool.update_snapshot(project.name, sha, opened, snapshot)
        feature = next(f for f in snapshot["features"] if f["kind"] == "irregular_hole")
        capability = pool.acquire(project.name).session.capability
        store = LocalOntologyStore(tmp_path / "catalog.sqlite3")
        store.install_package(core_publication("SLOT"))
        store.configure_geometric_bindings({g["geometric_id"]: g for g in capability["geometrics"]})
        plan = catalog_plan(store.compile("injection", {"material": "ABS"}, []))
        context = {"forming_scope_id": "MAIN", "draw_direction": [0,0,1],
                   "coordinate_system": "model", "direction_source": "user_confirmed"}
        bindings = [replace(binding, feature_refs=[feature["feature_id"]], context=context,
                    additional_operands=[replace(op, feature_refs=[feature["feature_id"]], context=context)
                                         for op in binding.additional_operands]) for binding in plan.rule_bindings]
        fragment = replace(plan.plan_fragments[0], snapshot_id=snapshot["snapshot_id"],
            capability_version=geometry_capability_identity(capability),
            items=[replace(item, feature_id=feature["feature_id"], context=context) for item in plan.plan_fragments[0].items])
        plan = replace(plan, rule_bindings=bindings, plan_fragments=[fragment])
        artifacts = OcctAnalyzer(EXECUTABLE, session_pool=pool).run(
            AnalyzerContext(project.name, project, "step", [record], "run", plan), CancellationToken())
        objective = next(a for a in artifacts if a.kind == "geometric_results")
        data = read_result_document(project / objective.relative_path, "geometric_results")
        groups = {}
        coverage = set()
        for row in data["results"]:
            assert row["status"] in {"ok", "unsupported"}, row
            if row["quality"]["measurement_instance_id"].endswith("_coverage"):
                assert row["status"] == "unsupported" and row["value"] is None
                coverage.add(row["geometric_id"])
                continue
            assert row["status"] == "ok" or shape == "reverse_draft", row
            instance = row["quality"]["measurement_instance_id"]
            groups.setdefault(instance, {})[row["geometric_id"]] = row
        assert groups
        widths = []
        regions = set()
        for group in groups.values():
            assert set(group) == {"G_SLOT_WID_MIN", "G_SLOT_HEIGHT", "G_SLOT_BOTTOM_THK"}
            width, height, bottom = (group[g] for g in ("G_SLOT_WID_MIN", "G_SLOT_HEIGHT", "G_SLOT_BOTTOM_THK"))
            widths.append(width["value"])
            assert width["value"] > 0
            if height["status"] == "ok":
                assert height["value"] == pytest.approx(8)
                assert bottom["value"] == pytest.approx(2)
            else:
                assert shape == "reverse_draft" and width["value"] > 1
                assert height["reason"] in {"local_core_exit_is_obstructed", "local_terminal_is_side_wall_not_floor"}
                assert height["value"] is None and bottom["value"] is None
            assert width["quality"]["core_section"]["witness_a"] == height["quality"]["core_section"]["witness_a"]
            regions.add(width["quality"]["core_region"]["region_id"])
        assert len(regions) == 1
        if minimum is not None: assert min(widths) == pytest.approx(minimum, abs=2e-5)
        if shape == "l_shape": assert len(groups) >= 2
        assert coverage == ({"G_SLOT_WID_MIN", "G_SLOT_HEIGHT", "G_SLOT_BOTTOM_THK"} if shape == "ellipse" else set())
        automatic = data["automatic_results"][snapshot["snapshot_id"]]
        assert {r["quality"]["measurement_instance_id"] for r in automatic if r["feature_id"] == feature["feature_id"]
                and not r["quality"]["measurement_instance_id"].endswith("_coverage")} == set(groups)
        artifacts.append(EvaluationEngine().materialize(project, "run", plan, artifacts))
        artifacts.extend(FieldEvidenceEngine().materialize(project, "run", artifacts))
        artifacts.extend(materialize_result_reports(project, "run", plan, artifacts))
        report = json.loads((project / "runs/run/artifacts/dfm_report.json").read_text(encoding="utf-8"))
        assert report["stats"]["evaluation_count"] == 2*(len(groups)+bool(coverage))
        assert report["stats"]["thin_steel_region_count"] <= 1
        if shape in {"l_shape", "draft", "reverse_draft"}:
            assert report["stats"]["failed_count"] >= 1
            assert report["stats"]["thin_steel_region_count"] == 1
            assert report["display_issues"][0]["images"]
        partial = coverage or any(r["status"] != "ok" for r in data["results"])
        assert data["postprocessing"][snapshot["snapshot_id"]]["hole_core"]["status"] == ("partial" if partial else "completed")
        if report["stats"]["failed_count"]:
            viewer = materialize_viewer_manifest(project, "run", plan, artifacts, features=[
                FeatureRecord(feature_id=feature["feature_id"], kind="irregular_hole", source_refs=[record.input_id],
                              confidence=1, properties={"geometry_refs": feature["geometry_refs"]})])
            assert json.loads((project/viewer.relative_path).read_text(encoding="utf-8"))["issue_count"] == 1
            runtime = materialize_html_runtime(project, "run", plan, [record], artifacts)
            output = project / "runs/run/artifacts"
            narrative = {"schema_version": "dfm-html-llm/v1",
                "part": {"name": shape, "general_tolerance": "Unspecified", "technical_note": "Native section regression"},
                "issues": [{"issue_id": r["id"], "title": r["title"], "description": r["message"]}
                           for r in report["display_issues"]],
                "conclusion": {"assessment_level": "Review", "summary": "Core regions require review.",
                               "risks": [], "actions": []}}
            llm = output / "llm_content.jsonl"
            llm.write_text(json.dumps(narrative), encoding="utf-8")
            html = output / "report.html"
            generate_html(llm, project/runtime.relative_path, html)
            assert html.read_text(encoding="utf-8").count('class="slide finding-slide"') == 1
    finally:
        pool.close()
