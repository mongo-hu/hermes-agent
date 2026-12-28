"""Fact reports commit once, survive process exit, and never rerun geometry."""
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import os
import subprocess
import sys
from threading import Barrier
import time

import pytest

from tests.tools.dfm.test_report_input import report_case, managed_case
from tools.dfm.analyzers.base import CancellationToken
from tools.dfm.contracts import ArtifactRecord, PlanRecord, RunStatus
from tools.dfm.errors import DFMError
from tools.dfm.reporting.fact_runtime import input_identity
from tools.dfm.reporting.report_input import read_report_input
from tools.dfm.runtime.jobs import JobManager


def test_process_ownership_probe_never_terminates_another_live_process(monkeypatch):
    # Only probe a private child that this test creates and closes.
    child = subprocess.Popen([sys.executable, "-c", "import sys; print('ready',flush=True); sys.stdin.read()"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "ready"
        if os.name == "nt":
            def forbidden_kill(*_args):
                raise AssertionError("Windows process queries must not send signals")
            monkeypatch.setattr(os, "kill", forbidden_kill)
        assert JobManager._pid_is_alive(child.pid)
        assert child.poll() is None
        child.stdin.close()
        child.wait(timeout=5)
        assert not JobManager._pid_is_alive(child.pid)
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=5)
        child.stdout.close()


def _ready(case):
    manager, store, manifest, run, sources = case
    manager._complete_success(manifest.project_id, run.run_id, sources)
    return manager, store, manifest.project_id, run.run_id


def _candidate(project_dir, run, source, **_kwargs):
    rows = []
    for kind, suffix, data, media in [
        ("report_fact_html", "html", b"<!doctype html><html><body>fact</body></html>", "text/html"),
        ("report_fact_pdf", "pdf", b"%PDF-1.7\n test", "application/pdf"),
        ("dfm_report_pages", "json", b'{"pages":[1]}', "application/json"),
    ]:
        path = project_dir / "runs" / run.run_id / "artifacts" / "report_candidates" / "test" / ("report." + suffix)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        rows.append(ArtifactRecord("artifact." + suffix, kind, path.relative_to(project_dir).as_posix(),
            media, run.created_at, run_id=run.run_id, logical_id=input_identity(source),
            size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest()))
    return rows


def test_fact_report_completes_without_agent_and_registers_facts_before_terminal(managed_case, monkeypatch):
    manager, store, project, run_id = _ready(managed_case)
    observations = []
    original = manager.attach_artifacts
    def attach(*args, **kwargs):
        run = manager.status(project, run_id)
        observations.append((run.status, {row.kind for row in run.artifacts}))
        return original(*args, **kwargs)
    monkeypatch.setattr(manager, "attach_artifacts", attach)
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", _candidate)
    manager._execute_report(project, run_id, None, CancellationToken())
    run = manager.status(project, run_id)
    assert run.status is RunStatus.SUCCEEDED and run.progress_percent == 100
    assert observations[0][0] is RunStatus.REPORTING
    assert {"report_fact_html", "report_fact_pdf", "dfm_report_pages"} <= observations[0][1]
    assert {"dfm_report_input", "report_html", "report_pdf", "dfm_report_pages"} <= {row.kind for row in run.artifacts}
    assert not any(row.kind == "report_html_runtime" for row in run.artifacts)


@pytest.mark.parametrize("error", ["report_fact_timeout", "report_fact_failed", "report_input_invalid"])
def test_fact_failure_is_explicit_and_preserves_fixed_input(managed_case, monkeypatch, error):
    manager, store, project, run_id = _ready(managed_case)
    source = manager._fixed_report_input(manager.status(project, run_id))
    def fail(*_a, **_k):
        raise DFMError(error, "Test failure")
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", fail)
    manager._execute_report(project, run_id, None, CancellationToken())
    run = manager.status(project, run_id)
    assert run.status is RunStatus.FAILED and run.error["code"] == error
    if error == "report_fact_timeout":
        assert f"事实报告构建超时（时限 {manager.config.timeout_seconds} 秒）" in run.error["message"]
        assert "最后进度：整理工程事实" in run.error["message"]
    else:
        assert run.error["message"] == "Test failure"
    assert manager._fixed_report_input(run) == source
    assert not any(row.kind == "report_html" for row in run.artifacts)


@pytest.mark.parametrize("point", ["after_build", "after_registration"])
def test_explicit_cancel_wins_before_final_commit(managed_case, monkeypatch, point):
    manager, store, project, run_id = _ready(managed_case)
    def build(*args, **kwargs):
        rows = _candidate(*args, **kwargs)
        if point == "after_build":
            manager.cancel(project, run_id)
        return rows
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", build)
    original = manager.attach_artifacts
    def attach(*args, **kwargs):
        if point == "after_registration":
            manager.cancel(project, run_id)
        return original(*args, **kwargs)
    monkeypatch.setattr(manager, "attach_artifacts", attach)
    manager._execute_report(project, run_id, None, CancellationToken())
    run = manager.status(project, run_id)
    assert run.status is RunStatus.CANCELLED
    assert not any(row.kind == "report_html" for row in run.artifacts)
    assert ("report_fact_html" in {row.kind for row in run.artifacts}) == (point == "after_registration")


def test_process_shutdown_preserves_reporting_for_recovery(managed_case, monkeypatch):
    manager, store, project, run_id = _ready(managed_case)
    def stop(*_a, **_k):
        manager.shutdown()
        raise DFMError("run_cancelled", "Private subprocess stopped")
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", stop)
    manager._execute_report(project, run_id, None, CancellationToken())
    run = manager.status(project, run_id)
    assert run.status is RunStatus.REPORTING
    assert run.error is None


def test_registered_candidate_recovery_validates_then_finishes_without_rebuilding(managed_case, monkeypatch):
    manager, store, project, run_id = _ready(managed_case)
    run = manager.status(project, run_id)
    rows = _candidate(store.project_dir, run, manager._fixed_report_input(run))
    store.update(lambda current: replace(current, runs=[replace(run, artifacts=[*run.artifacts, *rows])],
                                         artifacts=[*current.artifacts, *rows]))
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", lambda *_a, **_k: pytest.fail("Must not rebuild or run geometry"))
    manager._execute_report(project, run_id, None, CancellationToken())
    assert manager.status(project, run_id).status is RunStatus.SUCCEEDED


@pytest.mark.parametrize("damage", ["bytes", "identity", "incomplete", "run", "hash", "size", "path", "duplicate_path", "duplicate_id"])
def test_damaged_registered_fact_is_not_a_missing_image_degradation(managed_case, monkeypatch, damage):
    manager, store, project, run_id = _ready(managed_case)
    run = manager.status(project, run_id)
    rows = _candidate(store.project_dir, run, manager._fixed_report_input(run))
    if damage == "bytes":
        (store.project_dir / rows[0].relative_path).write_text("tampered")
    elif damage == "identity":
        rows[0] = replace(rows[0], logical_id="report-input:" + "f" * 64)
    elif damage == "incomplete":
        rows.pop()
    elif damage == "run":
        rows[0] = replace(rows[0], run_id="other.run")
    elif damage == "hash":
        rows[0] = replace(rows[0], sha256="")
    elif damage == "size":
        rows[0] = replace(rows[0], size_bytes=0)
    elif damage == "path":
        source = store.project_dir / rows[0].relative_path
        foreign = store.project_dir / "runs" / run_id / "artifacts" / "outside-candidate.html"
        foreign.write_bytes(source.read_bytes())
        rows[0] = replace(rows[0], relative_path=foreign.relative_to(store.project_dir).as_posix())
    elif damage == "duplicate_path":
        rows[1] = replace(rows[0], kind="report_fact_pdf", artifact_id=rows[1].artifact_id)
    else:
        rows[1] = replace(rows[1], artifact_id=rows[0].artifact_id)
    store.update(lambda current: replace(current, runs=[replace(run, artifacts=[*run.artifacts, *rows])]))
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", lambda *_a, **_k: pytest.fail("Must not hide corruption"))
    manager._execute_report(project, run_id, None, CancellationToken())
    assert manager.status(project, run_id).status is RunStatus.FAILED


def test_deadline_includes_final_commit_not_only_browser_work(managed_case, monkeypatch):
    manager, store, project, run_id = _ready(managed_case)
    manager.config = replace(manager.config, timeout_seconds=37)
    log = store.project_dir / "runs" / run_id / "events.jsonl"
    log.write_text("{}", encoding="utf-8")
    store.update(lambda current: replace(current, runs=[
        replace(item, event_log_path=log.relative_to(store.project_dir).as_posix())
        for item in current.runs
    ]))
    clock = [time.monotonic()]
    monkeypatch.setattr("tools.dfm.runtime.jobs.time.monotonic", lambda: clock[0])
    def late(*args, **kwargs):
        rows = _candidate(*args, **kwargs)
        clock[0] += manager.config.timeout_seconds + 1
        return rows
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", late)
    manager._execute_report(project, run_id, None, CancellationToken())
    run = manager.status(project, run_id)
    assert run.status is RunStatus.FAILED and run.error["code"] == "report_fact_timeout"
    assert "事实报告构建超时（时限 37 秒）" in run.error["message"]
    assert str(log.resolve()) in run.error["message"]
    assert not any(row.kind in {"report_html", "report_fact_html"} for row in run.artifacts)


def test_success_is_immutable_and_rejects_legacy_late_render_or_artifact_attach(managed_case, monkeypatch):
    manager, store, project, run_id = _ready(managed_case)
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", _candidate)
    manager._execute_report(project, run_id, None, CancellationToken())
    before = store.load().to_dict()
    run = manager.status(project, run_id)
    with pytest.raises(DFMError, match="新版报告"):
        manager.attach_artifacts(project, run_id, [row for row in run.artifacts if row.kind == "report_html"])
    assert manager.start_report(project, run_id, lambda *_: pytest.fail("Late renderer called")) == run
    assert manager.cancel(project, run_id) == run
    manager._advance_stage(project, run_id, "late", 99)
    # No semantic Run mutation; manifest housekeeping may still append a no-op.
    assert manager.status(project, run_id).to_dict() == before["runs"][0]


class RecordingExecutor:
    def __init__(self):
        self.calls = []
    def submit(self, fn, *args):
        self.calls.append((fn, args))
        return Future()
    def shutdown(self, **_kwargs):
        pass


@pytest.mark.parametrize("status,owned,supported,expected", [
    (RunStatus.REPORTING, False, True, 1), (RunStatus.REPORTING, True, True, 0),
    (RunStatus.REPORTING, False, False, 0), (RunStatus.SUCCEEDED, False, True, 0),
    (RunStatus.CANCELLED, False, True, 0),
])
def test_recovery_only_claims_supported_interrupted_reporting(managed_case, monkeypatch, status, owned, supported, expected):
    manager, store, project, run_id = _ready(managed_case)
    run = replace(manager.status(project, run_id), status=status, owner_pid=123456)
    store.update(lambda current: replace(current, runs=[run]))
    executor = RecordingExecutor()
    monkeypatch.setattr(JobManager, "_pid_is_alive", staticmethod(lambda _pid: owned))
    if not supported:
        monkeypatch.setattr(JobManager, "SUPPORTED_REPORT_FORMATS", ())
    recovery = JobManager(manager.workspace, manager.registry, manager.config, executor=executor, reconcile=True)
    assert len(executor.calls) == expected
    if expected:
        assert executor.calls[0][0].__name__ == "_execute_report"
        assert executor.calls[0][1][2] is None
    else:
        assert store.load().runs[0] == run
    recovery.shutdown()


def test_two_managers_atomically_claim_one_report_and_loser_cannot_fail_winner(managed_case, monkeypatch):
    manager, store, project, run_id = _ready(managed_case)
    executors = [RecordingExecutor(), RecordingExecutor()]
    owners = [JobManager(manager.workspace, manager.registry, manager.config, executor=executor, reconcile=False)
              for executor in executors]
    barrier = Barrier(2)
    for owner in owners:
        original = owner.status
        def stale_status(*args, _original=original, **kwargs):
            snapshot = _original(*args, **kwargs)
            barrier.wait(timeout=5)
            return snapshot
        monkeypatch.setattr(owner, "status", stale_status)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda owner: owner.start_report(project, run_id), owners))
        assert sum(len(executor.calls) for executor in executors) == 1
        winner = next(owner for owner, executor in zip(owners, executors) if executor.calls)
        assert store.load().runs[0].runtime_id == winner.runtime_id
        assert store.load().runs[0].status is RunStatus.REPORTING
        for owner in owners:
            monkeypatch.setattr(owner, "status", lambda project_id, identity, _owner=owner:
                                JobManager.status(_owner, project_id, identity))
        monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", _candidate)
        function, args = next(executor.calls[0] for executor in executors if executor.calls)
        function(*args)
        assert store.load().runs[0].status is RunStatus.SUCCEEDED
    finally:
        for owner in owners:
            owner.shutdown()


