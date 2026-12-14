"""C0 entry guards reject newer reports without changing their stored state."""

from concurrent.futures import Future
from copy import deepcopy
from dataclasses import replace
import hashlib
import json

import pytest

from tests.tools.dfm.test_report_input import report_case, _freeze_sources
from tools.dfm.analyzers.base import CancellationToken
from tools.dfm.analyzers.registry import AnalyzerRegistry
from tools.dfm.config import DFMConfig
from tools.dfm.contracts import ArtifactRecord, Capability, CapabilityStatus, FactRecord, PlanRecord, RunRecord, RunStatus, WorkerEvent
from tools.dfm.errors import DFMError
from tools.dfm.project.workspace import DFMWorkspace
from tools.dfm.report_catalog import REPORT_CATALOG_VERSION, freeze_report_metadata
from tools.dfm.reporting.html import materialize_html_runtime
from tools.dfm.runtime.jobs import JobManager
from tools.dfm.service import DFMService


NOW = "2026-11-25T00:00:00Z"


class RecordingExecutor:
    def __init__(self):
        self.calls = []

    def submit(self, fn, *args):
        self.calls.append((fn, args))
        return Future()

    def shutdown(self, **kwargs):
        pass


class LegacyAnalyzer:
    key = "compatibility-test"
    version = "1"
    supported_inputs = ("step",)

    def capability(self, context):
        return Capability(self.key, CapabilityStatus.AVAILABLE, "test")

    def run(self, context, cancellation):
        pytest.fail("A compatibility refusal must not invoke the analyzer")


@pytest.fixture
def env(tmp_path, monkeypatch):
    # Exercise the explicit C0 configuration after the current runtime gains
    # v2 support. Unknown future formats are still refused in both versions.
    monkeypatch.setattr(JobManager, "SUPPORTED_REPORT_FORMATS", ())
    workspace = DFMWorkspace(tmp_path / "workspace")
    registry = AnalyzerRegistry()
    registry.register(LegacyAnalyzer())
    service = DFMService(workspace=workspace, registry=registry,
                         config=DFMConfig(geometry_executable=str(tmp_path / "absent.exe")),
                         reconcile_jobs=False)
    service.jobs.shutdown()
    executor = RecordingExecutor()
    service.jobs = JobManager(workspace, registry, service.config, executor=executor, reconcile=False)
    project_id = workspace.create_project("Compatibility").project_id
    try:
        yield service, project_id, executor
    finally:
        service.close()


def _plan(version="dfm-html-runtime/v2", *, plan_id="new-plan"):
    source = {"snapshot_id": "snapshot.fixed", "content_sha256": "a" * 64}
    catalog = {
        "contract_version": REPORT_CATALOG_VERSION, "source": source,
        "order_version": "test/v1", "category_order": ["RISK_THK"],
        "categories": [{"category_id": "RISK_THK", "name": "壁厚类风险", "definition": ""}],
        "checks": [], "feature_types": [], "rules": [],
    }
    metadata = freeze_report_metadata(catalog, snapshot_id=source["snapshot_id"], snapshot_sha256=source["content_sha256"])
    metadata["report_format_version"] = version
    metadata["future_extension"] = {"keep": ["原样保留"]}
    return PlanRecord(plan_id, "step", [LegacyAnalyzer.key], "ready", NOW,
                      ontology_snapshot_id=source["snapshot_id"], ontology_snapshot_sha256=source["content_sha256"],
                      report_metadata=metadata)


def _seed(service, project_id, plan, *, status=RunStatus.RUNNING, artifacts=()):
    run = RunRecord("new-run", LegacyAnalyzer.key, "1", status, NOW, NOW,
                    plan_id=plan.plan_id, plan_snapshot=plan.to_dict(), stage="waiting_input",
                    artifacts=list(artifacts), runtime_id=service.jobs.runtime_id)
    service._store(project_id).update(lambda current: replace(current, plans=[plan], runs=[run]))
    return run


def _state(service, project_id):
    return service._store(project_id).load().to_dict()


@pytest.mark.parametrize("version", ["dfm-html-runtime/v2", "future/report/v9"])
def test_start_rejects_before_queue_or_executor_and_does_not_block_legacy_plan(env, version):
    service, project_id, executor = env
    plan = _plan(version)
    _seed(service, project_id, plan)
    before = _state(service, project_id)
    with pytest.raises(DFMError) as exc:
        service.jobs.start(project_id, LegacyAnalyzer.key, plan=plan)
    assert exc.value.code == "report_version_unsupported"
    assert _state(service, project_id) == before
    assert executor.calls == []
    legacy = replace(plan, plan_id="legacy-plan", report_metadata=None)
    started = service.jobs.start(project_id, LegacyAnalyzer.key, plan=legacy)
    assert started.status is RunStatus.QUEUED
    assert len(executor.calls) == 1
    assert service.jobs.status(project_id, "new-run").to_dict() == before["runs"][0]


