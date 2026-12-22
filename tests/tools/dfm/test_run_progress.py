"""Progress stays small and cannot revive a completed or superseded run."""
from dataclasses import replace
import json
from unittest.mock import Mock

import pytest

from tools.dfm.analyzers.registry import AnalyzerRegistry
from tools.dfm.config import DFMConfig
from tools.dfm.contracts import FeatureRecord, RunRecord, RunStatus, WorkerEvent
from tools.dfm.project.manifest import ManifestStore
from tools.dfm.project.workspace import DFMWorkspace
from tools.dfm.runtime.jobs import JobManager


@pytest.fixture
def progress_run(tmp_path):
    workspace = DFMWorkspace(tmp_path / "dfm")
    manifest = workspace.create_project("progress")
    store = ManifestStore(workspace.project_dir(manifest.project_id))
    run = RunRecord("run", "occt_cpp", "v2", RunStatus.RUNNING, "2026-12-10T00:00:00Z",
                    "2026-12-10T00:00:00Z", runtime_id="runtime", plan_id="plan",
                    plan_snapshot={"plan_fragments": []})
    store.update(lambda current: replace(current, runs=[run], features=[
        FeatureRecord("rib", "rib", [], 1.0, properties={"large": "x" * 200_000})]))
    manager = JobManager(workspace, AnalyzerRegistry(), DFMConfig(), reconcile=False)
    try:
        yield manager, store, manifest.project_id, run
    finally:
        manager.shutdown()


def test_pinned_metric_progress_is_lightweight_and_scoped(progress_run, monkeypatch):
    manager, store, project_id, run = progress_run
    guard = Mock()
    monkeypatch.setattr(manager, "require_report_support", guard)
    event = WorkerEvent(1, "progress", stage="thin_steel.sections", percent=51, message="候选面对 5/25")
    manager._record_event(project_id, run.run_id, event, validated_plan_id=run.plan_id)
    guard.assert_not_called()
    assert manager.status(project_id, run.run_id).to_dict()["progress_detail"] == event.message
    manager._record_event(project_id, run.run_id, replace(event, message=None, percent=2), validated_plan_id="old")
    guard.assert_called_once()
    updated = manager.status(project_id, run.run_id)
    assert updated.progress_detail is None
    assert updated.progress_percent == 51


def test_progress_neither_copies_nor_commits_model_and_survives_reader_restart(progress_run, monkeypatch):
    manager, store, project_id, run = progress_run
    before = store.cached_state_token()
    checkpoint = store.path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(ManifestStore, "load", Mock(side_effect=AssertionError("full CAD copy")))
        patch.setattr(ManifestStore, "update", Mock(side_effect=AssertionError("business commit for progress")))
        for percent in range(50):
            manager._record_event(project_id, run.run_id,
                WorkerEvent(1, "progress", stage="measure", percent=percent, external_job_id="job"))
        assert manager.status(project_id, run.run_id).progress_percent == 49
    assert store.cached_state_token() == before
    assert store.path.read_bytes() == checkpoint
    path = store.project_dir / "runs/run/progress.json"
    assert path.stat().st_size < 2000
    assert json.loads(path.read_text(encoding="utf-8"))["external_job_id"] == "job"
    other = JobManager(manager.workspace, AnalyzerRegistry(), DFMConfig(), reconcile=False)
    try:
        assert other.status(project_id, run.run_id).stage == "measure"
    finally:
        other.shutdown()


def test_progress_is_merged_at_failure_and_never_overrides_a_terminal_status(progress_run):
    manager, store, project_id, run = progress_run
    manager._record_event(project_id, run.run_id, WorkerEvent(1, "progress", stage="compute", percent=37))
    manager._mark_failure(project_id, run.run_id, RunStatus.FAILED, "geometry_operation_timeout", "timeout",
                          details={"timeout_seconds": 3600, "progress": {"stage": "wall"}})
    saved = store.load_run(run.run_id)
    assert saved.status is RunStatus.FAILED
    assert saved.progress_percent == 37
    assert saved.error["details"]["progress"]["stage"] == "wall"
    manager._record_event(project_id, run.run_id, WorkerEvent(1, "progress", stage="late", percent=99))
    assert manager.status(project_id, run.run_id).status is RunStatus.FAILED
    assert manager.status(project_id, run.run_id).stage == "failed"


def test_committed_plan_change_invalidates_old_progress(progress_run):
    manager, store, project_id, run = progress_run
    manager._record_event(project_id, run.run_id, WorkerEvent(1, "progress", stage="old", percent=37))
    store.update(lambda current: replace(current, runs=[replace(current.runs[0],
        plan_id="new-plan", updated_at="2026-12-10T01:00:00Z", stage="new-plan")]))
    assert manager.status(project_id, run.run_id).stage == "new-plan"


def test_targeted_run_read_detaches_plans_and_skips_full_manifest_copy(progress_run, monkeypatch):
    _, store, _, run = progress_run
    monkeypatch.setattr(store, "load", Mock(side_effect=AssertionError("full manifest read")))
    loaded = store.load_run(run.run_id)
    loaded.plan_snapshot["plan_fragments"].append({"untrusted": True})
    assert store.load_run(run.run_id).plan_snapshot == {"plan_fragments": []}
    assert store.load_run(run.run_id, include_plan=False).plan_snapshot is None
