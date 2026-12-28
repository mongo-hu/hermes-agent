"""Only audited, owned documents become previews. Final commits stay complete."""
from copy import deepcopy
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest

from tests.tools.dfm.test_report_input import managed_case, report_case
from tests.tools.dfm.test_fact_report_jobs import _ready
from tests.tools.dfm.test_fact_interpretation import _facts, _running, _service, content
from tools.dfm.analyzers.base import CancellationToken
from tools.dfm.contracts import PlanRecord, RunStatus
from tools.dfm.errors import DFMError
from tools.dfm.reporting import fact_runtime, report_preview


def _mark(project, source, kind, key, output=None):
    if output is None:
        output = project / "runs" / source.run_id / "artifacts" / "report_candidates" / uuid4().hex
    output.mkdir(parents=True)
    html = b"<!doctype html><html>verified</html>"
    (output / "report.html").write_bytes(html)
    plan = output / "page_plan.json"
    plan.write_bytes(b'{"pages":[1]}')
    report_preview.emit(project, output, source, kind, key, html, plan, [], set())
    return output


def _subprocess(project, source, observe, *, fail=False, change=False):
    def launch(argv, *, input, timeout, cancelled, on_tick):
        request = json.loads(input)
        assert not cancelled() and timeout > 0
        output = _mark(project, source, "fact", request["preview_key"], Path(request["output_dir"]))
        on_tick()
        on_tick()
        observe(output)
        if fail:
            result = {"error": {"code": "report_generation_failed"}}
        else:
            if change:
                (output / "report.html").write_bytes(b"<html>different</html>")
            (output / "report.pdf").write_bytes(b"%PDF-1.7")
            result = dict(html=str(output/"report.html"), pdf=str(output/"report.pdf"),
                          page_plan=str(output/"page_plan.json"), resources=[])
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(result), stderr="")
    return launch


def _owned(case):
    manager, store, project, run_id = _ready(case)
    run = manager._replace_run(project, run_id, lambda item: replace(
        item, runtime_id=manager.runtime_id, owner_pid=os.getpid()))
    return manager, store, project, run, manager._fixed_report_input(run)


def test_early_open_does_not_change_registered_artifacts_or_allow_late_replacement(managed_case, monkeypatch):
    manager, store, project, run, source = _owned(managed_case)
    service = _service(manager)
    observed = []
    assert service.report_preview(project, run.run_id) is None

    def observe(folder):
        observed.append(service.report_preview(project, run.run_id))
        assert not (folder / "report.pdf").exists()
        assert all(item.kind != "report_fact_html" for item in store.load_run(run.run_id).artifacts)

    monkeypatch.setattr(fact_runtime, "run_bounded", _subprocess(store.project_dir, source, observe))
    manager._execute_report(project, run.run_id, None, CancellationToken())
    assert len(observed) == 1
    early = observed[0]
    assert early["state"] == "generating" and early["kind"] == "fact" and not early["retryable"]
    finished = store.load_run(run.run_id)
    assert finished.status is RunStatus.SUCCEEDED
    item, = [row for row in finished.artifacts if row.kind == "report_html"]
    assert item.sha256 == early["html_sha256"]
    assert Path(early["html_path"]) == store.project_dir / item.relative_path
    assert any(row.kind == "report_pdf" for row in finished.artifacts)
    assert service.report_preview(project, run.run_id) is None
    assert not (Path(early["html_path"]).parent / report_preview.MARKER).exists()


def test_open_preview_checks_every_html_block_without_file_digest(managed_case, monkeypatch):
    manager, store, project, run, source = _owned(managed_case)
    key = "11" * 32
    folder = _mark(store.project_dir, source, "fact", key)
    row = report_preview.receive(store.project_dir, folder, source, "fact", key)
    html = folder / "report.html"
    data = html.read_bytes() + b" " * (1024 * 1024) + b"A"
    html.write_bytes(data)
    row = replace(row, html_sha256=report_preview.hashlib.sha256(data).hexdigest())
    monkeypatch.delattr(report_preview.hashlib, "file_digest", raising=False)
    assert row.check(store.project_dir, source, verify=True) == html
    html.write_bytes(data[:-1] + b"B")
    with pytest.raises(DFMError) as exc:
        row.check(store.project_dir, source, verify=True)
    assert exc.value.code == "report_preview_invalid"


