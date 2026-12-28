import io
import json
import threading
from queue import Queue
from types import SimpleNamespace

import pytest

from tools.dfm.errors import DFMError
from tools.dfm.runtime.process import GeometrySession, SESSION_CONTRACT


@pytest.mark.parametrize("code", ["invalid_brep", "unsupported_shape_structure"])
def test_geometry_failure_gives_repair_steps_only_for_invalid_brep(code):
    session = object.__new__(GeometrySession)
    session._job_event_lock = threading.Lock()
    session._job_events = {}
    session.call = lambda *_: {
        "status": "failed", "error": {"code": code, "detail": "a valid single solid is required"},
    }
    with pytest.raises(DFMError) as exc:
        session.wait_job("job", timeout_seconds=3, poll_interval_seconds=0)
    assert exc.value.code == code and exc.value.details["job_id"] == "job"
    if code == "invalid_brep":
        assert all(word in exc.value.message for word in ("CAD", "修复", "单个实体", "STEP"))
    else:
        assert exc.value.message == "a valid single solid is required"


def test_reader_coalesces_progress_without_executing_application_callbacks():
    session = object.__new__(GeometrySession)
    session._job_event_lock = threading.Lock()
    session._job_events = {"job": None}
    session._pending_lock = threading.Lock()
    waiter = Queue()
    session._pending = {1: waiter}
    session._closed = threading.Event()
    session._closed.set()
    messages = [
        {
            "jsonrpc": "2.0",
            "method": "job.event",
            "params": {"job_id": "job", "progress": {"percent": i}},
        }
        for i in range(1000)
    ]
    messages.append({
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"contract_version": SESSION_CONTRACT},
    })
    session._process = SimpleNamespace(
        stdout=io.StringIO("".join(json.dumps(m) + "\n" for m in messages))
    )
    session._read_responses()
    assert waiter.get_nowait()["id"] == 1
    assert len(session._job_events) == 1
    assert session._job_events["job"]["progress"]["percent"] == 999


