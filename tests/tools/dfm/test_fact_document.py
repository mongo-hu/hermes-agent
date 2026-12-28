"""Public facts retain their engineering meaning without internal identifiers."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import hashlib
import json
import math

import pytest

from tests.tools.dfm.test_report_input import report_case
from tools.dfm.contracts import GeometricResultRecord, PlanRecord
from tools.dfm.evaluation.engine import EvaluationEngine
from tools.dfm.errors import DFMError
from tools.dfm.reporting.fact_document import project_fact_document
from tools.dfm.reporting.fact_runtime import read_worker_support
from tools.dfm.reporting.report_input import materialize_report_input, read_report_input


def _seal(payload):
    payload.pop("content_sha256", None)
    payload["content_sha256"] = hashlib.sha256(json.dumps(payload, ensure_ascii=False,
        sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return payload


@pytest.fixture
def fact_input(report_case):
    root, manifest, run, sources = report_case
    frozen = deepcopy(run.plan_snapshot)
    catalog = frozen["report_metadata"]["report_catalog"]
    catalog["checks"].append({"check_id":"check.other", "name":"其他检查", "risk_category_ids":[], "feature_type_ids":[], "rule_version_ids":[]})
    catalog["display_terms"] = {"contract_version":"dfm.report-display-terms/v1", "concepts":[
        {"concept_id":"G_WALL_THK_MIN", "name":"最小壁厚", "kind":"metric", "runtime_key":"", "unit":"mm"},
        {"concept_id":"factor.material", "name":"材料", "kind":"factor", "runtime_key":"material", "unit":""}],
        "operands":[{"check_id":"check.thickness", "alias":"actual", "concept_id":"G_WALL_THK_MIN"}],
        "factor_options":[{"factor_id":"factor.material", "value":"ABS", "name":"ABS塑料"}]}
    catalog["rules"][0].update({"explanation_text":"依据G_WALL_THK_MIN，壁厚≥3 mm。", "recommendation_template":"保持壁厚均匀；厚度不足时增厚至3 mm。临时定级为低，待工程审核后调整。"})
    run = replace(run, plan_snapshot=frozen)
    manifest = replace(manifest, runs=[run])
    artifact = materialize_report_input(root, manifest, run, sources)
    return read_report_input(root, artifact, run=run)


def test_complete_four_states_are_distinct_from_check_coverage(fact_input):
    before = deepcopy(fact_input)
    projection = project_fact_document(fact_input)
    doc = projection.document
    assert fact_input == before
    assert doc["counts"]["evaluations"] == {"pass":1,"fail":1,"indeterminate":1,"not_applicable":1,"total":4}
    assert {key:doc["counts"]["checks"][key] for key in ("configured","evaluated","failed","incomplete","unsupported")} == {
        "configured":2,"evaluated":1,"failed":1,"incomplete":0,"unsupported":1}
    assert doc["counts"]["checks"]["status_counts"] == {"fail":1,"incomplete":0,"pass":0,"unsupported":1,"absent":0}
    assert [category["name"] for category in doc["categories"]] == ["壁厚类风险","空类别","未分类"]
    assert doc["categories"][1]["check_count"] == 0
    assert doc["categories"][1]["checks"] == []
    assert "0/0" not in json.dumps(doc,ensure_ascii=False)
    assert projection.issue_sources == {1:"evaluation.1"}
    issue = doc["issues"][0]
    assert issue["measured"][0]["value"] == 2
    assert issue["judgment"]["kind"] == "range"
    assert issue["judgment"]["axis"]["min"] < 2 < 3 < issue["judgment"]["axis"]["max"]
    assert issue["location"]["kind"] == "unmarked"
    assert doc["report"]["material"] == "未记录"


def test_public_whitelist_cleans_maintenance_not_engineering_advice(fact_input):
    rule = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]["rules"][0]
    rule["recommendation_template"] += "维护编号：INT-22；Excel单元格：Sheet1!B2；内部编号：rule.thickness；文件 C:/secret/model.step。材料ABS、M4、0.12345678901234566 mm和3/4比例保留。"
    fact_input["plan_snapshot"]["report_metadata"]["future_extension"] = {"secret":"should-not-leak"}
    text = json.dumps(project_fact_document(_seal(fact_input)).document,ensure_ascii=False)
    for forbidden in ("G_WALL_THK_MIN","临时定级","待工程审核","严重度","INT-22","Sheet1!B2","rule.thickness","C:/secret",".step","should-not-leak","evaluation.1","plan.test","run.test","feature.1"):
        assert forbidden not in text
    for preserved in ("保持壁厚均匀","增厚至3 mm","最小壁厚","ABS","M4","0.12345678901234566 mm","3/4"):
        assert preserved in text


def test_citation_is_never_used_as_rule_explanation_but_advice_meaning_remains(fact_input):
    rule = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]["rules"][0]
    rule["name"] = "普通凸台－凸台壁厚 - rule.thickness"
    rule["explanation_text"] = "Protolabs — Injection Molding Design Guidelines；Excel来源：V1.3.0_受控修订1.xlsx / 29_规则库 / 第6行 / rule_id=A6、check_id=B6、operand=AK6 / sha256=" + "f"*64
    rule["recommendation_template"] = "按rule.thickness复核，壁厚差≤25%。"
    doc = project_fact_document(_seal(fact_input)).document
    block = doc["categories"][0]["checks"][0]
    assert block["rule_explanation"] == "规则库未提供说明"
    assert block["rule_advice"] == "按普通凸台－凸台壁厚复核，壁厚差≤25%。"
    text = json.dumps(doc,ensure_ascii=False)
    assert all(token not in text for token in ("xlsx", "Excel", "rule_id", "AK6", "sha256", "rule.thickness"))


def test_source_envelopes_and_maintenance_lines_never_enter_rule_prose(fact_input):
    rule = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]["rules"][0]
    rule["explanation_text"] = ("V1.3.0 (1)24!A6:W6；2026-11-24确认；Excel来源：源表.xlsx；"
        "工作表：规则库；第 6 行；rule_id=A6/check_id=B6；sha256=" + "a" * 64 +
        "\n柱壁与邻近主体壁厚的比值；Excel来源：源表.xlsx / 第8行\nV1.3.0确认问卷28、29项及补充裁决")
    rule["citation_refs"] = [{"text":"Never display this source", "uri":"private.xlsx"}]
    rule["recommendation_template"] = "低于下限：增厚至3 mm。\n高于上限：减薄并保持均匀。"
    doc = project_fact_document(_seal(fact_input)).document
    block = doc["categories"][0]["checks"][0]
    assert block["rule_explanation"] == "柱壁与邻近主体壁厚的比值"
    assert block["rule_advice"] == "低于下限：增厚至3 mm。\n高于上限：减薄并保持均匀。"
    text = json.dumps(doc, ensure_ascii=False)
    for forbidden in ("Excel", "xlsx", "工作表", "第 6 行", "rule_id", "check_id", "sha256", "V1.3.0", "2026-11-24", "问卷", "补充裁决", "Never display"):
        assert forbidden not in text


@pytest.mark.parametrize("source", [
    "03_规则库_主体壁_壁厚范围!U6",
    "'03 规则库'!$U$6:$W$8",
    "本表03页（03_规则库_主体壁_壁厚范围!U6）“其他注意事项”第4条；Protolabs Network — Injection molding design guide",
    "面向制造和装配的产品设计指南(第二版)——钟元，P150",
])
def test_bare_cell_and_bibliographic_sources_do_not_become_explanations(fact_input, source):
    rule = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]["rules"][0]
    rule["explanation_text"] = source
    block = project_fact_document(_seal(fact_input)).document["categories"][0]["checks"][0]
    assert block["rule_explanation"] == "规则库未提供说明"


def test_cell_source_and_author_prefix_do_not_remove_engineering_conditions(fact_input):
    rule = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]["rules"][0]
    rule["explanation_text"] = ("3≥t≥1mm时适用此规则；03_规则库_主体壁_壁厚范围!U6\n"
                                "（双林许老师建议，十字交叉及以上，一票否决）\n"
                                "'规则说明'!$A$1，孔径大于壁厚时，孔边距需大于孔径")
    rule["recommendation_template"] = "低于下限：增厚至3 mm。\n高于上限：减薄并保持均匀。"
    block = project_fact_document(_seal(fact_input)).document["categories"][0]["checks"][0]
    assert block["rule_explanation"] == "3≥t≥1mm时适用此规则\n十字交叉及以上，一票否决\n孔径大于壁厚时，孔边距需大于孔径"
    assert block["rule_advice"] == "低于下限：增厚至3 mm。\n高于上限：减薄并保持均匀。"


@pytest.mark.parametrize("rule_id", ["R_HOLLOW_BOSS_BOTTOM_THK_001", "R_HOLLOW_BOSS_BOTTOM_THK_002"])
def test_v14_through_hole_advice_keeps_its_applicability_restriction(rule_id):
    from tools.dfm.reporting.fact_document import _PublicText, _rule_prose
    rule = {"rule_id":rule_id, "recommendation_template":
        f"{rule_id}：已确认通孔业务上直接满足孔底厚度项；此可执行分支仍受本规则原Factor范围约束。\n"
        f"{rule_id}：尽量保持与周边壁厚均匀，确保填充时料流的速度与压力的稳定性；"}
    shown = _rule_prose(rule, "recommendation_template", _PublicText({}))
    assert shown == ("已确认通孔业务上直接满足孔底厚度项；此分支仍需满足本规则适用条件。\n"
                     "尽量保持与周边壁厚均匀，确保填充时料流的速度与压力的稳定性")
    assert rule_id not in shown and "Factor" not in shown


@pytest.mark.parametrize("rule_id", ["R_HOLE_BOTTOM_THK_003", "R_SLOT_BOTTOM_THK_003"])
def test_v14_source_row_reference_becomes_explicit_alternative_condition(rule_id):
    from tools.dfm.reporting.fact_document import _PublicText, _rule_prose
    rule = {"rule_id":rule_id,"recommendation_template":
        f"{rule_id}：Tb=0为有效通孔，直接满足本项；与下一行外观盲孔厚度要求为OR。\n"
        f"{rule_id}：有效Tb>0时Tb≥T−0.5mm即可；T−0.5为负值仍直接计算，不补充额外限制。\n"
        "相邻件保持原间距，下一行加强筋仍按原位置检查。"}
    shown = _rule_prose(rule, "recommendation_template", _PublicText({}))
    assert "Tb=0为有效通孔，直接满足本项；与外观盲孔厚度要求满足任一组。" in shown
    assert "有效Tb>0时Tb≥T−0.5mm即可；T−0.5为负值仍直接计算，不补充额外限制。" in shown
    assert "相邻件保持原间距，下一行加强筋仍按原位置检查。" in shown
    assert "与下一行外观盲孔厚度要求为OR" not in shown


def _set_recognition_coverage(fact_input, report_case, kind, *statuses):
    from tests.tools.dfm.test_report_input import _freeze_sources
    from tools.dfm.reporting.report_sources import discovery_snapshot_content_hash

    _, manifest, run, _ = report_case
    snapshot = replace(manifest.discovery_snapshots[0],
                       coverage=[{"feature_kind": kind, "status": status} for status in statuses])
    digest = discovery_snapshot_content_hash(snapshot, features=manifest.features, regions=[])
    manifest = replace(manifest, discovery_snapshots=[replace(snapshot, content_sha256=digest)])
    _, frozen = _freeze_sources(manifest, replace(run, plan_snapshot=fact_input["plan_snapshot"]))
    fact_input["plan_snapshot"] = frozen.plan_snapshot
    fact_input["discovery"] = deepcopy(frozen.plan_snapshot["report_metadata"]["discovery_sources"])


def test_absence_requires_fixed_structure_scope_and_is_not_incomplete_or_a_gap(fact_input, report_case):
    _set_recognition_coverage(fact_input, report_case, "rib", "complete")
    catalog = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]
    catalog["feature_types"].append({"feature_type_id":"feature.rib", "feature_kind":"rib", "name":"加强筋/肋"})
    catalog["checks"][1]["feature_type_ids"] = ["feature.rib"]
    fact_input["coverage_gaps"] = []
    fact_input["plan_snapshot"]["coverage_gaps"] = []
    doc = project_fact_document(_seal(fact_input), worker_support=({"rib"}, set())).document
    checks = doc["counts"]["checks"]
    assert checks["status_counts"] == {"fail":1,"incomplete":0,"pass":0,"unsupported":0,"absent":1}
    assert sum(checks["status_counts"].values()) == checks["configured"]
    category = doc["categories"][-1]
    assert category["check_count"] == 0 and category["configured_check_count"] == 1
    assert category["matrix_checks"] == [] and category["checks"] == []
    assert category["other_checks"][0]["state"] == "absent"
    assert not any(row["check_name"] == "其他检查" for row in doc["gaps"])
    # Missing feature-type scope is unknown, never silently absence.
    catalog["checks"][1]["feature_type_ids"] = []
    unknown = project_fact_document(_seal(fact_input)).document
    assert unknown["counts"]["checks"]["status_counts"]["unconfirmed"] == 1
    assert unknown["categories"][-1]["matrix_checks"] == []
    assert any(row["status"] == "unconfirmed" and row["check_name"] == "其他检查" for row in unknown["gaps"])


@pytest.mark.parametrize("statuses", [(), ("partial",), ("complete", "failed")])
def test_unverified_coverage_cannot_establish_absence(fact_input, report_case, statuses):
    _set_recognition_coverage(fact_input, report_case, "rib", *statuses)
    plan = fact_input["plan_snapshot"]
    catalog = plan["report_metadata"]["report_catalog"]
    fact_input["coverage_gaps"] = plan["coverage_gaps"] = []
    catalog["feature_types"].append({"feature_type_id": "rib", "feature_kind": "rib", "name": "筋"})
    catalog["checks"][1]["feature_type_ids"] = ["rib"]
    doc = project_fact_document(_seal(fact_input), worker_support=({"rib"}, set())).document
    assert doc["counts"]["checks"]["status_counts"]["unconfirmed"] == 1
    assert doc["counts"]["checks"]["absent"] == 0
    assert doc["categories"][-1]["unconfirmed_check_count"] == 1
    assert doc["categories"][-1]["matrix_checks"] == []
    assert any("覆盖不完整" in row["reason"] for row in doc["gaps"])


@pytest.mark.parametrize("support, state", [
    (None, "incomplete"), (({"main_wall"}, set()), "unsupported"),
    (({"main_wall"}, {"G_DEPTH"}), "incomplete"),
])
def test_present_structure_keeps_its_tile_and_explains_the_gap(fact_input, support, state):
    plan = fact_input["plan_snapshot"]
    catalog = plan["report_metadata"]["report_catalog"]
    fact_input["coverage_gaps"] = plan["coverage_gaps"] = []
    catalog["feature_types"].append({"feature_type_id": "wall", "feature_kind": "wall", "name": "主体壁"})
    catalog["checks"][1].update(feature_type_ids=["wall"], rule_version_ids=["rule.other"])
    catalog["rules"].append(dict(rule_version_id="rule.other", check_id="check.other", name="其他检查",
                                 conditions=[{"geometric_id": "G_DEPTH"}]))
    doc = project_fact_document(_seal(fact_input), worker_support=support).document
    tile, = doc["categories"][-1]["matrix_checks"]
    assert tile["state"] == state
    group, = [g for g in doc["gap_groups"] if g["status"] == state and
              any(i["check_name"] == "其他检查" for i in g["check_entries"])]
    assert group["reason"]
    if state == "incomplete":
        assert tile["gap_group_numbers"] == [group["number"]]
        assert "已识别到对应结构" in group["reason"]


@pytest.mark.parametrize("missing", ["feature", "criterion", "gate", "condition", "optional", "manifest"])
def test_complete_recognition_without_a_match_precedes_missing_measurements(
        fact_input, report_case, tmp_path, monkeypatch, missing):
    _set_recognition_coverage(fact_input, report_case, "irregular_hole", "complete")
    # Use the companion declaration, with no callable geometry program.
    worker = tmp_path / "bin/dfm-geometry.exe"
    worker.parent.mkdir()
    worker.touch()
    monkeypatch.setenv("DFM_GEOMETRY_EXE", str(tmp_path / "other.exe"))
    declaration = tmp_path / "share/dfm-geometry/schemas/geometry_capability_v1.json"
    declaration.parent.mkdir(parents=True)
    if missing != "manifest":
        declaration.write_text(json.dumps({
            "contract_version": "dfm.geometry/v2", "dependency_fingerprint": "a" * 64,
            "schema_bundle_version": "2.13.0", "engine_version": "paired",
            "feature_kinds": ["rib"] if missing == "feature" else ["irregular_hole"],
            "geometrics": [{"geometric_id": "G_DEPTH", "support_status": "supported"}],
        }), encoding="utf-8")
    plan = fact_input["plan_snapshot"]
    catalog = plan["report_metadata"]["report_catalog"]
    fact_input["coverage_gaps"] = plan["coverage_gaps"] = []
    catalog["feature_types"].append({"feature_type_id": "slot", "feature_kind": "slot", "name": "槽"})
    catalog["checks"][1].update(feature_type_ids=["slot"], rule_version_ids=["rule.slot"],
                                risk_category_ids=["RISK_THK", "RISK_EMPTY"])
    terms = catalog["display_terms"]
    for name in ("depth", "extra"):
        identifier = "G_" + name.upper()
        terms["concepts"].append(dict(concept_id=identifier, name=name, kind="geometric", runtime_key="", unit="mm"))
        terms["operands"].append(dict(check_id="check.other", alias=name, concept_id=identifier))
    rule = dict(rule_version_id="rule.slot", check_id="check.other", name="槽深",
                acceptance_criteria=[[{"expression": {"operand": "depth"}}]])
    if missing == "criterion":
        rule["acceptance_criteria"].append([{"expression": {"op": "subtract",
            "args": [{"operand": "depth"}, {"operand": "extra"}]}}])
    elif missing == "gate":
        rule["evaluation_gate"] = {"expression": {"operand": "extra"}}
    elif missing == "condition":
        rule["conditions"] = [{"geometric_id": "extra"}]
    catalog["rules"].append(rule)
    original = deepcopy(_seal(fact_input))
    assert read_worker_support(str(worker), ["2.13.0:paired:" + "b" * 64]) is None
    support = read_worker_support(str(worker), ["2.13.0:paired:" + "a" * 64])
    result = project_fact_document(fact_input, worker_support=support)
    assert fact_input == original
    doc = result.document
    assert result.issue_sources == {1: "evaluation.1"}
    assert doc["counts"]["evaluations"] == {"pass": 1, "fail": 1, "indeterminate": 1, "not_applicable": 1, "total": 4}
    expected = {"feature": "unsupported", "manifest": "unconfirmed"}.get(missing, "absent")
    assert doc["counts"]["checks"]["status_counts"][expected] == 1
    for category in doc["categories"][:2]:
        assert any(group["state"] == expected and "其他检查" in group["check_names"]
                   for group in category["other_checks"])
    entries = [g for g in doc["gap_groups"] if g["status"] == "unsupported"]
    if expected == "unsupported":
        assert len(entries) == 1
        assert entries[0]["check_entries"] == [{"check_name": "其他检查", "category_numbers": [1, 2]}]
    else:
        assert not entries


@pytest.mark.parametrize("nested", [False, True])
def test_coverage_gap_parts_use_frozen_viewer_names_not_saved_labels(fact_input, nested):
    saved = fact_input["plan_snapshot"]["report_metadata"]["presentation_sources"]
    saved["snapshots"][0]["features"][1].update(viewer_number=23, label="当前标签不应展示")
    _seal(saved)
    gap = {"check_id":"check.other", "reason":"required_factor_missing"}
    refs = ["feature.1", "feature.0", "feature.1"]
    gap.update({"details":{"feature_refs":refs}} if nested else {"feature_refs":refs})
    fact_input["coverage_gaps"] = [gap]
    fact_input["plan_snapshot"]["coverage_gaps"] = [deepcopy(gap)]
    before = deepcopy(fact_input)
    doc = project_fact_document(_seal(fact_input)).document
    assert doc["gaps"][0]["part_name"] == "主体壁\u00a023、主体壁\u00a01"
    assert "当前标签不应展示" not in json.dumps(doc, ensure_ascii=False)
    assert fact_input["plan_snapshot"] == before["plan_snapshot"]


@pytest.mark.parametrize("refs,names", [
    ([], {"feature.1":{"主体壁\u00a02"}}),
    (["feature.missing"], {"feature.1":{"主体壁\u00a02"}}),
    (["feature.1"], {"feature.1":{"主体壁\u00a02", "主体壁\u00a05"}}),
    (["feature.1", "feature.missing"], {"feature.1":{"主体壁\u00a02"}}),
])
def test_coverage_gap_parts_do_not_invent_names_for_unresolved_fixed_refs(refs, names):
    from tools.dfm.reporting.fact_document import _coverage_part_name
    assert _coverage_part_name({"feature_refs":refs}, names) == "相关部位"


@pytest.mark.parametrize("actual,unit,threshold,expected", [
    (-89.42875431673653, "degree", 1, "-89.4°"),
    (.712345, "ratio", .6, "0.71"),
    (.923456, "mm", 1.2, "0.92\u00a0mm"),
    (0, "mm", 0, "0\u00a0mm"),
    (.00001, "mm", 0, "1×10⁻⁵\u00a0mm"),
    (1.2001, "mm", 1.2, "12.001×10⁻¹\u00a0mm"),
])
def test_display_precision_keeps_raw_values_and_units_separate(fact_input, actual, unit, threshold, expected):
    row = fact_input["evaluations"]["evaluations"][1]
    row["criterion_results"] = [{"group_index":0,"actual":actual,"expected":threshold,"operator":">=",
        "unit":unit,"expression":{"operand":"actual"},"outcome":"fail"}]
    issue = project_fact_document(_seal(fact_input)).document["issues"][0]
    assert issue["measured"][0]["text"] == expected
    assert issue["measured"][0]["value"] == actual
    assert issue["condition_groups"][0]["conditions"][0]["actual"] == actual
    assert issue["judgment"]["points"][0]["value"] == actual
    assert "degree" not in issue["measured"][0]["text"] and "ratio" not in issue["measured"][0]["text"]


@pytest.mark.parametrize("actual, threshold", [
    (math.nextafter(1.2, math.inf), 1.2),
    (math.nextafter(1.2, -math.inf), 1.2),
    (math.nextafter(-1.2, math.inf), -1.2),
    (math.nextafter(-1.2, -math.inf), -1.2),
    (math.nextafter(0.0, math.inf), 0),
    (math.nextafter(0.0, -math.inf), 0),
    (0, 0),
])
def test_displayed_decimal_preserves_exact_side_of_threshold(fact_input, actual, threshold):
    row = fact_input["evaluations"]["evaluations"][1]
    row["criterion_results"] = [{"group_index":0,"actual":actual,"expected":threshold,"operator":">=",
        "unit":"mm","expression":{"operand":"actual"},"outcome":"fail"}]
    issue = project_fact_document(_seal(fact_input)).document["issues"][0]
    displayed = issue["measured"][0]["text"].removesuffix("\u00a0mm")
    if "×10" in displayed:
        coefficient, power = displayed.split("×10")
        exponent = int(power.translate(str.maketrans("⁻⁰¹²³⁴⁵⁶⁷⁸⁹", "-0123456789")))
        rendered = Decimal(coefficient).scaleb(exponent)
    else:
        rendered = Decimal(displayed)
    exact, bound = Decimal(str(actual)), Decimal(str(threshold))
    assert (rendered > bound, rendered < bound) == (exact > bound, exact < bound)
    assert (rendered == 0) == (actual == 0)
    assert issue["measured"][0]["value"] == actual
    assert issue["condition_groups"][0]["conditions"][0]["actual"] == actual


def test_multiple_categories_share_one_problem_and_stable_number(fact_input):
    catalog = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]
    catalog["checks"][0]["risk_category_ids"].append("RISK_EMPTY")
    first = project_fact_document(_seal(fact_input))
    fact_input["evaluations"]["evaluations"].reverse()
    second = project_fact_document(_seal(fact_input))
    assert first.document == second.document
    assert len(first.document["issues"]) == 1
    assert first.document["issues"][0]["category_numbers"] == [1,2]
    assert [category["issue_numbers"] for category in first.document["categories"][:2]] == [[1],[1]]
    assert all(block["reference_category_number"] == 1 for block in first.document["categories"][1]["checks"])


def test_full_and_or_criteria_preserve_zero_null_and_units(fact_input):
    row = fact_input["evaluations"]["evaluations"][1]
    row["criterion_results"] = [
        {"group_index":0,"actual":0,"expected":0,"operator":">","unit":"mm","expression":{"operand":"actual"},"outcome":"fail"},
        {"group_index":0,"actual":None,"expected":2,"operator":"<=","unit":"mm","expression":{"operand":"actual"},"outcome":"not_applicable"},
        {"group_index":1,"actual":0.12345678901234566,"expected":4,"operator":">=","unit":"mm","expression":{"operand":"actual"},"outcome":"fail"},
    ]
    issue = project_fact_document(_seal(fact_input)).document["issues"][0]
    assert len(issue["condition_groups"]) == 2
    assert [item["group_unmet_count"] for item in issue["condition_groups"]] == [1,1]
    assert issue["measured"][0]["value"] == 0
    assert issue["measured"][0]["text"] == "0\u00a0mm"
    assert issue["measured"][1]["value"] is None
    assert issue["measured"][1]["text"] == "不适用"
    assert issue["measured"][2]["text"] == "0.12\u00a0mm"
    assert issue["measured"][2]["value"] == 0.12345678901234566
    assert "且" in issue["requirement_text"] and "或" in issue["requirement_text"]


def test_gate_unknown_keeps_published_rules_without_fabricating_criteria(fact_input):
    rule = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]["rules"][0]
    rule["acceptance_criteria"] = [[{"expression":{"operand":"actual"},"comparator":"GTE","threshold":3,"result_unit":"mm"}],
        [{"expression":{"operand":"actual"},"comparator":"EQ","threshold":0,"result_unit":"mm"}]]
    row = fact_input["evaluations"]["evaluations"][2]
    row["criterion_results"] = []
    row["evaluation_gate_result"] = {"outcome":"indeterminate", "unavailable_reasons":{"actual":{"code":"evaluation_operand_missing"}}}
    doc = project_fact_document(_seal(fact_input)).document
    assert any("≥\u00a03\u00a0mm" in block["requirement"] and "或" in block["requirement"] and "=\u00a00\u00a0mm" in block["requirement"] for block in doc["categories"][0]["checks"])
    assert any("适用门控尚不能判断" in gap["reason"] and "缺少该规则所需的测量数据" in gap["reason"] for gap in doc["gaps"])


@pytest.mark.parametrize("defect",["digest","catalog","evaluation_check","binding","presentation","missing_presentation","gap"])
def test_corrupt_or_foreign_input_is_never_unclassified(fact_input,defect):
    if defect == "digest":
        fact_input["report_id"] = "DFM-" + "A"*24
    elif defect == "catalog":
        fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]["checks"][0]["risk_category_ids"] = ["unknown"]
    elif defect == "evaluation_check":
        fact_input["evaluations"]["evaluations"][0]["check_id"] = "unknown"
    elif defect == "binding":
        fact_input["evaluations"]["provenance"]["evaluation.0"]["binding_id"] = "unknown"
    elif defect == "presentation":
        fact_input["plan_snapshot"]["report_metadata"]["presentation_sources"]["snapshots"][0]["features"][0]["label"] = "unsealed"
    elif defect == "missing_presentation":
        fact_input["plan_snapshot"]["report_metadata"].pop("presentation_sources")
    else:
        fact_input["coverage_gaps"][0]["check_id"] = "not.published"
        fact_input["plan_snapshot"]["coverage_gaps"] = deepcopy(fact_input["coverage_gaps"])
    if defect != "digest":
        _seal(fact_input)
    with pytest.raises(DFMError):
        project_fact_document(fact_input)


def test_null_not_applicable_is_not_a_zero_plot_point(fact_input):
    doc = project_fact_document(fact_input).document
    plots = [block["distribution"] for block in doc["categories"][0]["checks"]]
    assert [point["value"] for graph in plots for point in graph.get("points",[])] == [4,2]
    assert doc["counts"]["evaluations"]["not_applicable"] == 1
    assert all(point["state"] != "not_applicable" for graph in plots for point in graph.get("points", []))


def test_unresolved_and_inapplicable_results_are_counted_but_never_numeric_dots(fact_input):
    for row in fact_input["evaluations"]["evaluations"]:
        if row["outcome"] in {"indeterminate", "not_applicable"}:
            row["actual"] = 0
    doc = project_fact_document(_seal(fact_input)).document
    assert doc["counts"]["evaluations"]["indeterminate"] == 1
    assert doc["counts"]["evaluations"]["not_applicable"] == 1
    assert [point["value"] for block in doc["categories"][0]["checks"]
            for point in block["distribution"].get("points", [])] == [4, 2]


def test_check_matrix_uses_checks_not_repeated_part_blocks(fact_input):
    doc = project_fact_document(fact_input).document
    assert len(doc["categories"][0]["checks"]) == 1
    matrix = doc["categories"][0]["matrix_checks"]
    assert len(matrix) == 1
    assert matrix[0]["counts"]["total"] == 4
    assert matrix[0]["state"] == "fail"
    assert doc["categories"][2]["matrix_checks"][0]["state"] == "unsupported"


def test_missing_factor_and_exists_meaning_preserved_without_internal_code(fact_input):
    catalog = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]
    catalog["rules"][0]["conditions"] = [{"factor_id":"factor.material","operator":"EXISTS"}]
    gap = {"check_id":"check.other","reason":"required_factor_missing","details":{"missing_factor_ids":["factor.material"]}}
    fact_input["coverage_gaps"] = [gap]
    fact_input["plan_snapshot"]["coverage_gaps"] = [deepcopy(gap)]
    doc = project_fact_document(_seal(fact_input)).document
    assert all(block["context"] == "材料 应已提供有效值" for block in doc["categories"][0]["checks"])
    assert "尚未提供判定所需的材料" in doc["gaps"][0]["reason"]
    assert "factor.material" not in json.dumps(doc)


def test_future_metadata_preserved_in_input_but_not_public_document(fact_input):
    before = deepcopy(fact_input)
    projection = project_fact_document(fact_input)
    assert fact_input == before
    assert "future_extension" not in json.dumps(projection.document)
    assert "content_sha256" not in json.dumps(projection.document)


def test_dense_category_distribution_retains_public_issue_identity(fact_input):
    source = deepcopy(fact_input["evaluations"]["evaluations"][1])
    fact_input["evaluations"]["evaluations"] = []
    fact_input["evaluations"]["provenance"] = {}
    for index in range(13):
        row = deepcopy(source)
        row["evaluation_id"] = f"evaluation.repeat.{index:02d}"
        fact_input["evaluations"]["evaluations"].append(row)
        fact_input["evaluations"]["provenance"][row["evaluation_id"]] = {"binding_id":"binding.1"}
    _seal(fact_input)
    before = deepcopy(fact_input)
    doc = project_fact_document(fact_input).document
    assert fact_input == before
    assert len(doc["issues"]) == 13
    assert {point["issue_number"] for block in doc["categories"][0]["checks"]
            for point in block["distribution"]["points"]} == set(range(1, 14))
    assert doc["issues"][0]["judgment"]["points"][0]["issue_number"] == 1


@pytest.mark.parametrize("failed_points", [11, 12])
def test_nested_condition_charts_retain_identity_across_label_budget(fact_input, failed_points):
    row = fact_input["evaluations"]["evaluations"][1]
    row["criterion_results"] = [
        {"group_index": 0, "expression": {"operand": "actual"}, "operator": ">=",
         "expected": 3, "actual": 2, "unit": "mm", "outcome": "fail"}
        for _ in range(failed_points)
    ]
    # Each valid numeric condition of this failed Evaluation identifies the
    # same problem, even when that one condition passes. A null NA does not.
    row["criterion_results"].extend([
        {"group_index": 0, "expression": {"operand": "actual"}, "operator": ">=",
         "expected": 3, "actual": 4, "unit": "mm", "outcome": "pass"},
        {"group_index": 0, "expression": {"operand": "actual"}, "operator": ">=",
         "expected": 3, "actual": None, "unit": "mm", "outcome": "not_applicable"},
    ])
    doc = project_fact_document(_seal(fact_input)).document
    graph = next(block["distribution"] for block in doc["categories"][0]["checks"] if block["counts"]["fail"])
    points = [point for child in graph["rows"] for point in child["chart"]["points"] if point["state"] == "fail"]
    assert len(points) == failed_points + 1
    assert all(point["issue_number"] == 1 for point in points)
    details = doc["issues"][0]["judgment"]
    assert all(child["chart"]["points"][0]["issue_number"] == 1 for child in details["rows"][:failed_points])
    assert len(doc["issues"]) == 1


def test_category_points_identify_failed_evaluation_while_conditions_keep_own_outcome(fact_input):
    row = fact_input["evaluations"]["evaluations"][1]
    row["criterion_results"] = [
        {"group_index":0, "expression":{"operand":"actual"}, "operator":"<",
         "expected":5,"actual":3.2,"unit":"mm","outcome":"pass"},
        {"group_index":0, "expression":{"operand":"actual"}, "operator":"<=",
         "expected":2,"actual":2.6,"unit":"ratio","outcome":"fail"},
    ]
    doc = project_fact_document(_seal(fact_input)).document
    distributions = [child["chart"] for block in doc["categories"][0]["checks"]
                     for child in block["distribution"]["rows"] if child.get("chart")]
    problem_points = [point for graph in distributions for point in graph["points"]
                      if point.get("issue_number") == 1]
    assert [(point["value"], point["state"]) for point in problem_points] == [(3.2,"fail"),(2.6,"fail")]
    issue = doc["issues"][0]
    assert [condition["state"] for condition in issue["condition_groups"][0]["conditions"]] == ["pass","fail"]
    assert [child["chart"]["points"][0]["state"] for child in issue["judgment"]["rows"]] == ["pass","fail"]


def test_unsupported_rows_match_coverage_without_changing_evaluation_totals(fact_input):
    doc = project_fact_document(fact_input).document
    unsupported = [gap for gap in doc["gaps"] if gap["status"] == "unsupported"]
    assert len(unsupported) == doc["counts"]["checks"]["unsupported"] == 1
    assert unsupported[0]["kind_label"] == "能力不足"
    assert unsupported[0]["check_name"] == "其他检查"
    assert doc["counts"]["evaluations"]["total"] == 4
    assert sum(gap["status"] == "not_applicable" for gap in doc["gaps"]) == 1


def test_multiple_unsupported_features_count_as_one_check_without_losing_gaps(fact_input):
    gaps = [{"check_id": "check.other", "reason": "unsupported_geometric",
             "feature_refs": [feature]} for feature in ("feature.0", "feature.1")]
    fact_input["coverage_gaps"] = gaps
    fact_input["plan_snapshot"]["coverage_gaps"] = deepcopy(gaps)
    doc = project_fact_document(_seal(fact_input)).document
    assert sum(gap["status"] == "unsupported" for gap in doc["gaps"]) == 2
    checks = doc["counts"]["checks"]
    assert checks["status_counts"]["unsupported"] == checks["unsupported"] == 1


def test_real_engine_gate_false_unknown_and_true_keep_v14_gate_and_or_shapes(fact_input):
    # The released V14 transition gate uses GT 0.5 mm (or GT 0.2 mm),
    # separately from grouped acceptance criteria. Use the real engine so
    # empty gated-out criteria are not replaced with hand-invented rows.
    gate = {"expression": {"operand": "actual"}, "comparator": "GT", "threshold": .5, "result_unit": "mm"}
    criteria = [[{"criterion_id": "criterion.first", "expression": {"operand": "actual"},
                  "comparator": "GTE", "threshold": 3, "result_unit": "mm"}],
                [{"criterion_id": "criterion.second", "expression": {"operand": "actual"},
                  "comparator": "EQ", "threshold": 0, "result_unit": "mm"}]]
    plan = PlanRecord.from_dict(fact_input["plan_snapshot"])
    bindings = [replace(binding, evaluation_gate_json=gate, acceptance_criteria_json=criteria,
                        expression={"operand": "actual"}) for binding in plan.rule_bindings]
    metadata = deepcopy(plan.report_metadata)
    metadata["report_catalog"]["rules"][0].update(evaluation_gate=gate, acceptance_criteria=criteria)
    plan = replace(plan, rule_bindings=bindings, report_metadata=metadata)
    measurements = [GeometricResultRecord.from_dict(row) for row in fact_input["geometric_results"]["results"]]
    measurements[0] = replace(measurements[0], value=0)
    results, provenance = EvaluationEngine().evaluate(measurements, plan)
    fact_input["plan_snapshot"] = plan.to_dict()
    fact_input["evaluations"]["evaluations"] = [row.to_dict() for row in results]
    fact_input["evaluations"]["provenance"] = provenance
    doc = project_fact_document(_seal(fact_input)).document
    assert doc["counts"]["evaluations"] == {"pass": 0, "fail": 1, "indeterminate": 2, "not_applicable": 1, "total": 4}
    blocks = doc["categories"][0]["checks"]
    assert all("适用前提：最小壁厚 >\u00a00.5\u00a0mm；满足前提时：" in block["requirement"] for block in blocks)
    assert all("≥\u00a03\u00a0mm" in block["requirement"] and "=\u00a00\u00a0mm" in block["requirement"] and "或" in block["requirement"] for block in blocks)
    false_block = next(block for block in blocks if block["counts"]["not_applicable"])
    assert false_block["counts"]["not_applicable"] == 1
    assert false_block["distribution"]["kind"] == "conditions"
    assert len(doc["issues"][0]["condition_groups"]) == 2
    unknown = [gap for gap in doc["gaps"] if gap["status"] == "indeterminate"]
    assert len(unknown) == 2
    assert all("最小壁厚 >\u00a00.5\u00a0mm" in gap["reason"] and "本次实测：未取得" in gap["reason"] for gap in unknown)
    assert all("未执行后续判据，不能计作通过" in gap["reason"] for gap in unknown)
    na = [gap for gap in doc["gaps"] if gap["status"] == "not_applicable"]
    assert len(na) == 1 and "本次实测：0\u00a0mm" in na[0]["reason"]
    assert "本项不适用，未执行后续判据" in na[0]["reason"]


def test_check_with_four_real_engine_inapplicable_results_is_not_passed_or_absent(fact_input):
    gate = {"expression":{"operand":"actual"}, "comparator":"GT", "threshold":.5, "result_unit":"mm"}
    criteria = [{"criterion_id":"criterion.thickness", "expression":{"operand":"actual"},
                 "comparator":"GTE", "threshold":3, "result_unit":"mm"}]
    plan = PlanRecord.from_dict(fact_input["plan_snapshot"])
    bindings = [replace(binding, evaluation_gate_json=gate, acceptance_criteria_json=criteria,
                        expression={"operand":"actual"}) for binding in plan.rule_bindings]
    metadata = deepcopy(plan.report_metadata)
    metadata["report_catalog"]["rules"][0].update(evaluation_gate=gate, acceptance_criteria=criteria)
    plan = replace(plan, rule_bindings=bindings, report_metadata=metadata)
    measurements = [replace(GeometricResultRecord.from_dict(row), status="ok", value=0, reason=None)
                    for row in fact_input["geometric_results"]["results"]]
    results, provenance = EvaluationEngine().evaluate(measurements, plan)
    fact_input["plan_snapshot"] = plan.to_dict()
    fact_input["geometric_results"]["results"] = [row.to_dict() for row in measurements]
    fact_input["evaluations"]["evaluations"] = [row.to_dict() for row in results]
    fact_input["evaluations"]["provenance"] = provenance
    before = deepcopy(fact_input)
    doc = project_fact_document(_seal(fact_input)).document
    assert fact_input["evaluations"] == before["evaluations"]
    assert all(row.evaluation_gate_result["outcome"] == "false" for row in results)
    assert doc["counts"]["evaluations"] == {"pass":0,"fail":0,"indeterminate":0,"not_applicable":4,"total":4}
    checks = doc["counts"]["checks"]
    assert checks["status_counts"] == {"fail":0,"incomplete":0,"pass":0,"unsupported":1,"absent":0,"not_applicable":1}
    assert checks["not_applicable"] == 1
    assert sum(checks["status_counts"].values()) == checks["configured"]
    category = doc["categories"][0]
    assert category["checks"] == [] and category["issue_numbers"] == []
    assert category["matrix_checks"][0]["state"] == "not_applicable"
    assert category["other_checks"][0]["state"] == "not_applicable"
    assert category["other_checks"][0]["evaluation_count"] == 4
    assert len([gap for gap in doc["gaps"] if gap["status"] == "not_applicable"]) == 4
    assert len(doc["not_applicable_results"]) == doc["counts"]["evaluations"]["not_applicable"] == 4
    assert all("本项不适用，未执行后续判据" in row["reason"] for row in doc["not_applicable_results"])
    assert "六种" in checks["overlap_note"]


def test_known_feature_identifier_inside_frozen_label_uses_public_name(fact_input):
    saved = fact_input["plan_snapshot"]["report_metadata"]["presentation_sources"]
    saved["snapshots"][0]["features"][1]["label"] = "外壳 feature.1"
    _seal(saved)
    doc = project_fact_document(_seal(fact_input)).document
    assert doc["issues"][0]["part_name"] == "主体壁\u00a02"
    assert "feature.1" not in json.dumps(doc, ensure_ascii=False)


def test_arithmetic_expression_and_ratio_units_remain_explicit(fact_input):
    row = fact_input["evaluations"]["evaluations"][1]
    expression = {"op": "divide", "args": [
        {"op": "subtract", "args": [{"operand": "actual"}, {"constant": 0, "unit": "mm"}]},
        {"constant": 2, "unit": "mm"}]}
    row["criterion_results"] = [{"group_index": 0, "expression": expression, "operator": "between", "expected": [0, .25],
                                  "unit": "ratio", "actual": 1, "outcome": "fail"}]
    issue = project_fact_document(_seal(fact_input)).document["issues"][0]
    assert issue["measured"][0]["label"] == "((最小壁厚 − 0\u00a0mm) ÷ 2\u00a0mm)"
    assert issue["measured"][0]["text"] == "1.00"
    assert issue["requirement_text"] == "((最小壁厚 − 0\u00a0mm) ÷ 2\u00a0mm) 0.00–0.25"
    assert issue["judgment"]["thresholds"] == [{"value":0, "label":"0.00"}, {"value":.25, "label":"0.25"}]
    assert issue["judgment"]["axis"]["unit"] == ""
    assert issue["judgment"]["axis"]["display_decimals"] == 2
    assert issue["condition_groups"][0]["conditions"][0]["display_decimals"] == 2
    assert issue["condition_groups"][0]["conditions"][0]["threshold_labels"] == issue["judgment"]["thresholds"]


def test_real_engine_between_dictionary_preserves_released_bounds_and_chart(fact_input):
    criterion = {"criterion_id": "criterion.range", "expression": {"operand": "actual"},
                 "comparator": "BETWEEN", "threshold": {"lower": .2, "upper": .3}, "result_unit": "mm"}
    plan = PlanRecord.from_dict(fact_input["plan_snapshot"])
    metadata = deepcopy(plan.report_metadata)
    metadata["report_catalog"]["rules"][0]["acceptance_criteria"] = [criterion]
    plan = replace(plan, report_metadata=metadata,
        rules={key: replace(value, value={"lower": .2, "upper": .3}) for key, value in plan.rules.items()}, rule_bindings=[
        replace(binding, operator="between", expression={"operand": "actual"}, acceptance_criteria_json=[criterion])
        for binding in plan.rule_bindings])
    measurements = [GeometricResultRecord.from_dict(row) for row in fact_input["geometric_results"]["results"]]
    evaluations, provenance = EvaluationEngine().evaluate(measurements, plan)
    assert evaluations[0].criterion_results[0]["expected"] == {"lower": .2, "upper": .3}
    fact_input["plan_snapshot"] = plan.to_dict()
    fact_input["evaluations"].update(evaluations=[row.to_dict() for row in evaluations], provenance=provenance)
    doc = project_fact_document(_seal(fact_input)).document
    assert all("0.2–0.3\u00a0mm" in issue["requirement_text"] for issue in doc["issues"])
    assert all(issue["judgment"]["thresholds"] == [.2, .3] for issue in doc["issues"])
    assert all(issue["judgment"]["bands"] == [{"from": .2, "to": .3, "inclusive": True}] for issue in doc["issues"])
    assert "未提供可读值" not in json.dumps(doc, ensure_ascii=False)


def test_real_engine_appearance_scope_empty_remains_explained_not_applicable(fact_input):
    plan = PlanRecord.from_dict(fact_input["plan_snapshot"])
    binding = plan.rule_bindings[3]
    selection = {"outcome": "not_applicable", "appearance_class": "appearance",
                 "reason_codes": ["appearance_scope_empty"], "measurement_ids": ["result.3"],
                 "candidate_rule_ids": [binding.rule_id]}
    evaluation, provenance = EvaluationEngine()._appearance_selection_evaluation(
        binding, plan.rules[binding.rule_id], selection, "instance.empty")
    previous = fact_input["evaluations"]["evaluations"][3]["evaluation_id"]
    fact_input["evaluations"]["evaluations"][3] = evaluation.to_dict()
    fact_input["evaluations"]["provenance"].pop(previous)
    fact_input["evaluations"]["provenance"][evaluation.evaluation_id] = provenance
    doc = project_fact_document(_seal(fact_input)).document
    block = doc["categories"][0]["matrix_checks"][0]
    assert block["counts"]["not_applicable"] == 1
    assert all(item["counts"]["fail"] for item in doc["categories"][0]["checks"])
    assert doc["counts"]["evaluations"] == {"pass": 1, "fail": 1, "indeterminate": 1, "not_applicable": 1, "total": 4}
    assert "appearance_scope_empty" not in json.dumps(doc)
    na = [gap for gap in doc["gaps"] if gap["status"] == "not_applicable"]
    assert len(na) == 1
    assert na[0]["reason"] == "当前部位不在指定的外观范围内，因此本项不适用。"
    assert doc["counts"]["checks"]["incomplete"] == 0
    # The same recorded NA alone is evaluated, but is neither incomplete nor
    # a fabricated successful check or numeric zero.
    fact_input["evaluations"]["evaluations"] = [evaluation.to_dict()]
    fact_input["evaluations"]["provenance"] = {evaluation.evaluation_id: provenance}
    fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]["checks"] = [
        fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]["checks"][0]]
    fact_input["coverage_gaps"] = []
    fact_input["plan_snapshot"]["coverage_gaps"] = []
    only_na = project_fact_document(_seal(fact_input)).document
    assert only_na["counts"]["evaluations"] == {"pass": 0, "fail": 0, "indeterminate": 0, "not_applicable": 1, "total": 1}
    assert only_na["counts"]["checks"]["evaluated"] == 1
    assert only_na["counts"]["checks"]["incomplete"] == 0
    assert only_na["counts"]["checks"]["failed"] == 0
    assert only_na["counts"]["checks"]["absent"] == 1
    assert only_na["gaps"] == []
    assert only_na["issues"] == []
    assert len(only_na["not_applicable_results"]) == only_na["counts"]["evaluations"]["not_applicable"] == 1
    assert only_na["not_applicable_results"] == [{
        "kind_label":"不适用", "check_name":"厚度", "part_name":"主体壁\u00a04",
        "reason":"当前部位不在指定的外观范围内，因此本项不适用。",
        "next_step":"按实际适用条件确认即可。", "category_numbers":[1], "status":"not_applicable", "gap_group_numbers":[]}]
    from tools.dfm.reporting.fact_renderer import _validate_public_document
    from tools.dfm.reporting.report_text_audit import scan_visible_text
    _validate_public_document(only_na)
    assert scan_visible_text("\n".join(str(value) for row in only_na["not_applicable_results"] for value in row.values())) == []


def _through_hole_input(fact_input):
    """Use real engine unavailable-operands shape from a null NA measurement."""
    plan = PlanRecord.from_dict(fact_input["plan_snapshot"])
    terms = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]["display_terms"]
    terms["concepts"][0]["name"] = "孔底厚度（Tb）"
    measurements = [GeometricResultRecord.from_dict(row) for row in fact_input["geometric_results"]["results"]]
    measurements[2] = replace(measurements[2], status="not_applicable", value=None, unit=None,
                              reason="measurement_not_applicable: through_hole_has_no_bottom")
    evaluations, provenance = EvaluationEngine().evaluate(measurements, plan)
    fact_input["geometric_results"]["results"] = [row.to_dict() for row in measurements]
    fact_input["evaluations"].update(evaluations=[row.to_dict() for row in evaluations], provenance=provenance)
    return _seal(fact_input)


def test_sealed_through_hole_null_measurement_explains_indeterminate_without_changing_it(fact_input):
    payload = _through_hole_input(fact_input)
    before = deepcopy(payload)
    doc = project_fact_document(payload).document
    row = next(row for row in payload["evaluations"]["evaluations"] if "feature.2" in row["feature_refs"])
    assert row["outcome"] == "indeterminate"
    assert payload == before
    assert doc["counts"]["evaluations"] == {"pass": 1, "fail": 1, "indeterminate": 2, "not_applicable": 0, "total": 4}
    note = "通孔没有孔底，这项测量不适用，因此无法判定。"
    assert any(note in gap["reason"] for gap in doc["gaps"])
    gap = next(gap for gap in doc["gaps"] if "通孔没有孔底" in gap["reason"])
    assert gap["status"] == "indeterminate" and note in gap["reason"]
    assert all(jargon not in gap["reason"] for jargon in ("不补为0", "原判定仍为", "固定测量记录"))
    public = json.dumps(doc, ensure_ascii=False)
    assert all(value not in public for value in ("G_WALL_THK_MIN", "result.2", "through_hole_has_no_bottom", "not_applicable" + ": through"))
    assert len(doc["issues"]) == 1


@pytest.mark.parametrize("defect", ["fragment", "input", "feature", "geometric", "reason"])
def test_unavailable_measurement_explanation_rejects_foreign_sealed_source(fact_input, defect):
    payload = _through_hole_input(fact_input)
    measurement = payload["geometric_results"]["results"][2]
    field, value = {"fragment": ("provenance", {"plan_fragment_ref": "foreign.fragment"}),
                    "input": ("input_sha256", "f" * 64),
                    "feature": ("feature_id", "feature.1"),
                    "geometric": ("geometric_id", "foreign.metric"),
                    "reason": ("reason", "measurement_not_applicable: different_reason")}[defect]
    measurement[field] = value
    with pytest.raises(DFMError, match="sealed source"):
        project_fact_document(_seal(payload))


def test_unavailable_measurement_explanation_accepts_recovered_worker_handle(fact_input):
    payload = _through_hole_input(fact_input)
    payload["geometric_results"]["results"][2]["snapshot_id"] = "worker.recovered.handle"
    doc = project_fact_document(_seal(payload)).document
    assert any("通孔没有孔底" in gap["reason"] for gap in doc["gaps"])


@pytest.mark.parametrize("value,expected", [(0, "0.00"), (.1, "0.10"), (1, "1.00"), (.6, "0.60"),
                                           (.004, "0.004"), (.6001, "6.001×10⁻¹")])
def test_ratio_display_has_two_decimals_without_hiding_zero_or_threshold(value, expected):
    from tools.dfm.reporting.fact_document import _value
    assert _value(value, "ratio", .6) == expected
    assert _value(value, "1", .6) == expected


@pytest.mark.parametrize("actual,threshold,point_text,threshold_text", [
    (.7, .6, "0.70", "0.60"), (.6001, .6, "6.001×10⁻¹", "0.60"),
    (.6, .6001, "0.60", "6.001×10⁻¹"), (.00001, 0, "1×10⁻⁵", "0.00"),
])
def test_ratio_chart_uses_protected_labels_without_changing_raw_coordinates(fact_input, actual, threshold, point_text, threshold_text):
    row = fact_input["evaluations"]["evaluations"][1]
    row["criterion_results"] = [{"group_index":0, "expression":{"operand":"actual"},
        "operator":"<=", "expected":threshold, "unit":"ratio", "actual":actual, "outcome":"fail"}]
    issue = project_fact_document(_seal(fact_input)).document["issues"][0]
    graph = issue["judgment"]
    assert graph["points"][0]["value"] == actual
    assert graph["points"][0]["text"] == point_text
    assert graph["thresholds"] == [{"value":threshold, "label":threshold_text}]
    assert graph["bands"][0]["to"] == threshold
    assert graph["axis"]["min"] <= min(actual, threshold) < graph["axis"]["max"]
    assert issue["condition_groups"][0]["conditions"][0]["actual"] == actual
    assert issue["condition_groups"][0]["conditions"][0]["expected"] == threshold
    assert issue["condition_groups"][0]["conditions"][0]["threshold_labels"] == graph["thresholds"]


@pytest.mark.parametrize("ordinals,expected", [
    (list(range(24, 121)), "加强筋\u00a024–120（97处）"),
    ([*range(1, 6), 8, *range(11, 21)], "加强筋\u00a01–5、8、11–20（16处）"),
    ([5, 2, 1, 5, 8], "加强筋\u00a01–2、5、8（4处）"),
])
def test_gap_part_intervals_preserve_discontinuous_viewer_ordinals_and_count(ordinals, expected):
    from tools.dfm.reporting.fact_document import _compact_part_names
    names = [f"加强筋\u00a0{number}" for number in ordinals]
    before = list(names)
    assert _compact_part_names(names) == expected
    assert names == before
    assert _compact_part_names([*names, "主体壁\u00a023", "整件"]) == expected + "、主体壁\u00a023、整件"
    assert _compact_part_names(["相关部位"]) == "—"


def test_gap_grouping_retains_original_entries_and_all_checks_with_section_boundaries():
    from tools.dfm.reporting.fact_document import _group_gaps
    base = {"kind_label": "无法判定", "status": "incomplete", "reason": "尚缺测量。",
            "next_step": "补充测量。", "check_name": "筋厚", "part_name": "加强筋\u00a01", "category_numbers": [1]}
    gaps = [deepcopy(base), {**base, "check_name": "筋高", "part_name": "加强筋\u00a02", "category_numbers": [2], "status": "indeterminate"},
            {**base, "part_name": "加强筋\u00a08"}, {**base, "reason": "对象未选定。"},
            {**base, "next_step": "确认对象。"}, {**base, "kind_label": "缺少输入"},
            {**base, "status": "unsupported"}, {**base, "status": "not_applicable"}]
    before = deepcopy(gaps)
    groups = _group_gaps(gaps)
    assert gaps == before
    assert len(groups) == 6
    assert groups[0] == {"number": 1, "kind_label": "无法判定", "status": "incomplete", "reason": "尚缺测量。",
        "next_step": "补充测量。", "statuses": ["incomplete", "indeterminate"], "check_names": ["筋厚", "筋高"],
        "check_entries": [{"check_name": "筋厚", "category_numbers": [1]}, {"check_name": "筋高", "category_numbers": [2]}],
        "part_names": ["加强筋\u00a01", "加强筋\u00a02", "加强筋\u00a08"], "category_numbers": [1, 2],
        "entry_count": 3, "source_gap_indices": [0, 1, 2], "check_name": "筋厚、筋高", "part_name": "加强筋\u00a01–2、8（3处）"}
    assert sum(group["entry_count"] for group in groups) == len(gaps)
    assert sorted(index for group in groups for index in group["source_gap_indices"]) == list(range(len(gaps)))
    assert groups[-2]["statuses"] == ["unsupported"] and groups[-1]["statuses"] == ["not_applicable"]


def test_grouped_unsupported_checks_retain_each_original_category_pairing():
    from tools.dfm.reporting.fact_document import _group_gaps
    # Six different fixed checks share one reason; grouping may compact the
    # main table, but must not turn their category unions into four x six.
    pairs = [("筋－夹角", [3]), ("筋－十字交叉筋", [1]), ("筋－筋高/主体壁厚比", [5]),
             ("筋－拔模角", [2]), ("主体壁－夹角", [3]), ("主体壁－壁厚过渡（厚薄连接）", [1])]
    gaps = [{"kind_label": "能力不足", "status": "unsupported", "reason": "本次配套测量能力尚不支持所需检查。",
             "next_step": "补充测量能力或进行人工检查。", "check_name": name,
             "part_name": "加强筋\u00a024" if name.startswith("筋") else "主体壁\u00a023",
             "category_numbers": categories} for name, categories in pairs]
    before = deepcopy(gaps)
    group, = _group_gaps(gaps)
    assert gaps == before and group["entry_count"] == 6
    assert group["source_gap_indices"] == list(range(6))
    assert group["check_entries"] == [{"check_name": name, "category_numbers": categories} for name, categories in pairs]
    by_category = {number: [entry["check_name"] for entry in group["check_entries"]
                            if number in entry["category_numbers"]] for number in [1, 2, 3, 5]}
    assert by_category == {1: ["筋－十字交叉筋", "主体壁－壁厚过渡（厚薄连接）"], 2: ["筋－拔模角"],
                           3: ["筋－夹角", "主体壁－夹角"], 5: ["筋－筋高/主体壁厚比"]}


def test_gap_check_pairing_preserves_multi_category_and_equal_name_memberships():
    from tools.dfm.reporting.fact_document import _group_gaps
    base = {"kind_label": "能力不足", "status": "unsupported", "reason": "能力不足。",
            "next_step": "人工检查。", "check_name": "同名检查", "part_name": "主体壁\u00a01"}
    gaps = [{**base, "category_numbers": [1, 3]}, {**base, "category_numbers": [2]},
            {**base, "category_numbers": [1, 3], "part_name": "主体壁\u00a02"},
            {**base, "category_numbers": []}]
    group, = _group_gaps(gaps)
    assert group["entry_count"] == 4 and group["check_names"] == ["同名检查"]
    assert group["check_entries"] == [{"check_name": "同名检查", "category_numbers": [1, 3]},
                                      {"check_name": "同名检查", "category_numbers": [2]},
                                      {"check_name": "同名检查", "category_numbers": []}]
    group["check_entries"][0]["category_numbers"].append(9)
    assert gaps[0]["category_numbers"] == [1, 3]


def test_other_check_names_and_links_derive_from_fixed_id_not_equal_display_names(fact_input):
    catalog = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]
    catalog["checks"][1].update(name="相同名称", risk_category_ids=[catalog["category_order"][0]])
    catalog["checks"].append({**deepcopy(catalog["checks"][1]), "check_id": "check.uncovered"})
    catalog["checks"].append({**deepcopy(catalog["checks"][1]), "check_id": "check.missing"})
    gaps = [{"check_id":"check.other", "reason":"factor_combination_uncovered", "feature_refs":["feature.0"]},
            {"check_id":"check.uncovered", "reason":"factor_combination_uncovered", "feature_refs":["feature.1"]},
            {"check_id":"check.missing", "reason":"required_factor_missing", "feature_refs":["feature.3"]}]
    fact_input["coverage_gaps"] = deepcopy(gaps)
    fact_input["plan_snapshot"]["coverage_gaps"] = deepcopy(gaps)
    before = deepcopy(fact_input)
    doc = project_fact_document(_seal(fact_input)).document
    assert fact_input["plan_snapshot"] == before["plan_snapshot"]
    assert doc["counts"]["evaluations"] == {"pass":1,"fail":1,"indeterminate":1,"not_applicable":1,"total":4}
    assert len(doc["issues"]) == 1
    assert doc["gap_groups"][0]["entry_count"] == 2
    assert doc["gap_groups"][0]["part_name"] == "主体壁\u00a01–2（2处）"
    assert doc["gap_groups"][1]["entry_count"] == 1
    other = next(item for item in doc["categories"][0]["other_checks"] if item["state"] == "incomplete")
    assert other["count"] == 3 and other["evaluation_count"] == 0
    assert other["gap_group_numbers"] == [1, 2]
    assert other["checks"] == [
        {"name":"相同名称", "state":"incomplete", "evaluation_count":0,
         "reasons":["当前规则库未覆盖所选工艺条件组合，因此无法判定。"], "gap_group_numbers":[1]},
        {"name":"相同名称", "state":"incomplete", "evaluation_count":0,
         "reasons":["当前规则库未覆盖所选工艺条件组合，因此无法判定。"], "gap_group_numbers":[1]},
        {"name":"相同名称", "state":"incomplete", "evaluation_count":0,
         "reasons":["尚未提供判定所需的工艺条件，因此无法判定。"], "gap_group_numbers":[2]}]
    assert other["check_names"] == ["相同名称"] * 3
    assert sum(group["entry_count"] for group in doc["gap_groups"]) == len(doc["gaps"])
    from tools.dfm.reporting.fact_renderer import _public_document, _validate_public_document
    public = _public_document(doc)
    _validate_public_document(public)
    assert all("source_gap_indices" not in group for group in public["gap_groups"])
    assert doc["gap_groups"][0]["source_gap_indices"] == [0, 1]


def test_check_structure_synonym_is_shortened_without_changing_rules_or_ratio_names(fact_input):
    catalog = fact_input["plan_snapshot"]["report_metadata"]["report_catalog"]
    catalog["feature_types"].append({"feature_type_id":"feature.hollow_boss", "feature_kind":"hollow_boss", "name":"带孔BOSS柱/支柱"})
    catalog["checks"][0]["name"] = "带孔BOSS柱/支柱－柱壁/主体壁厚比"
    catalog["checks"][1]["name"] = "带孔BOSS柱/支柱－夹角"
    rule = catalog["rules"][0]
    rule["explanation_text"] = "带孔BOSS柱/支柱按柱壁/主体壁厚比检查。"
    rule["recommendation_template"] = "保持柱壁/主体壁厚比；按带孔BOSS柱/支柱结构复核。"
    doc = project_fact_document(_seal(fact_input)).document
    block = doc["categories"][0]["checks"][0]
    assert block["display_name"] == "带孔BOSS柱－柱壁/主体壁厚比"
    assert doc["issues"][0]["check_name"] == block["display_name"]
    assert doc["categories"][0]["matrix_checks"][0]["display_name"] == block["display_name"]
    assert doc["gaps"][0]["check_name"] == "带孔BOSS柱－夹角"
    assert doc["categories"][-1]["other_checks"][0]["checks"][0]["name"] == "带孔BOSS柱－夹角"
    assert block["rule_explanation"] == rule["explanation_text"]
    assert block["rule_advice"] == rule["recommendation_template"]


def test_not_applicable_links_bind_actual_results_without_name_based_matching(fact_input):
    # This fixed Check has multiple results with an identical public name.
    # Its NA explanation must link to its NA display group, not an earlier
    # indeterminate group or every group associated with the Check.
    doc = project_fact_document(fact_input).document
    summary = doc["not_applicable_results"][0]
    assert len(summary["gap_group_numbers"]) == 1
    group = next(group for group in doc["gap_groups"] if group["number"] == summary["gap_group_numbers"][0])
    assert group["status"] == "not_applicable"
    assert group["check_name"] == summary["check_name"]
    assert group["reason"] == summary["reason"]
    assert summary["part_name"] in group["part_names"]
    assert any(gap["check_name"] == summary["check_name"] and gap["status"] == "indeterminate" for gap in doc["gaps"])