@pytest.mark.parametrize("incoming_new", [True, False])
def test_append_checks_both_existing_run_and_incoming_plan_before_mutation(env, incoming_new):
    service, project_id, executor = env
    newer = _plan()
    current = replace(newer, report_metadata=None) if incoming_new else newer
    _seed(service, project_id, current)
    incoming = replace(newer, plan_id="next-plan", parent_plan_id=current.plan_id,
                       report_metadata=newer.report_metadata if incoming_new else None)
    before = _state(service, project_id)
    with pytest.raises(DFMError) as exc:
        service.jobs.append_plan(project_id, "new-run", incoming)
    assert exc.value.code == "report_version_unsupported"
    assert _state(service, project_id) == before
    assert executor.calls == []


@pytest.mark.parametrize("entry", ["start_report", "execute_report", "attach", "execute", "submit", "event", "materialize_runtime"])
@pytest.mark.parametrize("version", ["dfm-html-runtime/v2", "future/report/v9"])
def test_runtime_entry_refusals_leave_run_and_files_unchanged(env, entry, version):
    service, project_id, executor = env
    manager = service.jobs
    plan = _plan(version)
    _seed(service, project_id, plan, status=RunStatus.REPORTING if "report" in entry or entry == "attach" else RunStatus.RUNNING)
    before = _state(service, project_id)
    project_dir = service.workspace.project_dir(project_id)
    files = {str(path.relative_to(project_dir)): path.read_bytes() for path in project_dir.rglob("*") if path.is_file()}
    render = lambda *args: pytest.fail("Unsupported report renderer was invoked")
    token = CancellationToken()
    if entry == "execute_report":
        manager._tokens["new-run:report"] = token
        manager._listeners["new-run:report"] = lambda *_: None
    with pytest.raises(DFMError) as exc:
        if entry == "start_report":
            manager.start_report(project_id, "new-run", render)
        elif entry == "execute_report":
            manager._execute_report(project_id, "new-run", render, token)
        elif entry == "attach":
            manager.attach_artifacts(project_id, "new-run", [])
        elif entry == "execute":
            manager._execute(project_id, "new-run", LegacyAnalyzer(), token)
        elif entry == "submit":
            manager._submit_execution(project_id, "new-run", LegacyAnalyzer(), token)
        elif entry == "materialize_runtime":
            materialize_html_runtime(project_dir, "new-run", plan, [], [])
        else:
            manager._record_event(project_id, "new-run", WorkerEvent(1, "progress", percent=5, stage="starting"))
    assert exc.value.code == "report_version_unsupported"
    assert _state(service, project_id) == before
    assert {str(path.relative_to(project_dir)): path.read_bytes() for path in project_dir.rglob("*") if path.is_file()} == files
    assert executor.calls == []
    assert "new-run:report" not in manager._tokens
    assert "new-run:report" not in manager._listeners


@pytest.mark.parametrize("include_legacy", [False, True])
def test_startup_recovery_skips_only_unsupported_runs(env, include_legacy):
    service, project_id, _ = env
    run = _seed(service, project_id, _plan("future/report/v9"))
    store = service._store(project_id)
    if include_legacy:
        legacy = replace(run, run_id="legacy-run", plan_id=None, plan_snapshot=None)
        store.update(lambda current: replace(current, runs=[*current.runs, legacy]))
    before = store.load()
    service.jobs.reconcile_incomplete_runs()
    after = store.load()
    assert after.runs[0] == before.runs[0]
    assert after.plans == before.plans
    if include_legacy:
        assert after.runs[1].status is RunStatus.BLOCKED
        assert after.runs[1].error["code"] == "runtime_restarted"
    else:
        assert after == before


@pytest.mark.parametrize("action", ["start", "plan", "render_html", "report_context"])
def test_service_and_model_tool_refuse_before_reconciliation_or_report_writes(env, monkeypatch, action):
    from tools import dfm_tool
    service, project_id, executor = env
    plan = _plan()
    _seed(service, project_id, plan, status=RunStatus.REPORTING)
    params = {"project_id": project_id, "plan_id": plan.plan_id, "base_plan_id": plan.plan_id,
              "run_id": "new-run", "llm_content": {}}
    before = _state(service, project_id)
    with pytest.raises(DFMError) as exc:
        service.analysis(action, **params)
    assert exc.value.code == "report_version_unsupported"
    monkeypatch.setattr(dfm_tool, "get_dfm_service", lambda: service)
    output = json.loads(dfm_tool._call("analysis", {"action": action, **params}))
    assert output["error"]["code"] == "report_version_unsupported"
    assert _state(service, project_id) == before
    assert executor.calls == []


