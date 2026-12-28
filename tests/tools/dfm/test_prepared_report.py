"""One waiting renderer, one authenticated response, one existing deadline."""
from concurrent.futures import Future
from dataclasses import replace
import hmac
import json
from pathlib import Path
import subprocess
from threading import Event
import time
from types import SimpleNamespace

import pytest

from tests.tools.dfm.test_report_input import managed_case, report_case
from tests.tools.dfm.test_fact_interpretation import _facts, _running, _service, content
from tests.tools.dfm.test_report_preview import _owned
from tools.dfm.analyzers.base import CancellationToken
from tools.dfm.contracts import RunStatus
from tools.dfm.errors import DFMError
from tools.dfm.reporting import fact_runtime
from tools.dfm.reporting.fact_interpretation import CONTENT_VERSION
from tools.dfm.runtime import jobs
from tools.dfm.reporting.bounded_process import BoundedProcessCancelled


@pytest.fixture(autouse=True)
def capacity(monkeypatch):
    sample = SimpleNamespace(available=8 * 1024**3)
    monkeypatch.setattr(jobs.psutil, "virtual_memory", lambda: sample)
    return sample


@pytest.mark.parametrize("already_preparing", [False, True])
def test_memory_pressure_skips_or_releases_only_preparation(managed_case, monkeypatch, capacity, already_preparing):
    pressure, released = Event(), Event()
    attempts = []

    def sample():
        if capacity.available < jobs._PREPARATION_RESERVE:
            pressure.set()
        return capacity

    monkeypatch.setattr(jobs.psutil, "virtual_memory", sample)

    def builder(project, run, source, **kw):
        pending = kw.get("pending_ai")
        if pending:
            attempts.append(("prepare", kw["deadline"]))
            capacity.available = 1024**3
            try:
                pending(False, None)
            except DFMError as exc:
                if exc.code == "run_cancelled":
                    released.set()
                raise
            raise AssertionError("Preparation was not released")
        if "interpretation" in kw:
            attempts.append(("cold", kw["deadline"]))
        return _facts(project, run, source, **kw)

    manager, store, project, run_id, worker, _ = _running(managed_case, monkeypatch, builder=builder, budget=12)
    deadline = manager._report_ai_windows[project, run_id]["deadline"]
    if not already_preparing:
        capacity.available = 1024**3
    context = manager.report_interpretation_context(project, run_id)
    assert pressure.wait(4)
    if already_preparing:
        assert released.wait(4)
    assert manager.submit_report_interpretation(project, run_id, content(context["context"]))
    worker.join(5)
    expected = [("prepare", deadline)] if already_preparing else []
    assert attempts == expected + [("cold", deadline)]
    assert not worker.is_alive() and store.load_run(run_id).status is RunStatus.SUCCEEDED


@pytest.mark.parametrize("failure", ["timeout", "length", "truncated", "changed", "key", "none"])
def test_receive_only_the_complete_response(tmp_path, failure):
    key = b"k" * 32
    data = b'{"status":"generated"}'
    length = len(data).to_bytes(8, "big")
    packet = length + hmac.digest(key, length, "sha256") + hmac.digest(key, data, "sha256") + data
    if failure == "length":
        packet = b"\xff" * 8 + packet[8:]
    if failure == "truncated":
        packet = packet[:-1]
    if failure == "changed":
        packet = packet[:-2] + b"  "
    if failure == "key":
        key = b"x" * 32
    if failure != "timeout":
        (tmp_path / ".interpretation").write_bytes(packet)
    if failure == "none":
        assert fact_runtime._read_submission(tmp_path, key.hex(), 1) == json.loads(data)
        return
    with pytest.raises(DFMError) as exc:
        fact_runtime._read_submission(tmp_path, key.hex(), .02)
    assert exc.value.code == ("report_fact_timeout" if failure == "timeout" else "report_candidate_invalid")