def test_same_size_tampering_stale_generation_and_cancellation(managed_case):
    manager, store, project, run, source = _owned(managed_case)
    key = "11" * 32
    folder = _mark(store.project_dir, source, "fact", key)
    row = report_preview.receive(store.project_dir, folder, source, "fact", key)
    with pytest.raises(DFMError):
        report_preview.receive(store.project_dir, folder, source, "fact", "22" * 32)
    with pytest.raises(DFMError):
        report_preview.receive(store.project_dir, folder, source, "ai", key)
    with pytest.raises(DFMError):
        replace(row, generation="..").check(store.project_dir, source, verify=True)
    token = CancellationToken()
    deadline = time.monotonic() + 20
    assert manager._show_preview(project, run, source, deadline, token, row)
    html = folder / "report.html"
    before = html.stat()
    html.write_bytes(html.read_bytes().replace(b"verified", b"replaced"))
    os.utime(html, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert manager.report_preview(project, run.run_id) is None
    manager.cancel(project, run.run_id)
    assert manager.report_preview(project, run.run_id, verify=False) is None
    with pytest.raises(DFMError):
        manager._show_preview(project, run, source, deadline, token, row)


def test_final_html_must_match_preview(managed_case, monkeypatch):
    manager, store, project, run, source = _owned(managed_case)
    monkeypatch.setattr(fact_runtime, "run_bounded",
                        _subprocess(store.project_dir, source, lambda output: None, change=True))
    manager._execute_report(project, run.run_id, None, CancellationToken())
    final = store.load_run(run.run_id)
    assert final.status is RunStatus.FAILED
    assert final.error["code"] == "report_candidate_invalid"
    assert manager.report_preview(project, run.run_id) is None


def test_export_failure_persists_preview_and_explicit_retry_is_single_use(managed_case, monkeypatch):
    manager, store, project, run, source = _owned(managed_case)
    service = _service(manager)
    monkeypatch.setattr(fact_runtime, "run_bounded",
                        _subprocess(store.project_dir, source, lambda output: None, fail=True))
    manager._execute_report(project, run.run_id, None, CancellationToken())
    assert store.load_run(run.run_id).status is RunStatus.FAILED
    assert not manager._report_previews
    info = service.report_preview(project, run.run_id)
    assert info["state"] == "failed" and info["retryable"]
    with pytest.raises(DFMError):
        service.retry_report_preview(project, run.run_id, "0" * 32)
    launched = []
    submit = manager._report_executor.submit

    def capture(*args):
        task = submit(*args)
        launched.append(task)
        return task

    monkeypatch.setattr(manager._report_executor, "submit", capture)
    monkeypatch.setattr(fact_runtime, "run_bounded",
                        _subprocess(store.project_dir, source, lambda output: None))
    service.retry_report_preview(project, run.run_id, info["generation"])
    launched[0].result(timeout=10)
    with pytest.raises(DFMError):
        service.retry_report_preview(project, run.run_id, info["generation"])
    assert len(launched) == 1 and Path(info["html_path"]).is_file()
    assert "report_preview_recovery_v1" not in store.load().capabilities
    assert store.load_run(run.run_id).status is RunStatus.SUCCEEDED


def test_ai_retry_reuses_submission_and_never_restarts_deadline(managed_case, monkeypatch):
    attempts = []

    def builder(project, run, source, **kwargs):
        if "interpretation" in kwargs:
            attempts.append((kwargs["deadline"], kwargs["interpretation"]))
            if len(attempts) == 1:
                key = "33" * 32
                output = _mark(project, source, "ai", key)
                row = report_preview.receive(project, output, source, "ai", key)
                assert kwargs["on_preview"](row)
                raise DFMError("report_export_failed", "PDF", {"preview": vars(row)})
        return _facts(project, run, source, **kwargs)

    manager, store, project, run_id, worker, _ = _running(managed_case, monkeypatch, builder=builder, budget=10)
    service = _service(manager)
    context = service._report_context(project, run_id)
    service._render_html(project, run_id, content(context["interpretation_context"]))
    stop = time.monotonic() + 4
    while time.monotonic() < stop:
        view = service.report_preview(project, run_id)
        if view and view["retryable"]:
            break
        time.sleep(.02)
    assert view["kind"] == "ai" and view["state"] == "failed"
    service.retry_report_preview(project, run_id, view["generation"])
    worker.join(4)
    assert len(attempts) == 2 and attempts[1] == attempts[0]
    assert store.load_run(run_id).status is RunStatus.SUCCEEDED
    assert service.report_preview(project, run_id) is None

@pytest.mark.parametrize("fail_at", ["submit", "build"])
def test_failed_retry_and_reopen_can_use_only_the_original_verified_document(managed_case, monkeypatch, fail_at):
    manager, store, project, run, source = _owned(managed_case)
    service = _service(manager)
    monkeypatch.setattr(fact_runtime, "run_bounded",
                        _subprocess(store.project_dir, source, lambda output: None, fail=True))
    manager._execute_report(project, run.run_id, None, CancellationToken())
    info = service.report_preview(project, run.run_id)
    assert info and info["state"] == "failed"
    tasks = []
    submit = manager._report_executor.submit

    def schedule(*args):
        if fail_at == "submit":
            raise RuntimeError("queue unavailable")
        tasks.append(submit(*args))
        return tasks[-1]

    def unavailable(*args, **kwargs):
        raise DFMError("report_renderer_unavailable", "unavailable")

    monkeypatch.setattr(manager._report_executor, "submit", schedule)
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", unavailable)
    service.retry_report_preview(project, run.run_id, info["generation"])
    if tasks:
        tasks[0].result(timeout=10)
    assert store.load_run(run.run_id).status is RunStatus.FAILED
    assert service.report_preview(project, run.run_id) == info
    from tools.dfm.project import manifest as memory
    with memory._LOCKS_GUARD:
        memory._STATES.pop(store.path, None)
    other = type(manager)(manager.workspace, manager.registry, manager.config, reconcile=False)
    try:
        assert other.report_preview(project, run.run_id) == info
        store.update(lambda current: replace(current, runs=[*current.runs, current.runs[0]]))
        assert other.report_preview(project, run.run_id) is None
        with pytest.raises(DFMError):
            other.retry_report_preview(project, run.run_id, info["generation"])
    finally:
        other.shutdown()


def test_retry_receipt_survives_interrupted_claim_without_reopening_ai(managed_case, monkeypatch):
    from concurrent.futures import Future
    manager, store, project, run, source = _owned(managed_case)
    monkeypatch.setattr(fact_runtime, "run_bounded",
                        _subprocess(store.project_dir, source, lambda output: None, fail=True))
    manager._execute_report(project, run.run_id, None, CancellationToken())
    info = manager.report_preview(project, run.run_id)
    queued = Future()
    monkeypatch.setattr(manager._report_executor, "submit", lambda *args: queued)
    manager.retry_report_preview(project, run.run_id, info["generation"])
    manager.start_report(project, run.run_id, on_update=lambda row: None)
    job = manager._report_job_key(run.run_id)
    assert job in manager._tokens and job in manager._listeners
    assert (project, run.run_id) in manager._retry_receipts
    report = store.load_run(run.run_id)
    assert report.status is RunStatus.REPORTING and report.error is None
    assert manager.report_preview(project, run.run_id)["generation"] == info["generation"]
    manager.shutdown()
    # This stub future is outside the executor's queue. Simulate shutdown's
    # cancellation callback, not an explicit user cancellation.
    assert queued.cancel()
    assert job not in manager._tokens and job not in manager._listeners
    assert (project, run.run_id) not in manager._retry_receipts
    assert run.run_id in store.load().capabilities["report_preview_recovery_v1"]
    other = type(manager)(manager.workspace, manager.registry,
                          replace(manager.config, report_ai_enabled=True), reconcile=False)
    scheduled = []

    def queue(*args):
        scheduled.append(args)
        return Future()

    monkeypatch.setattr(other._report_executor, "submit", queue)
    try:
        other.reconcile_incomplete_runs()
        assert len(scheduled) == 1 and scheduled[0][-1] is True
        assert other.report_preview(project, run.run_id)["html_sha256"] == info["html_sha256"]
        assert manager.report_preview(project, run.run_id) is None
        other.cancel(project, run.run_id)
        assert not other.report_preview(project, run.run_id)
        assert "report_preview_recovery_v1" not in store.load().capabilities
    finally:
        other.shutdown()


def test_recovery_receipt_cannot_cross_project_or_bypass_the_sealed_plan(managed_case, monkeypatch):
    manager, store, project, run, source = _owned(managed_case)
    monkeypatch.setattr(fact_runtime, "run_bounded",
                        _subprocess(store.project_dir, source, lambda output: None, fail=True))
    manager._execute_report(project, run.run_id, None, CancellationToken())
    info = manager.report_preview(project, run.run_id)

    def fail(*args):
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(manager._report_executor, "submit", fail)
    manager.retry_report_preview(project, run.run_id, info["generation"])

    def foreign(current):
        current.capabilities["report_preview_recovery_v1"][run.run_id]["project_id"] = "foreign"
        return current

    store.update(foreign)
    assert manager.report_preview(project, run.run_id) is None
    with pytest.raises(DFMError):
        manager.retry_report_preview(project, run.run_id, info["generation"])

def test_preview_offer_borrows_run_without_copy_or_plan_decode(managed_case, monkeypatch):
    manager, store, project, run, source = _owned(managed_case)
    key = "11" * 32
    folder = _mark(store.project_dir, source, "fact", key)
    preview = report_preview.receive(store.project_dir, folder, source, "fact", key)
    deadline = time.monotonic() + 10
    token = CancellationToken()
    manager._check_fact_commit(run, run, source, deadline, token)
    original = store.load().to_dict()

    def unexpected(*args, **kwargs):
        pytest.fail("Only the checked ownership decision may leave the project lock")

    with monkeypatch.context() as patches:
        patches.setattr(type(store), "load_run", unexpected)
        patches.setattr(type(store), "load", unexpected)
        patches.setattr(PlanRecord, "from_dict", unexpected)
        assert manager._show_preview(project, run, source, deadline, token, preview)
    assert original == store.load().to_dict()
    assert manager.report_preview(project, run.run_id)["html_sha256"] == preview.html_sha256


@pytest.mark.parametrize("changed", ["plan", "source", "owner", "runtime", "project",
                                      "duplicate", "terminal", "format", "deadline", "cancelled"])
def test_preview_offer_rechecks_borrowed_identity_and_active_support(managed_case, monkeypatch, changed):
    manager, store, project, run, source = _owned(managed_case)
    key = "11" * 32
    folder = _mark(store.project_dir, source, "fact", key)
    preview = report_preview.receive(store.project_dir, folder, source, "fact", key)
    manifest = store.load()
    candidate = deepcopy(run)
    token = CancellationToken()
    deadline = time.monotonic() + 10
    manager._check_fact_commit(run, run, source, deadline, token)
    if changed == "plan":
        candidate.plan_snapshot["input_hashes"] = {"foreign": "f" * 64}
    elif changed == "source":
        candidate = replace(candidate, artifacts=[replace(row, sha256="f" * 64) if row == source else row
                                                  for row in candidate.artifacts])
    elif changed == "owner":
        candidate = replace(candidate, owner_pid=os.getpid() + 1)
    elif changed == "runtime":
        candidate = replace(candidate, runtime_id="foreign")
    elif changed == "project":
        manifest = replace(manifest, project_id="different")
    elif changed == "terminal":
        candidate = replace(candidate, status=RunStatus.SUCCEEDED)
    elif changed == "format":
        monkeypatch.setattr(type(manager), "SUPPORTED_REPORT_FORMATS", ())
    elif changed == "deadline":
        deadline = time.monotonic() - 1
    elif changed == "cancelled":
        token.cancel()
    manifest = replace(manifest, runs=[candidate, candidate] if changed == "duplicate" else [candidate])
    with monkeypatch.context() as patch:
        patch.setattr(type(store), "_read_projection", lambda self, select: select(manifest))
        if changed in {"owner", "runtime", "project"}:
            assert not manager._show_preview(project, run, source, deadline, token, preview)
        else:
            with pytest.raises(DFMError):
                manager._show_preview(project, run, source, deadline, token, preview)
    assert (project, run.run_id) not in manager._report_previews
