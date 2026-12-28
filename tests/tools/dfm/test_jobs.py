import json
import time
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from hermes_constants import reset_hermes_home_override, set_hermes_home_override
from tests.tools.dfm.test_report_input import managed_case, report_case
from tools.dfm.analyzers.base import AnalyzerContext
from tools.dfm.analyzers.registry import AnalyzerRegistry
from tools.dfm.config import DFMConfig
from tools.dfm.contracts import (
    ArtifactRecord,
    Capability,
    CapabilityStatus,
    EffectiveRule,
    GeometricResultRecord,
    GeometricRuleBinding,
    GeometricRequest,
    PlanFragmentRecord,
    PlanRecord,
    RunRecord,
    RunStatus,
    WorkerEvent,
)
from tools.dfm.errors import DFMError
from tools.dfm.project.manifest import ManifestStore
from tools.dfm.project.workspace import DFMWorkspace
from tools.dfm.runtime import jobs
from tools.dfm.runtime.jobs import JobManager


class ControlledAnalyzer:
    key = "test"
    version = "1"
    supported_inputs = ("step",)

    def __init__(self, *, fail=False):
        self.started = Event()
        self.release = Event()
        self.fail = fail
        self.contexts = []

    def capability(self, context):
        return Capability(self.key, CapabilityStatus.AVAILABLE, "test only")

    def run(self, context: AnalyzerContext, cancellation):
        self.contexts.append(context)
        self.started.set()
        while not self.release.wait(0.01):
            cancellation.raise_if_cancelled()
        cancellation.raise_if_cancelled()
        if self.fail:
            raise RuntimeError("secret internal failure")
        path = context.project_dir / "artifacts" / f"{context.run_id}.json"
        path.write_text(json.dumps({"ok": True}), encoding="utf-8")
        return [
            ArtifactRecord(
                f"artifact_{context.run_id}",
                "diagnostic",
                f"artifacts/{context.run_id}.json",
                "application/json",
                "2026-07-14T00:00:00Z",
            )
        ]


class ProgressAnalyzer(ControlledAnalyzer):
    def run(self, context: AnalyzerContext, cancellation):
        self.contexts.append(context)
        output = context.project_dir / "runs" / context.run_id / "artifacts"
        output.mkdir(parents=True, exist_ok=True)
        partial = output / "partial.png"
        partial.write_bytes(b"partial-image")
        assert context.event_sink is not None
        context.event_sink(
            WorkerEvent(
                1,
                "progress",
                stage="measure_wall_thickness_faces",
                percent=42,
                processed_faces=21,
                total_faces=50,
                elapsed_seconds=5.5,
            )
        )
        context.event_sink(
            WorkerEvent(1, "artifact", kind="evidence_image", path="partial.png")
        )
        self.started.set()
        while not self.release.wait(0.01):
            cancellation.raise_if_cancelled()
        return []


class FragmentAnalyzer:
    key = "fragment"
    version = "1"
    supported_inputs = ("step",)

    def __init__(self):
        self.first_started = Event()
        self.release_first = Event()
        self.executed = []

    def capability(self, context):
        return Capability(self.key, CapabilityStatus.AVAILABLE, "test only")

    def run(self, context: AnalyzerContext, cancellation):
        selected = [
            item.fragment_id
            for item in context.plan.active_plan_fragments(statuses={"ready"})
            if item.fragment_id not in context.completed_plan_fragment_refs
        ]
        self.executed.append(selected)
        if len(self.executed) == 1:
            self.first_started.set()
            while not self.release_first.wait(0.01):
                cancellation.raise_if_cancelled()
        path = context.project_dir / "artifacts" / (
            f"{context.run_id}.{len(self.executed)}.json"
        )
        path.write_text(json.dumps({"fragments": selected}), encoding="utf-8")
        return [
            ArtifactRecord(
                f"artifact_{context.run_id}_{len(self.executed)}",
                "diagnostic",
                path.relative_to(context.project_dir).as_posix(),
                "application/json",
                "2026-07-14T00:00:00Z",
            )
        ]


class InspectingExecutor:
    def __init__(self, inspect):
        self.inspect = inspect

    def submit(self, fn, *args):
        self.inspect()
        return Future()

    def shutdown(self, wait=True, cancel_futures=False):
        return None


class RejectingExecutor:
    def submit(self, fn, *args):
        raise RuntimeError("executor unavailable")

    def shutdown(self, wait=True, cancel_futures=False):
        return None


@pytest.fixture
def job_env(tmp_path):
    token = set_hermes_home_override(tmp_path / "home")
    workspace = DFMWorkspace()
    project = workspace.create_project("Bracket")
    registry = AnalyzerRegistry()
    analyzer = ControlledAnalyzer()
    registry.register(analyzer)
    managers = []
    try:
        yield workspace, project.project_id, registry, analyzer, managers
    finally:
        for manager in managers:
            manager.shutdown()
        reset_hermes_home_override(token)