@pytest.mark.parametrize("stop", ["cancel", "replace_failed", "none"])
def test_prepare_transfers_once_and_rechecks_source_before_preview(managed_case, monkeypatch, stop):
    _, store, _, run, source = _owned(managed_case)
    checks, previews, commits, folders = [], [], [], []
    validated = SimpleNamespace(recheck=lambda *args: checks.append(args))
    token = CancellationToken()
    submitted = {"status": "generated"}

    def pending(ready, publish):
        if not ready:
            return None
        if publish:
            if stop == "cancel":
                token.cancel()
            if stop == "replace_failed":
                raise OSError("atomic publish failed")
            publish()
            commits.append(True)
        return submitted

    def launch(argv, *, input, timeout, cancelled, on_tick):
        request = json.loads(input)
        assert request["prepare_ai"] and "interpretation" not in request
        output = Path(request["output_dir"])
        folders.append(output)
        on_tick()
        assert len(checks) == 1 and not commits
        # Stage the preview marker only after the candidate has a response.
        output.mkdir(parents=True)
        (output / ".prepared").touch()
        on_tick()
        assert len(checks) == 2
        if stop != "none":
            assert cancelled() and not commits and not (output / ".interpretation").exists()
            raise BoundedProcessCancelled()
        assert commits == [True] and not cancelled()
        assert fact_runtime._read_submission(output, request["submission_key"], 1) == submitted
        html = b"<!doctype html><html>verified</html>"
        (output / "report.html").write_bytes(html)
        plan = output / "page_plan.json"
        plan.write_bytes(b'{"pages":[1]}')
        fact_runtime.report_preview.emit(store.project_dir, output, source, "ai",
                                        request["preview_key"], html, plan, [], set())
        on_tick()
        assert len(previews) == 1 and previews[0].kind == "ai" and len(commits) == 1
        (output / "report.pdf").write_bytes(b"%PDF-1.7")
        result = dict(html=str(output/"report.html"), pdf=str(output/"report.pdf"),
                      page_plan=str(plan), resources=[])
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(result), stderr="")

    monkeypatch.setattr(fact_runtime, "run_bounded", launch)

    def generate():
        return fact_runtime.generate_fact_candidate(
            store.project_dir, run, source, deadline=time.monotonic() + 30,
            cancellation=token, validated=validated, base_document=source,
            pending_ai=pending, on_preview=lambda row: previews.append(row) or True)
    if stop == "none":
        assert {item.kind for item in generate()} == set(fact_runtime.FACT_KINDS.values())
    else:
        with pytest.raises((DFMError, OSError)):
            generate()
        assert not commits and not previews
    assert not list(folders[0].glob(".*"))


def test_cancelled_report_rejects_late_context_and_listener_before_and_after_cleanup(managed_case, monkeypatch):
    manager, store, project, run_id, worker, token = _running(managed_case, monkeypatch, budget=12)
    key = manager._report_job_key(run_id)

    def listener(run):
        pytest.fail("Late listener received a report")

    # Hold the scheduler lock so the cancelled window is still present even if
    # the waiting report thread has already observed the cancelled token.
    with manager._lock:
        context = manager.report_interpretation_context(project, run_id)
        reply = content(context["context"])
        token.cancel()
        assert manager.report_interpretation_context(project, run_id) is None
        assert not manager.submit_report_interpretation(project, run_id, reply, on_update=listener)
        assert key not in manager._listeners
    worker.join(4)
    assert not worker.is_alive()
    assert store.load_run(run_id).status is RunStatus.CANCELLED
    assert not manager.submit_report_interpretation(project, run_id, reply, on_update=listener)
    assert key not in manager._listeners


def test_interpretation_crossing_deadline_does_not_claim_submission_or_listener(managed_case, monkeypatch):
    manager, store, project, run_id, worker, _ = _running(managed_case, monkeypatch, budget=12)
    validate = jobs.validate_interpretation
    window = manager._report_ai_windows[project, run_id]

    def delayed(*args, **kwargs):
        response = validate(*args, **kwargs)
        monkeypatch.setattr(jobs, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + 20))
        return response

    monkeypatch.setattr(jobs, "validate_interpretation", delayed)
    with manager._lock:
        context = manager.report_interpretation_context(project, run_id)
        assert not manager.submit_report_interpretation(
            project, run_id, content(context["context"]), on_update=lambda row: None)
        assert window["submission"] is None
        assert manager._report_job_key(run_id) not in manager._listeners
        window["wake"].set()
    worker.join(4)
    assert not worker.is_alive()
    run = store.load_run(run_id)
    assert run.status is RunStatus.SUCCEEDED
    final, = [item for item in run.artifacts if item.kind == "report_html"]
    assert (store.project_dir / final.relative_path).read_bytes() == b"<html>timeout</html>"


