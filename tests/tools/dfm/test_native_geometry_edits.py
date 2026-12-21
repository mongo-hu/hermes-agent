"""Real OCCT snapshots, user range edits and durable cross-side commits."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
from threading import Event

import pytest

from tools.dfm.config import DFMConfig
from tools.dfm.contracts import GeometricRequest, PlanFragmentRecord, PlanRecord
from tools.dfm.errors import DFMError, ReviewSaveError
from tools.dfm.project.geometry_edits import GeometryEdit
from tools.dfm.service import DFMService


pytestmark = pytest.mark.skipif(
    not os.environ.get("DFM_GEOMETRY_E2E_EXECUTABLE"),
    reason="native Worker not configured",
)


@pytest.fixture
def model(tmp_path):
    service = DFMService(
        config=DFMConfig(
            geometry_backend="occt_cpp_external",
            report_enabled=False,  # This fixture uses a publication without a risk catalog.
            geometry_executable=os.environ["DFM_GEOMETRY_E2E_EXECUTABLE"],
            geometry_timeout_seconds=120,
            geometry_job_poll_interval_ms=20,
        ),
        reconcile_jobs=False,
    )
    try:
        project_id = service.project("create", name="native editable range")[
            "project_id"
        ]
        source = (
            Path(__file__).resolve().parents[2]
            / "fixtures/dfm/step/injection_plate_with_hole.step"
        )
        service.project("add_input", project_id=project_id, path=str(source))
        for key, value in {
            "process": "injection",
            "model_units": "mm",
            "pull_dir": [0, 0, 1],
        }.items():
            service.project(
                "confirm_fact", project_id=project_id, fact_name=key, fact_value=value
            )
        service.analysis("discover", project_id=project_id)
        context = service.analysis("review_context", project_id=project_id)
        wall = next(
            feature for feature in context["features"] if feature["kind"] == "main_wall"
        )
        refs = wall["properties"]["geometry_refs"]
        assert len(refs) >= 2
        created = service.analysis(
            "restructure_forming_scopes",
            project_id=project_id,
            expected_revision=context["revision"],
            forming_scopes=[
                {
                    "forming_scope_id": "SIDE_TEST",
                    "kind": "undercut",
                    "mode": "local",
                    "geometry_refs": refs,
                }
            ],
        )
        assert created["status"] == "forming_scope_review_required"
        yield service, project_id, wall, refs
    finally:
        service.close()


def test_native_appearance_edit_invalidates_consumers_and_resumes_after_confirmation(model, monkeypatch):
    service, project_id, wall, refs = model
    manifest, _, prior = metadata(service, project_id)
    capability = manifest.capabilities["geometry_discovery"]["geometry_capability"]
    assert any(row["geometric_id"] == "G_WALL_OUT_DRAFT" and row.get("requires_annotations") == ["appearance"]
               for row in capability["geometrics"])
    def fragment(identity, geometric_id):
        return PlanFragmentRecord(identity, prior["worker_snapshot_id"], "discovery", "test", "a" * 64,
                                  [], [], [GeometricRequest(wall["feature_id"], [geometric_id], {})])
    plans = [PlanRecord("appearance", "step", ["occt_cpp"], "ready", "now",
                        plan_fragments=[fragment("appearance", "G_WALL_OUT_DRAFT")]),
             PlanRecord("thickness", "step", ["occt_cpp"], "ready", "now",
                        plan_fragments=[fragment("thickness", "G_WALL_CORNER_ANGLE")])]
    service._store(project_id).update(lambda current: replace(current, plans=[*current.plans, *plans]))
    resumed = []
    def after_update(identity, response):
        resumed.append(identity)
        return response
    monkeypatch.setattr(service, "_after_workflow_update", after_update)
    before = service._store(project_id).load()
    saved = service.analysis("revise_annotations", project_id=project_id, expected_revision=before.revision,
                             annotations=[{"annotation_id": "appearance-dependency", "kind": "appearance",
                                           "value": "appearance", "geometry_refs": refs[:1]}])
    current = service._store(project_id).load()
    assert {plan.plan_id: plan.status for plan in current.plans if plan.plan_id in {"appearance", "thickness"}} == {
        "appearance": "invalidated", "thickness": "ready"}
    attribute = next(row for row in saved["review_groups"] if row["kind"] == "surface_attribute"
                     and row["target_refs"] == ["appearance-dependency"])
    service.analysis("confirm_discovery", project_id=project_id, expected_revision=saved["revision"],
                     review_group_ids=[attribute["review_group_id"]])
    assert resumed == [project_id, project_id]
    latest = service._store(project_id).load()
    removed = service.analysis("revise_annotations", project_id=project_id, expected_revision=latest.revision,
                               annotations=[], retire_annotation_ids=["appearance-dependency"])
    assert all(row["status"] == "stale" for row in removed["review_groups"]
               if row["kind"] == "surface_attribute" and row["target_refs"] == ["appearance-dependency"])
    assert resumed == [project_id, project_id, project_id]


def metadata(service, project_id):
    manifest = service._store(project_id).load()
    digest = manifest.inputs[0].sha256
    return (
        manifest,
        digest,
        manifest.capabilities["geometry_discovery"]["inputs"][digest],
    )


def test_default_acceptance_updates_all_categories_without_worker_or_geometry_revisions(model, monkeypatch):
    service, project_id, _wall, _refs = model
    context = service.analysis("review_context", project_id=project_id)
    before = service._store(project_id).load()
    ids = [group["review_group_id"] for group in context["review_groups"]
           if group["status"] == "pending_review" and group["kind"] != "forming_scope"]
    assert {group["kind"] for group in context["review_groups"] if group["review_group_id"] in ids} >= {"ordinary_structure", "surface_attribute"}
    def no_worker(*args, **kwargs):
        pytest.fail("Accepting unchanged recognition output must not call the Worker")
    monkeypatch.setattr(service.geometry_sessions, "call", no_worker)
    monkeypatch.setattr(service, "_prepare_geometry_edit", no_worker)
    monkeypatch.setattr("tools.dfm.service.materialize_discovery_viewer_manifest", no_worker)
    accepted = service.analysis("confirm_discovery", project_id=project_id, review_group_ids=ids,
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"], compact=True)
    after = service._store(project_id).load()
    assert accepted["snapshot_id"] == context["snapshot_id"]
    assert set(ids) <= set(accepted["review_update"]["confirmed_review_group_ids"])
    assert len(after.discovery_snapshots) == len(before.discovery_snapshots)
    assert after.geometry_edits == before.geometry_edits
    assert "features" not in accepted and "annotations" not in accepted and "forming_scopes" not in accepted
    assert after.findings == before.findings


@pytest.mark.parametrize("snapshot_ledger", [False, True])
def test_analyzer_calculates_accepted_defaults_without_revising_the_snapshot(model, snapshot_ledger):
    from tools.dfm.analyzers.base import AnalyzerContext, CancellationToken
    from tools.dfm.review_approvals import worker_review_approvals
    from tools.dfm.runtime.process import geometry_capability_identity
    from tools.dfm.runtime.result_documents import read_result_document

    service, project_id, wall, _refs = model
    context = service.analysis("review_context", project_id=project_id)
    side = next(scope for scope in context["forming_scopes"] if scope["forming_scope_id"] == "SIDE_TEST")
    service.analysis("stage_forming_direction", project_id=project_id,
        forming_scope={**side, "draw_direction": [0, 0, 1], "mechanism_kind": "slider"},
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    context = service.analysis("review_context", project_id=project_id)
    service.analysis("confirm_discovery", project_id=project_id,
        review_group_ids=[group["review_group_id"] for group in context["review_groups"] if group["status"] == "pending_review"],
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"], compact=True)
    manifest = service._store(project_id).load()
    snapshot = service._latest_discovery_snapshot(manifest)
    capability = service.geometry_sessions.acquire(project_id).session.capability
    approvals = worker_review_approvals(snapshot, manifest.review_groups)
    assert "SIDE_TEST" in approvals["forming_scope_ids"]
    fragment = PlanFragmentRecord("accepted-default", snapshot.worker_snapshot_id, snapshot.snapshot_id,
        geometry_capability_identity(capability), "f" * 64, [], [],
        [GeometricRequest(wall["feature_id"], ["G_WALL_OUT_DRAFT"], {})],
        review_approvals={} if snapshot_ledger else approvals)
    plan = PlanRecord("default", "step", ["occt_cpp"], "ready", "now", plan_fragments=[fragment],
        snapshot_review_approvals={snapshot.worker_snapshot_id: approvals} if snapshot_ledger else {})
    run_id = "run_default_acceptance"
    analyzer = service.registry.get("occt_cpp")
    request = AnalyzerContext(project_id, service.workspace.project_dir(project_id),
        "step", manifest.inputs, run_id=run_id, plan=plan)
    path = request.project_dir / "runs" / run_id / "artifacts" / "geometric_results.json"
    if capability.get("review_approvals"):
        analyzer.run(request, CancellationToken())
        assert read_result_document(path, "geometric_results")["results"][0]["status"] == "ok"
    else:
        # An older Worker must never calculate with the user's approvals dropped.
        with pytest.raises(DFMError) as failure:
            analyzer.run(request, CancellationToken())
        assert failure.value.code == "geometry_capability_changed"
        assert not path.exists()
    original = service.geometry_sessions.call(project_id, "snapshots.get", {"snapshot_id": snapshot.worker_snapshot_id})
    assert next(scope for scope in original["forming_scopes"] if scope["forming_scope_id"] == "SIDE_TEST")["status"] == "candidate"
    assert original["annotations"] == snapshot.annotations
    assert service._latest_discovery_snapshot(service._store(project_id).load()).snapshot_id == context["snapshot_id"]


def test_queued_default_acceptance_preserves_snapshot_and_group_ids(model, monkeypatch):
    service, project_id, _wall, refs = model
    context = service.analysis("review_context", project_id=project_id)
    before = service._store(project_id).load()
    snapshot = service._latest_discovery_snapshot(before)
    side = next(row for row in context["forming_scopes"] if row["forming_scope_id"] == "SIDE_TEST")
    candidate = {key: side[key] for key in ("forming_scope_id", "kind", "mode", "geometry_refs",
        "undercut_geometry_refs", "candidate_solutions", "coordinate_system")}
    candidate.update(draw_direction=[1, 0, 0], mechanism_kind="slider", direction_source="inferred", status="candidate")
    edit, result = service._prepare_geometry_edit(project_id, before, before.inputs[0].sha256,
        before.revision, "forming_scopes.revise", {"snapshot_id": snapshot.worker_snapshot_id, "scopes": [candidate]})
    service._persist_forming_snapshot(project_id, before.inputs[0].sha256, result,
        reviewed_scope_ids={"SIDE_TEST"}, confirmed=False, edit=edit, edited_scope_ids={"SIDE_TEST"})
    service._adopt_committed_geometry(project_id, before.inputs[0].sha256)
    context = service.analysis("review_context", project_id=project_id)
    service.analysis("revise_annotations", project_id=project_id,
        annotations=[{"annotation_id": "queued-attribute", "kind": "appearance", "value": "appearance", "geometry_refs": refs[:1]}],
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    reviewed = service.analysis("review_context", project_id=project_id)
    scope_group = next(row for row in reviewed["review_groups"] if row["kind"] == "forming_scope" and row["target_refs"] == ["SIDE_TEST"])
    attribute_group = next(row for row in reviewed["review_groups"] if row["kind"] == "surface_attribute" and row["target_refs"] == ["queued-attribute"])
    service.analysis("confirm_discovery", project_id=project_id, review_group_ids=[scope_group["review_group_id"]],
        expected_revision=reviewed["revision"], expected_snapshot_id=reviewed["snapshot_id"])
    current = service.analysis("review_context", project_id=project_id)
    assert current["snapshot_id"] == reviewed["snapshot_id"]
    accepted = next(row for row in current["review_groups"] if row["kind"] == "forming_scope"
                    and row["target_refs"] == ["SIDE_TEST"] and row["status"] == "confirmed")
    assert accepted["review_group_id"] == scope_group["review_group_id"]

    def no_worker(*args, **kwargs):
        pytest.fail("The concurrent request already committed this proposal")

    monkeypatch.setattr(service, "_prepare_geometry_edit", no_worker)
    params = {"project_id": project_id, "review_group_ids": [scope_group["review_group_id"], attribute_group["review_group_id"]],
        "expected_revision": reviewed["revision"], "expected_snapshot_id": reviewed["snapshot_id"]}
    result = service.analysis("confirm_discovery", **params)
    assert not result.get("review_rebased")
    current = service.analysis("review_context", project_id=project_id)
    assert next(row for row in current["review_groups"] if row["review_group_id"] == attribute_group["review_group_id"])["status"] == "confirmed"
    revision = current["revision"]
    repeated = service.analysis("confirm_discovery", **params)
    assert repeated["unchanged"] is True
    assert not repeated.get("review_rebased")
    assert service._store(project_id).load().revision == revision


@pytest.mark.parametrize("restore_original", [False, True])
def test_old_snapshot_cannot_approve_a_changed_or_recreated_attribute_group(model, restore_original):
    service, project_id, _wall, refs = model
    context = service.analysis("review_context", project_id=project_id)
    service.analysis("revise_annotations", project_id=project_id,
        annotations=[{"annotation_id": "changed-attribute", "kind": "appearance", "value": "appearance", "geometry_refs": refs[:1]}],
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    reviewed = service.analysis("review_context", project_id=project_id)
    group = next(row for row in reviewed["review_groups"] if row["kind"] == "surface_attribute" and row["target_refs"] == ["changed-attribute"])
    for value in (["non_appearance", "appearance"] if restore_original else ["non_appearance"]):
        current = service.analysis("review_context", project_id=project_id)
        service.analysis("revise_annotations", project_id=project_id,
            annotations=[{"annotation_id": "changed-attribute", "value": value}],
            expected_revision=current["revision"], expected_snapshot_id=current["snapshot_id"])
    before = service._store(project_id).load()
    with pytest.raises(DFMError) as failure:
        service.analysis("confirm_discovery", project_id=project_id, review_group_ids=[group["review_group_id"]],
            expected_revision=reviewed["revision"], expected_snapshot_id=reviewed["snapshot_id"])
    assert failure.value.code == "geometry_edit_conflict"
    assert service._store(project_id).load().revision == before.revision
    assert not before.capabilities.get("review_save_failure")


def test_user_main_direction_is_committed_once_without_an_extra_structure_review(model):
    service, project_id, _wall, _refs = model
    before = service._store(project_id).load()
    context = service.analysis("review_context", project_id=project_id)
    main = next(scope for scope in context["forming_scopes"] if scope["mode"] == "main")
    assert main["status"] == "confirmed"
    assert main["draw_direction"] == [0, 0, 1]
    assert any(group["kind"] == "product_forming" and group["status"] == "confirmed"
               for group in context["review_groups"])
    assert not any(feature["feature_id"] == main["forming_scope_id"] for feature in context["features"])
    assert any(group["kind"] == "forming_scope" and group["status"] == "pending_review"
               for group in context["review_groups"])
    assert service._sync_confirmed_main_direction(project_id, before).revision == before.revision
    assert service._store(project_id).load().revision == before.revision


def test_unchanged_range_save_preserves_direction_and_reviews_without_worker_work(model, monkeypatch):
    service, project_id, _wall, _refs = model
    context = service.analysis("review_context", project_id=project_id)
    scope = next(row for row in context["forming_scopes"] if row["forming_scope_id"] == "SIDE_TEST")
    service.analysis("stage_forming_direction", project_id=project_id,
        forming_scope={**scope, "draw_direction": [1, 0, 0]},
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    before = service._store(project_id).load()
    context = service.analysis("review_context", project_id=project_id)
    assert context["edit_timeout_ms"] == (service.config.geometry_job_timeout_seconds + 60) * 1000

    def no_worker(*args, **kwargs):
        pytest.fail("Unchanged geometry must not invoke Worker or invalidate reviews")

    monkeypatch.setattr(service, "_prepare_geometry_edit", no_worker)
    result = service.analysis("update_forming_scope_geometry", project_id=project_id,
        forming_scope_id="SIDE_TEST", geometry_refs=list(reversed(scope["geometry_refs"])),
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    assert result["unchanged"] is True
    assert service._store(project_id).load() == before
    current = service.analysis("review_context", project_id=project_id)
    assert current == context
    with pytest.raises(DFMError) as failure:
        service.analysis("update_forming_scope_geometry", project_id=project_id,
            forming_scope_id="SIDE_TEST", geometry_refs=scope["geometry_refs"], expected_revision=context["revision"] - 1)
    assert failure.value.code == "manifest_conflict"


def test_a_candidate_with_another_direction_is_not_implicitly_confirmed(model):
    service, project_id, _wall, _refs = model
    service.analysis("analyze_forming_scope", project_id=project_id,
                     forming_scope_id="MAIN", mode="main", draw_direction=[1, 0, 0])
    before = service._store(project_id).load()
    assert service._sync_confirmed_main_direction(project_id, before).revision == before.revision
    context = service.analysis("review_context", project_id=project_id)
    main = next(scope for scope in context["forming_scopes"] if scope["mode"] == "main")
    assert main["draw_direction"] == [1, 0, 0]
    assert main["status"] == "candidate"
    assert any(group["kind"] == "product_forming" and group["status"] == "pending_review"
               for group in context["review_groups"])


def test_default_forming_confirmation_never_revises_worker_and_reconfirm_is_noop(model, monkeypatch):
    service, project_id, _wall, _refs = model
    context = service.analysis("review_context", project_id=project_id)
    scope = next(row for row in context["forming_scopes"] if row["forming_scope_id"] == "SIDE_TEST")
    service.analysis("stage_forming_direction", project_id=project_id,
        forming_scope={**scope, "draw_direction": [1, 0, 0], "mechanism_kind": "slider"},
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    context = service.analysis("review_context", project_id=project_id)
    scope = next(row for row in context["forming_scopes"] if row["forming_scope_id"] == "SIDE_TEST")
    original = service._prepare_geometry_edit
    submitted = []

    def track(*args, **kwargs):
        if args[4] == "forming_scopes.revise":
            submitted.extend(args[5]["scopes"])
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "_prepare_geometry_edit", track)
    proposal = {key: scope[key] for key in ("forming_scope_id", "draw_direction", "geometry_refs",
                                          "undercut_geometry_refs", "mechanism_kind")}
    service.analysis("revise_forming_scopes", project_id=project_id, forming_scopes=[proposal],
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    assert submitted == []
    before = service._store(project_id).load()
    context = service.analysis("review_context", project_id=project_id)
    scopes = [{key: row[key] for key in ("forming_scope_id", "draw_direction", "geometry_refs",
                "undercut_geometry_refs", "mechanism_kind")} for row in context["forming_scopes"]
              if row["forming_scope_id"] in {"MAIN", "SIDE_TEST"}]

    def no_worker(*args, **kwargs):
        pytest.fail("Reconfirming unchanged approved proposals must preserve results")

    monkeypatch.setattr(service, "_prepare_geometry_edit", no_worker)
    result = service.analysis("revise_forming_scopes", project_id=project_id, forming_scopes=scopes,
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    assert result["unchanged"] is True
    assert service._store(project_id).load() == before


def test_equal_annotation_edit_preserves_snapshot_and_rejects_unknown_fields(model, monkeypatch):
    service, project_id, _wall, refs = model
    context = service.analysis("review_context", project_id=project_id)
    service.analysis("revise_annotations", project_id=project_id, annotations=[{
        "annotation_id": "user-appearance", "kind": "appearance", "value": "appearance", "geometry_refs": refs}],
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    before = service._store(project_id).load()
    context = service.analysis("review_context", project_id=project_id)

    def no_worker(*args, **kwargs):
        pytest.fail("Unchanged surface attributes must not create another Worker snapshot")

    monkeypatch.setattr(service, "_prepare_geometry_edit", no_worker)
    patch = {"annotation_id": "user-appearance", "kind": "appearance", "value": "appearance",
             "geometry_refs": list(reversed(refs))}
    result = service.analysis("revise_annotations", project_id=project_id, annotations=[patch],
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    assert result["unchanged"] is True
    assert service._store(project_id).load() == before
    accepted = service.analysis("revise_annotations", project_id=project_id,
        annotations=[{"annotation_id": "user-appearance"}],
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    assert accepted["unchanged"] is True
    assert service._store(project_id).load() == before
    with pytest.raises(DFMError) as failure:
        service.analysis("revise_annotations", project_id=project_id, annotations=[{**patch, "modified": False}],
            expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    assert failure.value.code == "annotation_revision_invalid"


def test_main_direction_edit_preserves_features_retires_old_ranges_and_reuses_model(model):
    service, project_id, wall, refs = model
    context = service.analysis("review_context", project_id=project_id)
    service.analysis("update_feature_geometry", project_id=project_id, feature_id=wall["feature_id"],
                     geometry_refs=refs[:2], expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    context = service.analysis("review_context", project_id=project_id)
    before_features = {row["feature_id"]: row["properties"]["geometry_refs"] for row in context["features"]}
    main = next(row for row in context["forming_scopes"] if row["mode"] == "main")
    payload = {key: main[key] for key in ("forming_scope_id", "kind", "mode", "geometry_refs")}
    payload.update(draw_direction=[1, 0, 0], coordinate_system="model", direction_source="user_confirmed")
    result = service.analysis("revise_forming_scopes", project_id=project_id, forming_scopes=[payload],
                              expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    assert result["viewer_manifest"]
    updated = service.analysis("review_context", project_id=project_id)
    assert {row["feature_id"]: row["properties"]["geometry_refs"] for row in updated["features"]} == before_features
    assert next(row for row in updated["forming_scopes"] if row["forming_scope_id"] == "SIDE_TEST")["status"] == "stale"
    assert not any("SIDE_TEST" in group["target_refs"] for group in updated["review_groups"])
    main = next(row for row in updated["forming_scopes"] if row["mode"] == "main")
    assert main["status"] == "confirmed" and main["draw_direction"] == [1, 0, 0]
    state, digest, _ = metadata(service, project_id)
    assert next(fact.value for fact in reversed(state.facts) if fact.name == "pull_dir") == [1, 0, 0]
    cached = service.geometry_sessions.acquire(project_id).snapshots_by_input_sha256[digest]
    assert cached["diagnostics"]["model_import_count"] == 1
    # A normal plan/discovery refresh must keep the user's edited Feature faces.
    service._persist_geometry_candidates(project_id)
    assert {row["feature_id"]: row["properties"]["geometry_refs"] for row in service.analysis("review_context", project_id=project_id)["features"]} == before_features
    service.geometry_sessions.close_project(project_id)
    state = service._store(project_id).load()
    service._open_committed_geometry(project_id, state, next(item for item in state.inputs if item.sha256 == digest))
    restored = service.analysis("review_context", project_id=project_id)
    assert next(row for row in restored["forming_scopes"] if row["mode"] == "main")["draw_direction"] == [1, 0, 0]
    assert {row["feature_id"]: row["properties"]["geometry_refs"] for row in restored["features"]} == before_features


def test_failed_main_direction_analysis_keeps_the_previous_fact_and_snapshot(model, monkeypatch):
    service, project_id, _wall, _refs = model
    context = service.analysis("review_context", project_id=project_id)
    state = service._store(project_id).load()
    main = next(row for row in context["forming_scopes"] if row["mode"] == "main")
    payload = {key: main[key] for key in ("forming_scope_id", "kind", "mode", "geometry_refs")}
    payload.update(draw_direction=[1, 0, 0], coordinate_system="model", direction_source="user_confirmed")
    call = service.geometry_sessions.call
    def fail_analysis(project, method, params):
        if method == "forming_scopes.analyze":
            raise DFMError("geometry_execution_failed", "native analysis failed")
        return call(project, method, params)
    monkeypatch.setattr(service.geometry_sessions, "call", fail_analysis)
    with pytest.raises(DFMError, match="native analysis failed"):
        service.analysis("revise_forming_scopes", project_id=project_id, forming_scopes=[payload],
                         expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    after = service._store(project_id).load()
    assert after.facts == state.facts
    assert service._latest_discovery_snapshot(after).snapshot_id == context["snapshot_id"]


def test_review_snapshot_rebases_confirmation_without_losing_new_artifacts(
    model, monkeypatch
):
    from tools.dfm.contracts import ArtifactRecord

    service, project_id, wall, _refs = model
    context = service.analysis("review_context", project_id=project_id)
    group = next(
        row
        for row in context["review_groups"]
        if row["kind"] == "ordinary_structure"
        and wall["feature_id"] in row["target_refs"]
    )
    store = service._store(project_id)
    update = store.update
    confirm = store.confirm_review_groups
    monkeypatch.setattr(service, "_store", lambda _project_id: store)
    added = ArtifactRecord(
        "artifact_progress",
        "fixture_progress",
        "progress.json",
        "application/json",
        "now",
    )
    path = service.workspace.project_dir(project_id) / added.relative_path
    path.write_text("{}", encoding="utf-8")
    update(lambda current: replace(current, name="unrelated progress before request"))
    injected = False

    def while_committing(*args, **kwargs):
        nonlocal injected
        if not injected:
            injected = True
            update(
                lambda current: replace(
                    current,
                    artifacts=[*current.artifacts, added],
                    capabilities={
                        **current.capabilities,
                        "concurrent_progress": {"value": 1},
                    },
                )
            )
        return confirm(*args, **kwargs)

    monkeypatch.setattr(store, "confirm_review_groups", while_committing)
    service.analysis(
        "confirm_discovery",
        project_id=project_id,
        expected_revision=context["revision"],
        expected_snapshot_id=context["snapshot_id"],
        review_group_ids=[group["review_group_id"]],
    )
    current = store.load()
    assert injected
    assert added in current.artifacts
    assert current.capabilities["concurrent_progress"] == {"value": 1}
    assert (
        next(
            row
            for row in current.review_groups
            if row.review_group_id == group["review_group_id"]
        ).status
        == "confirmed"
    )


def test_feature_face_removal_updates_worker_parts_and_requires_new_confirmation(model):
    service, project_id, wall, refs = model
    context = service.analysis("review_context", project_id=project_id)
    group = next(item for item in context["review_groups"]
                 if item["kind"] == "ordinary_structure" and wall["feature_id"] in item["target_refs"])
    service.analysis("confirm_discovery", project_id=project_id,
                     review_group_ids=[group["review_group_id"]], expected_revision=context["revision"])
    context = service.analysis("review_context", project_id=project_id)
    selected = refs[:1]
    saved = service.analysis("update_feature_geometry", project_id=project_id,
                            feature_id=wall["feature_id"], geometry_refs=selected,
                            expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    assert saved["geometry_refs"] == selected
    current = service.analysis("review_context", project_id=project_id)
    edited = next(row for row in current["features"] if row["feature_id"] == wall["feature_id"])
    assert edited["properties"]["diagnostics"]["revision_source"] == "user_confirmed"
    assert all(ref in selected for part in edited["properties"]["parts"].values() for ref in part)
    groups = [row for row in current["review_groups"] if row["kind"] == "ordinary_structure"
              and wall["feature_id"] in row["target_refs"]]
    assert len(groups) == 1
    assert groups[0]["status"] == "pending_review"
    assert groups[0]["review_group_id"] != group["review_group_id"]


def test_review_snapshot_edit_tolerates_progress_but_rejects_changed_geometry(
    model, monkeypatch
):
    service, project_id, _wall, refs = model
    context = service.analysis("review_context", project_id=project_id)
    prepare = service._prepare_geometry_edit

    def progress_before_intent(*args, **kwargs):
        service._store(project_id).update(
            lambda current: replace(current, name="progress before intent")
        )
        return prepare(*args, **kwargs)

    monkeypatch.setattr(service, "_prepare_geometry_edit", progress_before_intent)
    service.analysis(
        "revise_annotations",
        project_id=project_id,
        expected_revision=context["revision"],
        expected_snapshot_id=context["snapshot_id"],
        annotations=[
            {
                "annotation_id": "progress-safe",
                "kind": "appearance",
                "value": "appearance",
                "geometry_refs": refs[:1],
            }
        ],
    )
    before = service._store(project_id).load()
    assert before.geometry_edits[-1]["status"] == "committed"
    with pytest.raises(DFMError) as failure:
        service.analysis(
            "revise_annotations",
            project_id=project_id,
            expected_revision=context["revision"],
            expected_snapshot_id=context["snapshot_id"],
            annotations=[
                {
                    "annotation_id": "must-not-apply",
                    "kind": "appearance",
                    "value": "appearance",
                    "geometry_refs": refs[:1],
                }
            ],
        )
    assert failure.value.code == "geometry_edit_conflict"
    after = service._store(project_id).load()
    assert after.discovery_snapshots == before.discovery_snapshots
    assert after.geometry_edits == before.geometry_edits
    assert "review_save_failure" not in after.capabilities
    assert after.revision == before.revision


def test_native_attributes_commit_independently_and_recover_edge_references(
    model, monkeypatch
):
    service, project_id, wall, refs = model
    context = service.analysis("review_context", project_id=project_id)
    assert {item["kind"] for item in context["annotation_kinds"]} >= {
        "appearance",
        "mold_side",
        "forming_side",
        "parting_boundary",
    }
    structure = next(
        row
        for row in context["review_groups"]
        if row["kind"] == "ordinary_structure"
        and wall["feature_id"] in row["target_refs"]
    )
    service.analysis(
        "confirm_discovery",
        project_id=project_id,
        expected_revision=context["revision"],
        review_group_ids=[structure["review_group_id"]],
    )
    manifest, digest, prior = metadata(service, project_id)
    old_head = prior["worker_snapshot_id"]
    opened = service._open_committed_geometry(project_id, manifest, manifest.inputs[0])
    topology = json.loads(
        Path(opened["artifacts"]["topology_map"]).read_text(encoding="utf-8")
    )
    edge_ref = topology["edges"][0]["geometry_ref"]
    assert edge_ref["kind"] == "edge"

    def no_replan(*args, **kwargs):
        pytest.fail("An unrelated attribute update must not replan geometric work")

    monkeypatch.setattr(service, "_after_workflow_update", no_replan)
    original_annotations = service.geometry_sessions.call(
        project_id, "snapshots.get", {"snapshot_id": old_head}
    )["annotations"]
    rows = [
        {
            "annotation_id": "appearance",
            "kind": "appearance",
            "value": "appearance",
            "geometry_refs": refs[:1],
        },
        {
            "annotation_id": "mold",
            "kind": "mold_side",
            "value": "moving",
            "geometry_refs": refs[:1],
        },
        {
            "annotation_id": "parting",
            "kind": "parting_boundary",
            "value": "parting",
            "geometry_refs": [edge_ref],
        },
    ]
    saved = service.analysis(
        "revise_annotations",
        project_id=project_id,
        expected_revision=manifest.revision,
        annotations=rows,
    )
    attributes = [
        group
        for group in saved["review_groups"]
        if group["kind"] == "surface_attribute"
    ]
    assert {r["annotation_id"] for r in rows} <= {ref for g in attributes for ref in g["target_refs"]}
    assert (
        next(
            group
            for group in saved["review_groups"]
            if group["review_group_id"] == structure["review_group_id"]
        )["status"]
        == "confirmed"
    )
    assert (
        service.geometry_sessions.call(
            project_id, "snapshots.get", {"snapshot_id": old_head}
        )["annotations"]
        == original_annotations
    )
    selected = next(
        group for group in attributes if group["target_refs"] == ["appearance"]
    )
    service.analysis(
        "confirm_discovery",
        project_id=project_id,
        expected_revision=saved["revision"],
        review_group_ids=[selected["review_group_id"]],
    )
    current = service.analysis("review_context", project_id=project_id)
    assert (
        next(
            group
            for group in current["review_groups"]
            if group["target_refs"] == ["appearance"]
        )["status"]
        == "confirmed"
    )
    assert (
        next(
            group
            for group in current["review_groups"]
            if group["target_refs"] == ["mold"]
        )["status"]
        == "pending_review"
    )
    edited = service.analysis(
        "revise_annotations",
        project_id=project_id,
        expected_revision=current["revision"],
        annotations=[{"annotation_id": "appearance", "value": "non_appearance"}],
    )
    assert (
        next(
            group
            for group in edited["review_groups"]
            if group["target_refs"] == ["appearance"]
        )["status"]
        == "pending_review"
    )
    assert all(row["source"] == "user" for row in edited["annotations"]
               if row["annotation_id"] in {"appearance", "mold", "parting"})
    committed, _, _ = metadata(service, project_id)
    assert committed.geometry_edits[-1]["method"] == "annotations.revise"
    assert committed.geometry_edits[-1]["status"] == "committed"
    session = service.geometry_sessions.acquire(project_id).session
    session._process.terminate()
    session._process.wait(timeout=5)
    recovered = service._open_committed_geometry(
        project_id, committed, committed.inputs[0]
    )
    assert recovered["annotations"] == edited["annotations"]
    assert recovered["diagnostics"]["model_import_count"] == 1
    retired = service.analysis(
        "revise_annotations",
        project_id=project_id,
        expected_revision=committed.revision,
        annotations=[],
        retire_annotation_ids=["mold"],
    )
    assert not any(
        group["target_refs"] == ["mold"] for group in retired["review_groups"]
    )
    assert (
        next(row for row in retired["annotations"] if row["annotation_id"] == "mold")[
            "status"
        ]
        == "stale"
    )


def test_failed_attribute_revision_never_adopts_worker_or_project_state(model):
    service, project_id, _, refs = model
    manifest, digest, prior = metadata(service, project_id)
    old_head = prior["worker_snapshot_id"]
    with pytest.raises(DFMError) as error:
        service.analysis(
            "revise_annotations",
            project_id=project_id,
            expected_revision=manifest.revision,
            annotations=[
                {
                    "annotation_id": "wrong",
                    "kind": "mold_side",
                    "value": "core",
                    "geometry_refs": refs[:1],
                }
            ],
        )
    assert error.value.code == "annotation_revision_invalid"
    after, _, state = metadata(service, project_id)
    assert state["worker_snapshot_id"] == old_head
    assert state.get("annotations", []) == prior.get("annotations", [])
    assert after.geometry_edits[-1]["status"] == "failed"
    owned = service.geometry_sessions.acquire(project_id)
    assert owned.snapshots_by_input_sha256[digest]["snapshot_id"] == old_head


def raw_scope(service, project_id):
    return next(
        scope
        for scope in service.analysis("review_context", project_id=project_id)[
            "forming_scopes"
        ]
        if scope["forming_scope_id"] == "SIDE_TEST"
    )


def test_native_range_edit_commits_once_despite_progress_and_keeps_old_snapshot(
    model, monkeypatch
):
    service, project_id, wall, refs = model
    context = service.analysis("review_context", project_id=project_id)
    # Confirm the ordinary structure independently of the local candidate.
    group = next(
        row
        for row in context["review_groups"]
        if row["kind"] == "ordinary_structure"
        and wall["feature_id"] in row["target_refs"]
    )
    service.analysis(
        "confirm_discovery",
        project_id=project_id,
        expected_revision=context["revision"],
        review_group_ids=[group["review_group_id"]],
    )
    before, digest, prior = metadata(service, project_id)
    old_head = prior["worker_snapshot_id"]
    original = service.geometry_sessions.call

    def with_progress(pid, method, params):
        result = original(pid, method, params)
        if method == "forming_scopes.revise":
            pending = service._store(pid).load()
            assert pending.geometry_edits[-1]["status"] == "pending"
            assert (
                service.geometry_sessions.acquire(pid).snapshots_by_input_sha256[
                    digest
                ]["snapshot_id"]
                != result["snapshot_id"]
            )
            service._store(pid).update(
                lambda current: replace(current, name="progress changed")
            )
        return result

    monkeypatch.setattr(service.geometry_sessions, "call", with_progress)
    result = service.analysis(
        "update_forming_scope_geometry",
        project_id=project_id,
        forming_scope_id="SIDE_TEST",
        geometry_refs=refs[:1],
        expected_revision=before.revision,
    )
    after, _, current = metadata(service, project_id)
    assert result["revision"] == after.revision
    assert after.name == "progress changed"
    assert after.geometry_edits[-1]["status"] == "committed"
    assert raw_scope(service, project_id)["geometry_refs"] == refs[:1]
    assert raw_scope(service, project_id)["draw_direction"] is None
    assert raw_scope(service, project_id)["status"] == "candidate"
    ordinary = [
        row
        for row in service.analysis("review_context", project_id=project_id)[
            "review_groups"
        ]
        if row["review_group_id"] == group["review_group_id"]
    ]
    assert ordinary[0]["status"] == "confirmed"
    old = original(
        project_id,
        "snapshots.get",
        {
            "snapshot_id": service.geometry_sessions.resolve_snapshot_id(
                project_id, old_head
            )
        },
    )
    assert (
        next(
            row
            for row in old["forming_scopes"]
            if row["forming_scope_id"] == "SIDE_TEST"
        )["geometry_refs"]
        == refs
    )
    cached = service.geometry_sessions.acquire(project_id).snapshots_by_input_sha256[
        digest
    ]
    assert cached["snapshot_id"] == current["worker_snapshot_id"]
    assert cached["diagnostics"]["model_import_count"] == 1


def test_failed_native_geometry_commit_does_not_adopt_or_recover_the_orphan_branch(
    model, monkeypatch
):
    service, project_id, _, refs = model
    before, digest, prior = metadata(service, project_id)
    original_head = prior["worker_snapshot_id"]
    with monkeypatch.context() as patch:
        patch.setattr(
            GeometryEdit,
            "commit",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
        )
        with pytest.raises(ReviewSaveError, match="disk full"):
            service.analysis(
                "update_forming_scope_geometry",
                project_id=project_id,
                forming_scope_id="SIDE_TEST",
                geometry_refs=refs[:1],
                expected_revision=before.revision,
            )
    after, _, current = metadata(service, project_id)
    assert current["worker_snapshot_id"] == original_head
    assert after.geometry_edits[-1]["status"] == "failed"
    assert raw_scope(service, project_id)["geometry_refs"] == refs
    crashed = service.geometry_sessions.acquire(project_id).session
    crashed._process.terminate()
    crashed._process.wait(timeout=5)
    recovered = service._open_committed_geometry(project_id, after, after.inputs[0])
    assert recovered["diagnostics"]["model_import_count"] == 1
    scope = next(
        row
        for row in recovered["forming_scopes"]
        if row["forming_scope_id"] == "SIDE_TEST"
    )
    assert scope["geometry_refs"] == refs
    assert service.geometry_sessions.acquire(project_id).session.pid != crashed.pid


def test_concurrent_native_scope_commit_wins_without_being_overwritten_by_a_late_branch(
    model, monkeypatch
):
    service, project_id, _, refs = model
    before, _, _ = metadata(service, project_id)
    prepared, release = Event(), Event()
    original = service.geometry_sessions.call
    blocked = False

    def delay_first(pid, method, params):
        nonlocal blocked
        result = original(pid, method, params)
        if method == "forming_scopes.revise" and not blocked:
            blocked = True
            prepared.set()
            assert release.wait(10)
        return result

    monkeypatch.setattr(service.geometry_sessions, "call", delay_first)
    with ThreadPoolExecutor(max_workers=1) as executor:
        late = executor.submit(
            service.analysis,
            "update_forming_scope_geometry",
            project_id=project_id,
            forming_scope_id="SIDE_TEST",
            geometry_refs=refs[:1],
            expected_revision=before.revision,
        )
        try:
            assert prepared.wait(5)
            revision = service._store(project_id).load().revision
            # The public entrypoint serializes edits in this service. Exercise
            # the durable CAS boundary as an independent process would: its
            # commit is not protected by this process's request-coalescing lock.
            winner = service._analysis_checked(
                "update_forming_scope_geometry",
                project_id=project_id,
                forming_scope_id="SIDE_TEST",
                geometry_refs=refs[-1:],
                expected_revision=revision,
            )
        finally:
            release.set()
        with pytest.raises(DFMError) as error:
            late.result(timeout=10)
    assert error.value.code == "geometry_edit_conflict"
    assert raw_scope(service, project_id)["geometry_refs"] == refs[-1:]
    after, digest, state = metadata(service, project_id)
    assert state["worker_snapshot_id"] == winner["snapshot"]["worker_snapshot_id"]
    assert (
        service.geometry_sessions.acquire(project_id).snapshots_by_input_sha256[digest][
            "snapshot_id"
        ]
        == state["worker_snapshot_id"]
    )
    assert sorted(row["status"] for row in after.geometry_edits[-2:]) == [
        "committed",
        "failed",
    ]


def test_acknowledged_geometry_recovers_after_worker_dies_before_head_adoption(
    model, monkeypatch
):
    service, project_id, _, refs = model
    before, _, prior = metadata(service, project_id)
    original_head = prior["worker_snapshot_id"]
    select = service.geometry_sessions.select_snapshot
    crashed_pid = None

    def crash_on_adoption(pid, digest, snapshot_id):
        nonlocal crashed_pid
        if snapshot_id != original_head and crashed_pid is None:
            session = service.geometry_sessions.acquire(pid).session
            crashed_pid = session.pid
            session._process.terminate()
            session._process.wait(timeout=5)
            raise DFMError("geometry_session_lost", "worker died after project commit")
        return select(pid, digest, snapshot_id)

    monkeypatch.setattr(service.geometry_sessions, "select_snapshot", crash_on_adoption)
    saved = service.analysis(
        "update_forming_scope_geometry",
        project_id=project_id,
        forming_scope_id="SIDE_TEST",
        geometry_refs=refs[:1],
        expected_revision=before.revision,
    )
    after, _, state = metadata(service, project_id)
    assert saved["ok"] is True
    assert after.geometry_edits[-1]["status"] == "committed"
    assert crashed_pid is not None
    recovered = service._open_committed_geometry(project_id, after, after.inputs[0])
    scope = next(
        row
        for row in recovered["forming_scopes"]
        if row["forming_scope_id"] == "SIDE_TEST"
    )
    assert scope["geometry_refs"] == refs[:1]
    assert recovered["snapshot_id"] == service.geometry_sessions.resolve_snapshot_id(
        project_id, state["worker_snapshot_id"]
    )
    assert service.geometry_sessions.acquire(project_id).session.pid != crashed_pid


def test_native_scope_split_retires_old_waiting_tasks_without_duplicating_features(
    model,
):
    service, project_id, _, refs = model
    planned = service.analysis("plan", project_id=project_id)
    assert "plan" in planned, planned
    previous_plan = planned["plan"]
    previous, _, _ = metadata(service, project_id)
    feature_ids = {feature.feature_id for feature in previous.features}
    split = service.analysis(
        "restructure_forming_scopes",
        project_id=project_id,
        expected_revision=previous.revision,
        retire_scope_ids=["SIDE_TEST"],
        forming_scopes=[
            {
                "forming_scope_id": "SIDE_A",
                "kind": "undercut",
                "mode": "local",
                "geometry_refs": refs[:1],
            },
            {
                "forming_scope_id": "SIDE_B",
                "kind": "undercut",
                "mode": "local",
                "geometry_refs": refs[-1:],
            },
        ],
    )
    scopes = {row["forming_scope_id"]: row for row in split["forming_scopes"]}
    assert scopes["SIDE_TEST"]["status"] == "stale"
    assert scopes["SIDE_A"]["supersedes_scope_ids"] == ["SIDE_TEST"]
    assert scopes["SIDE_B"]["supersedes_scope_ids"] == ["SIDE_TEST"]
    after, _, _ = metadata(service, project_id)
    assert {feature.feature_id for feature in after.features} == feature_ids
    assert all(
        row.get("to_ref") != "SIDE_TEST" for row in split["snapshot"]["relationships"]
    )
    rebuilt = service.analysis(
        "plan", project_id=project_id, base_plan_id=previous_plan["plan_id"]
    )
    assert "plan" in rebuilt, rebuilt
    from tools.dfm.contracts import PlanRecord

    plan = PlanRecord.from_dict(rebuilt["plan"])
    active = plan.active_plan_fragments()
    # Context-free wall draft uses the reviewed model directions. Its dependencies
    # follow the two new review groups even though no scope ID travels in the RPC.
    groups = {group.review_group_id: group for group in after.review_groups}
    scope_ids = {ref for fragment in active for group_id in fragment.review_group_refs
                 if groups[group_id].kind == "forming_scope" for ref in groups[group_id].target_refs}
    assert "SIDE_TEST" not in scope_ids
    assert {"SIDE_A", "SIDE_B"} <= scope_ids
    old_ids = {row["fragment_id"] for row in previous_plan["plan_fragments"]}
    assert any(fragment.supersedes in old_ids for fragment in active)
    assert old_ids.isdisjoint(fragment.fragment_id for fragment in active)


def test_native_range_edit_invalidates_only_its_plan_and_preserves_other_reviews(model):
    service, project_id, wall, refs = model
    context = service.analysis("review_context", project_id=project_id)
    selected = [row["review_group_id"] for row in context["review_groups"]
                if row["status"] == "pending_review" and row["kind"] == "ordinary_structure"]
    service.analysis("confirm_discovery", project_id=project_id, expected_revision=context["revision"], review_group_ids=selected)
    context = service.analysis("review_context", project_id=project_id)
    scope = next(row for row in context["forming_scopes"] if row["forming_scope_id"] == "SIDE_TEST")
    service.analysis("stage_forming_direction", project_id=project_id,
        forming_scope={**scope, "mechanism_kind": "slider", "draw_direction": [1, 0, 0]},
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    context = service.analysis("review_context", project_id=project_id)
    group = next(row for row in context["review_groups"] if row["kind"] == "forming_scope" and "SIDE_TEST" in row["target_refs"])
    service.analysis("confirm_discovery", project_id=project_id, expected_revision=context["revision"],
        expected_snapshot_id=context["snapshot_id"], review_group_ids=[group["review_group_id"]])
    confirmed = service.analysis("review_context", project_id=project_id)
    result = service.analysis("update_forming_scope_geometry", project_id=project_id,
        forming_scope_id="SIDE_TEST", geometry_refs=refs[:1], expected_revision=confirmed["revision"],
        expected_snapshot_id=confirmed["snapshot_id"])
    state = service._store(project_id).load()
    assert any(row.kind == "ordinary_structure" and row.status == "confirmed" and wall["feature_id"] in row.target_refs
               for row in state.review_groups)
    assert any(row.kind == "forming_scope" and row.review_group_id == group["review_group_id"] and row.status == "stale"
               for row in state.review_groups)
    assert any(row.kind == "forming_scope" and row.status == "pending_review" and "SIDE_TEST" in row.target_refs
               for row in state.review_groups)
    assert not any(row.kind in {"local_structure", "local_direction", "undercut_scope"} and row.status != "stale"
                   for row in state.review_groups)
    assert any(row.kind == "product_forming" and "MAIN" in row.target_refs and row.status == "confirmed"
               for row in state.review_groups)
    updated = next(row for row in result["forming_scopes"] if row["forming_scope_id"] == "SIDE_TEST")
    assert updated["status"] == "candidate" and updated["draw_direction"] == [1, 0, 0]


def test_native_undercut_edit_preserves_forming_faces_and_allows_empty_either_collection(model):
    service, project_id, _, refs = model
    context = service.analysis("review_context", project_id=project_id)
    result = service.analysis("update_forming_scope_geometry", project_id=project_id,
        forming_scope_id="SIDE_TEST", face_role="undercut", geometry_refs=refs[:1],
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    scope = next(row for row in result["forming_scopes"] if row["forming_scope_id"] == "SIDE_TEST")
    assert scope["undercut_geometry_refs"] == refs[:1] and scope["geometry_refs"] == refs
    context = service.analysis("review_context", project_id=project_id)
    service.analysis("update_forming_scope_geometry", project_id=project_id,
        forming_scope_id="SIDE_TEST", geometry_refs=[], expected_revision=context["revision"],
        expected_snapshot_id=context["snapshot_id"])
    context = service.analysis("review_context", project_id=project_id)
    scope = next(row for row in context["forming_scopes"] if row["forming_scope_id"] == "SIDE_TEST")
    assert not scope["geometry_refs"] and scope["undercut_geometry_refs"] == refs[:1]
    with pytest.raises(DFMError) as empty:
        service.analysis("update_forming_scope_geometry", project_id=project_id,
            forming_scope_id="SIDE_TEST", face_role="undercut", geometry_refs=[],
            expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    assert empty.value.code == "forming_scope_invalid"


def test_expired_snapshot_is_replayed_without_reupload_or_adopting_an_orphan(model):
    service, project_id, _, refs = model
    manifest, digest, state = metadata(service, project_id)
    owned = service.geometry_sessions.acquire(project_id)
    before = owned.snapshots_by_input_sha256[digest]["snapshot_id"]
    owned.session.call("snapshots.close", {"snapshot_id": before})
    restored = service._open_committed_geometry(
        project_id, manifest, manifest.inputs[0]
    )
    assert restored["snapshot_id"] != before
    assert (
        service.geometry_sessions.resolve_snapshot_id(
            project_id, state["worker_snapshot_id"]
        )
        == restored["snapshot_id"]
    )
    scope = next(
        row
        for row in restored["forming_scopes"]
        if row["forming_scope_id"] == "SIDE_TEST"
    )
    assert scope["geometry_refs"] == refs
    assert scope["draw_direction"] is None


@pytest.mark.parametrize(
    "direction", [[0, 0, 0], [float("nan"), 0, 1], [0, float("inf"), 1], [True, 0, 1]]
)
def test_invalid_direction_is_rejected_before_creating_a_geometry_intent(
    model, direction
):
    service, project_id, _, refs = model
    before, _, _ = metadata(service, project_id)
    with pytest.raises(DFMError) as error:
        service.analysis(
            "revise_forming_scopes",
            project_id=project_id,
            expected_revision=before.revision,
            forming_scopes=[
                {
                    "forming_scope_id": "SIDE_TEST",
                    "kind": "undercut",
                    "mode": "local",
                    "geometry_refs": refs,
                    "coordinate_system": "model",
                    "direction_source": "user_confirmed",
                    "draw_direction": direction,
                }
            ],
        )
    assert error.value.code == "direction_invalid"
    assert service._store(project_id).load().geometry_edits == before.geometry_edits


def test_partial_plan_draft_preserves_omitted_direction_and_source(model):
    service, project_id, _wall, _refs = model
    context = service.analysis("review_context", project_id=project_id)
    service.analysis(
        "stage_forming_direction", project_id=project_id,
        forming_scope={"forming_scope_id": "SIDE_TEST", "draw_direction": [2, 0, 0]},
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"],
    )
    context = service.analysis("review_context", project_id=project_id)
    result = service.analysis(
        "stage_forming_direction", project_id=project_id,
        forming_scope={"forming_scope_id": "SIDE_TEST", "mechanism_kind": "slider"},
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"],
    )
    scope = next(item for item in result["snapshot"]["forming_scopes"]
                 if item["forming_scope_id"] == "SIDE_TEST")
    assert scope["draw_direction"] == [1.0, 0.0, 0.0]
    assert scope["direction_source"] == "user_confirmed"
    assert scope["mechanism_kind"] == "slider"
    assert scope["status"] == "candidate"


@pytest.mark.parametrize("kind", ["ordinary_structure", "surface_attribute", "forming_scope"])
def test_native_pending_item_removal_survives_worker_recovery(model, kind):
    service, project_id, wall, refs = model
    context = service.analysis("review_context", project_id=project_id)
    target = wall["feature_id"] if kind == "ordinary_structure" else "SIDE_TEST"
    if kind == "surface_attribute":
        target = "removable-appearance"
        service.analysis("revise_annotations", project_id=project_id, expected_revision=context["revision"],
            expected_snapshot_id=context["snapshot_id"], annotations=[{
                "annotation_id": target, "kind": "appearance", "value": "appearance", "geometry_refs": refs[:1]}])
        context = service.analysis("review_context", project_id=project_id)
    group = next(row for row in context["review_groups"]
        if row["kind"] == kind and row["target_refs"] == [target] and row["status"] == "pending_review")
    before = service._store(project_id).load()
    response = service.analysis("remove_review_group", project_id=project_id, review_group_id=group["review_group_id"],
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    after = service._store(project_id).load()
    assert all(row["review_group_id"] != group["review_group_id"] for row in response["review_groups"])
    assert not any(row["kind"] in {"undercut_scope", "local_structure", "local_direction"}
                   for row in response["review_groups"])
    if kind == "ordinary_structure":
        assert target not in {row["feature_id"] for row in response["features"]}
        assert after.geometry_edits == before.geometry_edits
    elif kind == "surface_attribute":
        assert next(row for row in response["annotations"] if row["annotation_id"] == target)["status"] == "stale"
        assert after.geometry_edits[-1]["method"] == "annotations.revise"
    else:
        assert next(row for row in response["forming_scopes"] if row["forming_scope_id"] == target)["status"] == "stale"
        assert {row.feature_id for row in after.features} == {row.feature_id for row in before.features}
    assert next(row for row in response["review_groups"] if row["kind"] == "product_forming")["status"] == "confirmed"
    viewer = json.loads(Path(response["viewer_manifest"]).read_text(encoding="utf-8"))
    assert viewer["project_revision"] == response["revision"]
    service.geometry_sessions.close_project(project_id)
    service.analysis("prepare_review", project_id=project_id, expected_revision=response["revision"],
        expected_snapshot_id=response["snapshot_id"])
    service.analysis("discover", project_id=project_id)
    recovered = service.analysis("review_context", project_id=project_id)
    assert all(row["review_group_id"] != group["review_group_id"] for row in recovered["review_groups"])
    if kind == "ordinary_structure":
        assert target not in {row["feature_id"] for row in recovered["features"]}
    with pytest.raises(DFMError) as conflict:
        service.analysis("remove_review_group", project_id=project_id, review_group_id=group["review_group_id"],
            expected_revision=recovered["revision"], expected_snapshot_id=recovered["snapshot_id"])
    assert conflict.value.code == "review_group_stale"


def test_native_feature_removal_supersedes_tasks_in_an_existing_plan(model):
    from tools.dfm.contracts import PlanRecord

    service, project_id, wall, _refs = model
    before = service.analysis("plan", project_id=project_id)["plan"]
    old_plan = PlanRecord.from_dict(before)
    affected = {fragment.fragment_id for fragment in old_plan.active_plan_fragments()
                if any(item.feature_id == wall["feature_id"] for item in fragment.items)}
    assert affected, "The fixture must schedule real wall tasks before removal"
    context = service.analysis("review_context", project_id=project_id)
    group = next(row for row in context["review_groups"]
                 if row["kind"] == "ordinary_structure" and row["target_refs"] == [wall["feature_id"]])
    service.analysis("remove_review_group", project_id=project_id, review_group_id=group["review_group_id"],
        expected_revision=context["revision"], expected_snapshot_id=context["snapshot_id"])
    result = service.analysis("plan", project_id=project_id, base_plan_id=before["plan_id"])
    assert "plan" in result, result
    new_plan = PlanRecord.from_dict(result["plan"])
    assert all(item.feature_id != wall["feature_id"] for fragment in new_plan.active_plan_fragments() for item in fragment.items)
    assert affected <= {fragment.supersedes for fragment in new_plan.plan_fragments if fragment.status == "stale"}
    assert new_plan.plan_fragments[:len(old_plan.plan_fragments)] == old_plan.plan_fragments


def test_worker_upgrade_replaces_fragments_despite_annotation_only_invalidation(model):
    service, project_id, _wall, _refs = model
    original = PlanRecord.from_dict(service.analysis("plan", project_id=project_id)["plan"])
    assert original.plan_fragments
    old_version = "previous-worker-build"
    previous = replace(original, invalidated_by="annotation:appearance", plan_fragments=[
        replace(item, capability_version=old_version,
                dependency_fingerprint=hashlib.sha256((old_version + item.fragment_id).encode()).hexdigest())
        for item in original.plan_fragments
    ])
    service._store(project_id).update(lambda current: replace(current, plans=[
        previous if plan.plan_id == previous.plan_id else plan for plan in current.plans
    ]))
    rebuilt = PlanRecord.from_dict(service.analysis(
        "plan", project_id=project_id, base_plan_id=previous.plan_id
    )["plan"])
    assert rebuilt.plan_fragments[:len(previous.plan_fragments)] == previous.plan_fragments
    assert all(item.capability_version != old_version for item in rebuilt.active_plan_fragments())


def test_native_removal_uses_the_same_current_groups_as_the_review_projection(model):
    service, project_id, _wall, _refs = model
    store = service._store(project_id)
    store.update(lambda current: replace(current, review_groups=[
        group for group in current.review_groups if group.kind != "forming_scope"
    ]))
    context = service.analysis("review_context", project_id=project_id)
    group = next(row for row in context["review_groups"]
                 if row["kind"] == "forming_scope" and row["target_refs"] == ["SIDE_TEST"])
    assert group["status"] == "pending_review"
    assert all(row.review_group_id != group["review_group_id"] for row in store.load().review_groups)
    removed = service.analysis("remove_review_group", project_id=project_id,
        review_group_id=group["review_group_id"], expected_revision=context["revision"],
        expected_snapshot_id=context["snapshot_id"])
    assert next(row for row in removed["forming_scopes"]
                if row["forming_scope_id"] == "SIDE_TEST")["status"] == "stale"
    assert all(row["review_group_id"] != group["review_group_id"] for row in removed["review_groups"])
    assert next(row for row in removed["review_groups"] if row["kind"] == "product_forming")["status"] == "confirmed"