def _wait_status(manager, project_id, run_id, expected, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = manager.status(project_id, run_id)
        if run.status is expected:
            return run
        time.sleep(0.01)
    pytest.fail(f"run did not reach {expected}: {manager.status(project_id, run_id).status}")


def test_low_memory_alone_does_not_delay_measurement(job_env, monkeypatch):
    workspace, project_id, registry, analyzer, managers = job_env
    manager = JobManager(workspace, registry, DFMConfig(), reconcile=False)
    managers.append(manager)
    monkeypatch.setattr(jobs.psutil, "virtual_memory", lambda: SimpleNamespace(available=1024**3))
    analyzer.release.set()
    measurement = manager.start(project_id, "test")
    _wait_status(manager, project_id, measurement.run_id, RunStatus.SUCCEEDED)
    assert analyzer.started.is_set()


def test_start_persists_queued_before_executor_submission(job_env):
    workspace, project_id, registry, _, managers = job_env
    observed = []
    executor = InspectingExecutor(
        lambda: observed.append(ManifestStore(workspace.project_dir(project_id)).load().runs[0].status)
    )
    manager = JobManager(workspace, registry, DFMConfig(), executor=executor, reconcile=False)
    managers.append(manager)

    run = manager.start(project_id, "test")

    assert run.status is RunStatus.QUEUED
    assert observed == [RunStatus.QUEUED]


def test_run_succeeds_and_registers_safe_artifact(job_env):
    workspace, project_id, registry, analyzer, managers = job_env
    manager = JobManager(workspace, registry, DFMConfig())
    managers.append(manager)

    run = manager.start(project_id, "test", idempotency_key="same")
    assert analyzer.started.wait(1)
    analyzer.release.set()
    finished = _wait_status(manager, project_id, run.run_id, RunStatus.SUCCEEDED)
    repeated = manager.start(project_id, "test", idempotency_key="same")

    assert repeated.run_id == run.run_id
    assert finished.artifacts[0].relative_path.startswith("artifacts/")
    assert (workspace.project_dir(project_id) / finished.artifacts[0].relative_path).exists()


def test_html_capable_run_succeeds_only_after_html_is_attached(job_env):
    workspace, project_id, registry, _, managers = job_env
    manager = JobManager(workspace, registry, DFMConfig(), reconcile=False)
    managers.append(manager)
    run_id = "run_report_pending"
    project_dir = workspace.project_dir(project_id)
    output_dir = project_dir / "runs" / run_id / "artifacts"
    output_dir.mkdir(parents=True)
    runtime_path = output_dir / "runtime_data.jsonl"
    runtime_path.write_text('{"schema_version":"dfm-html-runtime/v1"}\n', encoding="utf-8")
    runtime = ArtifactRecord(
        f"artifact_{run_id}_report_html_runtime",
        "report_html_runtime",
        runtime_path.relative_to(project_dir).as_posix(),
        "application/x-ndjson",
        "2026-07-14T00:00:00Z",
    )
    store = ManifestStore(project_dir)
    store.update(
        lambda current: replace(
            current,
            runs=[
                RunRecord(
                    run_id,
                    "test",
                    "1",
                    RunStatus.RUNNING,
                    "2026-07-14T00:00:00Z",
                    "2026-07-14T00:00:00Z",
                    stage="report_materialize",
                    progress_percent=94,
                )
            ],
        )
    )

    manager._complete_success(project_id, run_id, [runtime])

    pending = manager.status(project_id, run_id)
    assert pending.status is RunStatus.REPORTING
    assert pending.stage == "report_editing"
    assert pending.progress_percent == 98
    with pytest.raises(DFMError) as exc_info:
        manager.result(project_id, run_id)
    assert exc_info.value.code == "result_not_ready"

    html_path = output_dir / "report.html"
    html_path.write_text("<html>report</html>", encoding="utf-8")
    completed = manager.attach_artifacts(
        project_id,
        run_id,
        [
            ArtifactRecord(
                f"artifact_{run_id}_report_html",
                "report_html",
                html_path.relative_to(project_dir).as_posix(),
                "text/html; charset=utf-8",
                "2026-07-14T00:00:00Z",
            )
        ],
    )

    assert completed.status is RunStatus.SUCCEEDED
    assert completed.stage == "complete"
    assert completed.progress_percent == 100


@pytest.mark.parametrize("memory", ["threshold", "low", "unavailable", "cancel", "shutdown"])
def test_report_rendering_is_queued_and_reports_progress(job_env, monkeypatch, memory):
    def sample():
        if memory == "unavailable":
            raise OSError("counter unavailable")
        return SimpleNamespace(available=6 * 1024**3 if memory == "threshold" else 1121 * 1024**2)

    monkeypatch.setattr(jobs.psutil, "virtual_memory", sample)
    workspace, project_id, registry, analyzer, managers = job_env
    manager = JobManager(workspace, registry, DFMConfig(), reconcile=False)
    managers.append(manager)
    run_id = "run_async_report"
    project_dir = workspace.project_dir(project_id)
    output_dir = project_dir / "runs" / run_id / "artifacts"
    output_dir.mkdir(parents=True)
    runtime_path = output_dir / "runtime_data.jsonl"
    runtime_path.write_text('{"schema_version":"dfm-html-runtime/v1"}\n', encoding="utf-8")
    runtime = ArtifactRecord(
        f"artifact_{run_id}_report_html_runtime",
        "report_html_runtime",
        runtime_path.relative_to(project_dir).as_posix(),
        "application/x-ndjson",
        "2026-07-14T00:00:00Z",
    )
    ManifestStore(project_dir).update(
        lambda current: replace(
            current,
            runs=[
                RunRecord(
                    run_id,
                    "test",
                    "1",
                    RunStatus.REPORTING,
                    "2026-07-14T00:00:00Z",
                    "2026-07-14T00:00:00Z",
                    artifacts=[runtime],
                    stage="report_editing",
                    progress_percent=98,
                )
            ],
            artifacts=[runtime],
        )
    )
    started = Event()
    release = Event()
    updates = []

    def render(progress, cancellation):
        progress("report_layout", 99)
        started.set()
        while not release.wait(0.01):
            cancellation.raise_if_cancelled()
        html_path = output_dir / "report.html"
        html_path.write_text("<html>report</html>", encoding="utf-8")
        return [
            ArtifactRecord(
                f"artifact_{run_id}_report_html",
                "report_html",
                html_path.relative_to(project_dir).as_posix(),
                "text/html; charset=utf-8",
                "2026-07-14T00:00:00Z",
            )
        ]

    queued = manager.start_report(
        project_id,
        run_id,
        render,
        on_update=updates.append,
    )

    assert queued.status is RunStatus.REPORTING
    assert queued.stage == "report_queued"
    assert started.wait(1)
    rendering = manager.status(project_id, run_id)
    assert rendering.status is RunStatus.REPORTING
    assert rendering.stage == "report_layout"
    assert rendering.progress_percent == 99
    assert manager.active_run_ids() == [(project_id, run_id)]
    assert manager.active_measurement_ids() == []
    other = workspace.create_project("other").project_id
    waiting, allow_exit = Event(), Event()
    phases = []

    def progress(row):
        phases.append(row.stage)
        if row.stage == "waiting_report_memory":
            waiting.set()
            if memory == "cancel":
                allow_exit.wait(5)

    try:
        measurement = manager.start(other, "test", on_update=progress)
        key = (other, measurement.run_id)
        if memory in {"low", "cancel", "shutdown"}:
            assert waiting.wait(4)
            assert manager.status(*key).status is RunStatus.QUEUED
            assert manager.status(*key).stage == "waiting_report_memory"
            assert manager.measurement_status(*key) == "waiting_for_report"
            assert manager._tokens[measurement.run_id].measurement_elapsed_seconds == 0
            assert not analyzer.started.is_set()
        else:
            assert analyzer.started.wait(2) and not waiting.is_set()
        assert manager.active_measurement_ids() == [key]
        blocked = manager.start(workspace.create_project("third").project_id, "test")
        assert blocked.status is RunStatus.BLOCKED
        assert blocked.error["code"] == "concurrency_limit"
        if memory == "cancel":
            assert manager.cancel_measurement(*key) == "cancelling"
            assert manager.measurement_status(*key) == "cancelling"
            assert manager.active_measurement_ids() == [key]
            assert manager.status(*key).status is RunStatus.QUEUED
            allow_exit.set()
        if memory == "shutdown":
            manager.shutdown()
        if memory in {"cancel", "shutdown"}:
            _wait_status(manager, *key, RunStatus.CANCELLED, timeout=5)
            assert not manager.active_measurement_ids() and not analyzer.started.is_set()
            if memory == "shutdown":
                return
        else:
            release.set()
            assert analyzer.started.wait(4)
            if memory == "low":
                assert phases[:2] == ["waiting_report_memory", "starting"]
                assert manager.status(project_id, run_id).status is RunStatus.SUCCEEDED
    finally:
        allow_exit.set()
        analyzer.release.set()
        release.set()
    if memory != "cancel":
        _wait_status(manager, *key, RunStatus.SUCCEEDED)
    completed = _wait_status(manager, project_id, run_id, RunStatus.SUCCEEDED)
    assert completed.stage == "complete"
    assert completed.progress_percent == 100
    assert any(item.kind == "report_html" for item in completed.artifacts)
    deadline = time.monotonic() + 1
    while updates[-1].status is not RunStatus.SUCCEEDED and time.monotonic() < deadline:
        time.sleep(0.01)
    assert updates[-1].status is RunStatus.SUCCEEDED


def test_cancel_queued_fact_report_notifies_once_and_releases_tracking(managed_case):
    manager, _, manifest, run, sources = managed_case
    project, run_id = manifest.project_id, run.run_id
    manager._complete_success(project, run_id, sources)
    key = manager._report_job_key(run_id)
    updates = []
    release = Event()
    # Occupy the only report thread so the queued job cannot run its finally.
    busy = manager._report_executor.submit(release.wait, 10)
    try:
        manager.start_report(project, run_id, on_update=updates.append)
        queued = manager._futures[key]
        assert manager.active_run_ids() == [(project, run_id)]
        assert manager.active_measurement_ids() == []
        cancelled = manager.cancel(project, run_id)
        assert queued.cancelled()
        assert cancelled.status is RunStatus.CANCELLED
        assert manager.status(project, run_id).status is RunStatus.CANCELLED
        assert updates == [cancelled]
        assert all(key not in table for table in (
            manager._tokens, manager._listeners, manager._futures, manager._owners
        ))
    finally:
        release.set()
        busy.result(timeout=2)


def test_report_rendering_failure_is_persisted_notified_and_retryable(job_env):
    workspace, project_id, registry, _, managers = job_env
    manager = JobManager(workspace, registry, DFMConfig(), reconcile=False)
    managers.append(manager)
    run_id = "run_report_failure"
    project_dir = workspace.project_dir(project_id)
    output_dir = project_dir / "runs" / run_id / "artifacts"
    output_dir.mkdir(parents=True)
    runtime_path = output_dir / "runtime_data.jsonl"
    runtime_path.write_text('{}\n', encoding="utf-8")
    manifest_path = output_dir / "result_manifest.json"
    manifest_path.write_text(
        json.dumps({"run_id": run_id, "result_refs": ["result-1"]}),
        encoding="utf-8",
    )
    results_path = output_dir / "geometric_results.json"
    results_path.write_text(
        json.dumps({"results": [{"result_id": "result-1", "value": 1.2}]}),
        encoding="utf-8",
    )
    frozen_result_bytes = results_path.read_bytes()
    frozen_artifacts = [
        ArtifactRecord(
            f"artifact_{run_id}_geometric_results",
            "geometric_results",
            results_path.relative_to(project_dir).as_posix(),
            "application/json",
            "2026-07-14T00:00:00Z",
        ),
        ArtifactRecord(
            f"artifact_{run_id}_runtime",
            "report_html_runtime",
            runtime_path.relative_to(project_dir).as_posix(),
            "application/x-ndjson",
            "2026-07-14T00:00:00Z",
        ),
        ArtifactRecord(
            f"artifact_{run_id}_result_manifest",
            "result_manifest",
            manifest_path.relative_to(project_dir).as_posix(),
            "application/json",
            "2026-07-14T00:00:00Z",
        ),
    ]
    ManifestStore(project_dir).update(
        lambda current: replace(
            current,
            runs=[
                RunRecord(
                    run_id,
                    "test",
                    "1",
                    RunStatus.REPORTING,
                    "2026-07-14T00:00:00Z",
                    "2026-07-14T00:00:00Z",
                    artifacts=frozen_artifacts,
                    stage="report_editing",
                    progress_percent=98,
                )
            ],
            artifacts=frozen_artifacts,
        )
    )
    updates = []

    def render(_progress, _cancellation):
        raise DFMError("report_generation_failed", "layout failed")

    manager.start_report(
        project_id,
        run_id,
        render,
        on_update=updates.append,
    )

    failed = _wait_status(manager, project_id, run_id, RunStatus.FAILED)
    assert failed.stage == "failed"
    assert failed.error == {
        "code": "report_generation_failed",
        "message": "layout failed",
    }
    deadline = time.monotonic() + 1
    while updates[-1].status is not RunStatus.FAILED and time.monotonic() < deadline:
        time.sleep(0.01)
    assert updates[-1].status is RunStatus.FAILED

    def retry(progress, _cancellation):
        progress("report_layout", 99)
        html_path = output_dir / "report.html"
        html_path.write_text("<html>retry</html>", encoding="utf-8")
        return [
            ArtifactRecord(
                f"artifact_{run_id}_report_html",
                "report_html",
                html_path.relative_to(project_dir).as_posix(),
                "text/html; charset=utf-8",
                "2026-07-14T00:01:00Z",
            )
        ]

    manager.start_report(project_id, run_id, retry)
    completed = _wait_status(manager, project_id, run_id, RunStatus.SUCCEEDED)
    retained_manifest = next(
        item for item in completed.artifacts if item.kind == "result_manifest"
    )
    retained_results = next(
        item for item in completed.artifacts if item.kind == "geometric_results"
    )
    assert retained_results.artifact_id == frozen_artifacts[0].artifact_id
    assert results_path.read_bytes() == frozen_result_bytes
    assert retained_manifest.artifact_id == frozen_artifacts[2].artifact_id
    assert retained_manifest.relative_path == frozen_artifacts[2].relative_path
    assert any(item.kind == "report_html" for item in completed.artifacts)


def test_run_persists_incremental_progress_artifacts_and_event_log(job_env):
    workspace, project_id, _, _, managers = job_env
    analyzer = ProgressAnalyzer()
    registry = AnalyzerRegistry()
    registry.register(analyzer)
    manager = JobManager(workspace, registry, DFMConfig())
    managers.append(manager)

    updates = []
    run = manager.start(project_id, "test", on_update=updates.append)
    assert analyzer.started.wait(1)
    running = manager.status(project_id, run.run_id)

    assert running.status is RunStatus.RUNNING
    assert running.stage == "measure_wall_thickness_faces"
    assert running.progress_percent == 42
    assert running.processed_faces == 21
    assert running.total_faces == 50
    assert running.elapsed_seconds == 5.5
    assert running.heartbeat_at is not None
    assert [item.kind for item in running.artifacts] == ["evidence_image"]
    assert running.event_log_path is not None
    assert updates[-1].progress_percent == 42
    event_log = workspace.project_dir(project_id) / running.event_log_path
    assert '"measure_wall_thickness_faces"' in event_log.read_text(encoding="utf-8")

    analyzer.release.set()
    finished = _wait_status(manager, project_id, run.run_id, RunStatus.SUCCEEDED)
    assert finished.progress_percent == 100
    assert finished.artifacts == running.artifacts
    deadline = time.monotonic() + 1
    while updates[-1].status is not RunStatus.SUCCEEDED and time.monotonic() < deadline:
        time.sleep(0.01)
    assert updates[-1].status is RunStatus.SUCCEEDED


def test_run_executes_and_persists_the_named_plan_snapshot(job_env):
    workspace, project_id, registry, analyzer, managers = job_env
    manager = JobManager(workspace, registry, DFMConfig())
    managers.append(manager)
    plan = PlanRecord(
        "plan_m1",
        "step",
        ["test"],
        "ready",
        "2026-07-15T00:00:00Z",
        process="injection",
        scope_id="injection.wall-draft",
        scope_version="1.0.0",
    )

    run = manager.start(project_id, "test", plan=plan)
    assert analyzer.started.wait(1)
    analyzer.release.set()
    finished = _wait_status(manager, project_id, run.run_id, RunStatus.SUCCEEDED)

    assert finished.plan_id == plan.plan_id
    assert finished.plan_snapshot == plan.to_dict()
    assert analyzer.contexts[0].plan == plan


def test_executing_run_accepts_only_appended_immutable_fragments(job_env):
    workspace, project_id, _, _, managers = job_env
    analyzer = FragmentAnalyzer()
    registry = AnalyzerRegistry()
    registry.register(analyzer)
    manager = JobManager(workspace, registry, DFMConfig())
    managers.append(manager)

    first_fragment = PlanFragmentRecord(
        "fragment-first",
        "snapshot-1",
        "discovery-1",
        "v2:test",
        "a" * 64,
        [],
        [],
        [GeometricRequest("feature-1", ["G_FIRST"], {})],
    )
    first_plan = PlanRecord(
        "plan-first",
        "step",
        ["fragment"],
        "ready",
        "2026-07-15T00:00:00Z",
        process="injection",
        plan_fragments=[first_fragment],
    )
    run = manager.start(project_id, "fragment", plan=first_plan)
    assert analyzer.first_started.wait(1)

    second_fragment = PlanFragmentRecord(
        "fragment-second",
        "snapshot-2",
        "discovery-2",
        "v2:test",
        "b" * 64,
        [],
        [],
        [GeometricRequest("feature-2", ["G_SECOND"], {})],
    )
    appended_plan = replace(
        first_plan,
        plan_id="plan-second",
        parent_plan_id=first_plan.plan_id,
        plan_fragments=[first_fragment, second_fragment],
    )
    appended = manager.append_plan(project_id, run.run_id, appended_plan)
    analyzer.release_first.set()
    finished = _wait_status(manager, project_id, run.run_id, RunStatus.SUCCEEDED)

    assert appended.run_id == run.run_id
    assert finished.plan_id == appended_plan.plan_id
    assert finished.plan_snapshot == appended_plan.to_dict()
    assert analyzer.executed == [["fragment-first"], ["fragment-second"]]


def test_run_can_be_cancelled_cooperatively(job_env):
    workspace, project_id, registry, analyzer, managers = job_env
    manager = JobManager(workspace, registry, DFMConfig())
    managers.append(manager)
    run = manager.start(project_id, "test")
    assert analyzer.started.wait(1)

    manager.cancel(project_id, run.run_id)

    assert _wait_status(manager, project_id, run.run_id, RunStatus.CANCELLED)


def test_analyzer_exception_becomes_sanitized_failed_run(job_env):
    workspace, project_id, registry, _, managers = job_env
    failing = ControlledAnalyzer(fail=True)
    registry = AnalyzerRegistry()
    registry.register(failing)
    manager = JobManager(workspace, registry, DFMConfig())
    managers.append(manager)
    run = manager.start(project_id, "test")
    assert failing.started.wait(1)
    failing.release.set()

    failed = _wait_status(manager, project_id, run.run_id, RunStatus.FAILED)

    assert failed.error["code"] == "analyzer_failed"
    assert "secret internal failure" not in failed.error["message"]


def test_reconcile_blocks_stale_incomplete_runs(job_env):
    workspace, project_id, registry, _, managers = job_env
    store = ManifestStore(workspace.project_dir(project_id))
    store.update(
        lambda current: replace(
            current,
            runs=[
                RunRecord(
                    "run_stale",
                    "test",
                    "1",
                    RunStatus.RUNNING,
                    "2026-07-14T00:00:00Z",
                    "2026-07-14T00:00:00Z",
                )
            ],
        )
    )

    manager = JobManager(workspace, registry, DFMConfig(), reconcile=True)
    managers.append(manager)

    recovered = manager.status(project_id, "run_stale")
    assert recovered.status is RunStatus.BLOCKED
    assert recovered.error["code"] == "runtime_restarted"


def test_second_manager_does_not_block_run_owned_by_live_process(job_env):
    workspace, project_id, registry, analyzer, managers = job_env
    first = JobManager(workspace, registry, DFMConfig())
    managers.append(first)
    run = first.start(project_id, "test")
    assert analyzer.started.wait(1)

    second = JobManager(workspace, registry, DFMConfig(), reconcile=True)
    managers.append(second)

    observed = second.status(project_id, run.run_id).status
    analyzer.release.set()
    assert observed is RunStatus.RUNNING
    _wait_status(first, project_id, run.run_id, RunStatus.SUCCEEDED)


def test_executor_submit_failure_does_not_leave_queued_run(job_env):
    workspace, project_id, registry, _, managers = job_env
    manager = JobManager(
        workspace,
        registry,
        DFMConfig(),
        executor=RejectingExecutor(),
        reconcile=False,
    )
    managers.append(manager)

    run = manager.start(project_id, "test")
    persisted = manager.status(project_id, run.run_id)

    assert persisted.status is RunStatus.FAILED
    assert persisted.error["code"] == "runtime_submit_failed"


def _wait_stage(manager, project_id, run_id, stage):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        run = manager.status(project_id, run_id)
        if run.stage == stage:
            return run
        time.sleep(0.01)
    pytest.fail(f"run did not reach {stage}: {manager.status(project_id, run_id)}")


def _waiting_fragment_setup(job_env):
    workspace, project_id, registry, _, managers = job_env
    analyzer = FragmentAnalyzer()
    registry.register(analyzer)
    manager = JobManager(workspace, registry, DFMConfig(max_concurrent_runs=1))
    managers.append(manager)
    ready = PlanFragmentRecord("ready", "s1", "d1", "caps", "a" * 64, [], [],
                               [GeometricRequest("wall", ["G_THICKNESS"], {})])
    pending = replace(ready, fragment_id="pending", dependency_fingerprint="b" * 64,
                      status="waiting_input", items=[GeometricRequest("boss", ["G_DRAFT"], {"forming_scope_id": "SIDE"})],
                      blocking_reasons=[{"code": "missing_context"}])
    plan = PlanRecord("p1", "step", ["fragment"], "ready", "now", plan_fragments=[ready, pending])
    return manager, project_id, analyzer, plan


def test_waiting_run_commits_completed_fragments_and_releases_execution_slot(job_env):
    manager, project_id, analyzer, plan = _waiting_fragment_setup(job_env)
    run = manager.start(project_id, "fragment", plan=plan)
    assert analyzer.first_started.wait(2)
    analyzer.release_first.set()
    parked = _wait_stage(manager, project_id, run.run_id, "waiting_input")
    assert parked.status is RunStatus.RUNNING
    assert parked.completed_fragment_refs == ["ready"]
    assert len(parked.artifacts) == 1
    assert parked.artifacts[0].kind == "diagnostic"
    deadline = time.monotonic() + 2
    while run.run_id in manager._futures and time.monotonic() < deadline:
        time.sleep(0.01)
    assert run.run_id not in manager._futures
    assert len(analyzer.executed) == 1
    # A waiting Run must not occupy the only geometry execution slot.
    other = manager.start(project_id, "test")
    assert other.status is RunStatus.QUEUED
    job_env[3].release.set()
    _wait_status(manager, project_id, other.run_id, RunStatus.SUCCEEDED)
    assert manager.status(project_id, run.run_id).stage == "waiting_input"


def test_append_resumes_waiting_run_without_repeating_completed_fragments(job_env):
    manager, project_id, analyzer, plan = _waiting_fragment_setup(job_env)
    run = manager.start(project_id, "fragment", plan=plan)
    assert analyzer.first_started.wait(2)
    analyzer.release_first.set()
    _wait_stage(manager, project_id, run.run_id, "waiting_input")
    revised = replace(plan.plan_fragments[1], fragment_id="unblocked", status="ready",
                      supersedes="pending", dependency_fingerprint="c" * 64,
                      blocking_reasons=[], items=[GeometricRequest("boss", ["G_DRAFT"], {"forming_scope_id": "SIDE", "draw_direction": [1, 0, 0]})])
    appended = replace(plan, plan_id="p2", parent_plan_id=plan.plan_id,
                       plan_fragments=[*plan.plan_fragments, revised])
    manager.append_plan(project_id, run.run_id, appended)
    finished = _wait_status(manager, project_id, run.run_id, RunStatus.SUCCEEDED, timeout=3)
    assert analyzer.executed == [["ready"], ["unblocked"]]
    assert set(finished.completed_fragment_refs) == {"ready", "unblocked"}
    assert len(finished.artifacts) == 2


def test_waiting_run_can_be_cancelled_without_an_executor(job_env):
    manager, project_id, analyzer, plan = _waiting_fragment_setup(job_env)
    run = manager.start(project_id, "fragment", plan=plan)
    assert analyzer.first_started.wait(2)
    analyzer.release_first.set()
    _wait_stage(manager, project_id, run.run_id, "waiting_input")
    manager.cancel(project_id, run.run_id)
    cancelled = _wait_status(manager, project_id, run.run_id, RunStatus.CANCELLED)
    assert cancelled.completed_fragment_refs == ["ready"]
    assert analyzer.executed == [["ready"]]


def test_rule_input_wait_is_not_sealed_and_can_be_resolved_without_new_geometry(job_env):
    manager, project_id, analyzer, plan = _waiting_fragment_setup(job_env)
    plan = replace(plan, plan_fragments=plan.plan_fragments[:1], pending_inputs=[{
        "clarification_id": "material", "question": "material?", "status": "open"}])
    run = manager.start(project_id, "fragment", plan=plan)
    assert analyzer.first_started.wait(2)
    analyzer.release_first.set()
    parked = _wait_stage(manager, project_id, run.run_id, "waiting_input")
    assert parked.status is RunStatus.RUNNING
    manager.append_plan(project_id, run.run_id, replace(plan, plan_id="resolved", parent_plan_id=plan.plan_id, pending_inputs=[]))
    _wait_status(manager, project_id, run.run_id, RunStatus.SUCCEEDED, timeout=3)
    assert analyzer.executed == [["ready"]]


def test_append_during_wait_notification_is_not_lost_before_executor_returns(job_env):
    manager, project_id, analyzer, plan = _waiting_fragment_setup(job_env)
    replacement = replace(plan.plan_fragments[1], fragment_id="unblocked", status="ready", supersedes="pending",
                          dependency_fingerprint="c" * 64, blocking_reasons=[])
    appended = replace(plan, plan_id="p2", parent_plan_id=plan.plan_id,
                       plan_fragments=[*plan.plan_fragments, replacement])
    invoked = Event()

    def on_update(updated):
        if updated.stage == "waiting_input" and not invoked.is_set():
            invoked.set()
            # This listener runs inside _execute, before its Future completes.
            assert updated.run_id in manager._futures
            manager.append_plan(project_id, updated.run_id, appended)

    run = manager.start(project_id, "fragment", plan=plan, on_update=on_update)
    assert analyzer.first_started.wait(2)
    analyzer.release_first.set()
    _wait_status(manager, project_id, run.run_id, RunStatus.SUCCEEDED, timeout=3)
    assert invoked.is_set()
    assert analyzer.executed == [["ready"], ["unblocked"]]


def test_waiting_replacement_refreshes_findings_and_viewer_without_more_geometry(job_env):
    manager, project_id, analyzer, plan = _waiting_fragment_setup(job_env)
    binding = GeometricRuleBinding(binding_id="wall_check", geometric_id="G_THICKNESS", rule_id="wall_rule",
        operator=">=", aggregation="identity", feature_refs=["wall"], check_id="C_WALL_THK_RANGE")
    ready = replace(plan.plan_fragments[0], rule_binding_refs=[binding.binding_id])
    plan = replace(plan, rule_bindings=[binding], rules={binding.rule_id: EffectiveRule(3.0, "mm", "fixture")},
                   plan_fragments=[ready, plan.plan_fragments[1]])
    native_run = analyzer.run

    def objective(context, cancellation):
        artifacts = native_run(context, cancellation)
        row = GeometricResultRecord(result_id="wall_result", snapshot_id="s1", feature_id="wall",
            geometric_id="G_THICKNESS", context={}, status="ok", value=1.0, unit="mm",
            evidence={"geometry_refs": [{"kind": "face", "index": 7}], "field_refs": []},
            quality={"fixture": True, "measurement_coverage": {"status": "complete"}}, reason=None, provenance={"plan_fragment_ref": "ready"}, input_sha256="a" * 64)
        payloads = {
            "geometric_results": {"input_sha256": "a" * 64, "results": [row.to_dict()]},
            "render_scene": {"schema_version": 2, "primitives": []},
            "topology_map": {"schema_version": 2, "faces": []},
        }
        for kind, payload in payloads.items():
            path = context.project_dir / "runs" / context.run_id / "artifacts" / (kind + ".json")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload), encoding="utf-8")
            artifacts.append(ArtifactRecord(kind, kind, path.relative_to(context.project_dir).as_posix(), "application/json", "now"))
        return artifacts

    analyzer.run = objective
    run = manager.start(project_id, "fragment", plan=plan)
    assert analyzer.first_started.wait(2)
    analyzer.release_first.set()
    first = _wait_stage(manager, project_id, run.run_id, "waiting_input")
    project_dir = manager.workspace.project_dir(project_id)
    viewer = next(item for item in first.artifacts if item.kind == "dfm_viewer")
    prior = json.loads((project_dir / viewer.relative_path).read_text(encoding="utf-8"))
    assert len(prior["issues"]) == 1
    revision = replace(ready, fragment_id="wall_recheck", supersedes="ready", status="pending_review",
                       dependency_fingerprint="d" * 64, blocking_reasons=[{"code": "review_required"}])
    manager.append_plan(project_id, run.run_id, replace(plan, plan_id="p2", parent_plan_id=plan.plan_id,
                        plan_fragments=[*plan.plan_fragments, revision]))
    parked = _wait_stage(manager, project_id, run.run_id, "waiting_review")
    updated = json.loads((project_dir / viewer.relative_path).read_text(encoding="utf-8"))
    assert updated["issues"] == []
    assert updated["status"] == "partial"
    assert parked.completed_fragment_refs == ["ready"]
    assert analyzer.executed == [["ready"]]
    finding = ManifestStore(project_dir).load().findings[0]
    assert finding.status == "stale"
    assert finding.stale_reason == "plan_replaced"


