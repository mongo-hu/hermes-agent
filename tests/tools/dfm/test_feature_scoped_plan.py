"""Instance planning scales with factor profiles while preserving operand scope."""
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.tools.dfm.test_catalog_alignment import (
    appearance_payload, operations, rehash, wall_geometric_capability,
)
from tools.dfm.contracts import EffectiveRule, FactRecord, FeatureRecord, GeometricRuleBinding, GeometricRuleOperand
from tools.dfm.errors import DFMError
from tools.dfm.ontology import LocalOntologyStore
from tools.dfm.processes.base import ProcessPlan
from tools.dfm.processes.feature_scoped_plan import compile_feature_scoped_plan
from tools.dfm.service import DFMService

CHECK = "C_PAD_ROOT_FILLET"


@pytest.fixture
def runtime():
    payload = appearance_payload(check_id=CHECK)
    factor = next(row for row in payload["concepts"] if row["concept_id"] == "F_APPR_REGION_REQ")
    factor["properties_json"].update(impact_scope="特征实例级", default_value=None)
    store = LocalOntologyStore.from_package(rehash(payload))
    store.configure_geometric_bindings(wall_geometric_capability())
    service = object.__new__(DFMService)
    service.ontology_store = store
    service.occt_geometry_capability = {"contract_version": "dfm.geometry/v2", "geometrics": [
        {"geometric_id": gid, "support_status": "supported", **row}
        for gid, row in wall_geometric_capability().items()
    ]}

    def compile_template(facts):
        compiled = store.compile("injection", {"material": "ABS"}, operations(), scoped_facts=facts)
        return ProcessPlan("injection", "test", "test", "test", compiled.rules, [], set(),
            rule_bindings=compiled.rule_bindings, binding_selectors=compiled.binding_selectors,
            skipped_checks=compiled.skipped_checks)

    yield service, Mock(side_effect=compile_template)
    store.close()


def inputs(count=1):
    features = [FeatureRecord(f"wall-{i}", "main_wall", [], 1.0, status="confirmed") for i in range(count)]
    return (SimpleNamespace(features=features, facts=[], capabilities={}, review_groups=[]),
            SimpleNamespace(feature_refs=[f.feature_id for f in features],
                            worker_snapshot_id="snapshot", forming_scopes=[]))


def fact(identity, value, *, check_id=CHECK, status="confirmed"):
    return FactRecord(f"fact-{identity}", "appr_region_req", value, "user", status,
                      check_id=check_id, feature_id=identity)


def compile_plan(runtime, manifest, snapshot, *, scoped=None, scopes=None, bind=None):
    service, compiler = runtime
    return compile_feature_scoped_plan(manifest, snapshot, scoped or {},
        compile_template=compiler, bind_scope=bind or service._bind_geometric_scope,
        analysis_scopes=scopes or Mock(side_effect=AssertionError("Check-specific facts need no scope query")))


def test_hundreds_of_answers_expand_each_primary_once_and_share_rule_templates(runtime):
    manifest, snapshot = inputs(602)
    manifest.facts = [fact(f"wall-{i}", "外观" if i % 2 else "非外观") for i in range(600)]
    before = json.dumps([f.to_dict() for f in manifest.facts], sort_keys=True)
    bind = Mock(wraps=runtime[0]._bind_geometric_scope)
    plan = compile_plan(runtime, manifest, snapshot, bind=bind)
    assert runtime[1].call_count == 3  # Missing default and the two published Factor branches.
    targets = [identity for call in bind.call_args_list for identity in call.kwargs["primary_feature_refs"]]
    assert len(targets) == len(set(targets)) == 602
    assert [row.feature_refs[0] for row in plan.rule_bindings] == [f"wall-{i}" for i in range(600)]
    assert all(row.rule_id == ("R_外观" if i % 2 else "R_非外观") for i, row in enumerate(plan.rule_bindings))
    assert {identity for gap in plan.skipped_checks for identity in gap.details["feature_refs"]} == {"wall-600", "wall-601"}
    assert json.dumps([f.to_dict() for f in manifest.facts], sort_keys=True) == before