def test_job_consumer_bounds_progress_and_always_delivers_terminal_state(monkeypatch):
    session = object.__new__(GeometrySession)
    session._job_event_lock = threading.Lock()
    session._job_events = {}
    tick = [0.0]
    count = [0]
    monkeypatch.setattr("tools.dfm.runtime.process.time.monotonic", lambda: tick[0])
    monkeypatch.setattr("tools.dfm.runtime.process.time.sleep", lambda duration: None)

    def call(method, params):
        count[0] += 1
        tick[0] += 0.01
        return {
            "status": "completed" if count[0] >= 1000 else "running",
            "progress": {"stage": "compute", "percent": count[0] // 10},
            "result": {"done": True},
        }

    session.call = call
    updates = []
    result = session.wait_job(
        "job", timeout_seconds=30, poll_interval_seconds=0, on_progress=updates.append
    )
    assert result == {"done": True}
    assert 2 <= len(updates) <= 22
    assert updates[-1]["status"] == "completed"
    assert session._job_events == {}


def test_application_callback_failure_is_reported_on_the_consumer_thread():
    session = object.__new__(GeometrySession)
    session._job_event_lock = threading.Lock()
    session._job_events = {}
    session.call = lambda *_args: {"status": "running", "progress": {"percent": 1}}
    thread = threading.get_ident()

    def progress(_status):
        assert threading.get_ident() == thread
        raise ValueError("state persistence failed")

    with pytest.raises(ValueError, match="state persistence failed"):
        session.wait_job(
            "job", timeout_seconds=5, poll_interval_seconds=0, on_progress=progress
        )
    assert session._job_events == {}


def test_progress_does_not_extend_absolute_job_budget_and_timeout_keeps_g_context(monkeypatch):
    from tools.dfm.errors import DFMError
    session = object.__new__(GeometrySession)
    session._job_event_lock = threading.Lock()
    session._job_events = {}
    clock = [0.0]
    calls = []
    monkeypatch.setattr("tools.dfm.runtime.process.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("tools.dfm.runtime.process.time.sleep", lambda duration: None)
    def call(method, params):
        calls.append(method)
        clock[0] += 2
        return {"status": "running", "progress": {"stage": "hole_core.measure", "percent": 0,
            "details": {"feature_id": "slot-7", "geometric_id": "G_SLOT_HEIGHT", "large_payload": [1] * 1000}}}
    session.call = call
    with pytest.raises(DFMError) as failure:
        session.wait_job("job", timeout_seconds=3, poll_interval_seconds=0, on_progress=lambda status: None)
    assert calls == ["jobs.status", "jobs.status", "jobs.cancel"]
    assert failure.value.details["timeout_seconds"] == 3
    assert "3-second task budget at hole_core.measure" in failure.value.message
    assert failure.value.details["progress"]["details"] == {"feature_id": "slot-7", "geometric_id": "G_SLOT_HEIGHT"}


def test_unbounded_metric_job_can_finish_after_many_hours_without_cancellation(monkeypatch):
    session = object.__new__(GeometrySession)
    session._job_event_lock = threading.Lock()
    session._job_events = {}
    clock, calls = [0.0], []
    monkeypatch.setattr("tools.dfm.runtime.process.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("tools.dfm.runtime.process.time.sleep", lambda duration: None)

    def call(method, params):
        calls.append(method)
        clock[0] += 7200
        return {"status": "completed" if len(calls) == 3 else "running",
                "progress": {"stage": "thin_steel.sections", "percent": 70},
                "result": {"done": True}}

    session.call = call
    assert session.wait_job("job", timeout_seconds=None, poll_interval_seconds=0) == {"done": True}
    assert calls == ["jobs.status"] * 3
    assert session._job_events == {}


def test_unbounded_metric_wait_retries_transient_status_timeout(monkeypatch):
    from tools.dfm.errors import DFMError
    session = object.__new__(GeometrySession)
    session._job_event_lock = threading.Lock()
    session._job_events = {}
    calls = []
    monkeypatch.setattr("tools.dfm.runtime.process.time.sleep", lambda duration: None)

    def call(method, params):
        calls.append(method)
        if len(calls) == 1:
            raise DFMError("geometry_request_timeout", "Status response delayed.")
        return {"status": "completed", "result": {"done": True}}

    session.call = call
    assert session.wait_job("job", timeout_seconds=None, poll_interval_seconds=0) == {"done": True}
    assert calls == ["jobs.status", "jobs.status"]


@pytest.mark.parametrize("method, expected_timeout", [
    ("geometrics.compute", None), ("fields.prepare", None), ("features.discover", 3600),
])
def test_pool_wait_policy_follows_the_submitted_method(method, expected_timeout):
    from tools.dfm.runtime.process import GeometrySessionPool, ProjectGeometrySession
    pool = object.__new__(GeometrySessionPool)
    pool.job_timeout_seconds, pool.poll_interval_seconds = 3600, .01

    class Session:
        capability = {"optional_job_methods": []}

        def call(self, actual_method, params):
            assert actual_method == method
            return {"job_id": "job"}

        def wait_job(self, job_id, **kwargs):
            assert kwargs["timeout_seconds"] == expected_timeout
            return {"snapshot_id": "snapshot"}

    owned = ProjectGeometrySession("project", Session())
    pool.acquire = lambda project_id: owned
    pool._call(owned, method, {"snapshot_id": "snapshot"})
    assert pool.wait_job("project", "job")["snapshot_id"] == "snapshot"
    assert not owned.metric_job_ids


def test_unbounded_metric_wait_still_honors_user_cancellation():
    from tools.dfm.errors import DFMError
    session = object.__new__(GeometrySession)
    session._job_event_lock = threading.Lock()
    session._job_events = {}
    calls = []

    def call(method, params):
        calls.append(method)
        return {"status": "cancelled"}

    session.call = call
    with pytest.raises(DFMError) as error:
        session.wait_job("job", timeout_seconds=None, poll_interval_seconds=0,
                         cancellation=SimpleNamespace(is_cancelled=True))
    assert error.value.code == "run_cancelled"
    assert calls == ["jobs.cancel", "jobs.status"]


def test_pool_keeps_diagnostic_logging_when_application_progress_is_supplied(caplog):
    from tools.dfm.runtime.process import GeometrySessionPool, ProjectGeometrySession
    pool = object.__new__(GeometrySessionPool)
    pool.job_timeout_seconds = 3600
    pool.poll_interval_seconds = 0.01
    class Session:
        def wait_job(self, job_id, **kwargs):
            assert kwargs["timeout_seconds"] == 3600
            kwargs["on_progress"]({"status": "running", "progress": {"stage": "hole_core.measure",
                "percent": 0, "details": {"feature_id": "slot-7", "geometric_id": "G_SLOT_HEIGHT"}}})
            return {"snapshot_id": "snapshot"}
    owned = ProjectGeometrySession("project", Session())
    pool.acquire = lambda project_id: owned
    updates = []
    caplog.set_level("INFO", logger="tools.dfm.runtime.process")
    pool.wait_job("project", "job", on_progress=updates.append)
    assert len(updates) == 1
    assert "feature=slot-7 geometric=G_SLOT_HEIGHT" in caplog.text


def test_internal_phase_changes_are_logged_without_waiting_for_the_heartbeat(caplog, monkeypatch):
    from tools.dfm.runtime import process as module
    clock = iter((0.0, 1.0, 2.0))
    monkeypatch.setattr(module.time, "monotonic", lambda: next(clock))
    caplog.set_level("INFO", logger="tools.dfm.runtime.process")
    report = module.GeometrySessionPool._job_logger("project", "geometrics.compute")
    for phase in ("boundary_exclusion", "local_transition_measurement"):
        report({"status": "running", "progress": {"stage": "main_wall_field", "percent": 50,
                "details": {"phase": phase, "feature_id": "wall"}}})
    assert "phase=boundary_exclusion" in caplog.text
    assert "phase=local_transition_measurement" in caplog.text
    assert "elapsed=2.0s" in caplog.text


def test_model_open_uses_declared_async_job_budget_and_releases_activity():
    from tools.dfm.runtime.process import GeometrySessionPool, ProjectGeometrySession
    pool = object.__new__(GeometrySessionPool)
    pool.job_timeout_seconds = 3600
    pool.poll_interval_seconds = 0.01
    class Session:
        capability = {"optional_job_methods": ["snapshots.open"]}
        def call(self, method, params, **kwargs):
            assert method == "snapshots.open" and kwargs == {"as_job": True}
            return {"job_id": "load"}
        def wait_job(self, job_id, **kwargs):
            assert job_id in owned.active_job_ids
            assert kwargs["timeout_seconds"] == 3600
            return {"snapshot_id": "loaded"}
    owned = ProjectGeometrySession("project", Session())
    assert pool._open_worker_snapshot(owned, {}) == {"snapshot_id": "loaded"}
    assert not owned.active_job_ids


def test_thin_steel_logging_includes_current_face_pair(caplog):
    from tools.dfm.runtime.process import GeometrySessionPool
    caplog.set_level("INFO", logger="tools.dfm.runtime.process")
    report = GeometrySessionPool._job_logger("project", "geometrics.compute")
    report({"status": "running", "progress": {"stage": "thin_steel.sections", "percent": 0,
        "details": {"candidate_pairs":1200, "pair_index":7,
                    "side_a_face_index":3,"side_b_face_index":6}}})
    assert "pairs=7/1200 faces=3,6" in caplog.text