@pytest.mark.parametrize("terminal", [RunStatus.CANCELLED, RunStatus.FAILED, RunStatus.SUCCEEDED])
def test_report_claim_rechecks_terminal_state_inside_transaction(managed_case, monkeypatch, terminal):
    manager, store, project, run_id = _ready(managed_case)
    executor = RecordingExecutor()
    owner = JobManager(manager.workspace, manager.registry, manager.config, executor=executor, reconcile=False)
    original = owner._replace_run
    def finish_then_claim(*args, **kwargs):
        store.update(lambda current: replace(current, runs=[replace(current.runs[0], status=terminal)]))
        return original(*args, **kwargs)
    monkeypatch.setattr(owner, "_replace_run", finish_then_claim)
    try:
        result = owner.start_report(project, run_id)
        assert result.status is terminal
        assert executor.calls == []
        assert owner._tokens == {}
    finally:
        owner.shutdown()


@pytest.mark.parametrize("user_cancel", [False, True])
@pytest.mark.parametrize("unexpected", [False, True])
def test_running_shutdown_preserves_explicit_cancel_and_never_relabels_exit_failure(managed_case, monkeypatch, user_cancel, unexpected):
    manager, store, manifest, run, sources = managed_case
    token = CancellationToken()
    active = Future()
    active.set_running_or_notify_cancel()
    manager._tokens[run.run_id] = token
    manager._futures[run.run_id] = active
    def stop(_manifest):
        if user_cancel:
            assert manager.cancel(manifest.project_id, run.run_id).status is RunStatus.CANCELLED
        manager.shutdown()
        if unexpected:
            raise RuntimeError("transport closed during shutdown")
        raise DFMError("run_cancelled", "Private worker stopped")
    monkeypatch.setattr("tools.dfm.project.manifest.require_saved_review", stop)
    manager._execute(manifest.project_id, run.run_id, object(), token)
    persisted = store.load().runs[0]
    assert persisted.status is (RunStatus.CANCELLED if user_cancel else RunStatus.RUNNING)
    assert persisted.error is None