@pytest.mark.parametrize("stage,limit,label", [
    ("geometrics.compute", 900, "计算几何量"),
    ("thin_steel.sections", 1800, "薄钢截面测量"),
    ("measure_rib_wall_faces", 900, "加强筋壁面测量"),
])
def test_timeout_records_last_progress_and_registered_log(job_env, stage, limit, label):
    workspace, project, registry, analyzer, managers = job_env

    def timed_out(context, cancellation):
        context.event_sink(WorkerEvent(1, "progress", stage=stage, percent=42))
        raise DFMError("geometry_operation_timeout", "Worker timeout.", {"timeout_seconds": limit})

    analyzer.run = timed_out
    manager = JobManager(workspace, registry, DFMConfig())
    managers.append(manager)
    run = manager.start(project, "test")
    failed = _wait_status(manager, project, run.run_id, RunStatus.FAILED)
    log = workspace.project_dir(project) / failed.event_log_path
    assert log.is_file() and failed.stage == "failed" and failed.progress_percent == 42
    assert failed.error == {
        "code": "geometry_operation_timeout",
        "details": {"timeout_seconds": limit},
        "message": f"几何测量等待超时（时限 {limit} 秒），本次任务已停止。最后进度：{label}。运行日志：{log}。",
    }
    assert failed.plan_snapshot == run.plan_snapshot and failed.elapsed_seconds is None
    manager._mark_failure(project, run.run_id, RunStatus.FAILED, "report_fact_timeout", "late")
    assert manager.status(project, run.run_id).error == failed.error


