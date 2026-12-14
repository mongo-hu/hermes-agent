"""Report-only publication projection, immutable plans and compatibility guards."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from tools.dfm.analyzers.base import AnalyzerContext
from tools.dfm.contracts import PlanRecord, RunRecord, RunStatus
from tools.dfm.errors import DFMError
from tools.dfm.ontology import LocalOntologyStore
from tools.dfm.processes.injection import InjectionProcessAdapter
from tools.dfm.processes.occt_injection import compile_occt_injection_plan
from tools.dfm.report_catalog import (
    compile_report_catalog, freeze_report_metadata, require_report_support,
    select_report_metadata, validate_report_catalog,
)


CHECK = "check.main_wall_minimum_thickness"
PACKAGE = Path(__file__).resolve().parents[3] / "tools/dfm/scopes/injection/ontology_snapshot_v2.json"


def _rehash(value):
    value.pop("content_sha256", None)
    value["content_sha256"] = hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    return value


def _package(*, classified=True):
    value = json.loads(PACKAGE.read_text(encoding="utf-8"))
    value["schema_version"] = 5
    for concept in value["concepts"]:
        for key in ("aliases", "data_schema", "properties"):
            if key in concept:
                concept[f"{key}_json"] = concept.pop(key)
    for relation in value["relations"]:
        relation["qualifiers_json"] = relation.pop("qualifiers")
    for option in value["factor_options"]:
        option["value_json"] = option.pop("value")
    for rule in value["rules"]:
        criterion = {key: rule.pop(key) for key in ("expression", "comparator", "threshold", "result_unit")}
        criterion["criterion_id"] = "minimum"
        rule["acceptance_criteria_json"] = [[criterion]]
        rule["conditions_json"] = rule.pop("conditions")
        rule["evaluation_gate_json"] = None
        rule["severity"] = "medium"
        rule["severity_rationale"] = "Released engineering rule."
    if classified:
        for identifier, name in (("RISK_ZZ", "新增分类"), ("RISK_STEEL", "模具强度类风险"), ("RISK_THK", "壁厚类风险"), ("RISK_EMPTY", "未配置检查类风险")):
            value["concepts"].append({
                "concept_id": identifier, "concept_type": "risk_category",
                "name_zh": name, "name_en": "", "definition": "发布定义",
                "aliases_json": [], "data_schema_json": {}, "properties_json": {},
                "status": "active",
            })
        for identifier in ("RISK_STEEL", "RISK_THK"):
            value["relations"].append({
                "relation_id": f"assignment.{identifier}", "subject_id": CHECK,
                "predicate": "HAS_RISK_CATEGORY", "object_id": identifier,
                "qualifiers_json": {}, "sort_order": 1,
            })
    return _rehash(value)


@pytest.fixture
def compiled(tmp_path):
    store = LocalOntologyStore(tmp_path / "catalog.sqlite3")
    store.install_package(_package())
    return store.compile("injection", {"material": "ABS"}, [])


def _metadata(compiled):
    return freeze_report_metadata(
        compiled.report_catalog, snapshot_id=compiled.identity.snapshot_id,
        snapshot_sha256=compiled.identity.content_sha256,
    )


def _plan(compiled, metadata=None):
    return PlanRecord(
        "plan.report", "step", ["occt_cpp"], "ready", "2026-11-25T00:00:00Z",
        process="injection", ontology_snapshot_id=compiled.identity.snapshot_id,
        ontology_snapshot_sha256=compiled.identity.content_sha256,
        report_metadata=metadata,
        coverage_gaps=[{"check_id": CHECK, "reason": "unsupported_geometric"}],
    )


def test_catalog_keeps_empty_categories_multiple_assignments_and_unclassified_checks(compiled):
    catalog = compiled.report_catalog
    assert catalog["category_order"] == ["RISK_THK", "RISK_STEEL", "RISK_EMPTY", "RISK_ZZ"]
    checks = {row["check_id"]: row for row in catalog["checks"]}
    assert checks[CHECK]["risk_category_ids"] == ["RISK_THK", "RISK_STEEL"]
    assert checks["check.main_wall_minimum_draft"]["risk_category_ids"] == []
    assert not any("RISK_EMPTY" in row["risk_category_ids"] for row in checks.values())
    assert checks[CHECK]["feature_type_ids"] == ["feature.main_wall"]
    assert {row["rule_version_id"] for row in catalog["rules"]} == {
        row["rule_version_id"] for row in _package()["rules"]
    }
    rule = next(row for row in catalog["rules"] if row["check_id"] == CHECK)
    assert rule["acceptance_criteria"] == _package()["rules"][0]["acceptance_criteria_json"]
    assert "severity" not in rule


def test_display_terms_come_from_same_snapshot_check_closure(compiled):
    terms = compiled.report_catalog["display_terms"]
    package = _package()
    scoped = {check["check_id"] for check in compiled.report_catalog["checks"]} | {"process.injection"}
    wanted = {relation["object_id"] for relation in package["relations"] if relation["subject_id"] in scoped
              and relation["predicate"] in {"USES_OPERAND", "REQUIRES_FACTOR"}}
    assert {row["concept_id"] for row in terms["concepts"]} == wanted
    source = {row["concept_id"]:row for row in package["concepts"]}
    assert all(row["name"] == source[row["concept_id"]]["name_zh"] for row in terms["concepts"])
    assert all(row["factor_id"] in wanted for row in terms["factor_options"])
    assert {row["concept_id"] for row in terms["operands"]}.issubset(wanted)


@pytest.mark.parametrize("defect", ["alias", "foreign_check", "foreign_concept", "empty_name"])
def test_display_terms_reject_corrupt_aliases_or_names(compiled, defect):
    catalog = deepcopy(compiled.report_catalog)
    terms = catalog["display_terms"]
    if defect == "alias":
        terms["operands"].append(deepcopy(terms["operands"][0]))
    elif defect == "foreign_check":
        terms["operands"][0]["check_id"] = "foreign.check"
    elif defect == "foreign_concept":
        terms["operands"][0]["concept_id"] = "foreign.metric"
    else:
        terms["concepts"][0]["name"] = ""
    with pytest.raises(DFMError):
        validate_report_catalog(catalog, snapshot_id=compiled.identity.snapshot_id, snapshot_sha256=compiled.identity.content_sha256)


def test_display_terms_preserve_unknown_nested_fields_and_legacy_absence(compiled):
    catalog = deepcopy(compiled.report_catalog)
    catalog["display_terms"]["future"] = {"nested":["保留"]}
    before = deepcopy(catalog)
    frozen = freeze_report_metadata(catalog, snapshot_id=compiled.identity.snapshot_id, snapshot_sha256=compiled.identity.content_sha256)
    assert frozen["report_catalog"] == before == catalog
    catalog.pop("display_terms")
    validate_report_catalog(catalog, snapshot_id=compiled.identity.snapshot_id, snapshot_sha256=compiled.identity.content_sha256)


def test_report_projection_does_not_change_rule_compilation_or_worker_coverage(tmp_path):
    store = LocalOntologyStore(tmp_path / "catalog.sqlite3")
    original = _package(classified=False)
    store.install_package(original)
    store.configure_geometric_bindings({})
    before = store.compile("injection", {"material": "ABS"}, [])
    classified = _package()
    classified["snapshot_id"] += ".classified"
    store.install_package(_rehash(classified))
    after = store.compile("injection", {"material": "ABS"}, [])
    assert before.report_catalog is None
    assert after.report_catalog["rules"]
    assert after.rules == before.rules
    assert after.rule_bindings == before.rule_bindings
    assert after.skipped_checks == before.skipped_checks


def test_legacy_schema2_has_no_catalog_and_keeps_compiling(tmp_path):
    store = LocalOntologyStore(tmp_path / "legacy.sqlite3")
    store.install_package(json.loads(PACKAGE.read_text(encoding="utf-8")))
    assert store.compile("injection", {"material": "ABS"}, []).report_catalog is None


def test_process_adapters_keep_complete_catalog_when_worker_cannot_execute_checks(tmp_path):
    store = LocalOntologyStore(tmp_path / "process.sqlite3")
    store.install_package(_package())
    adapter = InjectionProcessAdapter(ontology_store=store)
    context = AnalyzerContext(project_id="project.report", project_dir=tmp_path, input_mode="step", inputs=[])
    ordinary = adapter.compile(context, {"material": "ABS"})
    unavailable_capability = {
        "contract_version": "dfm.geometry/v2",
        "geometrics": [{"geometric_id": "G_WALL_THK_MIN", "support_status": "unsupported"}],
    }
    worker_plan = compile_occt_injection_plan(adapter, context, {}, unavailable_capability)
    assert worker_plan.report_catalog == ordinary.report_catalog
    assert worker_plan.report_catalog["rules"]
    assert worker_plan.rule_bindings == []
    assert worker_plan.skipped_checks


@pytest.mark.parametrize("corruption", ["missing_category", "inactive_category", "empty_name", "wrong_source"])
def test_corrupt_projection_cannot_downgrade_to_legacy(tmp_path, corruption):
    path = tmp_path / "damaged.sqlite3"
    store = LocalOntologyStore(path)
    store.install_package(_package())
    identity = store.identity().to_dict()
    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row
        if corruption == "missing_category":
            connection.execute("DELETE FROM ontology_concept WHERE concept_id='RISK_THK'")
        elif corruption == "inactive_category":
            connection.execute("UPDATE ontology_concept SET status='retired' WHERE concept_id='RISK_THK'")
        elif corruption == "empty_name":
            connection.execute("UPDATE ontology_concept SET name_zh='',name_en='' WHERE concept_id='RISK_THK'")
        else:
            identity["snapshot_id"] = "another.snapshot"
        with pytest.raises(DFMError) as exc:
            compile_report_catalog(connection, identity)
    assert exc.value.code in {"report_catalog_invalid", "report_snapshot_mismatch"}


def test_plan_and_run_preserve_report_metadata_without_aliases(compiled):
    metadata = _metadata(compiled)
    metadata["display_name"] = "已确认的产品名称"
    metadata["future_extension"] = {"nested": ["原样保留"]}
    plan = _plan(compiled, metadata)
    wire = plan.to_dict()
    restored = PlanRecord.from_dict(wire)
    wire["report_metadata"]["future_extension"]["nested"].append("mutation")
    assert restored.report_metadata == metadata
    assert plan.report_metadata == metadata
    run = RunRecord("run.report", "step", "worker", RunStatus.QUEUED,
                    plan.created_at, plan.created_at, plan_id=plan.plan_id,
                    plan_snapshot=plan.to_dict())
    reloaded = RunRecord.from_dict(json.loads(json.dumps(run.to_dict(), ensure_ascii=False)))
    assert PlanRecord.from_dict(reloaded.plan_snapshot) == plan
    assert reloaded.plan_snapshot["coverage_gaps"] == plan.coverage_gaps


def test_old_plan_omits_optional_metadata_even_after_save(compiled):
    plan = _plan(compiled)
    assert "report_metadata" not in PlanRecord.from_dict(plan.to_dict()).to_dict()
    assert select_report_metadata(compiled.report_catalog, snapshot_id=compiled.identity.snapshot_id,
                                  snapshot_sha256=compiled.identity.content_sha256, enabled=True,
                                  parent_plan=plan) is None


def test_flag_only_selects_new_plan_and_continuations_keep_frozen_copy(compiled):
    args = dict(snapshot_id=compiled.identity.snapshot_id, snapshot_sha256=compiled.identity.content_sha256)
    assert select_report_metadata(compiled.report_catalog, **args) is None
    selected = select_report_metadata(compiled.report_catalog, enabled=True, **args)
    plan = _plan(compiled, selected)
    inherited = select_report_metadata(None, enabled=False, parent_plan=plan, **args)
    assert inherited == selected
    inherited["report_catalog"]["categories"][0]["name"] = "changed"
    assert plan.report_metadata == selected
    with pytest.raises(DFMError, match="original publication"):
        select_report_metadata(compiled.report_catalog, parent_plan=plan,
                               snapshot_id="updated.snapshot", snapshot_sha256="b" * 64)
    with pytest.raises(DFMError) as exc:
        select_report_metadata(None, enabled=True, **args)
    assert exc.value.code == "report_catalog_missing"


@pytest.mark.parametrize("future_field", ["contract_version", "report_format_version"])
def test_future_metadata_roundtrips_but_execution_is_rejected(compiled, future_field):
    metadata = _metadata(compiled)
    metadata[future_field] = "future/version"
    plan = PlanRecord.from_dict(_plan(compiled, metadata).to_dict())
    assert plan.report_metadata == metadata
    with pytest.raises(DFMError) as exc:
        require_report_support(plan)
    assert exc.value.code == "report_version_unsupported"
    assert plan.to_dict()["report_metadata"] == metadata


def test_compatibility_guard_allows_legacy_and_blocks_new_before_mutation(compiled):
    require_report_support(_plan(compiled), supported_formats=())
    plan = _plan(compiled, _metadata(compiled))
    before = plan.to_dict()
    with pytest.raises(DFMError) as exc:
        require_report_support(plan, supported_formats=())
    assert exc.value.code == "report_version_unsupported"
    assert plan.to_dict() == before
    require_report_support(plan)
    with pytest.raises(DFMError) as exc:
        require_report_support(replace(plan, ontology_snapshot_sha256="b" * 64))
    assert exc.value.code == "report_snapshot_mismatch"


def test_catalog_rejects_rule_assigned_to_another_check(compiled):
    catalog = deepcopy(compiled.report_catalog)
    catalog["rules"][0]["check_id"] = "missing.check"
    with pytest.raises(DFMError) as exc:
        validate_report_catalog(catalog, snapshot_id=compiled.identity.snapshot_id,
                                snapshot_sha256=compiled.identity.content_sha256)
    assert exc.value.code == "report_catalog_invalid"
