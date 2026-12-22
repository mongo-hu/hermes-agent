"""Only the desktop session bound to the actual measurement can stop it."""

from types import SimpleNamespace

import pytest


@pytest.fixture
def desk(tmp_path, monkeypatch):
    import threading
    from tools import dfm_tool
    from tools.dfm import service
    from tui_gateway import server

    def session(key):
        return dict(source="desktop", session_key=key, history_lock=threading.Lock(), profile_home=tmp_path)

    sessions = {"first": session("A"), "second": session("B")}
    projects = {"A": "P", "B": "Q"}
    calls = []

    def project_store(pid):
        blocked = pid == "Q"
        run = SimpleNamespace(run_id="run-" + pid, stage="starting", status=SimpleNamespace(value="blocked" if blocked else "running"),
                              error={"code": "concurrency_limit"} if blocked else None)
        return SimpleNamespace(_read_projection=lambda fn, **kw: fn(SimpleNamespace(name="零件" + pid, runs=[run])))

    jobs = SimpleNamespace(active_run_ids=lambda: [("P", "run-P")],
                           measurement_status=lambda p, r: "measuring" if p == "P" else "inactive",
                           cancel_measurement=lambda p, r: calls.append((p, r)) or "cancelling")
    monkeypatch.setattr(server, "_sessions", sessions)
    monkeypatch.setattr(dfm_tool, "_session_projects", projects)
    monkeypatch.setitem(service._SERVICES, tmp_path.resolve(), SimpleNamespace(jobs=jobs, _store=project_store))

    def query(action, **kwargs):
        return server._methods["dfm.measurement." + action](1, {"session_id": "first", **kwargs})

    return sessions, jobs, calls, query


def test_desktop_measurement_control(desk):
    sessions, jobs, calls, query = desk
    assert query("status")["result"]["status"] == "measuring"
    target = dict(project_id="P", run_id="run-P", expected_session_key="A")
    assert query("cancel", **target)["result"]["status"] == "cancelling"
    assert calls == [("P", "run-P")]
    assert sessions["first"]["_dfm_stopped"] and not sessions["second"].get("_dfm_stopped")


def test_poll_follows_only_a_live_launch(desk):
    _, jobs, calls, query = desk
    jobs.measurement_status = lambda p, r: "inactive"
    assert query("status")["result"]["status"] == "unconfirmed"
    jobs.active_run_ids = lambda: []
    assert query("status")["result"]["status"] == "inactive"
    assert not calls


def test_status_defers_during_project_write_but_cancel_rechecks_committed_run(desk, tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from tools.dfm import service
    from tools.dfm.project.manifest import ManifestStore

    _, _, calls, query = desk
    store = ManifestStore(tmp_path)
    run = SimpleNamespace(run_id="new", status=SimpleNamespace(value="running"), stage="starting")
    monkeypatch.setattr(store, "_projection_state_unlocked", lambda: SimpleNamespace(manifest=SimpleNamespace(runs=[run])))
    monkeypatch.setattr(service._SERVICES[tmp_path.resolve()], "_store", lambda pid: store)
    started = threading.Event()

    def cancel():
        started.set()
        return query("cancel", project_id="P", run_id="run-P")

    with ThreadPoolExecutor() as pool:
        with store._lock:
            status = pool.submit(query, "status").result(timeout=2)["result"]
            assert status["status"] == "unconfirmed" and not status["run_id"]
            pending = pool.submit(cancel)
            assert started.wait(2)
        assert "error" in pending.result(timeout=2)
    assert not calls


def test_blocker_lookup_defers_busy_scheduler_and_keeps_a_name_during_owner_write(desk, tmp_path, monkeypatch):
    from tools.dfm import service

    _, jobs, calls, query = desk
    svc = service._SERVICES[tmp_path.resolve()]
    store = svc._store
    busy = SimpleNamespace(_read_projection=lambda fn, *, blocking: None if not blocking else pytest.fail())
    monkeypatch.setattr(svc, "_store", lambda pid: busy if pid == "P" else store(pid))
    assert query("status", session_id="second")["result"]["blocker"]["name"] == "P"
    jobs.measurement_status = lambda p, r: "unconfirmed"
    jobs.active_run_ids = lambda: pytest.fail("must not wait for a busy scheduler")
    assert query("status", session_id="second")["result"]["status"] == "unconfirmed"
    assert not calls


def test_concurrency_points_to_owner_without_cancelling_it(desk):
    sessions, jobs, calls, query = desk
    blocked = query("status", session_id="second")["result"]
    assert blocked["status"] == "blocked"
    assert blocked["blocker"] == dict(name="零件P", project_id="P", run_id="run-P",
                                      session_key="A", measuring=True)
    assert "error" in query("cancel", session_id="second", project_id="P", run_id="run-P")
    jobs.active_run_ids = lambda: []
    assert "blocker" not in query("status", session_id="second")["result"]
    assert not calls


def test_stale_or_foreign_cancellation_is_denied(desk, tmp_path, monkeypatch):
    sessions, jobs, calls, query = desk
    target = dict(project_id="P", run_id="run-P")
    for bad in ({"project_id": "Q"}, {"run_id": "old"}, {"expected_session_key": "B"}):
        assert "error" in query("cancel", **{**target, **bad})
    for bad in ({"source": "tui"}, {"profile_home": tmp_path / "other"}):
        with monkeypatch.context() as scoped:
            for key, value in bad.items():
                scoped.setitem(sessions["first"], key, value)
            assert "error" in query("cancel", **target)
    assert not calls