def test_legacy_unexpected_failure_after_shutdown_keeps_existing_behavior(managed_case, monkeypatch):
    manager, store, manifest, run, sources = managed_case
    old_snapshot = {**run.plan_snapshot, "report_metadata": None}
    run = replace(run, plan_snapshot=old_snapshot)
    store.update(lambda current: replace(current, runs=[run]))
    def stop(_manifest):
        manager.shutdown()
        raise RuntimeError("existing legacy failure")
    monkeypatch.setattr("tools.dfm.runtime.jobs.require_saved_review", stop)
    manager._execute(manifest.project_id, run.run_id, object(), CancellationToken())
    assert store.load().runs[0].status is RunStatus.FAILED
    assert store.load().runs[0].error["code"] == "analyzer_failed"


def test_stopped_runtime_releases_only_its_reporting_claim_for_same_process_recovery(managed_case):
    manager, store, project, run_id = _ready(managed_case)
    executor = RecordingExecutor()
    owner = JobManager(manager.workspace, manager.registry, manager.config, executor=executor, reconcile=False)
    owner.start_report(project, run_id)
    assert store.load().runs[0].owner_pid == os.getpid()
    unrelated = JobManager(manager.workspace, manager.registry, manager.config, executor=RecordingExecutor(), reconcile=False)
    unrelated.shutdown()
    assert store.load().runs[0].runtime_id == owner.runtime_id
    owner.shutdown()
    interrupted = store.load().runs[0]
    assert interrupted.status is RunStatus.REPORTING and interrupted.owner_pid is None
    recovered_executor = RecordingExecutor()
    recovered = JobManager(manager.workspace, manager.registry, manager.config, executor=recovered_executor, reconcile=True)
    try:
        assert len(recovered_executor.calls) == 1
        assert store.load().runs[0].runtime_id == recovered.runtime_id
    finally:
        recovered.shutdown()


