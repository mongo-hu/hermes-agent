"""The normal planning entry fixes report metadata before writing a new Plan."""

from dataclasses import replace
from copy import deepcopy
import json
from pathlib import Path

import pytest

from tests.tools.dfm.test_catalog_alignment import wall_geometric_capability
from tests.tools.dfm.test_report_catalog import _package
from tests.tools.dfm.test_service import STEP_PAYLOAD, confirm_step_facts, service
from tools.dfm.contracts import Capability, CapabilityStatus, FeatureRecord
from tools.dfm.errors import DFMError
from tools.dfm.processes.occt_injection import geometry_binding_index
from tools.dfm.reporting.report_sources import validate_report_discovery_sources


def test_interactive_discovery_waits_for_classified_rules_without_losing_input(service, monkeypatch):
    from types import SimpleNamespace
    from tools import dfm_tool

    dfm, temp = service
    dfm.ontology_store.install_package(_package(classified=False))
    dfm.config = replace(dfm.config, report_enabled=True, ontology_pinned_snapshot_id="fixed-old")
    pid = dfm.project("create", name="保留原工程")["project_id"]
    model = temp / "part.step"
    model.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=pid, path=str(model))
    confirm_step_facts(dfm, pid)
    store = dfm._store(pid)
    before = store.load()
    monkeypatch.setattr(dfm_tool, "get_dfm_service", lambda: dfm)
    monkeypatch.setattr(dfm_tool, "_session_projects", {})
    sync = SimpleNamespace(ensure_current_not_revoked=lambda: None, sync_once=lambda: pytest.fail("fixed"))
    dfm.ontology_synchronizer = sync

    def discover():
        return json.loads(dfm_tool._call("analysis", {"action": "discover", "project_id": pid}, session_id="test"))

    refused = discover()
    assert refused["error"]["code"] == "report_catalog_missing"
    assert "fixed-old" in refused["error"]["message"]
    dfm.config = replace(dfm.config, ontology_pinned_snapshot_id="")
    sync.sync_once = lambda: None
    assert "发布状态" in discover()["error"]["message"]
    paused = store.load()
    assert paused.inputs == before.inputs and paused.facts == before.facts
    assert not paused.plans and not paused.runs and not paused.discovery_snapshots
    sync.sync_once = lambda: dfm.ontology_store.install_package(_package(classified=True))
    assert discover()["ok"]
    assert store.load().discovery_snapshots and store.load().inputs == before.inputs


@pytest.fixture
def ready_report_project(service, monkeypatch, request):
    dfm, temp = service
    dfm.ontology_store.install_package(_package(classified=getattr(request, "param", True)))
    capability = {
        "contract_version": "dfm.geometry/v2", "engine_version": "fixture",
        "schema_bundle_version": "fixture", "dependency_fingerprint": "f" * 64,
        "geometrics": [{"geometric_id": "G_WALL_THK_MIN", "support_status": "supported",
                        **wall_geometric_capability()["G_WALL_THK_MIN"]}],
    }

    class AvailableAnalyzer:
        key, version, supported_inputs = "occt_cpp", "test", ("step",)

        @staticmethod
        def capability(_context):
            return Capability("occt_cpp", CapabilityStatus.AVAILABLE, "test")

    dfm.registry.register(AvailableAnalyzer())
    dfm.occt_geometry_capability = capability
    dfm.ontology_store.configure_geometric_bindings(geometry_binding_index(capability))
    monkeypatch.setattr(dfm, "_ensure_occt_geometry_capability", lambda _project: capability)
    project_id = dfm.project("create", name="Source project name")["project_id"]
    source = temp / "internal-file.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))
    confirm_step_facts(dfm, project_id)
    dfm.analysis("discover", project_id=project_id)
    store = dfm._store(project_id)
    current = store.load()
    snapshot = current.discovery_snapshots[-1]
    feature = FeatureRecord("feature.wall", "main_wall", [], 1.0, status="confirmed",
                            input_sha256=current.inputs[0].sha256)
    def frozen_fixture(value):
        value = replace(value, features=[feature], capabilities={
            **value.capabilities, "geometry_discovery": {
                "geometry_capability": capability,
                "inputs": {current.inputs[0].sha256: {"worker_snapshot_id": "snapshot.worker"}},
            },
        })
        return dfm.discovery._freeze_snapshot(value, snapshot.provider_versions)[0]
    store.update(frozen_fixture)
    return dfm, project_id, store


@pytest.mark.parametrize("ready_report_project", [False], indirect=True)
def test_unclassified_publication_requires_update_before_new_plan(ready_report_project):
    dfm, project_id, store = ready_report_project
    before = store.load()
    with pytest.raises(DFMError) as caught:
        dfm.analysis("plan", project_id=project_id, analyzer_key="occt_cpp")
    assert caught.value.code == "report_catalog_missing"
    assert "风险分类" in caught.value.message and "同步" in caught.value.message
    after = store.load()
    assert after.plans == before.plans
    assert after.runs == before.runs


