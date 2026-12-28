"""Optional AI text cannot replace facts, bypass source identity, or extend time."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from threading import Event
import time

import pytest

from tests.tools.dfm.test_report_input import report_case, managed_case
from tests.tools.dfm.test_fact_document import fact_input
from tests.tools.dfm.test_fact_report_jobs import _ready, _candidate
from tests.tools.dfm.test_report_editor_context import collect, rebuild
from tools.dfm.analyzers.base import CancellationToken
from tools.dfm.contracts import ArtifactRecord, RunStatus
from tools.dfm.errors import DFMError
from tools.dfm.reporting.fact_document import project_fact_document
from tools.dfm.reporting.fact_interpretation import (
    CONTENT_VERSION, PROVENANCE, STATUS_TEXT, apply_interpretation,
    interpretation_context, validate_interpretation,
)
from tools.dfm.reporting.fact_runtime import FALLBACK_KINDS, input_identity
from tools.dfm.reporting.report_input import read_report_input
from tools.dfm.service import DFMService


def content(context):
    category = context["categories"][0]
    numbers = [row["number"] for row in category["representative_issues"]]
    return {"schema_version": CONTENT_VERSION, "status": "generated",
            "categories": [{"category_number": category["number"], "paragraphs": [
                {"text": "请结合本类未通过问题复核壁厚，并保持壁厚均匀。", "evidence_issue_numbers": numbers}]}],
            "summary": [{"text": "未完成项应补齐适用条件后复核，不能作为通过。", "evidence_issue_numbers": []}]}


def test_context_has_all_coverage_but_only_three_stable_sample_issues(fact_input):
    doc = project_fact_document(fact_input).document
    doc["issues"] = [{**deepcopy(doc["issues"][0]), "number": index} for index in range(1, 201)]
    doc["categories"][0]["issue_numbers"] = list(range(1, 201))
    before = deepcopy(doc)
    context = interpretation_context(doc)
    assert doc == before
    assert context["counts"] == doc["counts"]
    assert len(context["categories"]) == len(doc["categories"])
    assert [row["number"] for row in context["categories"][0]["representative_issues"]] == [1, 2, 3]
    assert context["categories"][0]["issue_count"] == 200
    assert context["coverage_gaps"] and "source_gap_indices" not in json.dumps(context)
    assert all("units" in row for row in context["categories"][0]["groups"])
    assert not any(key in json.dumps(context) for key in ("data_uri", "evaluation_id", "feature_id", "source_gap_indices"))


def test_context_pages_round_trip_all_categories_groups_and_long_gaps(fact_input):
    context = interpretation_context(project_fact_document(fact_input).document)
    context["coverage_gaps"] *= 200
    result = {"ok": True, "project_id": "private.project", "run": {"run_id": "private.run"},
              "ready": True, "interpretation_context": context, "remaining_seconds": 120}
    pages, records = collect(result)
    assert len(pages) > 1
    assert rebuild(records) == {"context": context}
    assert all(page["context_contract"] == "dfm.report-editor/v2" for page in pages)
    assert all(page["remaining_seconds"] == 120 for page in pages)


@pytest.mark.parametrize("text", ["<script>alert(1)</script>", "来源：Excel源表.xlsx", "已获批准，可以放行。",
    "结果为9999 mm。", "sha256=" + "a"*64, "rule_id=private", "参考https://example.com", "严重度：高"])
def test_invalid_paragraph_is_dropped_without_discarding_other_valid_text(fact_input, text):
    doc = project_fact_document(fact_input).document
    context = interpretation_context(doc)
    proposed = content(context)
    proposed["categories"][0]["paragraphs"].append({"text": text, "evidence_issue_numbers": []})
    accepted = validate_interpretation(proposed, context)
    assert len(accepted["categories"][0]["paragraphs"]) == 1
    result = apply_interpretation(doc, status="generated", content=accepted)
    assert result["summary"]["ai"]["status"] == "generated"
    assert result["categories"][0]["interpretation"]["provenance"] == PROVENANCE
    for key in ("issues", "counts", "gaps", "gap_groups", "not_applicable_results", "evidence"):
        assert result[key] == doc[key]
    assert result["summary"]["manual_note"] == doc["summary"]["manual_note"]


@pytest.mark.parametrize("status", list(STATUS_TEXT))
def test_fallback_status_is_distinct_and_readonly_with_facts_preserved(fact_input, status):
    doc = project_fact_document(fact_input).document
    result = apply_interpretation(doc, status=status)
    assert result["summary"]["ai"]["text"] == STATUS_TEXT[status]
    assert result["summary"]["ai"]["status"] == status
    assert result["counts"] == doc["counts"] and result["issues"] == doc["issues"]


def _facts(project, run, source, **kwargs):
    rows = _candidate(project, run, source)
    directory = (project / rows[0].relative_path).parent
    doc = project_fact_document(read_report_input(project, source, run=run)).document
    def artifact(name, kind, data, media):
        path = directory / name
        path.write_bytes(data)
        return ArtifactRecord("artifact." + name, kind, path.relative_to(project).as_posix(), media, run.created_at,
            run_id=run.run_id, logical_id=input_identity(source), size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    rows.append(artifact("document.json", "report_fact_document", json.dumps(doc).encode(), "application/json"))
    if kwargs.get("ai_enabled"):
        for status, kinds in FALLBACK_KINDS.items():
            for key, kind in kinds.items():
                data = (("<html>"+status+"</html>").encode() if key == "html" else
                        b"%PDF-1.7\n" + status.encode() if key == "pdf" else json.dumps({"pages":[1],"status":status}).encode())
                rows.append(artifact(status+"."+key, kind, data,
                    {"html":"text/html","pdf":"application/pdf","page_plan":"application/json"}[key]))
    return rows


def _service(manager):
    # Real methods/imports/store; only the optional browser boundary is replaced
    # in these race tests. End-to-end render tests cover actual Chromium output.
    service = object.__new__(DFMService)
    service.jobs, service.workspace = manager, manager.workspace
    return service


def _running(managed_case, monkeypatch, *, budget=3, builder=_facts, wait_ready=3, on_update=None):
    manager, store, manifest, run, sources = managed_case
    frozen = deepcopy(run.plan_snapshot)
    frozen["report_metadata"]["report_catalog"]["checks"].append({"check_id":"check.other",
        "name":"其他检查", "risk_category_ids":[], "feature_type_ids":[], "rule_version_ids":[]})
    run = replace(run, plan_snapshot=frozen)
    manifest = replace(manifest, runs=[run])
    store.save(manifest)
    managed_case = manager, store, manifest, run, sources
    manager, store, project, run_id = _ready(managed_case)
    manager.config = replace(manager.config, report_ai_enabled=True, report_ai_budget_seconds=budget)
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", builder)
    # Exercise the scheduler's real ownership/future registration. Calling its
    # private executor directly would make report_context appear to need a
    # second recovery job and create a race that production scheduling avoids.
    manager.start_report(project, run_id, on_update=on_update)
    key = manager._report_job_key(run_id)
    future, token = manager._futures[key], manager._tokens[key]
    class ReportJob:
        def is_alive(self):
            return not future.done()
        def join(self, timeout=None):
            try:
                future.result(timeout=timeout)
            except TimeoutError:
                pass
    worker = ReportJob()
    limit = time.monotonic() + wait_ready
    while (project, run_id) not in manager._report_ai_windows and worker.is_alive() and time.monotonic() < limit:
        time.sleep(.01)
    assert (project, run_id) in manager._report_ai_windows, manager.status(project, run_id).error
    return manager, store, project, run_id, worker, token


def test_idle_conversation_receives_one_v2_request_after_fact_registration(managed_case, monkeypatch):
    from queue import Queue

    from tools.dfm import service as service_module
    from tools.process_registry import process_registry
    from tui_gateway import server

    manager, _, manifest, _, _ = managed_case
    service = _service(manager)
    notifications = Queue()
    monkeypatch.setattr(service_module, "get_dfm_service", lambda: service)
    monkeypatch.setattr(process_registry, "completion_queue", notifications)
    monkeypatch.setattr(server, "_sessions", {"sid": {"session_key": "conversation-1"}})
    monkeypatch.setattr(server, "_tool_progress_enabled", lambda _sid: False)
    listener = service._tool_progress_listener(manifest.project_id, {
        "_tool_progress_callback": lambda *a, **kw: server._on_tool_progress("sid", *a, **kw),
    })
    _, _, project, run_id, worker, _ = _running(managed_case, monkeypatch, on_update=listener)
    event = notifications.get(timeout=2)
    assert event["type"] == "dfm_report_ready"
    assert server._dfm_report_notification_is_current(event)
    assert notifications.empty()
    response = service._report_context(project, run_id)
    assert not server._dfm_report_notification_is_current(event)
    assert service._render_html(project, run_id, content(response["interpretation_context"]))["accepted"]
    worker.join(3)
    assert manager.status(project, run_id).status is RunStatus.SUCCEEDED
    assert notifications.get(timeout=1)["type"] == "dfm_report_complete"
    assert notifications.empty()


def test_actual_service_chain_accepts_v2_and_commits_before_deadline(managed_case, monkeypatch):
    manager, store, project, run_id, worker, token = _running(managed_case, monkeypatch)
    service = _service(manager)
    response = service._report_context(project, run_id)
    assert response["ready"] and response["remaining_seconds"] <= 3
    scheduled = manager._futures[manager._report_job_key(run_id)]
    assert manager.active_measurement_ids() == []
    assert manager.status(project, run_id).progress_percent == 98
    with monkeypatch.context() as check:
        def unexpected(*args, **kwargs):
            pytest.fail("Repeated AI page loaded the full plan or decoded the document again")
        check.setattr(manager, "status", unexpected)
        check.setattr("tools.dfm.runtime.jobs.interpretation_context", unexpected)
        page = service._report_context(project, run_id)
        assert page["ready"]
        page["interpretation_context"].clear()
        assert service._report_context(project, run_id)["interpretation_context"] == response["interpretation_context"]
    assert manager._futures[manager._report_job_key(run_id)] is scheduled
    accepted = service._render_html(project, run_id, content(response["interpretation_context"]))
    assert accepted["accepted"]
    worker.join(3)
    run = manager.status(project, run_id)
    assert run.status is RunStatus.SUCCEEDED, run.error
    before = run.to_dict()
    assert not manager.submit_report_interpretation(project, run_id, content(response["interpretation_context"]))
    assert manager.status(project, run_id).to_dict() == before


def test_enabled_missing_agent_response_is_real_timeout_not_not_enabled(managed_case, monkeypatch):
    manager, store, project, run_id, worker, token = _running(managed_case, monkeypatch, budget=.15)
    worker.join(2)
    run = manager.status(project, run_id)
    assert run.status is RunStatus.SUCCEEDED
    output = next(row for row in run.artifacts if row.kind == "report_html")
    assert (store.project_dir / output.relative_path).read_text() == "<html>timeout</html>"
    plans = [row for row in run.artifacts if row.kind == "dfm_report_pages"]
    assert any(json.loads((store.project_dir / row.relative_path).read_bytes()).get("status")=="timeout" for row in plans)


def test_explicit_model_failure_finishes_facts_without_waiting_budget(managed_case, monkeypatch):
    manager, store, project, run_id, worker, token = _running(managed_case, monkeypatch)
    response = manager.report_interpretation_context(project, run_id)
    start = time.monotonic()
    assert manager.submit_report_interpretation(project, run_id, {"schema_version": CONTENT_VERSION, "status":"failed"})
    worker.join(1)
    assert not worker.is_alive() and time.monotonic()-start < 1
    output = next(row for row in manager.status(project, run_id).artifacts if row.kind == "report_html")
    assert (store.project_dir / output.relative_path).read_text() == "<html>failed</html>"


def test_submitted_ai_context_does_not_reopen_during_render(managed_case, monkeypatch):
    entered, release = Event(), Event()

    def build(*args, **kwargs):
        if kwargs.get("interpretation"):
            entered.set()
            release.wait(10)
        return _facts(*args, **kwargs)

    manager, _, project, run_id, worker, _ = _running(managed_case, monkeypatch, budget=10, builder=build)
    service = _service(manager)
    key = manager._report_job_key(run_id)
    scheduled = manager._futures[key]
    try:
        proposed = content(service._report_context(project, run_id)["interpretation_context"])
        accepted = service._render_html(project, run_id, proposed)
        assert accepted["accepted"] and not accepted["complete"]
        assert accepted["next_action"] == "status"
        assert accepted["next_call"] == {"tool": "dfm_analysis", "arguments": {
            "action": "report_context", "project_id": project, "run_id": run_id, "wait_seconds": 180,
        }}
        assert entered.wait(2)
        pending = service._report_context(project, run_id, wait_seconds=0)
        assert not pending["ready"] and not pending["complete"]
        assert pending["next_action"] == "report_context"
        assert "interpretation_context" not in pending
        assert not service._render_html(project, run_id, proposed)["accepted"]
        assert manager._futures[key] is scheduled
    finally:
        release.set()
        worker.join(3)
    assert manager.status(project, run_id).status is RunStatus.SUCCEEDED


def test_stuck_ai_renderer_cannot_block_timeout_or_late_overwrite(managed_case, monkeypatch):
    entered, release = Event(), Event()
    def build(*args, **kwargs):
        if kwargs.get("interpretation"):
            entered.set()
            release.wait(3)
        return _facts(*args, **kwargs)
    manager, store, project, run_id, worker, token = _running(managed_case, monkeypatch, budget=.3, builder=build)
    response = manager.report_interpretation_context(project, run_id)
    manager.submit_report_interpretation(project, run_id, content(response["context"]))
    assert entered.wait(1)
    worker.join(1)
    assert not worker.is_alive()
    before = manager.status(project, run_id).to_dict()
    assert before["status"] == "succeeded"
    release.set()
    time.sleep(.15)
    assert manager.status(project, run_id).to_dict() == before


def test_user_cancel_during_ai_window_wins_and_preserves_fact_candidate(managed_case, monkeypatch):
    manager, store, project, run_id, worker, token = _running(managed_case, monkeypatch)
    manager.cancel(project, run_id)
    token.cancel()
    worker.join(1)
    run = manager.status(project, run_id)
    assert run.status is RunStatus.CANCELLED
    assert any(row.kind == "report_fact_html" for row in run.artifacts)
    assert not any(row.kind == "report_html" for row in run.artifacts)


def test_corrupt_fact_document_is_failure_not_optional_ai_fallback(managed_case, monkeypatch):
    manager, store, project, run_id, worker, token = _running(managed_case, monkeypatch)
    source = manager._report_ai_windows[(project, run_id)]["document"]
    (store.project_dir / source.relative_path).write_text("tampered")
    with pytest.raises(DFMError, match="损坏"):
        manager.report_interpretation_context(project, run_id)
    worker.join(1)
    run = manager.status(project, run_id)
    assert run.status is RunStatus.FAILED and run.error["code"] == "report_candidate_invalid"
    assert not any(row.kind == "report_html" for row in run.artifacts)


@pytest.mark.parametrize("code,status", [("report_input_invalid", RunStatus.FAILED),
    ("report_candidate_invalid", RunStatus.FAILED), ("report_fact_failed", RunStatus.SUCCEEDED)])
def test_ai_renderer_integrity_failure_is_never_disguised_as_optional_ai_failure(managed_case, monkeypatch, code, status):
    def build(*args, **kwargs):
        if kwargs.get("interpretation"):
            raise DFMError(code, "isolated failure")
        return _facts(*args, **kwargs)
    manager, store, project, run_id, worker, token = _running(managed_case, monkeypatch, builder=build)
    response = manager.report_interpretation_context(project, run_id)
    manager.submit_report_interpretation(project, run_id, content(response["context"]))
    worker.join(1)
    run = manager.status(project, run_id)
    assert run.status is status
    final = [row for row in run.artifacts if row.kind == "report_html"]
    if status is RunStatus.FAILED:
        assert run.error["code"] == code and not final
    else:
        assert (store.project_dir / final[0].relative_path).read_text() == "<html>failed</html>"


def test_shutdown_during_ai_preserves_facts_and_recovery_does_not_reopen_ai(managed_case, monkeypatch):
    manager, store, project, run_id, worker, token = _running(managed_case, monkeypatch)
    manager.shutdown()
    worker.join(1)
    assert manager.status(project, run_id).status is RunStatus.REPORTING
    from tools.dfm.runtime.jobs import JobManager
    replacement = JobManager(manager.workspace, manager.registry, manager.config, reconcile=False)
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate", lambda *_a, **_k: pytest.fail("Recovery must use facts"))
    replacement._execute_report(project, run_id, None, CancellationToken())
    try:
        assert replacement.status(project, run_id).status is RunStatus.SUCCEEDED
        assert not replacement._report_ai_windows
    finally:
        replacement.shutdown()


def test_recovery_with_only_fixed_input_builds_facts_without_starting_ai(managed_case, monkeypatch):
    manager, store, project, run_id = _ready(managed_case)
    store.update(lambda current: replace(current,runs=[replace(r,owner_pid=None,runtime_id=None) for r in current.runs]))
    builds=[]
    def build(*args,**kwargs):
        builds.append(kwargs["ai_enabled"])
        return _candidate(*args,**kwargs)
    monkeypatch.setattr("tools.dfm.runtime.jobs.generate_fact_candidate",build)
    from tools.dfm.runtime.jobs import JobManager
    config=replace(manager.config,report_ai_enabled=True,report_ai_budget_seconds=180)
    replacement=JobManager(manager.workspace,manager.registry,config,reconcile=True)
    try:
        limit=time.monotonic()+3
        while replacement.status(project,run_id).status is RunStatus.REPORTING and time.monotonic()<limit:
            time.sleep(.01)
        assert replacement.status(project,run_id).status is RunStatus.SUCCEEDED
        assert builds==[False] and not replacement._report_ai_windows
    finally:
        replacement.shutdown()


def test_ai_result_that_misses_manifest_deadline_uses_timeout_facts(managed_case, monkeypatch):
    manager, store, project, run_id, worker, token = _running(managed_case, monkeypatch, budget=.3)
    original_attach = manager.attach_artifacts
    first = True
    def late_attach(*args, **kwargs):
        nonlocal first
        if first:
            first = False
            time.sleep(.35)
        return original_attach(*args, **kwargs)
    monkeypatch.setattr(manager, "attach_artifacts", late_attach)
    response = manager.report_interpretation_context(project, run_id)
    assert manager.submit_report_interpretation(project, run_id, content(response["context"]))
    worker.join(2)
    run = manager.status(project, run_id)
    assert run.status is RunStatus.SUCCEEDED
    output = next(row for row in run.artifacts if row.kind == "report_html")
    assert (store.project_dir / output.relative_path).read_text() == "<html>timeout</html>"


def test_each_check_keeps_its_own_largest_deviation_per_criterion_and_unit():
    from tools.dfm.reporting.fact_interpretation import check_examples

    def issue(*criteria):
        return {"condition_groups": [{"conditions": [
            {"label": "尺寸", "state": state, "operator": op, "unit": unit,
             "actual": value, "expected": bound}
            for state, op, unit, value, bound in criteria
        ]}]}

    category = {"matrix_checks": [
        {"display_name": "相同名称", "issue_numbers": [1, 2, 3, 4]},
        {"display_name": "相同名称", "issue_numbers": [5, 6]},
        {"display_name": "枚举检查", "issue_numbers": [7, 8]},
        {"display_name": "严格下界", "issue_numbers": [9, 10]},
        {"display_name": "无问题", "issue_numbers": []},
    ]}
    issues = {
        1: issue(("fail", ">=", "mm", 0.3002, 1)),
        2: issue(("fail", "GTE", "mm", 0.3001, 1), ("fail", "<", "°", 11, 10)),
        3: issue(("fail", "<=", "°", 16, 10), ("pass", ">", "mm", 200, 1)),
        4: issue(("fail", "LT", "mm", 1.6999, 1)),  # Equal distance to 2.
        5: issue(("fail", "between", "mm", 0, [1, 2])),
        6: issue(("fail", "BETWEEN", "mm", 5, {"lower": 1, "upper": 2})),
        7: issue(("fail", "==", "", False, True)),
        8: issue(("fail", "==", "", "a", "b")),
        9: issue(("fail", ">", "°", None, 0)),
        10: issue(("fail", ">", "°", 0, 0)),
    }
    selected = check_examples(category, issues)
    assert list(selected) == [2, 3, 6, 7, 10]
    assert selected[7] == []
    assert [c["unit"] for c in selected[2]] == ["mm"]


def test_expanded_references_keep_previous_replays_and_do_not_allow_unknown_issues(fact_input):
    doc = project_fact_document(fact_input).document
    category = doc["categories"][0]
    category["issue_numbers"] = [1, 2, 3, 4, 5]
    category["matrix_checks"] = [{"issue_numbers": [1, 2, 3, 4, 5]}]
    doc["issues"] = [
        {**doc["issues"][0], "number": number, "condition_groups": [{"conditions": [
            {"state": "fail", "label": "偏差", "unit": "mm", "operator": "==",
             "actual": actual, "expected": 1}
        ]}]} for number, actual in enumerate([2, 3, 4, 6, 5], 1)
    ]
    before = deepcopy(doc)
    ctx = interpretation_context(doc)
    assert before == doc
    assert [r["number"] for r in ctx["categories"][0]["representative_issues"]] == [1, 2, 3, 4]
    proposed = content(ctx)
    rows = proposed["categories"][0]["paragraphs"]
    rows[0]["evidence_issue_numbers"] = [1, 2, 3]
    rows.extend({"text": "应复核偏差。", "evidence_issue_numbers": [n]} for n in [4, 5])
    assert validate_interpretation(proposed, ctx)["categories"][0]["paragraphs"] == rows[:2]
