from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event, Lock

import pytest

from tools.dfm import service as module
from tools.dfm.service import DFMService


def isolated_dispatch(operation):
    service = DFMService.__new__(DFMService)
    service._review_requests_lock = Lock()
    service._review_project_locks = {}
    service._review_requests = {}
    service._analysis_checked = operation
    return service


def test_identical_inflight_confirmation_runs_once_and_detaches_each_response(monkeypatch):
    entered, release, joined = Event(), Event(), Event()
    calls = []
    class JoinFuture(Future):
        def result(self, *args, **kwargs):
            joined.set()
            return super().result(*args, **kwargs)
    monkeypatch.setattr(module, "Future", JoinFuture)
    def operation(action, **params):
        calls.append(params)
        entered.set()
        assert release.wait(5)
        return {"revision": 2, "data": [1]}
    service = isolated_dispatch(operation)
    params = {"project_id": "part", "review_group_ids": ["b", "a"], "expected_snapshot_id": "snapshot", "expected_revision": 7}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(service.analysis, "confirm_discovery", **params)
        assert entered.wait(5)
        second = pool.submit(service.analysis, "confirm_discovery", **{**params, "review_group_ids": ["a", "b"], "expected_revision": 8})
        assert joined.wait(5)
        release.set()
        one, two = first.result(), second.result()
    assert len(calls) == 1
    one["data"].append(2)
    assert two["data"] == [1]
    assert not service._review_requests


def test_different_edits_serialize_per_project_but_not_between_projects():
    guard, release = Lock(), Event()
    both_entered = Event()
    active, maximum = {}, {}
    def operation(action, **params):
        key = params["project_id"]
        with guard:
            active[key] = active.get(key, 0) + 1
            maximum[key] = max(maximum.get(key, 0), active[key])
            if sum(active.values()) == 2:
                both_entered.set()
        assert release.wait(5)
        with guard:
            active[key] -= 1
        return {"ok": True}
    service = isolated_dispatch(operation)
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = [pool.submit(service.analysis, "confirm_discovery", project_id=project,
                             review_group_ids=[group]) for project, group in [("one", "a"), ("one", "b"), ("two", "a")]]
        assert both_entered.wait(5)
        release.set()
        assert all(task.result()["ok"] for task in tasks)
    assert maximum == {"one": 1, "two": 1}


def test_failed_edit_can_retry_and_completed_results_are_not_reused():
    calls = []
    def operation(action, **params):
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("save failed")
        return {"revision": len(calls)}
    service = isolated_dispatch(operation)
    with pytest.raises(ValueError):
        service.analysis("confirm_discovery", project_id="one")
    assert not service._review_requests
    assert service.analysis("confirm_discovery", project_id="one")["revision"] == 2
    assert service.analysis("confirm_discovery", project_id="one")["revision"] == 3


def test_reentrant_dispatch_keeps_the_outer_inflight_result():
    depth = []
    def operation(action, **params):
        if depth:
            return {"nested": True}
        depth.append(1)
        try:
            return {"outer": service.analysis(action, **params)}
        finally:
            depth.pop()
    service = isolated_dispatch(operation)
    assert service.analysis("confirm_discovery", project_id="one") == {"outer": {"nested": True}}
    assert not service._review_requests
