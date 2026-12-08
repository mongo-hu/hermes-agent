"""Analysis forms commit atomically rather than rewriting a CAD project per answer."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools.dfm.contracts import ClarificationRecord, DiscoverySnapshotRecord, PlanOperation, PlanRecord
from tools.dfm.errors import DFMError
from tools.dfm.project.manifest import ManifestStore
from tools.dfm.project.workspace import DFMWorkspace
from tools.dfm.service import DFMService


@pytest.fixture
def batch(tmp_path):
    workspace = DFMWorkspace(tmp_path / "dfm")
    manifest = workspace.create_project("analysis answers")
    store = ManifestStore(workspace.project_dir(manifest.project_id))
    snapshot = DiscoverySnapshotRecord("snapshot", "now", {}, [], [], [], [], {}, "a" * 64)
    questions = [ClarificationRecord(f"clarification_finish#rib-{i}", "Finish?", "open") for i in range(1130)]
    manifest = store.update(lambda current: replace(current, discovery_snapshots=[snapshot], clarifications=questions))
    service = object.__new__(DFMService)
    service.config = SimpleNamespace(default_process="injection")
    service._store = lambda project_id: store
    service._latest_discovery_snapshot = Mock(side_effect=lambda current: current.discovery_snapshots[-1])
    service._open_clarifications = Mock(side_effect=lambda current, **kw: [q for q in current.clarifications if q.status == "open"])
    service.clarification_choices = Mock(return_value=("smooth", "texture"))
    service._after_workflow_update = Mock(side_effect=AssertionError("no active run to resume"))
    answers = [{"fact_name": f"finish#rib-{i}", "value": "texture"} for i in range(1130)]
    return service, store, manifest, answers


def submit(batch, answers=None, **overrides):
    service, _, manifest, defaults = batch
    return service.confirm_clarification_batch(manifest.project_id, defaults if answers is None else answers,
        **{"expected_revision": manifest.revision, "expected_snapshot_id": "snapshot", **overrides})


def test_large_form_uses_one_durable_commit_and_keeps_every_feature_scope(batch, monkeypatch):
    service, store, manifest, _ = batch
    update = Mock(wraps=store.update)
    monkeypatch.setattr(store, "update", update)
    result = submit(batch)
    assert result["revision"] == manifest.revision + 1
    assert result["next_action"] == "plan"
    update.assert_called_once()
    service.clarification_choices.assert_called_once_with("injection", "finish")
    assert service._open_clarifications.call_count == 2
    # Replaying the durable journal also recovers the whole batch.
    from tools.dfm.project import manifest as module
    with module._LOCKS_GUARD:
        module._STATES.pop(store.path, None)
    saved = ManifestStore(store.project_dir).load()
    assert len(saved.facts) == 1130
    assert {fact.feature_id for fact in saved.facts} == {f"rib-{i}" for i in range(1130)}
    assert all(q.status == "answered" and q.answer == "texture" for q in saved.clarifications)


@pytest.mark.parametrize("invalid", [
    {"fact_name": "finish#rib-1129", "value": "unknown"},
    {"fact_name": "finish#not-discovered", "value": "texture"},
    {"fact_name": "finish#rib-1129", "value": " "},
    {"fact_name": "pull_dir", "value": "+Z"},
    {"fact_name": "finish#rib-0", "value": "texture"},
])
def test_invalid_last_answer_leaves_no_partial_save(batch, invalid):
    _, store, manifest, answers = batch
    with pytest.raises(DFMError) as failure:
        submit(batch, [*answers[:-1], invalid])
    assert failure.value.code == "fact_invalid"
    saved = store.load()
    assert saved.revision == manifest.revision
    assert saved.facts == []
    assert all(q.status == "open" for q in saved.clarifications)


@pytest.mark.parametrize("overrides,code", [
    ({"expected_revision": 0}, "manifest_conflict"),
    ({"expected_snapshot_id": "old"}, "geometry_edit_conflict"),
])
def test_stale_form_never_commits(batch, overrides, code):
    _, store, _, _ = batch
    with pytest.raises(DFMError) as failure:
        submit(batch, **overrides)
    assert failure.value.code == code
    assert not store.load().facts


def test_concurrent_commit_rejects_entire_batch(batch):
    service, store, manifest, _ = batch
    original = service.clarification_choices
    def choices(*args):
        store.update(lambda current: replace(current, name="concurrent review"))
        return original(*args)
    service.clarification_choices = choices
    with pytest.raises(DFMError) as failure:
        submit(batch)
    assert failure.value.code == "manifest_conflict"
    assert store.load().revision == manifest.revision + 1
    assert not store.load().facts


@pytest.mark.parametrize("pending", [False, True])
def test_unsaved_review_blocks_answer_persistence(batch, pending):
    _, store, _, _ = batch
    saved = store.update(lambda current: replace(current,
        capabilities={"review_save_failure": {"message": "failed"}} if not pending else {},
        geometry_edits=[{"status": "pending"}] if pending else []))
    with pytest.raises(DFMError) as failure:
        submit(batch, expected_revision=saved.revision)
    assert failure.value.code == ("review_save_pending" if pending else "review_save_failed")
    assert not store.load().facts


def test_batch_invalidates_dependent_plan_once_and_preserves_unrelated_work(batch):
    _, store, _, _ = batch
    affected = PlanRecord("dependent", "step", ["step"], "ready", "now", operations=[
        PlanOperation("measure", "measure", required_fact_names=["finish"]),
        PlanOperation("derived", "derived", depends_on=["measure"]),
        PlanOperation("other", "other")])
    unrelated = PlanRecord("independent", "step", ["step"], "ready", "now")
    current = store.update(lambda current: replace(current, plans=[affected, unrelated]))
    submit(batch, expected_revision=current.revision)
    saved = store.load()
    assert saved.plans[0].status == "invalidated"
    assert saved.plans[0].invalidated_by.startswith("fact:")
    assert saved.plans[0].affected_operation_ids == ["measure", "derived"]
    assert saved.plans[1] == unrelated