@pytest.mark.parametrize("limit", [None, True, -1, float("inf")])
def test_timeout_does_not_invent_budget_or_expose_foreign_log(job_env, limit):
    workspace, project, registry, _, managers = job_env
    manager = JobManager(workspace, registry, DFMConfig(), reconcile=False)
    managers.append(manager)
    other = workspace.project_dir(project) / "runs/another/events.jsonl"
    other.parent.mkdir(parents=True)
    other.write_text("foreign")
    run = RunRecord("run-timeout", "test", "1", RunStatus.RUNNING, "now", "now",
                    stage="geometrics.compute.queued", event_log_path="runs/another/events.jsonl",
                    worker_stderr_path=str(other))
    ManifestStore(workspace.project_dir(project)).update(lambda current: replace(current, runs=[run]))
    manager._mark_failure(project, run.run_id, RunStatus.FAILED, "geometry_operation_timeout",
                          "timeout", timeout_seconds=limit)
    failed = manager.status(project, run.run_id)
    assert failed.status is RunStatus.FAILED
    assert failed.error["message"] == (
        "几何测量等待超时（具体时限未记录），本次任务已停止。最后进度：等待几何测量。未找到本次运行的日志文件。"
    )


@pytest.mark.parametrize("value", [0, -1, True, 0.5, "900"])
def test_measurement_limit_requires_positive_seconds(value):
    from tools.dfm.config import load_dfm_config

    with pytest.raises(DFMError) as error:
        load_dfm_config({"dfm": {"geometry": {"measurement_timeout_seconds": value}}})
    assert error.value.details["path"] == "dfm.geometry.measurement_timeout_seconds"