def test_check_overrides_last_answer_and_uncovered_instance_remain_separate(runtime):
    manifest, snapshot = inputs(3)
    manifest.facts = [fact("wall-0", "非外观", check_id=None), fact("wall-0", "外观"),
                      fact("wall-1", "未发布"), fact("wall-2", "外观", status="rejected")]
    scopes = Mock(return_value=[{"feature": feature, "check_id": CHECK} for feature in manifest.features])
    plan = compile_plan(runtime, manifest, snapshot, scoped={CHECK: {"appr_region_req": "非外观"}}, scopes=scopes)
    scopes.assert_called_once_with(manifest, snapshot)
    assert {tuple(row.feature_refs): row.rule_id for row in plan.rule_bindings} == {
        ("wall-0",): "R_外观", ("wall-2",): "R_非外观",
    }
    assert [(gap.reason, gap.details["feature_refs"]) for gap in plan.skipped_checks] == [
        ("factor_combination_uncovered", ["wall-1"]),
    ]


def test_review_exclusion_and_snapshot_inventory_still_filter_instance_answers(runtime):
    manifest, snapshot = inputs(3)
    manifest.facts = [fact(feature.feature_id, "外观") for feature in manifest.features]
    manifest.capabilities = {"feature_exclusions": {"": {"wall-1": {}}}}
    snapshot.feature_refs = ["wall-0", "wall-1"]
    plan = compile_plan(runtime, manifest, snapshot)
    assert [row.feature_refs for row in plan.rule_bindings] == [["wall-0"]]
    assert not plan.skipped_checks


def test_template_cache_never_survives_changed_answers(runtime):
    manifest, snapshot = inputs()
    manifest.facts = [fact("wall-0", "外观")]
    first = compile_plan(runtime, manifest, snapshot)
    manifest.facts = [fact("wall-0", "非外观")]
    second = compile_plan(runtime, manifest, snapshot)
    assert first.rule_bindings[0].rule_id == "R_外观"
    assert second.rule_bindings[0].rule_id == "R_非外观"
    assert runtime[1].call_count == 4


def test_without_instance_answers_uses_one_unrestricted_binding(runtime):
    manifest, snapshot = inputs()
    bind = Mock(wraps=runtime[0]._bind_geometric_scope)
    plan = compile_plan(runtime, manifest, snapshot, bind=bind)
    assert not plan.rule_bindings
    assert plan.skipped_checks[0].details["feature_refs"] == ["wall-0"]
    assert bind.call_count == runtime[1].call_count == 1
    assert not bind.call_args.kwargs


@pytest.mark.parametrize("linked", [False, True])
def test_primary_filter_keeps_external_reference_operands_and_ambiguity_guard(runtime, linked):
    service, _ = runtime
    boss = FeatureRecord("boss", "hollow_boss", [], 1.0,
        relationships=[{"target_feature_id": "wall-1"}] if linked else [])
    manifest, snapshot = inputs(2)
    manifest.features.append(boss)
    snapshot.feature_refs.append("boss")
    plan = ProcessPlan("injection", "test", "test", "test", {"rule": EffectiveRule(1.0, "mm", "test")}, [], set(),
        rule_bindings=[GeometricRuleBinding("binding", "G_BOSS_T", "rule", ">=", "identity",
            additional_operands=[GeometricRuleOperand("reference", "G_WALL_THK_MIN")])],
        binding_selectors={"binding": {"actual": {"feature_kind": "hollow_boss"},
                                        "reference": {"feature_kind": "main_wall"}}})
    if not linked:
        with pytest.raises(DFMError) as failure:
            service._bind_geometric_scope(plan, manifest, snapshot, primary_feature_refs={"boss"})
        assert failure.value.code == "analysis_operand_ambiguous"
    else:
        bound = service._bind_geometric_scope(plan, manifest, snapshot, primary_feature_refs={"boss"})
        assert bound.rule_bindings[0].feature_refs == ["boss"]
        assert bound.rule_bindings[0].additional_operands[0].feature_refs == ["wall-1"]