def test_fact_document_io_error_closes_window_without_model_fallback(managed_case, monkeypatch):
    manager, store, project, run_id, worker, _ = _running(managed_case, monkeypatch, budget=12)
    document = manager._report_ai_windows[project, run_id]["document"]
    validate = manager._validate_artifact

    def unavailable(directory, record, **options):
        if record == document:
            raise PermissionError("Cannot read document")
        return validate(directory, record, **options)

    monkeypatch.setattr(manager, "_validate_artifact", unavailable)
    with pytest.raises(DFMError) as exc:
        manager.report_interpretation_context(project, run_id)
    assert exc.value.code == "report_candidate_invalid"
    worker.join(4)
    run = store.load_run(run_id)
    assert run.status is RunStatus.FAILED and run.error["code"] == "report_candidate_invalid"
    assert not any(row.kind == "report_html" for row in run.artifacts)


def test_preparation_failure_after_response_falls_back_to_cold_with_same_deadline(managed_case, monkeypatch):
    started, release = Event(), Event()
    attempts = []

    def builder(project, run, source, **kwargs):
        if "pending_ai" in kwargs:
            started.set()
            assert release.wait(5)
            attempts.append(("prepare", kwargs["deadline"]))
            raise DFMError("report_fact_failed", "preparation failed")
        if "interpretation" in kwargs:
            attempts.append(("cold", kwargs["deadline"]))
        return _facts(project, run, source, **kwargs)

    manager, store, project, run_id, worker, _ = _running(managed_case, monkeypatch, builder=builder, budget=12)
    service = _service(manager)
    context = service._report_context(project, run_id)
    try:
        assert started.wait(4)
        service._render_html(project, run_id, content(context["interpretation_context"]))
    finally:
        release.set()
    worker.join(5)
    assert [role for role, _ in attempts] == ["prepare", "cold"]
    assert attempts[0][1] == attempts[1][1]
    assert store.load_run(run_id).status is RunStatus.SUCCEEDED
    assert (project, run_id) not in manager._report_ai_windows


def _measurement(manager, project, run_id, monkeypatch):
    """An active measurement with the production completion callback."""
    measurement_id = "run_other_measurement"
    status = manager.status
    other = replace(status(project, run_id), run_id=measurement_id, status=RunStatus.SUCCEEDED)
    monkeypatch.setattr(manager, "status",
                        lambda p, r: other if (p, r) == (project, measurement_id) else status(p, r))
    future = Future()
    with manager._lock:
        manager._owners[measurement_id] = (project, measurement_id)
        manager._futures[measurement_id] = future
        future.add_done_callback(lambda done: manager._execution_finished(
            project, measurement_id, None, CancellationToken(), done))
    return future