def test_workflow_auto_resume_skips_new_run_but_still_checks_legacy_run(env, monkeypatch):
    service, project_id, _ = env
    plan = replace(_plan(), pending_inputs=[{"clarification_id": "clarify-one"}])
    run = _seed(service, project_id, plan)
    legacy_plan = replace(plan, plan_id="legacy-plan", report_metadata=None)
    legacy_run = replace(run, run_id="legacy-run", plan_id=legacy_plan.plan_id, plan_snapshot=legacy_plan.to_dict())
    service._store(project_id).update(lambda current: replace(current, plans=[plan, legacy_plan], runs=[run, legacy_run]))
    calls = []
    def plan_legacy(action, **params):
        calls.append(params["base_plan_id"])
        return {"plan": legacy_plan.to_dict(), "unchanged": True}
    monkeypatch.setattr(service, "analysis", plan_legacy)
    before = _state(service, project_id)
    response = service._after_workflow_update(project_id, {"ok": True})
    assert calls == ["legacy-plan"]
    assert response["workflow"] == [{"run_id": "new-run", "status": "needs_attention", "reason_code": "report_version_unsupported"}]
    assert _state(service, project_id) == before


def test_executor_completion_does_not_resume_or_fail_unsupported_run(env):
    service, project_id, executor = env
    plan = replace(_plan(), pending_inputs=[{"clarification_id": "clarify-one"}])
    _seed(service, project_id, plan)
    before = _state(service, project_id)
    future = Future()
    service.jobs._futures["new-run"] = future
    service.jobs._execution_finished(project_id, "new-run", LegacyAnalyzer(), CancellationToken(), future)
    assert _state(service, project_id) == before
    assert executor.calls == []


@pytest.mark.parametrize("status", [RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.REPORTING])
def test_explicit_user_cancel_remains_available_for_unsupported_runs(env, status):
    service, project_id, _ = env
    plan = _plan("future/report/v9")
    _seed(service, project_id, plan, status=status)
    response = service.analysis("cancel", project_id=project_id, run_id="new-run")
    assert response["run"]["status"] == "cancelled"
    assert service.jobs.status(project_id, "new-run").plan_snapshot == plan.to_dict()


def test_completed_new_report_can_be_read_without_regeneration(env):
    service, project_id, executor = env
    artifact = ArtifactRecord("html-new", "report_html", "artifacts/new-report.html", "text/html", NOW)
    path = service.workspace.project_dir(project_id) / artifact.relative_path
    path.write_text("<html>saved newer report</html>", encoding="utf-8")
    _seed(service, project_id, _plan("future/report/v9"), status=RunStatus.SUCCEEDED, artifacts=[artifact])
    before = _state(service, project_id)
    assert service.analysis("status", project_id=project_id, run_id="new-run")["run"]["status"] == "succeeded"
    assert service.analysis("result", project_id=project_id, run_id="new-run")["run"]["status"] == "succeeded"
    assert service.analysis("report_context", project_id=project_id, run_id="new-run")["complete"]
    result = service.analysis("render_html", project_id=project_id, run_id="new-run", llm_content={})
    assert result["complete"] and not result["accepted"]
    assert service.jobs.start_report(project_id, "new-run", lambda *_: pytest.fail("should reuse saved artifact")).status is RunStatus.SUCCEEDED
    assert _state(service, project_id) == before
    assert executor.calls == []
    assert path.read_text(encoding="utf-8") == "<html>saved newer report</html>"


def test_c0_preserves_unbound_report_facts_and_unknown_nested_projection_fields(env, report_case):
    service, project_id, executor = env
    _, manifest, run, _ = report_case
    manifest = replace(manifest, facts=[FactRecord("material.pa", "mat_family", "PA", "user", "confirmed")])
    manifest, _ = _freeze_sources(manifest, run)
    plan = manifest.plans[0]
    metadata = deepcopy(plan.report_metadata)
    payload = metadata["presentation_sources"]
    payload["snapshots"][0]["future"] = {"unknown": ["保留", {"nested": True}]}
    payload.pop("content_sha256")
    payload["content_sha256"] = hashlib.sha256(json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    plan = replace(plan, report_metadata=metadata)
    _seed(service, project_id, plan)
    before = _state(service, project_id)
    with pytest.raises(DFMError) as caught:
        service.jobs.start(project_id, LegacyAnalyzer.key, plan=plan)
    assert caught.value.code == "report_version_unsupported"
    service.jobs.reconcile_incomplete_runs()
    assert _state(service, project_id) == before
    assert executor.calls == []
    response = service.analysis("cancel", project_id=project_id, run_id="new-run")
    assert response["run"]["status"] == "cancelled"
    restored = service._store(project_id).load()
    assert restored.plans[0].to_dict() == plan.to_dict()
    assert restored.runs[0].plan_snapshot == plan.to_dict()
    entry = restored.plans[0].report_metadata["presentation_sources"]["snapshots"][0]
    assert entry["plan_report_fact_refs"] == ["material.pa"]
    assert entry["report_facts"][0]["value"] == "PA"
    assert entry["future"] == {"unknown": ["保留", {"nested": True}]}