@pytest.mark.parametrize("geometry", [{}, {"measurement_timeout_seconds": None}, {"measurement_timeout_seconds": 10}])
def test_measurement_budget_is_shared_by_batches_and_released_after_timeout(job_env, monkeypatch, geometry):
    from threading import Lock, RLock
    from types import SimpleNamespace
    from tools.dfm.analyzers.occt import OcctAnalyzer
    from tools.dfm.config import load_dfm_config
    from tools.dfm.runtime.process import GeometrySession, GeometrySessionPool, ProjectGeometrySession

    workspace, project, registry, analyzer, managers = job_env
    config = load_dfm_config({"dfm": {"geometry": geometry, "runtime": {"timeout_seconds": 1}}})
    manager = JobManager(workspace, registry, config)
    managers.append(manager)
    clock = SimpleNamespace(now=0)
    clock.monotonic = lambda: clock.now
    clock.sleep = lambda seconds: setattr(clock, "now", clock.now + seconds)
    monkeypatch.setattr("tools.dfm.runtime.process.time", clock)
    monkeypatch.setattr("tools.dfm.analyzers.occt.time", clock)
    session = object.__new__(GeometrySession)
    session.capability, session.request_timeout_seconds = {}, 120
    session._job_event_lock, session._job_events = Lock(), {}
    pool = object.__new__(GeometrySessionPool)
    pool._lock, pool.job_timeout_seconds, pool.poll_interval_seconds = RLock(), 1, 0.25
    owned = ProjectGeometrySession(project, session)
    pool.acquire = lambda project_id: owned
    occt = OcctAnalyzer(None, session_pool=pool)
    submitted, cancelled, waits = [], [], []

    def call(method, params, **options):
        if method == "geometrics.compute":
            submitted.append(clock.now)
            return {"job_id": str(len(submitted))}
        if method == "jobs.cancel":
            cancelled.append((params["job_id"], clock.now))
            return {}
        assert method == "jobs.status"
        if params["job_id"] == "2":
            waits.append(options.get("timeout_seconds"))
            if len(waits) == 1:
                return {"status": "running", "progress": {"stage": "hole_core.width_sections"}}
            if waits[-1] is not None:
                clock.now += waits[-1]
                raise DFMError("geometry_request_timeout", "Slow status reply")
            clock.now += 7200
        clock.now += 6
        return {"status": "completed", "result": {}}

    session.call = call

    def measure(context, cancellation):
        occt._compute_batch(context, cancellation, "snapshot", [], include_scan=False)
        if len(submitted) == 1:
            folder = context.project_dir / "runs" / context.run_id / "artifacts"
            folder.mkdir(parents=True, exist_ok=True)
            partial = folder / "geometric_batch_0123456789abcdef.incremental.json"
            partial.write_bytes(b"{}")
            context.event_sink(WorkerEvent(1, "artifact", kind="geometric_batch", path=partial.name))
            clock.now += 1800  # time outside measurement must not consume the budget
            occt._compute_batch(context, cancellation, "snapshot", [], include_scan=False)
        return []

    analyzer.run = measure
    run = manager.start(project, "test")
    if geometry.get("measurement_timeout_seconds") is None:
        _wait_status(manager, project, run.run_id, RunStatus.SUCCEEDED)
        assert not cancelled and waits == [None, None]
        return
    failed = _wait_status(manager, project, run.run_id, RunStatus.FAILED)
    assert cancelled == [("2", 1810)] and waits == [4, 3.75]
    assert failed.error["code"] == "geometry_operation_timeout"
    assert "几何测量等待超时（时限 10 秒）" in failed.error["message"]
    assert "最后进度：孔槽宽度截面测量" in failed.error["message"]
    assert not failed.artifacts and not failed.completed_fragment_refs
    with manager._lock:
        finishing = manager._futures.get(run.run_id)
    if finishing is not None:
        finishing.result(timeout=2)
    assert not list((workspace.project_dir(project) / "runs" / run.run_id / "artifacts").glob("*.json"))
    assert not owned.active_job_ids and not owned.metric_job_ids
    assert not session._job_events
    next_project = workspace.create_project("Next part").project_id
    following = manager.start(next_project, "test")
    _wait_status(manager, next_project, following.run_id, RunStatus.SUCCEEDED)
    assert len(submitted) == 3 and len(cancelled) == 1