@pytest.mark.parametrize("preempted", [False, True])
def test_deferred_preparation_restarts_only_after_measurement_exit(managed_case, monkeypatch, preempted):
    attempted, resume, deferred, warmed = Event(), Event(), Event(), Event()
    deadlines = []

    def builder(project, run, source, **kw):
        pending = kw.get("pending_ai")
        if pending is None:
            return _facts(project, run, source, **kw)
        deadlines.append(kw["deadline"])
        if preempted and len(deadlines) == 1:
            attempted.set()
            assert resume.wait(4)
            pending(False, None)
            raise AssertionError("A concurrent measurement must win")
        warmed.set()
        assert kw["cancellation"]._event.wait(5)
        kw["cancellation"].raise_if_cancelled()

    manager, store, project, run_id, worker, _ = _running(managed_case, monkeypatch, builder=builder, budget=12)
    current = manager.active_measurement_ids
    lookups = []

    def active():
        rows = current()
        if rows:
            lookups.append(True)
            deferred.set()
        return rows

    monkeypatch.setattr(manager, "active_measurement_ids", active)
    if preempted:
        assert manager.report_interpretation_context(project, run_id)
        assert attempted.wait(4)
    future = _measurement(manager, project, run_id, monkeypatch)
    try:
        if not preempted:
            assert manager.report_interpretation_context(project, run_id)
        resume.set()
        assert deferred.wait(4)
        with manager._lock:
            window = manager._report_ai_windows[project, run_id]
            deadline = window["deadline"]
            assert window["wait_for_measurement"]
        # The existing deadline ticks must not poll measurement state.
        assert not warmed.wait(.25)
        assert len(lookups) == 1
        future.set_result(None)
        assert warmed.wait(4)
        assert deadlines == [deadline] * (2 if preempted else 1)
        assert manager.submit_report_interpretation(project, run_id, {
            "schema_version": CONTENT_VERSION, "status": "failed"})
    finally:
        resume.set()
        if not future.done():
            future.set_result(None)
        worker.join(3)
    assert store.load_run(run_id).status is RunStatus.SUCCEEDED
    assert not worker.is_alive()


def test_response_before_measurement_exit_does_not_wait_for_preparation(managed_case, monkeypatch):
    deferred = Event()
    attempts = []

    def builder(project, run, source, **kw):
        if "pending_ai" in kw or "interpretation" in kw:
            attempts.append("pending" if "pending_ai" in kw else "cold")
        return _facts(project, run, source, **kw)

    manager, store, project, run_id, worker, _ = _running(managed_case, monkeypatch, builder=builder, budget=12)
    current = manager.active_measurement_ids

    def active():
        rows = current()
        if rows:
            deferred.set()
        return rows

    monkeypatch.setattr(manager, "active_measurement_ids", active)
    future = _measurement(manager, project, run_id, monkeypatch)
    try:
        context = manager.report_interpretation_context(project, run_id)
        assert deferred.wait(4)
        assert manager.submit_report_interpretation(project, run_id, content(context["context"]))
        worker.join(4)
        assert not worker.is_alive()
        assert attempts == ["cold"] and not future.done()
    finally:
        future.set_result(None)
    assert store.load_run(run_id).status is RunStatus.SUCCEEDED


@pytest.mark.parametrize("reason", ["timeout", "cancel", "failed"])
def test_prepared_exit_is_supervised_outside_lock_before_fallback(managed_case, monkeypatch, reason):
    entered, stopped = Event(), Event()
    observed = []

    def builder(project, run, source, **kw):
        if "pending_ai" not in kw:
            return _facts(project, run, source, **kw)
        entered.set()
        token = kw["cancellation"]
        assert token._event.wait(5)
        # The owning report must permit the renderer to take this lock on exit.
        with manager._lock:
            observed.append((project_id, run_id) not in manager._report_ai_windows)
        stopped.set()
        token.raise_if_cancelled()

    manager, store, project_id, run_id, worker, _ = _running(managed_case, monkeypatch, builder=builder, budget=12)
    resolve = manager._resolve_fact_fallback

    def fallback(*args, **kw):
        observed.append(stopped.is_set())
        return resolve(*args, **kw)

    monkeypatch.setattr(manager, "_resolve_fact_fallback", fallback)
    assert manager.report_interpretation_context(project_id, run_id)
    assert entered.wait(4)
    if reason == "timeout":
        with manager._lock:
            monotonic = time.monotonic
            monkeypatch.setattr(jobs, "time", SimpleNamespace(monotonic=lambda: monotonic() + 20))
            manager._report_ai_windows[project_id, run_id]["wake"].set()
    elif reason == "cancel":
        manager.cancel(project_id, run_id)
    else:
        assert manager.submit_report_interpretation(project_id, run_id, {
            "schema_version": CONTENT_VERSION, "status": "failed"})
    worker.join(4)
    assert not worker.is_alive() and stopped.is_set()
    assert observed == ([True] if reason == "cancel" else [True, True])
    assert (project_id, run_id) not in manager._report_ai_windows
    run = store.load_run(run_id)
    assert run.status is (RunStatus.CANCELLED if reason == "cancel" else RunStatus.SUCCEEDED)
    if reason != "cancel":
        final, = [row for row in run.artifacts if row.kind == "report_html"]
        assert (store.project_dir / final.relative_path).read_bytes() == f"<html>{reason}</html>".encode()


