"""User stops must release exactly one execution, after its Worker is quiet."""

import io
from threading import Event, Lock, RLock
import time
from types import SimpleNamespace

import pytest

from tools.dfm.analyzers.occt import OcctAnalyzer
from tools.dfm.analyzers.registry import AnalyzerRegistry
from tools.dfm.config import DFMConfig
from tools.dfm.contracts import (
    ArtifactRecord, Capability, CapabilityStatus, GeometricRequest, PlanFragmentRecord, PlanRecord, RunStatus,
)
from tools.dfm.project.workspace import DFMWorkspace
from tools.dfm.runtime import jobs, process
from tools.dfm.runtime.jobs import JobManager


def eventually(predicate):
    until = time.monotonic() + 4
    while not predicate():
        assert time.monotonic() < until
        time.sleep(.01)


class Worker:
    def __init__(self):
        self.stdin = io.StringIO()
        self.terminated = Event()
        self.exited = Event()

    def poll(self):
        return 0 if self.exited.is_set() else None

    def terminate(self):
        self.terminated.set()

    def wait(self, timeout):
        assert self.exited.wait(timeout)


@pytest.fixture
def rig():
    workspace = DFMWorkspace()
    project = workspace.create_project("First").project_id
    other = workspace.create_project("Second").project_id
    session = object.__new__(process.GeometrySession)
    session.capability = {}
    session._process = worker = Worker()
    session._job_event_lock, session._job_events = Lock(), {}
    session._closed, session._on_disconnect = Event(), None
    session._pending_lock, session._write_lock = Lock(), Lock()
    session._pending, session._next_request_id = {}, 0
    session.request_timeout_seconds = 120
    pool = object.__new__(process.GeometrySessionPool)
    owned = process.ProjectGeometrySession(project, session)
    pool._projects = {project: owned, other: process.ProjectGeometrySession(other, Worker())}
    pool._lock = RLock()
    pool.poll_interval_seconds = .005
    pool.acquire = lambda key: pool._projects[key]
    occt = OcctAnalyzer(None, session_pool=pool)
    state = SimpleNamespace(
        worker=worker, session=session, pool=pool, project=project, other=other,
        first=Event(), cancel=Event(), acknowledge=Event(), release=Event(), between=Event(),
        unwinding=Event(), batches=[], hang=False, two_batches=False,
    )

    def rpc(method, params, **options):
        if method == "geometrics.compute":
            state.batches.append(params)
            return {"job_id": "job_1"}
        assert params["job_id"] == "job_1"
        if method == "jobs.cancel":
            state.cancel.set()
            if state.hang:
                # Block a real pending JSON-RPC waiter, without a real Worker.
                return process.GeometrySession.call(session, method, params)
            return {"status": "running"}
        assert method == "jobs.status"
        state.first.set()
        if state.two_batches:
            return {"status": "completed", "result": {}}
        return {"status": "cancelled" if state.acknowledge.is_set() else "running"}

    session.call = rpc

    class Analyzer:
        key, version, supported_inputs = "test", "1", ("step",)

        def capability(self, context):
            return Capability(self.key, CapabilityStatus.AVAILABLE, "test")

        def run(self, context, token):
            if context.project_id == other:
                return []
            if context.plan:
                occt._compute_batch(context, token, "snapshot", [], include_scan=False)
                path = f"runs/{context.run_id}/artifacts/geometric_results.json"
                (context.project_dir / path).parent.mkdir(parents=True, exist_ok=True)
                (context.project_dir / path).write_text('{"results":[]}', encoding="utf-8")
                return [ArtifactRecord("geometry", "geometric_results", path, "application/json", "now")]
            try:
                occt._compute_batch(context, token, "snapshot", [], include_scan=False)
                state.between.set()
                assert state.release.wait(5)
                occt._compute_batch(context, token, "snapshot", [], include_scan=False)
            finally:
                state.unwinding.set()
                assert state.release.wait(5)
            return []

    registry = AnalyzerRegistry()
    registry.register(Analyzer())
    manager = state.manager = JobManager(workspace, registry, DFMConfig(max_concurrent_runs=1))
    try:
        yield state
    finally:
        state.acknowledge.set()
        state.release.set()
        state.worker.exited.set()
        manager.shutdown()


def test_wait_for_worker_then_executor_before_showing_cancelled(rig):
    m, p = rig.manager, rig.project
    r = m.start(p, "test").run_id
    assert rig.first.wait(3)
    assert m.measurement_status(p, r) == "measuring"
    assert m.cancel_measurement(rig.other, r) == "inactive"
    assert m.cancel_measurement(p, r) == m.cancel_measurement(p, r) == "cancelling"
    assert rig.cancel.wait(2)
    blocked = m.start(rig.other, "test")
    assert blocked.status is RunStatus.BLOCKED
    assert m.active_run_ids() == [(p, r)]
    assert m.cancel_measurement(rig.other, blocked.run_id) == "inactive"
    rig.acknowledge.set()
    assert rig.unwinding.wait(2)
    assert m.status(p, r).status is RunStatus.RUNNING
    assert m.measurement_status(p, r) == "cancelling"
    assert m.active_run_ids() == [(p, r)]
    rig.release.set()
    eventually(lambda: m.measurement_status(p, r) == "cancelled")
    assert not m.active_run_ids() and r not in m._tokens and r not in m._listeners
    assert not rig.worker.terminated.is_set()
    following = m.start(rig.other, "test")
    eventually(lambda: m.status(rig.other, following.run_id).status is RunStatus.SUCCEEDED)
    assert m.cancel_measurement(rig.other, following.run_id) == "inactive"


