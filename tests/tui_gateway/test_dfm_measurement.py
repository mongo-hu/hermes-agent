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
        run = SimpleNamespace(run_id="run-" + pid, status=SimpleNamespace(value="blocked" if blocked else "running"),
                              error={"code": "concurrency_limit"} if blocked else None)
        return SimpleNamespace(_read_projection=lambda fn: fn(SimpleNamespace(name="零件" + pid, runs=[run])))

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