def test_unresponsive_preparation_does_not_keep_window_open(managed_case, monkeypatch, caplog):
    entered, release, done = Event(), Event(), Event()

    def builder(project, run, source, **kw):
        if "pending_ai" not in kw:
            return _facts(project, run, source, **kw)
        entered.set()
        assert release.wait(5)
        done.set()
        kw["cancellation"].raise_if_cancelled()

    monkeypatch.setattr(jobs, "_PREPARE_REAP_SECONDS", .03)
    manager, store, project, run_id, worker, _ = _running(managed_case, monkeypatch, builder=builder, budget=12)
    try:
        assert manager.report_interpretation_context(project, run_id)
        assert entered.wait(4)
        assert manager.submit_report_interpretation(project, run_id, {
            "schema_version": CONTENT_VERSION, "status": "failed"})
        worker.join(2)
        assert not worker.is_alive() and not done.is_set()
        assert "still exiting after bounded cancellation" in caplog.text
        assert not manager.submit_report_interpretation(project, run_id, {})
        assert store.load_run(run_id).status is RunStatus.SUCCEEDED
    finally:
        release.set()
        assert done.wait(3)


def test_occupied_message_cannot_skip_other_cleanup(tmp_path, monkeypatch, caplog):
    tmp_path = tmp_path / "candidate"
    tmp_path.mkdir()
    messages = (".interpretation", ".interpretation.tmp", ".prepared",
                ".checked-preview.json", ".checked-preview.json.tmp")
    for name in messages + ("report.html",):
        (tmp_path / name).write_bytes(b"preserve")
    unlink = Path.unlink

    def occupied(path, **kwargs):
        if path.name == ".interpretation":
            raise PermissionError("busy")
        return unlink(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", occupied)
        fact_runtime._clear_handoff_files(tmp_path, prepared=True, preview=True)
    assert sorted(p.name for p in tmp_path.iterdir()) == [".interpretation", "report.html"]
    assert "PermissionError" in caplog.text


def test_preparation_losing_priority_during_source_check_does_not_spawn(managed_case, monkeypatch):
    _, store, _, run, source = _owned(managed_case)
    calls = []
    validated = SimpleNamespace(recheck=lambda *args: calls.append("validated"))

    def pending(ready, publish):
        assert not ready and publish is None
        calls.append("measurement")
        raise DFMError("run_cancelled", "Measurement started")

    def unexpected(*args, **kwargs):
        pytest.fail("Must not start a prepared renderer after yielding to measurement")

    monkeypatch.setattr(fact_runtime, "run_bounded", unexpected)
    with pytest.raises(DFMError) as exc:
        fact_runtime.generate_fact_candidate(store.project_dir, run, source, deadline=time.monotonic() + 30,
            cancellation=CancellationToken(), validated=validated, base_document=source, pending_ai=pending)
    assert exc.value.code == "run_cancelled"
    assert calls == ["validated", "measurement"]


def test_ordinary_preparation_failure_never_loops(managed_case, monkeypatch):
    failed, repeated = Event(), Event()
    deadlines = []

    def builder(project, run, source, **kw):
        if "pending_ai" in kw:
            deadlines.append(kw["deadline"])
            if failed.is_set():
                repeated.set()
            failed.set()
            raise DFMError("report_fact_failed", "Optional preparation unavailable")
        if "interpretation" in kw:
            deadlines.append(kw["deadline"])
        return _facts(project, run, source, **kw)

    manager, store, project, run_id, worker, _ = _running(managed_case, monkeypatch, builder=builder, budget=12)
    context = manager.report_interpretation_context(project, run_id)
    assert failed.wait(4) and not repeated.wait(.25)
    assert manager.submit_report_interpretation(project, run_id, content(context["context"]))
    worker.join(3)
    assert not worker.is_alive() and store.load_run(run_id).status is RunStatus.SUCCEEDED
    assert len(deadlines) == 2 and deadlines[0] == deadlines[1]