def test_stop_between_batches_neither_submits_nor_closes_worker(rig, monkeypatch):
    monkeypatch.setattr(process, "_MEASUREMENT_STOP_GRACE", 0)
    rig.two_batches = True
    m, p = rig.manager, rig.project
    r = m.start(p, "test").run_id
    assert rig.between.wait(3)
    assert m.cancel_measurement(p, r) == "cancelling"
    rig.release.set()
    eventually(lambda: m.measurement_status(p, r) == "cancelled")
    assert len(rig.batches) == 1
    assert not rig.cancel.is_set() and not rig.worker.terminated.is_set()


def test_poll_defers_during_scheduling_without_changing_the_run(rig):
    from concurrent.futures import ThreadPoolExecutor

    m, p = rig.manager, rig.project
    run = m.start(p, "test").run_id
    assert rig.first.wait(5)
    with ThreadPoolExecutor() as pool:
        with m._lock:
            assert pool.submit(m.measurement_status, p, run).result(timeout=2) == "unconfirmed"
    assert m.measurement_status(p, run) == "measuring"
    assert not rig.cancel.is_set()
    rig.acknowledge.set()
    rig.release.set()


@pytest.mark.parametrize("stop_during", ["findings", "evaluation"])
def test_stop_during_batch_refresh_skips_remaining_work(rig, monkeypatch, stop_during):
    rig.two_batches = True
    m, p = rig.manager, rig.project
    fragment = PlanFragmentRecord("ready", "s1", "d1", "caps", "a" * 64, [], [],
                                  [GeometricRequest("wall", ["G_THICKNESS"], {})])
    plan = PlanRecord("p1", "step", ["test"], "ready", "now", plan_fragments=[fragment])
    stages = []

    def track(stage, operation):
        def tracked(*args, **kwargs):
            if stage == stop_during:
                rig.between.set()
                assert rig.release.wait(5)
            result = operation(*args, **kwargs)
            stages.append(stage)
            return result
        return tracked

    monkeypatch.setattr(jobs, "materialize_evaluated_findings", track("findings", jobs.materialize_evaluated_findings))
    monkeypatch.setattr(m.evaluation_engine, "materialize", track("evaluation", m.evaluation_engine.materialize))
    monkeypatch.setattr(jobs, "materialize_viewer_manifest", lambda *args, **kwargs: stages.append("viewer"))
    r = m.start(p, "test", plan=plan).run_id
    assert rig.between.wait(3)
    assert m.cancel_measurement(p, r) == "cancelling"
    assert m.active_run_ids() == [(p, r)]
    rig.release.set()
    eventually(lambda: m.measurement_status(p, r) == "cancelled")
    assert stages == (["findings"] if stop_during == "findings" else ["findings", "evaluation"])
    assert len(rig.batches) == 1 and not rig.cancel.is_set()
    assert not m.status(p, r).completed_fragment_refs and not m.active_run_ids()


def test_stuck_cancel_wakes_rpc_and_waits_for_original_process_exit(rig, monkeypatch):
    monkeypatch.setattr(process, "_MEASUREMENT_STOP_GRACE", .25)
    rig.hang = True
    m, p = rig.manager, rig.project
    r = m.start(p, "test").run_id
    assert rig.first.wait(3)
    assert m.cancel_measurement(p, r) == "cancelling"
    assert rig.cancel.wait(2)
    assert rig.worker.terminated.wait(2)
    assert rig.session._closed.is_set() and not rig.session._pending
    assert not rig.pool._projects[rig.other].session.terminated.is_set()
    assert p not in rig.pool._projects
    # A late Worker reply cannot release the slot during process teardown.
    m._tokens[r].measurement_job.observe({"job_id": "job_1", "status": "cancelled"})
    assert not rig.unwinding.is_set() and m.active_run_ids() == [(p, r)]
    rig.release.set()
    rig.worker.exited.set()
    eventually(lambda: m.measurement_status(p, r) == "cancelled")
    assert not m.active_run_ids()


@pytest.mark.parametrize("replacement", [True, False])
def test_changed_session_or_another_job_cannot_be_closed(rig, monkeypatch, replacement):
    monkeypatch.setattr(process, "_MEASUREMENT_STOP_GRACE", .1)
    m, p = rig.manager, rig.project
    r = m.start(p, "test").run_id
    assert rig.first.wait(3)
    original = rig.pool._projects[p]
    other = process.ProjectGeometrySession(p, Worker(), active_job_ids={"job_1"})
    with rig.pool._lock:
        assert m.cancel_measurement(p, r) == "cancelling"
        if replacement:
            rig.pool._projects[p] = other
        else:
            original.active_job_ids.add("job_2")
    eventually(lambda: m.measurement_status(p, r) == "unconfirmed")
    assert m.active_run_ids() == [(p, r)]
    assert not rig.worker.terminated.is_set() and not other.session.terminated.is_set()
    rig.release.set()
    rig.acknowledge.set()
    eventually(lambda: m.measurement_status(p, r) == "cancelled")
    assert rig.pool._projects[p] is (other if replacement else original)