def test_rejected_display_name_creates_no_analysis_plan_or_run(ready_report_project, monkeypatch):
    dfm, project_id, store = ready_report_project
    calls = []

    def reject(value, *, cover_fields):
        calls.append((value, cover_fields))
        raise DFMError("report_display_name_too_long", "请调整报告显示名。")

    monkeypatch.setattr("tools.dfm.service.validate_report_display_name", reject)
    before = store.load()
    with pytest.raises(DFMError) as caught:
        dfm.analysis("plan", project_id=project_id, analyzer_key="occt_cpp", report_display_name="长名称")
    assert caught.value.code == "report_display_name_too_long"
    assert calls[0][0] == "长名称"
    after = store.load()
    assert after.plans == before.plans
    assert after.runs == before.runs
    assert after.inputs == before.inputs
    assert not after.capabilities.get("review_save_failure")


@pytest.mark.parametrize("name,fragment", [
    ("14.stp DFM Analysis", "14.stp"),
    ("壳体 CHECK_WALL", "CHECK_WALL"),
    ("壳体 V1.2", "V1.2"),
])
def test_visible_text_violation_rejected_before_saving_plan(ready_report_project, name, fragment):
    dfm, project_id, store = ready_report_project
    before = store.load()
    with pytest.raises(DFMError) as caught:
        dfm.analysis("plan", project_id=project_id, analyzer_key="occt_cpp", report_display_name=name)
    assert caught.value.code == "report_display_name_invalid"
    assert fragment in caught.value.message and "请只写零件名称" in caught.value.message
    after = store.load()
    assert after.plans == before.plans
    assert after.runs == before.runs


@pytest.mark.parametrize("name", [
    "圆角支柱V15联调件", "通孔支柱V15联调件", "零件分析", "复杂结构8-2全量报告",
    "薄钢高槽测试夹具", "薄钢低槽测试夹具",
])
def test_sample_display_names_can_be_saved(ready_report_project, name):
    dfm, project_id, store = ready_report_project
    dfm.analysis("plan", project_id=project_id, analyzer_key="occt_cpp", report_display_name=name)
    assert store.load().plans[-1].report_metadata["display_name"]["text"] == name


def test_validated_name_and_catalog_are_saved_in_plan_without_changing_source(ready_report_project, monkeypatch):
    dfm, project_id, store = ready_report_project
    calls = []
    # The measured-layout contract is tested with Chromium in test_display_name;
    # this test isolates the service boundary and never runs geometry.
    measured = json.loads((Path(__file__).with_name("fixtures") / "report_display_names.json")
                          .read_text(encoding="utf-8"))["short"]

    def accept(value, *, cover_fields):
        calls.append((value, deepcopy(cover_fields)))
        return deepcopy(measured)

    monkeypatch.setattr("tools.dfm.service.validate_report_display_name", accept)
    before = store.load()
    result = dfm.analysis("plan", project_id=project_id, analyzer_key="occt_cpp", report_display_name=measured["text"])
    assert "plan" in result, result
    saved = store.load().plans[-1]
    assert result["plan"]["plan_id"] == saved.plan_id
    assert saved.report_metadata["display_name"] == measured
    assert calls == [(measured["text"], {
        "analysis_date": saved.created_at[:10],
        "ruleset": saved.report_metadata["source"]["rule_set_version"],
    })]
    assert saved.report_metadata["source"]["snapshot_id"] == saved.ontology_snapshot_id
    assert saved.report_metadata["report_catalog"]["categories"]
    sources = validate_report_discovery_sources(saved)
    assert saved.discovery_snapshot_refs[0] in {
        entry["snapshot"]["snapshot_id"] for entry in sources["snapshots"]
    }
    assert sources["snapshots"][0]["geometry_features"][0]["feature_id"] == "feature.wall"
    assert store.load().inputs == before.inputs
    assert store.load().runs == before.runs
    # The C0 fallback leaves the new Plan readable but must not execute it.
    monkeypatch.setattr(type(dfm.jobs), "SUPPORTED_REPORT_FORMATS", ())
    with pytest.raises(DFMError) as caught:
        dfm.analysis("start", project_id=project_id, plan_id=saved.plan_id)
    assert caught.value.code == "report_version_unsupported"
    assert store.load().runs == before.runs


def test_disabled_v2_keeps_legacy_plan_shape_without_font_dependency(ready_report_project, monkeypatch):
    dfm, project_id, store = ready_report_project
    dfm.config = replace(dfm.config, report_enabled=False)
    monkeypatch.setattr("tools.dfm.service.validate_report_display_name",
                        lambda *_a, **_k: pytest.fail("Legacy plans must not measure a v2 cover"))
    result = dfm.analysis("plan", project_id=project_id, analyzer_key="occt_cpp", report_display_name="14.stp DFM Analysis")
    assert "plan" in result, result
    saved = store.load().plans[-1]
    assert saved.report_metadata is None
    assert "report_metadata" not in saved.to_dict()