def test_incomplete_inventory_parks_for_attention_and_can_resume(job_env):
    manager, project_id, analyzer, plan = _waiting_fragment_setup(job_env)
    pending = replace(plan.plan_fragments[1], blocking_reasons=[{
        "code": "incomplete_inventory", "feature_kind": "isolated", "status": "partial"}])
    # A persisted pre-fix fragment may still carry waiting_input.
    plan = replace(plan, plan_fragments=[plan.plan_fragments[0], pending])
    run = manager.start(project_id, "fragment", plan=plan)
    assert analyzer.first_started.wait(2)
    analyzer.release_first.set()
    parked = _wait_stage(manager, project_id, run.run_id, "needs_attention")
    assert parked.completed_fragment_refs == ["ready"]
    assert not manager._has_ready_work(parked)
    from tools.dfm.runtime.plan_wait import plan_wait_details
    details = plan_wait_details(plan)
    assert details["requires_user_response"] is False
    assert details["retry_by_waiting"] is False
    assert details["blocked_fragment_count"] == 1
    assert details["blocking_reasons"][0]["feature_kind"] == "isolated"
    resolved = replace(pending, fragment_id="resolved", supersedes="pending", status="ready",
                       dependency_fingerprint="c" * 64, blocking_reasons=[])
    manager.append_plan(project_id, run.run_id, replace(plan, plan_id="p2", parent_plan_id="p1",
                        plan_fragments=[*plan.plan_fragments, resolved]))
    finished = _wait_status(manager, project_id, run.run_id, RunStatus.SUCCEEDED)
    assert finished.completed_fragment_refs == ["ready", "resolved"]
    assert len(analyzer.executed) == 2