@pytest.mark.parametrize("v2", [False, True])
def test_finalizer_replaces_partial_derivations_before_collecting_final_sources(managed_case, monkeypatch, v2):
    manager, store, manifest, run, sources = managed_case
    plan = PlanRecord.from_dict(run.plan_snapshot)
    if not v2:
        plan = replace(plan, report_metadata=None)
        run = replace(run, plan_snapshot=plan.to_dict())
    project_dir = store.project_dir
    geometry = next(item for item in sources if item.kind == "geometric_results")
    geometry_payload = json.loads((project_dir / geometry.relative_path).read_bytes())
    for row in geometry_payload["results"]:
        row["quality"] = {"backend": "test"}
    raw = json.dumps(geometry_payload).encode()
    (project_dir / geometry.relative_path).write_bytes(raw)
    sources = [replace(item, size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
               if item.artifact_id == geometry.artifact_id else item for item in sources]
    partial_evaluation = manager._validate_artifact(project_dir, manager.evaluation_engine.materialize(
        project_dir, run.run_id, plan, sources))

    def viewer(_project, _run, _plan, artifacts, **_kwargs):
        # The final Viewer legitimately includes the final manifest while the
        # partial Viewer did not. Its regenerated ID/path stay the same.
        data = json.dumps({"has_result_manifest": any(item.kind == "result_manifest" for item in artifacts)}).encode()
        path = project_dir / "runs" / run.run_id / "artifacts" / "dfm_viewer.json"
        path.write_bytes(data)
        return ArtifactRecord(f"artifact_{run.run_id}_dfm_viewer", "dfm_viewer",
                              path.relative_to(project_dir).as_posix(), "application/json", run.created_at)

    partial_viewer = manager._validate_artifact(project_dir, viewer(project_dir, run.run_id, plan, []))
    partial = [item for item in sources if item.kind != "evaluations"] + [partial_evaluation, partial_viewer]
    run = replace(run, artifacts=partial, completed_fragment_refs=["fragment.fixed"])
    store.update(lambda current: replace(current, runs=[run], artifacts=partial))
    monkeypatch.setattr("tools.dfm.runtime.jobs.materialize_viewer_manifest", viewer)
    monkeypatch.setattr("tools.dfm.runtime.jobs.materialize_html_runtime", lambda *_a, **_k: None)
    manager._execute(manifest.project_id, run.run_id, object(), CancellationToken())
    saved = store.load().runs[0]
    assert saved.status is (RunStatus.REPORTING if v2 else RunStatus.SUCCEEDED), saved.error
    assert len({item.artifact_id for item in saved.artifacts}) == len(saved.artifacts)
    assert len({item.relative_path for item in saved.artifacts}) == len(saved.artifacts)
    assert all(sum(item.kind == kind for item in saved.artifacts) == 1 for kind in ("evaluations", "dfm_viewer", "result_manifest"))
    final_viewer = next(item for item in saved.artifacts if item.kind == "dfm_viewer")
    assert final_viewer.sha256 != partial_viewer.sha256
    assert json.loads((project_dir / final_viewer.relative_path).read_bytes())["has_result_manifest"]
    if v2:
        source = next(item for item in saved.artifacts if item.kind == "dfm_report_input")
        payload = read_report_input(project_dir, source, run=saved)
        assert len(payload["evaluations"]["evaluations"]) == 4
        assert sum(item["kind"] == "evaluations" for item in payload["sources"]) == 1


@pytest.mark.parametrize("change", [{"relative_path": "runs/test/other.json"}, {"sha256": "b" * 64}, {"size_bytes": 2}, {"kind": "evidence_image"}])
def test_finalizer_never_hides_conflicting_final_identity(change):
    item = ArtifactRecord("same.id", "report_json", "runs/test/report.json", "application/json", "now",
                          run_id="test", size_bytes=1, sha256="a" * 64)
    with pytest.raises(DFMError) as error:
        JobManager._merge_final_artifacts([item], [replace(item, **change)])
    assert error.value.code == "artifact_identity_conflict"
    assert JobManager._merge_final_artifacts([item], [replace(item, created_at="later")]) == [replace(item, created_at="later")]


def test_start_report_inherits_run_listener_and_attaches_late_listener(managed_case):
    manager, _store, project, run_id = _ready(managed_case)
    executor = RecordingExecutor()
    owner = JobManager(manager.workspace, manager.registry, manager.config, executor=executor, reconcile=False)
    try:
        inherited_cb = lambda _run: None
        owner._listeners[run_id] = inherited_cb
        owner.start_report(project, run_id)
        assert owner._listeners.get(owner._report_job_key(run_id)) is inherited_cb

        # If a report job is already running without a listener, a later caller attaches one.
        owner._listeners.pop(owner._report_job_key(run_id), None)
        late_cb = lambda _run: None
        owner.start_report(project, run_id, on_update=late_cb)
        assert owner._listeners.get(owner._report_job_key(run_id)) is late_cb
    finally:
        owner.shutdown()


@pytest.mark.parametrize("recovering", [False, True])
def test_fact_evidence_detail_updates_without_moving_percentage_and_clears(managed_case, monkeypatch, recovering):
    manager, store, project, run_id = _ready(managed_case)
    if recovering:
        manager._advance_stage(project, run_id, "report_layout", 96)
    seen = []

    def build(project_dir, run, source, **kw):
        kw["on_progress"]("report_evidence", 94)
        before = store.load().revision
        for page in range(1, 41):
            kw["on_evidence_detail"]("report_evidence", 94, f"定位页 {page} 页")
            state = manager.progress(project, run_id)
            assert state.progress_detail == f"定位页 {page} 页"
            if page in (1, 2):
                seen.append((state.stage, state.progress_percent, state.progress_detail))
        assert manager.status(project, run_id).progress_detail == "定位页 40 页"
        assert store.load().revision == before
        kw["on_evidence_detail"]("report_evidence", 95, "定位完成")
        assert store.load().revision == before + (0 if recovering else 1)
        assert manager.status(project, run_id).progress_detail == "定位完成"
        kw["on_progress"]("report_layout", 96)
        assert manager.status(project, run_id).progress_detail is None
        return _candidate(project_dir, run, source)

    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", build)
    manager._execute_report(project, run_id, None, CancellationToken(), recovering=recovering)
    assert manager.status(project, run_id).status is RunStatus.SUCCEEDED
    floor = 96 if recovering else 94
    assert seen == [("report_evidence", floor, "定位页 1 页"), ("report_evidence", floor, "定位页 2 页")]
