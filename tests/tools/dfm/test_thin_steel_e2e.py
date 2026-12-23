"""Published spacing Gs -> one native batch -> paired evaluation and finding."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil

import pytest

from tests.tools.dfm.test_catalog_alignment import gated_payload, plan as catalog_plan, rehash
from tools.dfm.analyzers.base import AnalyzerContext, CancellationToken
from tools.dfm.analyzers.occt import OcctAnalyzer
from tools.dfm.contracts import InputRecord
from tools.dfm.evaluation import EvaluationEngine
from tools.dfm.feature_recognition.occt_cpp import OCCTCppFeatureRecognitionProvider
from tools.dfm.findings import materialize_evaluated_findings
from tools.dfm.ontology import LocalOntologyStore
from tools.dfm.runtime.process import GeometrySessionPool, geometry_capability_identity
from tools.dfm.runtime.result_documents import read_result_document


EXECUTABLE = os.environ.get("DFM_GEOMETRY_E2E_EXECUTABLE", "")
WIDTH = "G_WALL_SPACING_WID"
HEIGHT = "G_WALL_SPACING_HEIGHT"
FEATURE = "feature-main-wall-1"


def spacing_publication():
    """A small catalog with the hardened-steel 1/1.5/3/10 mm branches."""
    publication = gated_payload()
    old_check = publication["rules"][0]["check_id"]
    replacements = {old_check: "C_WALL_SPACING", "G_WALL_THK_MIN": WIDTH}
    for concept in publication["concepts"]:
        concept["concept_id"] = replacements.get(concept["concept_id"], concept["concept_id"])
    for relation in publication["relations"]:
        for key in ("subject_id", "object_id"):
            relation[key] = replacements.get(relation[key], relation[key])
    width = next(c for c in publication["concepts"] if c["concept_id"] == WIDTH)
    height = deepcopy(width)
    height["concept_id"] = HEIGHT
    publication["concepts"].append(height)
    operand = next(r for r in publication["relations"]
                   if r["subject_id"] == "C_WALL_SPACING" and r["predicate"] == "USES_OPERAND")
    operand["qualifiers_json"].update(alias="gap", aggregation="identity")
    second = deepcopy(operand)
    second.update(relation_id="rel.wall.spacing.height", object_id=HEIGHT, sort_order=21)
    second["qualifiers_json"]["alias"] = "height"
    publication["relations"].append(second)
    rule = publication["rules"][0]
    rule.update(check_id="C_WALL_SPACING", rule_id="R_WALL_SPACING_TEST", evaluation_gate_json=None)

    def criterion(identity, expression, comparator, threshold, unit):
        return {"criterion_id": identity, "expression": expression, "comparator": comparator,
                "threshold": threshold, "result_unit": unit}

    groups = []
    for index, (lower, upper, ratio) in enumerate(((1, 1.5, 2), (1.5, 3, 3), (3, 10, 5))):
        groups.append([
            criterion(f"lower_{index}", {"operand": "gap"}, "GTE", lower, "mm"),
            criterion(f"upper_{index}", {"operand": "gap"}, "LT", upper, "mm"),
            criterion(f"ratio_{index}", {"op": "divide", "args": [{"operand": "height"}, {"operand": "gap"}]},
                      "LTE", ratio, "ratio"),
        ])
    groups.append([criterion("wide", {"operand": "gap"}, "GTE", 10, "mm")])
    rule["acceptance_criteria_json"] = groups
    return rehash(publication)


@pytest.mark.skipif(not EXECUTABLE, reason="DFM_GEOMETRY_E2E_EXECUTABLE is unset")
@pytest.mark.parametrize("fixture,height,outcome", [("low", 2, "pass"), ("high", 8, "fail")])
def test_native_gap_height_catalog_rule_and_finding_share_one_physical_instance(tmp_path, fixture, height, outcome):
    project_id = "spacing-project"
    project_dir = tmp_path / project_id
    project_dir.mkdir()
    source = Path(__file__).resolve().parents[2] / "fixtures/dfm/step" / f"thin_steel_gap_{fixture}.step"
    model = project_dir / "model.step"
    shutil.copy2(source, model)
    sha = hashlib.sha256(model.read_bytes()).hexdigest()
    input_record = InputRecord("input", "step", model.name, model.name, model.stat().st_size, sha, "now")
    pool = GeometrySessionPool(EXECUTABLE, request_timeout_seconds=30, job_timeout_seconds=120,
                               poll_interval_seconds=.02, idle_timeout_seconds=300,
                               max_sessions=1, memory_budget_mb=4096)
    calls, completed = [], []
    native_call, native_wait = pool._call, pool.wait_job

    # Both direct RPCs and cancellable measurement_batch submissions pass here.
    def observe(owned, method, params, **options):
        if method == "geometrics.compute":
            calls.append(params)
        return native_call(owned, method, params, **options)

    def wait(project, job_id, **kwargs):
        result = native_wait(project, job_id, **kwargs)
        if "automatic_results" in result:
            completed.append(result)
        return result

    pool._call, pool.wait_job = observe, wait
    try:
        provider = OCCTCppFeatureRecognitionProvider(EXECUTABLE, session_pool=pool)
        discovery = provider.recognize(input_record, process="injection", facts={"pull_dir": [0, 0, 1]},
                                       project_dir=project_dir)
        snapshot = pool.call(project_id, "snapshots.get", {"snapshot_id": discovery.worker_snapshot_id})
        refs = {ref["entity_id"]: ref for feature in snapshot["features"] for ref in feature["geometry_refs"]}
        refs = list(refs.values())

        def revise(method, **params):
            opened = pool.acquire(project_id).snapshots_by_input_sha256[sha]
            result = pool.call(project_id, method, params)
            return pool.update_snapshot(project_id, sha, opened, result)

        # A reviewed main-wall scope keeps this test independent of recognizer
        # classification changes; the B-Rep distances and local height are real.
        snapshot = revise("features.revise", snapshot_id=snapshot["snapshot_id"], revisions=[{
            "action": "create", "feature_id": FEATURE, "kind": "main_wall", "geometry_refs": refs,
            "parts": {"wall": refs}, "source": "user_confirmed"}])
        snapshot = revise("forming_scopes.revise", snapshot_id=snapshot["snapshot_id"], scopes=[{
            "forming_scope_id": "MAIN", "kind": "main_forming", "mode": "main", "geometry_refs": refs,
            "draw_direction": [0, 0, 1], "coordinate_system": "model", "direction_source": "user_confirmed"}])
        snapshot = revise("annotations.revise", snapshot_id=snapshot["snapshot_id"], annotations=[{
            "annotation_id": "appearance-all", "kind": "appearance", "value": "non_appearance", "geometry_refs": refs}])
        capability = pool.acquire(project_id).session.capability
        store = LocalOntologyStore(tmp_path / "catalog.sqlite3")
        store.install_package(spacing_publication())
        store.configure_geometric_bindings({row["geometric_id"]: row for row in capability["geometrics"]})
        compiled = store.compile("injection", {"material": "ABS"}, [])
        plan = catalog_plan(compiled)
        fragment = replace(plan.plan_fragments[0], snapshot_id=snapshot["snapshot_id"],
                           capability_version=geometry_capability_identity(capability))
        plan = replace(plan, plan_fragments=[fragment])
        artifacts = OcctAnalyzer(EXECUTABLE, session_pool=pool).run(
            AnalyzerContext(project_id, project_dir, "step", [input_record], "run", plan), CancellationToken())
        assert len(calls) == 1
        assert calls[0]["finalize_phase"] is True
        assert set(calls[0]["items"][0]["geometric_ids"]) == {WIDTH, HEIGHT}
        assert completed[0]["diagnostics"]["model_import_count"] == 1
        assert completed[0]["diagnostics"]["thin_steel"]["status"] == "completed"
        objective = next(a for a in artifacts if a.kind == "geometric_results")
        data = read_result_document(project_dir / objective.relative_path, "geometric_results")
        measured = {r["geometric_id"]: r for r in data["results"] if r["feature_id"] == FEATURE}
        assert set(measured) == {WIDTH, HEIGHT}
        assert measured[WIDTH]["value"] == pytest.approx(1.2)
        assert measured[HEIGHT]["value"] == pytest.approx(height)
        assert measured[WIDTH]["quality"]["measurement_instance_id"] == measured[HEIGHT]["quality"]["measurement_instance_id"]
        assert measured[HEIGHT]["quality"]["height_definition"] == "local_section_at_minimum_gap_floor_to_confirmed_opening"
        auto = [r for r in data["automatic_results"][snapshot["snapshot_id"]] if r["feature_id"] == FEATURE]
        assert {r["geometric_id"] for r in auto} == {WIDTH, HEIGHT}
        evaluation = EvaluationEngine().materialize(project_dir, "run", plan, artifacts)
        artifacts.append(evaluation)
        rows = read_result_document(project_dir / evaluation.relative_path, "evaluations")["evaluations"]
        assert len(rows) == 1  # Automatic and requested copies never double count.
        assert rows[0]["outcome"] == outcome
        findings = materialize_evaluated_findings(project_dir, artifacts)
        assert len(findings) == (1 if outcome == "fail" else 0)
        if findings:
            assert set(findings[0].measurement_ids) == {row["result_id"] for row in measured.values()}
            assert all(row["evidence"]["geometry_refs"] for row in measured.values())
        # Repeating the same phase reuses the scan and the imported model.
        again = pool.call(project_id, "geometrics.compute", calls[0])
        again = pool.wait_job(project_id, str(again["job_id"]))
        assert again["diagnostics"]["model_import_count"] == 1
        assert again["diagnostics"]["thin_steel"]["cache_hit"] is True
    finally:
        pool.close()
