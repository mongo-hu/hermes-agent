"""Deterministic public projection of the sealed, complete report input.

No live project rows, latest ontology, geometry operation, or model call is
consulted here. Engineering outcomes are copied, never recomputed. The source
map returned beside the document is private and must never enter HTML/PDF.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, localcontext
import hashlib
import json
import math
import re
from typing import Any

from ..contracts import PlanRecord, _acceptance_criteria_groups, _expression_operand_aliases
from ..errors import DFMError
from ..ontology.catalog_contract import catalog_feature_kind
from ..report_catalog import REPORT_FORMAT_VERSION, require_report_support
from .display_name import validate_frozen_display_name
from .presentation_sources import validate_report_presentation_sources


PUBLIC_DOCUMENT_VERSION = "dfm.report-document/v2"
_STATES = ("pass", "fail", "indeterminate", "not_applicable")
_STATE_TEXT = {"pass": "通过", "fail": "未通过", "indeterminate": "无法判定", "not_applicable": "不适用"}
_OPERATORS = {">=": "≥", "<=": "≤", ">": ">", "<": "<", "==": "=", "!=": "≠",
              "GT": ">", "GTE": "≥", "LT": "<", "LTE": "≤", "EQ": "=", "NE": "≠"}
_REASONS = {
    "required_factor_missing": ("缺少输入", "尚未提供判定所需的工艺条件，因此无法判定。", "请补充缺失的工艺条件后重新分析。"),
    "factor_combination_uncovered": ("组合未覆盖", "当前规则库未覆盖所选工艺条件组合，因此无法判定。", "请由工程人员确认规则适用范围。"),
    "unsupported_geometric": ("能力不足", "当前几何测量能力暂不支持这项检查。", "请补充测量能力或进行人工检查。"),
    "geometric_id_unsupported": ("能力不足", "当前几何测量能力暂不支持这项检查。", "请补充测量能力或进行人工检查。"),
    "geometric_semantics_unsupported": ("能力不足", "当前配套测量程序版本尚不支持该规则所需的测量语义。", "请升级配套测量程序后重新分析。"),
    "geometric_context_unsupported": ("能力不足", "当前配套测量能力暂不支持该部位所需的测量上下文。", "请升级配套测量程序或进行人工检查。"),
    "appearance_classification_unsupported": ("能力不足", "当前能力暂不能自动识别该位置的外观要求。", "请补充外观范围或进行人工检查。"),
    "operand_unresolvable": ("测量缺口", "未能取得该检查所需的测量对象，因此无法判定。", "请确认测量范围和对象后重新分析。"),
    "missing_context": ("缺少输入", "缺少测量所需的条件信息，因此无法判定。", "请补充适用条件或测量范围后重新分析。"),
    "missing_or_inapplicable": ("测量缺口", "所需测量不可用或不适用，因此无法判定。", "请核对适用条件及测量范围。"),
    "not_applicable": ("不适用", "当前结构或工艺条件不适用本项检查。", "按实际适用条件确认即可。"),
    "evaluation_expression_invalid": ("无法判定", "测量结果组合无效，无法形成判定结论。", "请核对测量输入及组合条件。"),
    "evaluation_value_invalid": ("无法判定", "未取得有效的测量数值，因此无法判定。", "请复核测量结果或补充人工检查。"),
    "evaluation_unit_invalid": ("无法判定", "测量值与规则要求的单位无法一致比较，因此无法判定。", "请核对单位设置和测量依据。"),
    "evaluation_operand_missing": ("测量缺口", "缺少该规则所需的测量数据，因此无法判定。", "请补充相应测量后重新检查。"),
    "evaluation_operand_ambiguous": ("测量缺口", "该部位存在多个候选测量对象，无法唯一确定对应值。", "请确认对应部位与测量对象。"),
    "evaluation_operand_unavailable": ("测量缺口", "当前部位未取得可用测量结果，因此无法判定。", "请核对测量适用性与部位结构，必要时人工复核。"),
    "appearance_class_missing": ("缺少输入", "尚未确认该位置属于外观面还是非外观面，因此无法判定。", "请补充外观面确认后重新分析。"),
    "appearance_scope_empty": ("不适用", "当前部位不在指定的外观范围内，因此本项不适用。", "按实际外观范围确认即可。"),
    "measurement_support_missing": ("测量缺口", "当前部位未识别到该规则所需的测量特征，因此无法判定。", "请复核该部位特征识别结果或进行人工检查。"),
    "conflicting_instance_appearance": ("无法判定", "同一测量对象的外观归属存在冲突，因此无法判定。", "请核对并统一该部位的外观面范围。"),
}


@dataclass(frozen=True)
class FactProjection:
    document: dict[str, Any]
    issue_sources: dict[int, str]


def _invalid(message: str) -> DFMError:
    return DFMError("report_projection_invalid", message)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _index(rows, key):
    result = {}
    for row in rows:
        value = row.get(key) if isinstance(row, dict) else None
        if not isinstance(value, str) or not value or value in result:
            raise _invalid("Report projection identities must be unique and explicit.")
        result[value] = row
    return result


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _unit(unit):
    return {"degree": "°", "deg": "°", "ratio": "", "1": "", "percent": "%"}.get(unit, unit or "")


def _numeric_text(value, unit=None, expected=None):
    """Display precision only; raw values still drive the saved judgment chart.

    Avoid changing a nonzero value into zero or hiding its side of a boundary.
    Very small values use scientific notation instead of violating the three
    decimal place limit or pretending to be exactly zero.
    """
    if not _number(value):
        return str(value)
    thresholds = _range_values(expected) or ([expected] if _number(expected) else [])
    exact = Decimal(str(value))
    boundaries = [Decimal(str(bound)) for bound in thresholds if _number(bound)]
    def preserves_relation(shown):
        return all((exact > bound) == (shown > bound) and
                   (exact < bound) == (shown < bound) for bound in boundaries)
    threshold_digits = max((len(format(item, ".3f").rstrip("0").partition(".")[2])
                            for item in thresholds if _number(item)), default=0)
    digits = 1 if _unit(unit) == "°" else 2 if unit in {"ratio", "1"} else min(3, threshold_digits + 1)
    if value:
        digits = max(digits, min(3, 1 - math.floor(math.log10(abs(value)))))
    for places in range(digits, 4):
        rounded = round(value, places)
        text = f"{rounded:.{places}f}"
        shown = Decimal(text)
        if value != 0 and shown == 0:
            continue
        if not preserves_relation(shown):
            continue
        # Ratios have a fixed two-decimal display. A third decimal is retained
        # only when needed above to preserve a nonzero value/boundary relation.
        if unit in {"ratio", "1"}:
            return text
        return text.rstrip("0").rstrip(".") if places else text
    exponent = math.floor(math.log10(abs(value)))
    # Compare the decimal number the reader sees, not a binary reconstruction
    # (12 * 0.1 is > 1.2 in float arithmetic, but "12×10⁻¹" equals 1.2).
    # Decimal scaling also handles finite subnormal values without 10**-324
    # becoming a zero denominator.
    with localcontext() as context:
        context.prec = max(40, len(exact.as_tuple().digits) + 22)
        for _ in range(18):
            coefficient = exact.scaleb(-exponent).quantize(Decimal(".001"))
            shown = coefficient.scaleb(exponent)
            if preserves_relation(shown):
                power = str(exponent).translate(str.maketrans("-0123456789", "⁻⁰¹²³⁴⁵⁶⁷⁸⁹"))
                return f"{coefficient:.3f}".rstrip("0").rstrip(".") + "×10" + power
            exponent -= 1
    raise _invalid("A displayed number cannot preserve its relation to the fixed threshold.")


def _value(value, unit=None, expected=None):
    if value is None:
        return "未取得"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, list):
        return "、".join(_value(item, unit, expected) for item in value)
    if not isinstance(value, (str, int, float)):
        return "未提供可读值"
    text = _numeric_text(value, unit, expected)
    suffix = _unit(unit)
    return text + (suffix if suffix in {"°", "%"} else f"\u00a0{suffix}" if suffix else "")


def _rule_prose(rule, field, clean):
    """Read only the named prose field, never a citation/source fallback.

    Legacy publication imports put citation cells into explanation_text. Their
    labelled provenance clauses and standalone bibliographic/maintenance lines
    are not engineering explanations. Preserve independent engineering clauses
    and paragraph boundaries; do not attempt to repair an arbitrary source blob.
    """
    raw = rule.get(field) or ""
    if not isinstance(raw, str):
        raise _invalid("Rule prose must be plain text.")
    paragraphs = []
    citation = re.compile(r"^(?:参考\s*)?(?:Protolabs(?:\s+Network)?|Envalior|BASF|Covestro|HCL DFMPro)\s*[—–-]|^工程师经验(?:[（(]|$)|^模具工程师(?:[（(]|$)|^面向制造和装配的产品设计指南[（(]第二版[）)]\s*[—–-]+\s*钟元[，,]\s*P\s*\d+\s*$", re.I)
    provenance = re.compile(r"Excel|\.(?:xlsx|xls|csv)\b|\bsha256\b|\b\w+_id\s*=|第\s*\d+\s*行|\bV\d+\.\d+(?:\.\d+)?\b|\d{4}[-/]\d{1,2}[-/]\d{1,2}|确认问卷|补充裁决|维护记录|修订[）)]?$", re.I)
    sheet_cell = r"(?:'[^'\n]+'|[\w\u3400-\u9fff()（）]+)!\$?[A-Z]{1,3}\$?\d+(?:\s*[:：]\s*\$?[A-Z]{1,3}\$?\d+)?"
    source_cell = re.compile(sheet_cell, re.I)
    for paragraph in raw.splitlines():
        # The release importer appends an Excel source envelope. It may contain
        # semicolons itself, so its boundary is the end of the paragraph.
        paragraph = re.split(r"Excel来源\s*[:：]", paragraph, maxsplit=1, flags=re.I)[0]
        clauses = []
        for clause in re.split(r"[；;]", paragraph):
            clause = clause.strip()
            # This legacy attribution contains an actual engineering condition.
            # Remove only its known author prefix, retaining the entire advice.
            clause = re.sub(r"^[（(]双林许老师建议[，,]\s*(.*)[）)]$", r"\1", clause)
            clause = clause.replace("此可执行分支仍受本规则原Factor范围约束",
                                    "此分支仍需满足本规则适用条件")
            clause = clause.replace("与下一行外观盲孔厚度要求为OR",
                                    "与外观盲孔厚度要求满足任一组")
            if source_cell.search(clause):
                # A source-only cell reference can also be wrapped in a workbook
                # page/section locator. Remove that envelope, not adjacent
                # engineering clauses or an inline condition after the locator.
                clause = re.sub(r"本表\s*\d+\s*页\s*[（(]" + sheet_cell + r"[）)]\s*[“\"]其他注意事项[”\"]第\s*\d+\s*条", "", clause, flags=re.I)
                clause = source_cell.sub("", clause)
                clause = re.sub(r"^[（(]\s*[）)]\s*", "", clause)
                clause = re.sub(r"^(?:参考|参见|引用|依据)\s*[:：，,]?\s*$", "", clause).strip(" \t，,:：。")
            if not clause or citation.search(clause) or provenance.search(clause):
                continue
            # A rule's own maintenance ID is a prefix, not part of its advice.
            for key in (rule.get("rule_id"), rule.get("rule_version_id")):
                if key:
                    clause = re.sub(r"^" + re.escape(key) + r"\s*[:：]\s*", "", clause)
            public = clean(clause)
            if public:
                clauses.append(public)
        if clauses:
            paragraphs.append("；".join(clauses))
    return "\n".join(dict.fromkeys(paragraphs))


_RE_TEMP_SEVERITY = re.compile(
    r"(?:临时定级|严重度|风险等级)\s*(?:为|[:：])\s*(?:高|中|低|待定|未分级|high|medium|low|unclassified)(?:，待工程审核后调整)?[。；;]?",
    re.I,
)
_RE_INTERNAL_META = re.compile(r"(?:维护编号|内部编号|Excel单元格|单元格定位|调试信息)\s*[:：][^。；;\n]*(?:[。；;]|$)")
_RE_EXCEL_SOURCE = re.compile(r"Excel来源\s*[:：][^；;\n]*(?:[；;]|$)")
_RE_G_CODE = re.compile(r"(?<![A-Za-z0-9_])G_[A-Z][A-Z0-9_]*(?![A-Za-z0-9_])")
_RE_ENTITY_CODE = re.compile(r"(?<![A-Za-z0-9_])(?:C|F|R|RISK)_[A-Z][A-Z0-9_]*(?![A-Za-z0-9_])")
_RE_HEX64 = re.compile(r"(?<![A-Za-z0-9])[0-9a-f]{64}(?![A-Za-z0-9])", re.I)
_RE_FILE_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|file:///|\\\\)[^\s，。；;<>]+")
_RE_CAD_FILE = re.compile(r"(?<![A-Za-z0-9_.])[A-Za-z0-9_.()-]+\.(?:step|stp|stpz|iges|igs|x_t|x_b)(?![A-Za-z0-9_])", re.I)
_RE_MULTI_SPACE = re.compile(r"[ \t]+")


class _PublicText:
    def __init__(self, replacements):
        self.replacements = []
        for key, value in replacements.items():
            if not key:
                continue
            # Published rule/metric titles sometimes append their own maintenance
            # ID. Strip that exact suffix before using a title as a replacement.
            label = re.sub(r"\s*[-－—:/：]\s*" + re.escape(str(key)) + r"\s*$", "", str(value)).strip()
            self.replacements.append((str(key), label or "工程项"))
        self.replacements.sort(key=lambda pair: -len(pair[0]))
        self._lookup = dict(self.replacements)
        self._combined = (
            re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(re.escape(k) for k, _ in self.replacements) + r")(?![A-Za-z0-9_])")
            if self.replacements else None
        )

    def __call__(self, value):
        if value is None:
            return ""
        if not isinstance(value, (str, int, float, bool)):
            raise _invalid("Public text must be an explicit scalar, never raw structured data.")
        text = str(value)
        # Specific maintenance annotations, not broad deletion of words such as
        # 'risk' or engineering advice about severe sink marks.
        text = text.replace("临时定级为低，待工程审核后调整。", "")
        text = _RE_TEMP_SEVERITY.sub("", text)
        text = _RE_INTERNAL_META.sub("", text)
        # Release explanations contain a labelled Excel provenance clause. Its
        # workbook/row/cell/hash are internal; retain the cited engineering source
        # before that semicolon and any following independent prose.
        text = _RE_EXCEL_SOURCE.sub("", text)
        if self._combined is not None:
            lookup = self._lookup
            text = self._combined.sub(lambda m: lookup[m.group(0)], text)
        # These are reserved technical identifier forms, not arbitrary alphanumeric
        # engineering quantities or material names. Values and units are untouched.
        text = _RE_G_CODE.sub("未命名测量项", text)
        text = _RE_ENTITY_CODE.sub("未命名工程项", text)
        text = _RE_HEX64.sub("", text)
        text = _RE_FILE_PATH.sub("", text)
        text = _RE_CAD_FILE.sub("零件", text)
        return _RE_MULTI_SPACE.sub(" ", text).strip(" \t\n，；;")


def _counts(rows):
    counts = {state: sum(row["outcome"] == state for row in rows) for state in _STATES}
    counts["total"] = len(rows)
    return counts


def _expression(expression, aliases, clean, depth=0):
    if depth > 32 or not isinstance(expression, dict):
        return "测量值"
    if "operand" in expression:
        return aliases.get(expression["operand"], "未命名测量量")
    if "constant" in expression:
        return clean(_value(expression["constant"], expression.get("unit")))
    args = [_expression(item, aliases, clean, depth + 1) for item in expression.get("args", [])]
    op = expression.get("op")
    operators = {"add": " + ", "subtract": " − ", "multiply": " × ", "divide": " ÷ "}
    if op in operators:
        return "(" + operators[op].join(args) + ")"
    if op in {"minimum", "maximum", "abs", "negate"}:
        return {"minimum": "最小值", "maximum": "最大值", "abs": "绝对值", "negate": "取负值"}[op] + "(" + "，".join(args) + ")"
    return "组合测量值（表达方式未提供）"


def _range_values(expected):
    if isinstance(expected, dict) and "lower" in expected and "upper" in expected:
        return [expected["lower"], expected["upper"]]
    return expected if isinstance(expected, list) and len(expected) == 2 else None


def _ratio_basis(expression, aliases, clean, operand_values=None):
    if (isinstance(expression, dict) and expression.get("op") == "divide"
            and len(expression.get("args", [])) == 2):
        denominator = expression["args"][1]
        label = _expression(denominator, aliases, clean)
        # Only append a sealed operand value. A quotient does not authorize
        # reverse-solving or remeasuring the denominator in the report.
        value = (operand_values or {}).get(denominator.get("operand")) if isinstance(denominator, dict) else None
        if isinstance(value, dict) and _number(value.get("value")):
            label += " " + clean(_value(value["value"], value.get("unit")))
        return label
    return ""


def _requirement(operator, expected, unit, clean):
    bounds = _range_values(expected) if operator in {"between", "BETWEEN"} else None
    if bounds is not None:
        lower_unit = unit if unit in {"ratio", "1"} else None
        return clean(f"{_value(bounds[0], lower_unit, bounds[0])}–{_value(bounds[1], unit, bounds[1])}")
    if operator in _OPERATORS:
        return clean(f"{_OPERATORS[operator]}\u00a0{_value(expected, unit, expected)}")
    if operator == "IN":
        return clean("属于：" + _value(expected, unit))
    if operator == "EXISTS":
        return "应已提供有效值"
    return clean(_value(expected, unit))


def _criteria(row, binding):
    criteria = row.get("criterion_results", [])
    if not isinstance(criteria, list):
        raise _invalid("Criterion results must be a complete explicit list.")
    if not criteria and not (row.get("evaluation_gate_result") or row.get("rule_selection_result")):
        return [{"actual": row.get("actual"), "expected": row.get("expected"),
                 "operator": row.get("operator", binding.get("operator")), "unit": row.get("actual_unit"),
                 "expression": row.get("expression") or binding.get("expression") or {"operand":binding.get("operand_alias", "actual")}, "outcome": row["outcome"]}]
    result = []
    for criterion in criteria:
        if not isinstance(criterion, dict) or criterion.get("outcome") not in _STATES:
            raise _invalid("A criterion has an invalid recorded outcome.")
        item = dict(criterion)
        if "actual" not in item and len(criteria) == 1:
            item["actual"] = row.get("actual")
        item.setdefault("expected", item.get("threshold"))
        item.setdefault("unit", row.get("actual_unit"))
        item.setdefault("expression", row.get("expression") or binding.get("expression") or {"operand":binding.get("operand_alias", "actual")})
        result.append(item)
    return result


def _gate_text(gate, aliases, clean):
    return (_expression(gate.get("expression"), aliases, clean) + " " +
            _requirement(gate.get("operator", gate.get("comparator")),
                         gate.get("expected", gate.get("threshold")),
                         gate.get("unit", gate.get("result_unit")), clean))


def _gate_result_text(row, aliases, clean):
    """Explain the recorded applicability decision; never rerun the gate."""
    gate = row.get("evaluation_gate_result")
    if not gate:
        return ""
    outcome = gate.get("outcome")
    decisions = {"true": "适用前提满足，按后续判据检查。",
                 "false": "适用前提不满足，本项不适用，未执行后续判据。",
                 "indeterminate": "适用前提无法判定，未执行后续判据，不能计作通过。"}
    if outcome not in decisions:
        raise _invalid("A recorded applicability gate has an unknown outcome.")
    return ("适用前提：" + _gate_text(gate, aliases, clean) + "；本次实测：" +
            clean(_value(gate.get("actual"), gate.get("unit"))) + "；" + decisions[outcome])


def _selection_result_text(row):
    selection = row.get("rule_selection_result")
    if not selection:
        return ""
    outcome = selection.get("outcome")
    decisions = {"selected": "已据此选择适用规则。",
                 "not_applicable": "当前结构或工艺条件不适用本项检查。",
                 "indeterminate": "适用规则尚不能确定，因此无法判定。"}
    if outcome not in decisions:
        raise _invalid("A recorded rule selection has an unknown outcome.")
    reasons = "".join(dict.fromkeys(_REASONS[code][1] for code in selection.get("reason_codes", []) if code in _REASONS))
    if reasons:
        return reasons
    appearance = {"appearance": "外观面", "non_appearance": "非外观面"}.get(selection.get("appearance_class"))
    context = ("本次测量部位属于" + appearance + "。") if appearance else ""
    return context + decisions[outcome]


def _published_requirement(rule, binding, row, aliases, clean):
    """Display the complete fixed rule, even when gates skipped all criteria."""
    source = rule.get("acceptance_criteria") or binding.get("acceptance_criteria_json")
    if source:
        groups = source if isinstance(source[0], list) else [source]
    else:
        indexed = defaultdict(list)
        for item in _criteria(row, binding):
            indexed[item.get("group_index", 0)].append(item)
        groups = list(indexed.values())
    result = []
    for group in groups:
        requirements = []
        for item in group:
            label = _expression(item.get("expression") or {"operand":binding.get("operand_alias", "actual")}, aliases, clean)
            requirements.append(label + " " + _requirement(item.get("operator", item.get("comparator")),
                item.get("expected", item.get("threshold")), item.get("unit", item.get("result_unit")), clean))
        result.append(" 且 ".join(requirements))
    text = " 或 ".join(f"（{group}）" if len(result)>1 else group for group in result) or "尚未提供可展示的判据文字"
    gate = rule.get("evaluation_gate") or binding.get("evaluation_gate_json")
    return "适用前提：" + _gate_text(gate, aliases, clean) + "；满足前提时：" + text if gate else text


def _undetermined_reason(row):
    codes = []
    sources = [row.get("evaluation_gate_result") or {}, row.get("rule_selection_result") or {}, *row.get("criterion_results", [])]
    for source in sources:
        code = source.get("error_code") or source.get("reason")
        if isinstance(code, str):
            codes.append(code)
        codes.extend(code for code in source.get("reason_codes", []) if isinstance(code, str))
        for reason in source.get("unavailable_reasons", {}).values():
            if isinstance(reason, dict):
                codes.append(reason.get("code"))
    details = list(dict.fromkeys(_REASONS[code][1] for code in codes if code in _REASONS))
    prefix = "适用门控尚不能判断。" if (row.get("evaluation_gate_result") or {}).get("outcome") == "indeterminate" else ""
    return prefix + ("".join(details) or "本次未形成可确认的判定结果，不能计作通过。")


def _measurement_explanations(row, binding, measurements, aliases, clean, *, source_snapshot_id, fragments, source_features):
    """Explain unavailable operands using their sealed measurement records.

    An unavailable operand usually has no successful measurement_ids. Its
    recorded reason links the rejected result instead; never infer that link
    by looking for another live result with the same metric or feature.
    """
    operands = {binding.get("operand_alias", "actual"): binding,
                **{item["alias"]: item for item in binding.get("additional_operands", [])}}
    reasons = []
    for source in [row.get("evaluation_gate_result") or {}, *row.get("criterion_results", [])]:
        reasons.extend(source.get("unavailable_reasons", {}).items())
    reasons.extend((alias, value.get("reason")) for alias, value in row.get("operand_values", {}).items()
                   if isinstance(value, dict) and isinstance(value.get("reason"), dict))
    known = {
        "measurement_not_applicable: through_hole_has_no_bottom": "通孔没有孔底",
        "measurement_not_applicable: appearance_scope_empty": "当前部位不在指定的外观范围内",
        "measurement_not_applicable: no supported draft side wall in the selected appearance class": "当前外观范围内没有可测拔模的侧壁",
        "measurement_not_applicable: no supported internal main-wall corner": "主体壁上没有可测的内转角",
        "measurement_not_applicable: no_adjacent_rib_face_pair": "该加强筋没有相邻的筋壁面",
        "measurement_not_applicable: no_non_tangent_rib_face_pair": "该加强筋相邻面平滑相切，没有形成转角",
        "本范围不存在需报告的局部实例。": "当前部位没有符合条件的局部结构",
    }
    messages, absent_geometry = [], []
    for alias, reason in reasons:
        if not isinstance(reason, dict) or not isinstance(reason.get("details"), dict):
            continue
        details = reason["details"]
        references = details.get("results", [])
        if not references:
            continue
        spec = operands.get(alias)
        if (spec is None or details.get("binding_id", binding["binding_id"]) != binding["binding_id"]
                or details.get("geometric_id", spec["geometric_id"]) != spec["geometric_id"]):
            raise _invalid("An unavailable measurement reason differs from the fixed operand.")
        for ref in references:
            measurement = measurements.get(ref.get("result_id"))
            source = source_features.get(measurement.get("feature_id")) if measurement else None
            fragment = fragments.get((measurement.get("provenance") or {}).get("plan_fragment_ref")) if measurement else None
            # Worker recovery changes the live handle. Ownership follows the
            # fixed logical Discovery and requested measurement, not that handle.
            if (measurement is None or source is None or fragment is None
                    or fragment.source_discovery_snapshot_id != source_snapshot_id
                    or not any(item.feature_id == measurement["feature_id"]
                               and measurement["geometric_id"] in item.geometric_ids
                               and item.context == measurement.get("context", {}) for item in fragment.items)
                    or measurement["input_sha256"] != source["input_sha256"]
                    or measurement["geometric_id"] != spec["geometric_id"]
                    or (spec.get("feature_refs") and measurement["feature_id"] not in spec["feature_refs"])
                    or ref.get("status", measurement["status"]) != measurement["status"]
                    or ref.get("reason", measurement.get("reason")) != measurement.get("reason")):
                raise _invalid("An unavailable measurement reason has no matching sealed source.")
            if measurement["status"] != "not_applicable":
                continue
            absent_geometry.append(measurement.get("reason") in {
                "measurement_not_applicable: appearance_scope_empty",
                "measurement_not_applicable: no supported draft side wall in the selected appearance class",
                "measurement_not_applicable: no supported internal main-wall corner",
            })
            explanation = known.get(measurement.get("reason"), "当前部位不满足这项测量前提")
            if row["outcome"] == "not_applicable":
                messages.append(f"{explanation}，这项测量不适用。")
            else:
                messages.append(f"{explanation}，这项测量不适用，因此无法判定。")
    if not messages:
        return "", False
    return ("；".join(dict.fromkeys(m.rstrip("。") for m in messages)) + "。",
            bool(absent_geometry) and all(absent_geometry))


def _graph(rows, binding_by_eval, aliases_by_eval, part_by_eval, issue_numbers, clean, *, hide_issue_numbers=False,
           evaluation_state_points=False):
    expanded = [(row, _criteria(row, binding_by_eval[row["evaluation_id"]])) for row in rows]
    if any(len(criteria) > 1 for _, criteria in expanded):
        grouped = {}
        for row, criteria in expanded:
            for ordinal, criterion in enumerate(criteria):
                signature = (criterion.get("group_index", 0), ordinal, _json(criterion.get("expression")),
                             criterion.get("operator"), _json(criterion.get("expected")), criterion.get("unit"))
                grouped.setdefault(signature, []).append((row, criterion))
        details = []
        for group in grouped.values():
            row, criterion = group[0]
            aliases = aliases_by_eval[row["evaluation_id"]]
            single_rows = [{**item, "criterion_results":[value],
                            "outcome":item["outcome"] if evaluation_state_points else value["outcome"]}
                           for item, value in group]
            graph = _graph(single_rows, binding_by_eval, aliases_by_eval, part_by_eval, issue_numbers, clean,
                           hide_issue_numbers=hide_issue_numbers, evaluation_state_points=evaluation_state_points)
            entry = {"label":f"条件组{criterion.get('group_index', 0) + 1} · " + _expression(criterion.get("expression"), aliases, clean),
                     "state":criterion["outcome"],
                     "requirement_text":_requirement(criterion.get("operator"), criterion.get("expected"), criterion.get("unit"), clean)}
            if len(rows) == 1:
                entry["measured_text"] = ("不适用" if criterion["outcome"] == "not_applicable" and criterion.get("actual") is None
                    else clean(_value(criterion.get("actual"), criterion.get("unit"), criterion.get("expected"))))
            if graph["kind"] == "range":
                entry["chart"] = graph
            details.append(entry)
        return {"kind":"conditions", "text":"各条件按原判据分别列示；组内同时满足，组间满足任一组。", "rows":details}
    points, signature = [], None
    for row in rows:
        criteria = _criteria(row, binding_by_eval[row["evaluation_id"]])
        if not criteria and (row.get("evaluation_gate_result") or row.get("rule_selection_result")):
            # Applicability-only values are not acceptance-criterion points.
            # Mixed groups still retain genuine acceptance points from peers.
            continue
        if len(criteria) != 1:
            details = []
            if len(rows) == 1:
                aliases = aliases_by_eval[row["evaluation_id"]]
                for criterion in criteria:
                    measured = "不适用" if criterion["outcome"] == "not_applicable" and criterion.get("actual") is None else clean(_value(criterion.get("actual"),criterion.get("unit")))
                    entry = {"label":f"条件组{criterion.get('group_index',0)+1} · " + _expression(criterion.get("expression"), aliases, clean),
                             "state":criterion["outcome"],"measured_text":measured,
                             "requirement_text":_requirement(criterion.get("operator"),criterion.get("expected"),criterion.get("unit"),clean)}
                    single = {**row,"criterion_results":[criterion],
                              "outcome":row["outcome"] if evaluation_state_points else criterion["outcome"]}
                    graph = _graph([single],binding_by_eval,aliases_by_eval,part_by_eval,issue_numbers,clean,
                                   hide_issue_numbers=hide_issue_numbers, evaluation_state_points=evaluation_state_points)
                    if graph["kind"] == "range":
                        entry["chart"] = graph
                    details.append(entry)
            return {"kind": "conditions", "text": "各条件按原判据分别列示；组内同时满足，组间满足任一组。", "rows":details}
        criterion = criteria[0]
        expected, operator = criterion.get("expected"), criterion.get("operator")
        thresholds = _range_values(expected) if operator in {"between", "BETWEEN"} else [expected]
        if not thresholds or not all(_number(value) for value in thresholds) or operator not in {*_OPERATORS, "between", "BETWEEN"}:
            return {"kind": "text", "text": "本项以条件文字及原判定结果为准。"}
        current = (operator, tuple(thresholds), criterion.get("unit"), _json(criterion.get("expression")))
        if signature is not None and signature != current:
            return {"kind": "conditions", "text": "不同判据或单位分别列示，不合并数值刻度。"}
        signature = current
        actual = criterion.get("actual")
        if (_number(actual) and row["outcome"] in {"pass", "fail"}
                and criterion["outcome"] in {"pass", "fail"}):
            point = {"value": actual, "state": row["outcome"], "part_name": part_by_eval[row["evaluation_id"]]}
            if criterion.get("unit") in {"ratio", "1"}:
                # The shared SVG renderer prefers this deterministic label to
                # rounding raw coordinates independently across a threshold.
                point["text"] = _numeric_text(actual, criterion.get("unit"), expected)
            if row["outcome"] == "fail" and not hide_issue_numbers and row["evaluation_id"] in issue_numbers:
                point["issue_number"] = issue_numbers[row["evaluation_id"]]
            points.append(point)
    if signature is None:
        gate_text = " ".join(dict.fromkeys(_gate_result_text(item, aliases_by_eval[item["evaluation_id"]], clean) +
                                          _selection_result_text(item) for item in rows))
        return {"kind": "text", "text": gate_text or "本次未形成数值判定。"}
    operator, thresholds, unit, _ = signature
    values = [*thresholds, *(point["value"] for point in points)]
    low, high = min(values), max(values)
    padding = (high - low) * .1 if high > low else max(abs(high) * .1, 1)
    axis = {"min": low - padding, "max": high + padding, "unit": _unit(unit),
            **({"display_decimals": 2} if unit in {"ratio", "1"} else {})}
    if operator in {">=", ">", "GTE", "GT"}:
        bands = [{"from": thresholds[0], "to": axis["max"], "inclusive": operator in {">=", "GTE"}}]
    elif operator in {"<=", "<", "LTE", "LT"}:
        bands = [{"from": axis["min"], "to": thresholds[0], "inclusive": operator in {"<=", "LTE"}}]
    elif operator in {"between", "BETWEEN"} and len(thresholds) == 2:
        bands = [{"from": thresholds[0], "to": thresholds[1], "inclusive": True}]
    else:
        bands = []
    displayed_thresholds = ([{"value": value, "label": _numeric_text(value, unit, value)} for value in thresholds]
                            if unit in {"ratio", "1"} else list(thresholds))
    return {"kind": "range", "axis": axis, "bands": bands, "thresholds": displayed_thresholds,
            "operator": _OPERATORS.get(operator, operator), "points": points,
            "requirement_text": _requirement(operator, list(thresholds) if len(thresholds) > 1 else thresholds[0], unit, clean)}


def _distribution_points(value):
    """Include condition subcharts when applying a category's label budget."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "points" and isinstance(child, list):
                yield from (point for point in child if isinstance(point, dict))
            else:
                yield from _distribution_points(child)
    elif isinstance(value, list):
        for child in value:
            yield from _distribution_points(child)


def _coverage_part_name(gap, names_by_ref):
    """Use only unambiguous part names already frozen with the Plan.

    Coverage gaps need not belong to one binding/Discovery. A missing or
    ambiguous reference cannot be assigned a current Viewer label instead.
    """
    details = gap.get("details") if isinstance(gap.get("details"), dict) else {}
    refs = gap.get("feature_refs", details.get("feature_refs", []))
    if (not isinstance(refs, list) or not refs or
            any(not isinstance(ref, str) or len(names_by_ref.get(ref, ())) != 1 for ref in refs)):
        return "相关部位"
    return "、".join(dict.fromkeys(next(iter(names_by_ref[ref])) for ref in refs))


def _compact_part_names(names):
    """Compact only fixed Viewer ordinals, retaining every distinct part.

    Original public names remain on each gap and group. No new ordinal or
    structure identity is inferred from an arbitrary description.
    """
    structures, order = {}, []
    for name in names:
        match = re.fullmatch(r"(.+?)\s+(\d+)", name)
        if match and int(match[2]) > 0:
            kind = match[1].rstrip()
            key = ("structure", kind)
            if key not in structures:
                structures[key] = set()
                order.append(key)
            structures[key].add(int(match[2]))
        else:
            key = ("literal", name)
            if key not in structures:
                structures[key] = None
                order.append(key)
    labels = []
    for key in order:
        if key[0] == "literal":
            labels.append("—" if key[1] == "相关部位" else key[1])
            continue
        numbers = sorted(structures[key])
        spans = []
        start = end = numbers[0]
        for number in numbers[1:]:
            if number == end + 1:
                end = number
            else:
                spans.append(str(start) if start == end else f"{start}–{end}")
                start = end = number
        spans.append(str(start) if start == end else f"{start}–{end}")
        label = key[1] + "\u00a0" + "、".join(spans)
        labels.append(label + (f"（{len(numbers)}处）" if len(numbers) > 1 else ""))
    return "、".join(labels) or "—"


def _group_gaps(gaps):
    """Derived display rows; original gaps and their counts remain unchanged."""
    grouped = {}
    for index, gap in enumerate(gaps):
        # Pending coverage and indeterminate judgments can share a display
        # row, but platform limitations and applicability are never pending.
        section = gap["status"] if gap["status"] in {"unsupported", "not_applicable"} else "pending"
        key = (section, gap["kind_label"], gap["reason"], gap["next_step"])
        if key not in grouped:
            grouped[key] = {"number": len(grouped) + 1,
                **{field: gap[field] for field in ("kind_label", "status", "reason", "next_step")},
                "statuses": [], "check_names": [], "check_entries": [], "part_names": [], "category_numbers": [],
                "entry_count": 0, "source_gap_indices": []}
        group = grouped[key]
        group["entry_count"] += 1
        group["source_gap_indices"].append(index)
        # Keep each name/category pairing. The two aggregate lists below are
        # useful for the merged table row but their Cartesian product is not
        # a valid per-category list of unsupported checks.
        entry = {"check_name": gap["check_name"], "category_numbers": list(gap["category_numbers"])}
        if entry not in group["check_entries"]:
            group["check_entries"].append(entry)
        for field, values in (("statuses", [gap["status"]]), ("check_names", [gap["check_name"]]),
                              ("part_names", gap["part_name"].split("、")),
                              ("category_numbers", gap["category_numbers"])):
            for value in values:
                if value not in group[field]:
                    group[field].append(value)
    for group in grouped.values():
        group["check_name"] = "、".join(group["check_names"])
        group["part_name"] = _compact_part_names(group["part_names"])
    return list(grouped.values())


def _required_measurements(catalog):
    # A published operand need not be used. Resolve only references in the
    # sealed rules, including gates and conditions, in the owning check.
    aliases = {(item["check_id"], item["alias"]): item["concept_id"]
               for item in catalog.get("display_terms", {}).get("operands", [])}
    required = defaultdict(set)
    for rule in catalog["rules"]:
        key = rule["check_id"]
        version = rule["rule_version_id"]
        refs = {condition["geometric_id"] for condition in rule.get("conditions") or []
                if "geometric_id" in condition}
        if rule.get("acceptance_criteria"):
            for group in _acceptance_criteria_groups(rule["acceptance_criteria"], binding_id=version):
                for criterion in group:
                    refs.update(_expression_operand_aliases(criterion["expression"], binding_id=version))
        if rule.get("evaluation_gate"):
            refs.update(_expression_operand_aliases(rule["evaluation_gate"]["expression"], binding_id=version))
        for alias in refs:
            geometric_id = aliases.get((key, alias), alias)
            if (key, alias) in aliases or geometric_id.startswith("G_"):
                required[key].add(geometric_id)
    return required


def _uncertain_kinds(snapshots, support):
    """Absence requires complete recognition on every contributing snapshot."""
    if not support:
        return set()
    if not snapshots:
        return set(support[0])
    uncertain = set()
    for entry in snapshots:
        complete = set()
        for row in entry["snapshot"].get("coverage", []):
            kind = catalog_feature_kind({"feature_kind": row.get("feature_kind", "")})
            (complete if row.get("status") == "complete" else uncertain).add(kind)
        uncertain.update(support[0] - complete)
    return uncertain


def _uncovered_check(kinds, known, support, required, uncertain):
    """Classify only checks with neither a result nor an explicit coverage decision."""
    if not kinds or "" in kinds:
        return "unconfirmed", "规则没有提供完整的对应结构信息，无法确认是否适用。"
    if support is None:
        if kinds & known:
            return "incomplete", "已识别到对应结构，但本次没有该项判定或缺口记录。"
        return "unconfirmed", "无法核实分析时的结构识别能力，不能确认零件上是否有对应结构。"
    recognizers, measurements = support
    if kinds - recognizers:
        return "unsupported", "当前版本暂不支持所需的结构识别或测量。"
    if not kinds & known:
        if kinds & uncertain:
            return "unconfirmed", "本次结构识别覆盖不完整，无法确认零件上是否有对应结构。"
        return "absent", ""
    if required - measurements:
        return "unsupported", "当前版本暂不支持所需的结构识别或测量。"
    return "incomplete", "已识别到对应结构，但本次没有该项判定或缺口记录。"


def project_fact_document(payload: dict[str, Any], *,
                          worker_support: tuple[set[str], set[str]] | None = None) -> FactProjection:
    """Project a previously source-verified report input into display-only data."""
    try:
        if (not isinstance(payload, dict) or payload.get("schema_version") != REPORT_FORMAT_VERSION
                or not re.fullmatch(r"DFM-[0-9A-F]{24}", payload.get("report_id", ""))
                or hashlib.sha256(_json({key: value for key, value in payload.items() if key != "content_sha256"}).encode()).hexdigest() != payload.get("content_sha256")):
            raise _invalid("The report input is not a sealed v2 document.")
        plan = PlanRecord.from_dict(payload["plan_snapshot"])
        require_report_support(plan)
        metadata = plan.report_metadata
        validate_frozen_display_name(metadata.get("display_name"))
        presentation = validate_report_presentation_sources(plan)
        if payload.get("plan_id") != plan.plan_id or payload.get("coverage_gaps") != plan.coverage_gaps:
            raise _invalid("Report identities or coverage differ from the fixed Plan.")
        catalog = metadata["report_catalog"]
        checks = _index(catalog["checks"], "check_id")
        categories = _index(catalog["categories"], "category_id")
        rows = payload["evaluations"]["evaluations"]
        evaluations = _index(rows, "evaluation_id")
        if payload["evaluations"].get("run_id") != payload["run_id"]:
            raise _invalid("The evaluation source belongs to another report Run.")
        provenance = payload["evaluations"]["provenance"]
        bindings = {item.binding_id: item.to_dict() for item in plan.rule_bindings}
        fragments = {item.fragment_id: item for item in plan.active_plan_fragments()}
        binding_sources = {ref: item.source_discovery_snapshot_id for item in fragments.values() for ref in item.rule_binding_refs}
        measurements = _index(payload["geometric_results"]["results"], "result_id")
        features = {(entry["snapshot_id"], item["feature_id"]): item for entry in presentation["snapshots"] for item in entry["features"]}
        # Viewer numbers features by their frozen Discovery order, globally
        # across structure types. Never renumber a kind independently.
        feature_order = {(entry["snapshot_id"], item["feature_id"]): item.get("viewer_number", index + 1)
                         for entry in presentation["snapshots"] for index, item in enumerate(entry["features"])}
        feature_types = {item["feature_type_id"]: item["name"] for item in catalog["feature_types"]}
        feature_types.update({item["feature_kind"]: item["name"] for item in catalog["feature_types"] if item.get("feature_kind")})
        feature_types.update({catalog_feature_kind({"feature_kind": item["feature_kind"]}): item["name"]
                              for item in catalog["feature_types"] if item.get("feature_kind")})
        viewer_types = {"main_wall":"主体壁", "hollow_boss":"带孔BOSS柱", "screw_boss":"带孔BOSS柱",
            "solid_boss":"实心BOSS柱", "blend":"圆角链", "canonical_surface":"规范曲面", "cavity":"几何凹腔",
            "chamfer":"倒角", "convex_hull":"凸包面集", "drilled_hole":"钻孔", "isolated":"孤立特征",
            "rib":"加强筋", "shaft":"轴类特征", "surface_probe":"曲面探针"}
        def feature_type_name(item):
            # The fixed ontology supplies names for business-only structures;
            # Viewer names cover its geometric structures, including main_wall.
            return viewer_types.get(item["kind"].removeprefix("feature.")) or feature_types.get(item["kind"], "未命名结构").split("/")[0].strip()
        terms = catalog.get("display_terms", {})
        concepts = {item["concept_id"]: item for item in terms.get("concepts", [])}
        options = terms.get("factor_options", [])
        replacements = {key: item["name"] for key, item in {**checks, **categories, **concepts}.items()}
        for item in catalog["rules"]:
            for key in ("rule_id", "rule_version_id"):
                if item.get(key):
                    replacements[item[key]] = item["name"]
        replacements.update({plan.plan_id: "本次分析", payload["run_id"]: "本次分析"})
        for item in payload.get("inputs", []):
            for key in ("input_id", "source_name", "filename", "original_name", "relative_path"):
                if item.get(key):
                    replacements[item[key]] = "零件"
        for item in payload.get("sources", []):
            for key in ("artifact_id", "relative_path"):
                if item.get(key):
                    replacements[item[key]] = "证据"
        # A saved label can itself contain a known internal feature ID. Seed
        # deterministic public fallbacks before cleaning those saved labels.
        for key, item in features.items():
            replacements.setdefault(key[1], feature_type_name(item) + f" {feature_order[key]}")
        clean = _PublicText(replacements)
        feature_names = {key: clean(feature_type_name(item)) + f"\u00a0{feature_order[key]}" for key, item in features.items()}
        names_by_ref = defaultdict(set)
        for (_, ref), name in feature_names.items():
            names_by_ref[ref].add(name)
        replacements.update({ref: next(iter(names)) if len(names) == 1 else "相关部位" for ref, names in names_by_ref.items()})
        clean = _PublicText(replacements)
        structure_synonyms = sorted({item["name"] for item in catalog["feature_types"]
                                     if "/" in item["name"]}, key=len, reverse=True)
        def check_name(check):
            # Only the fixed ontology's leading structure synonym is shortened.
            # Rule prose, engineering ratios and the remaining check title are
            # not rewritten by this presentation-only naming rule.
            name = check["name"]
            for structure in structure_synonyms:
                if name.startswith(structure):
                    name = structure.split("/", 1)[0].strip() + name[len(structure):]
                    break
            return clean(name) or "未命名检查"
        category_order = list(catalog["category_order"])
        if any(not item["risk_category_ids"] for item in checks.values()):
            category_order.append("__unclassified__")
        category_number = {key: index + 1 for index, key in enumerate(category_order)}
        check_order = {key: index for index, key in enumerate(checks)}
        rule_order = {row["rule_version_id"]: index for index, row in enumerate(catalog["rules"])}
        binding_by_eval, rule_by_eval, aliases_by_eval, part_by_eval, context_by_eval, measurement_text_by_eval = {}, {}, {}, {}, {}, {}
        applicability_by_eval, detail_context_by_eval, absent_evaluations = {}, {}, set()
        def check_categories(check):
            return check["risk_category_ids"] or ["__unclassified__"]
        def condition_value(condition):
            value = condition.get("value")
            for option in options:
                if option["factor_id"] == condition.get("factor_id") and option["value"] == value:
                    return option["name"]
            return value
        for identifier, row in evaluations.items():
            if row.get("outcome") not in _STATES or row.get("check_id") not in checks:
                raise _invalid("An evaluation lacks a valid fixed outcome/check.")
            binding = bindings.get(provenance.get(identifier, {}).get("binding_id"))
            if binding is None or row.get("rule_id") != binding["rule_id"] or row["check_id"] != binding["check_id"]:
                raise _invalid("An evaluation differs from its fixed rule binding.")
            matched = [item for item in catalog["rules"] if item.get("rule_id", item["rule_version_id"]) == row["rule_id"]
                       and item["check_id"] == row["check_id"] and str(item.get("version", row.get("rule_version"))) == str(row.get("rule_version"))]
            if len(matched) != 1:
                raise _invalid("An evaluation has no unique published rule text.")
            rule = matched[0]
            binding_by_eval[identifier], rule_by_eval[identifier] = binding, rule
            aliases = {item["alias"]: clean(concepts[item["concept_id"]]["name"]) for item in terms.get("operands", []) if item["check_id"] == row["check_id"]}
            for index, operand in enumerate([{"alias":binding.get("operand_alias", "actual"),"geometric_id":binding.get("geometric_id")}, *binding.get("additional_operands", [])]):
                aliases.setdefault(operand["alias"], clean(concepts.get(operand.get("geometric_id"), {}).get("name") or f"测量量{index + 1}"))
            aliases_by_eval[identifier] = aliases
            snapshot = binding_sources.get(binding["binding_id"])
            refs = row.get("feature_refs", [])
            if any((snapshot, ref) not in features for ref in refs):
                raise _invalid("A report part name has no matching fixed Discovery projection.")
            part_by_eval[identifier] = "、".join(dict.fromkeys(feature_names[(snapshot, ref)] for ref in refs)) or "整件"
            measurement_text_by_eval[identifier], absent_geometry = _measurement_explanations(
                row, binding, measurements, aliases, clean, source_snapshot_id=snapshot, fragments=fragments,
                source_features={ref: value for (source, ref), value in features.items() if source == snapshot})
            if (row["outcome"] in {"indeterminate", "not_applicable"}
                    and not any(_number(criterion.get("actual")) for criterion in _criteria(row, binding))
                    and (absent_geometry or "appearance_scope_empty" in
                         (row.get("rule_selection_result") or {}).get("reason_codes", []))):
                absent_evaluations.add(identifier)
            conditions, short_conditions, applicability = [], [], []
            for condition in rule.get("conditions", []):
                term = condition.get("factor_id") or condition.get("geometric_id")
                name = clean(concepts.get(term, {}).get("name") or aliases.get(term) or "适用条件")
                requirement = _requirement(condition.get("operator"), condition_value(condition), condition.get("unit"), clean)
                conditions.append(name + " " + requirement)
                applicability.append({"name": name, "requirement": requirement})
                runtime_key = concepts.get(term, {}).get("runtime_key", "")
                if runtime_key in {"proc_base", "process", "proc_aux"}:
                    continue
                value = condition_value(condition)
                if condition.get("operator") in {"EQ", "==", "IN"} and isinstance(value, (str, list)):
                    short_conditions.append(clean(_value(value)))
                elif runtime_key in {"mat_family", "material", "appr_region_req", "tool_steel_type"}:
                    short_conditions.append(name + " " + requirement)
            gate_text = _gate_result_text(row, aliases, clean)
            if gate_text:
                conditions.append(gate_text)
            selection_text = _selection_result_text(row)
            if selection_text:
                conditions.append(selection_text)
            if measurement_text_by_eval[identifier]:
                conditions.append(measurement_text_by_eval[identifier])
            context_by_eval[identifier] = " · ".join(dict.fromkeys(short_conditions))
            detail_context_by_eval[identifier] = "；".join(conditions)
            applicability_by_eval[identifier] = applicability
        def order(row):
            identifier = row["evaluation_id"]
            return (min(category_number[key] for key in check_categories(checks[row["check_id"]])), check_order[row["check_id"]],
                    rule_order[rule_by_eval[identifier]["rule_version_id"]], part_by_eval[identifier], identifier)
        ordered = sorted(rows, key=order)
        failures = [row for row in ordered if row["outcome"] == "fail"]
        issue_numbers = {row["evaluation_id"]: index + 1 for index, row in enumerate(failures)}
        issues = []
        blocks = {}
        block_index_by_eval = {}
        for row in ordered:
            identifier = row["evaluation_id"]
            binding, rule = binding_by_eval[identifier], rule_by_eval[identifier]
            key = (row["check_id"], rule["rule_version_id"], binding.get("comparison_operand_alias"),
                   _json(binding.get("context", {})),
                   _json([{name: item.get(name) for name in ("alias", "geometric_id", "aggregation", "context")}
                          for item in binding.get("additional_operands", [])]),
                   _json(rule.get("acceptance_criteria") or binding.get("acceptance_criteria_json") or
                         [{name: item.get(name) for name in ("group_index", "expression", "operator", "expected", "unit")}
                          for item in _criteria(row, binding)]))
            if key not in blocks:
                blocks[key] = []
            blocks[key].append(row)
            block_index_by_eval[identifier] = list(blocks).index(key)
        public_blocks = []
        for index, group in enumerate(blocks.values()):
            row = group[0]
            identifier = row["evaluation_id"]
            rule, binding, aliases = rule_by_eval[identifier], binding_by_eval[identifier], aliases_by_eval[identifier]
            public_blocks.append({"index": index, "display_name": check_name(checks[row["check_id"]]),
                "context": " ".join(dict.fromkeys(context_by_eval[item["evaluation_id"]] for item in group)), "requirement": _published_requirement(rule,binding,row,aliases,clean),
                "counts": _counts(group), "rule_explanation": _rule_prose(rule, "explanation_text", clean) or "规则库未提供说明",
                "rule_advice": _rule_prose(rule, "recommendation_template", clean),
                "issue_numbers": [issue_numbers[item["evaluation_id"]] for item in group if item["outcome"] == "fail"],
                "distribution": _graph(group,binding_by_eval,aliases_by_eval,part_by_eval,issue_numbers,clean,
                                       evaluation_state_points=True),
                "other_category_numbers": [category_number[key] for key in check_categories(checks[row["check_id"]])][1:]})
        for row in failures:
            identifier = row["evaluation_id"]
            binding, aliases = binding_by_eval[identifier], aliases_by_eval[identifier]
            groups = defaultdict(list)
            measured = []
            for criterion in _criteria(row, binding):
                group_index = criterion.get("group_index", 0)
                if type(group_index) is not int or group_index < 0:
                    raise _invalid("A criterion has an invalid fixed AND/OR group.")
                label = _expression(criterion.get("expression"), aliases, clean)
                state = criterion["outcome"]
                actual = criterion.get("actual")
                measured_text = "不适用" if state == "not_applicable" and actual is None else clean(_value(actual, criterion.get("unit"), criterion.get("expected")))
                requirement = _requirement(criterion.get("operator"),criterion.get("expected"),criterion.get("unit"),clean)
                groups[group_index].append({"label":label,"measured_text":measured_text,"requirement_text":requirement,
                                            "actual":actual,"expected":deepcopy(criterion.get("expected")),
                                            "operator":criterion.get("operator"),"unit":_unit(criterion.get("unit")),
                                            **({"display_decimals":2, "threshold_labels":[
                                                {"value":value, "label":_numeric_text(value, criterion.get("unit"), value)}
                                                for value in (_range_values(criterion.get("expected")) or [criterion.get("expected")])
                                                if _number(value)]} if criterion.get("unit") in {"ratio", "1"} else {}),
                                            "basis_text":_ratio_basis(criterion.get("expression"), aliases, clean, row.get("operand_values")),
                                            "state":state,"text":_STATE_TEXT[state]})
                measured.append({"label":label,"value":actual if _number(actual) else None,"text":measured_text,"unit":_unit(criterion.get("unit"))})
            category_numbers = [category_number[key] for key in check_categories(checks[row["check_id"]])]
            block = public_blocks[block_index_by_eval[identifier]]
            issues.append({"number":issue_numbers[identifier],"primary_category_number":category_numbers[0],
                "category_numbers":category_numbers,"check_block_index":block["index"],"part_name":part_by_eval[identifier],
                "check_name":check_name(checks[row["check_id"]]),"context":context_by_eval[identifier],
                "applicability":applicability_by_eval[identifier],
                "location":{"kind":"unmarked","text":"未标出：尚无经核验的定位证据。"},
                "measured":measured,"requirement_text":block["requirement"],
                "judgment":_graph([row],binding_by_eval,aliases_by_eval,part_by_eval,issue_numbers,clean),
                "condition_groups":[{"label":f"条件组{index + 1}","logic_text":"组内条件同时满足" + ("；不同组满足任一组" if len(groups)>1 else ""),
                    "group_unmet_count":sum(item["state"] == "fail" for item in group),
                    "group_indeterminate_count":sum(item["state"] == "indeterminate" for item in group),
                    "conditions":group} for index,group in groups.items()],"notes":[]})
        evaluated = {row["check_id"] for row in rows}
        failed = {row["check_id"] for row in failures}
        known_kinds = {catalog_feature_kind({"feature_kind": item["kind"].removeprefix("feature.")}) for item in features.values()}
        feature_definitions = {item["feature_type_id"]: item for item in catalog["feature_types"]}
        explicit_gaps = {gap.get("check_id") for gap in plan.coverage_gaps}
        required = _required_measurements(catalog)
        uncertain = _uncertain_kinds(metadata["discovery_sources"]["snapshots"], worker_support)
        absent, unconfirmed, extra_gaps = set(), set(), []
        for check_id, check in checks.items():
            if check_id not in evaluated and check_id not in explicit_gaps:
                kinds = {catalog_feature_kind({"feature_kind": feature_definitions.get(key, {}).get("feature_kind", "")})
                         for key in check.get("feature_type_ids", [])}
                state, reason = _uncovered_check(kinds, known_kinds, worker_support, required[check_id], uncertain)
                if state == "absent":
                    absent.add(check_id)
                else:
                    if state == "unconfirmed":
                        unconfirmed.add(check_id)
                    extra_gaps.append((check_id, state, reason))
                continue
            matching = [row for row in rows if row["check_id"] == check_id]
            if (matching and check_id not in explicit_gaps and
                    all(row["evaluation_id"] in absent_evaluations for row in matching)):
                absent.add(check_id)
        gap_checks, unsupported = set(), set()
        gaps, gap_check_ids = [], []
        for gap in plan.coverage_gaps:
            check_id = gap.get("check_id")
            if check_id and check_id not in checks:
                raise _invalid("A coverage gap references a check outside the fixed catalog.")
            reason = gap.get("reason", "")
            label, explanation, next_step = _REASONS.get(reason, ("覆盖缺口", "本项尚未形成完整判定，不能计作通过。", "由工程人员核对适用条件及测量覆盖。"))
            status = "unsupported" if label == "能力不足" else "not_applicable" if label == "不适用" else "incomplete"
            if check_id and status != "not_applicable":
                gap_checks.add(check_id)
            if label == "能力不足" and check_id:
                unsupported.add(check_id)
            missing = gap.get("details", {}).get("missing_factor_ids", []) if isinstance(gap.get("details"), dict) else []
            if missing:
                missing_names = "、".join(clean(concepts.get(key, {}).get("name") or "适用条件") for key in missing)
                explanation = f"尚未提供判定所需的{missing_names}，因此无法判定。"
            gaps.append({"kind_label":label,"check_name":check_name(checks[check_id]) if check_id else "整体检查",
                         "part_name":_coverage_part_name(gap, names_by_ref),"reason":explanation,"next_step":next_step,
                         "category_numbers":[category_number[key] for key in check_categories(checks[check_id])] if check_id else [],"status":status})
            gap_check_ids.append(check_id)
        not_applicable_results, not_applicable_gap_indices = [], []
        for row in ordered:
            if row["outcome"] not in {"indeterminate", "not_applicable"}:
                continue
            if row["outcome"] == "indeterminate" and row["check_id"] in absent:
                continue
            identifier = row["evaluation_id"]
            gate_text = _gate_result_text(row, aliases_by_eval[identifier], clean)
            if row["outcome"] == "not_applicable":
                explanation = measurement_text_by_eval[identifier] or gate_text or _selection_result_text(row)
                explanation = explanation or "当前结构或工艺条件不适用本项检查。"
                label, next_step = "不适用", "按实际适用条件确认即可。"
            else:
                gap_checks.add(row["check_id"])
                meas_text = measurement_text_by_eval[identifier]
                if meas_text:
                    explanation = (gate_text + meas_text) if gate_text else meas_text
                    next_step = (
                        "如按通孔设计可确认忽略，否则请核对孔型结构。"
                        if "通孔没有孔底" in meas_text
                        else "请核对该部位结构与规则适用条件，必要时人工复核。"
                    )
                else:
                    explanation = gate_text + _undetermined_reason(row)
                    next_step = "请补充所需测量或工艺条件后重新检查。"
                label = "无法判定"
            result_summary = {"kind_label":label,"check_name":check_name(checks[row["check_id"]]),
                         "part_name":part_by_eval[identifier],"reason":explanation,
                         "next_step":next_step,"category_numbers":[category_number[key] for key in check_categories(checks[row["check_id"]])],"status":row["outcome"]}
            # Absence removes a check from pending coverage, not an actual
            # recorded applicability decision from the all-Evaluation summary.
            if row["outcome"] == "not_applicable":
                not_applicable_results.append(deepcopy(result_summary))
                not_applicable_gap_indices.append(len(gaps) if row["check_id"] not in absent else None)
            if row["check_id"] not in absent:
                gaps.append(result_summary)
                gap_check_ids.append(row["check_id"])
        # Append display rows after all recorded gaps. Keep source counts,
        # evaluation outcomes and applicability references intact.
        for check_id, state, reason in extra_gaps:
            check = checks[check_id]
            if state == "unsupported":
                unsupported.add(check_id)
            label, next_step = {
                "unsupported": ("能力不足", "请人工检查，或在平台支持后重新分析。"),
                "unconfirmed": ("无法确认", "请核对零件结构，必要时重新分析。"),
                "incomplete": ("未完成", "请核对适用条件，必要时补充人工检查。"),
            }[state]
            gaps.append({"kind_label": label, "check_name": check_name(check), "part_name": "—",
                         "reason": reason, "next_step": next_step,
                         "category_numbers": [category_number[key] for key in check_categories(check)],
                         "status": state})
            gap_check_ids.append(check_id)
        gap_groups = _group_gaps(gaps)
        group_by_gap_index = {index: group["number"] for group in gap_groups for index in group["source_gap_indices"]}
        for result, index in zip(not_applicable_results, not_applicable_gap_indices):
            # Bind the actual Evaluation's public summary to its own display
            # group, not another check or same-named result. Absent structures
            # still have their recorded NA summary without a fabricated gap.
            result["gap_group_numbers"] = [group_by_gap_index[index]] if index is not None else []
        gap_groups_by_check = defaultdict(list)
        for group in gap_groups:
            for check_id in dict.fromkeys(gap_check_ids[index] for index in group["source_gap_indices"]):
                if check_id:
                    gap_groups_by_check[check_id].append(group["number"])
        incomplete = (gap_checks | (set(checks) - evaluated)) - absent - unsupported - unconfirmed
        inapplicable = {key for key in evaluated if all(
            row["outcome"] == "not_applicable" for row in rows if row["check_id"] == key)}
        check_states = {key: "fail" if key in failed else "incomplete" if key in incomplete else
                        "unsupported" if key in unsupported else "absent" if key in absent else
                        "unconfirmed" if key in unconfirmed else
                        "not_applicable" if key in inapplicable else "pass"
                        for key in checks}
        status_counts = {state: sum(value == state for value in check_states.values())
                         for state in ("fail", "incomplete", "pass", "unsupported", "absent")}
        # A pure applicability decision is neither a pass nor proof that the
        # structure is absent. Keep the five-state baseline unchanged unless
        # this independent, explicitly recorded coverage state actually occurs.
        inapplicable_count = sum(value == "not_applicable" for value in check_states.values())
        if inapplicable_count:
            status_counts["not_applicable"] = inapplicable_count
        if unconfirmed:
            status_counts["unconfirmed"] = len(unconfirmed)
        public_categories = []
        for key in category_order:
            selected = [check for check in checks.values() if key in check_categories(check)]
            selected_ids = {check["check_id"] for check in selected}
            assigned_blocks = [block for block, group in zip(public_blocks, blocks.values())
                               if group[0]["check_id"] in selected_ids and block["counts"]["fail"]]
            assigned_blocks = deepcopy(assigned_blocks)
            # Keep public identities for histogram selection and zoomed points.
            # The renderer controls label visibility above twelve failures.
            for block in assigned_blocks:
                check_id = list(blocks.values())[block["index"]][0]["check_id"]
                primary = category_number[check_categories(checks[check_id])[0]]
                if primary != category_number[key]:
                    block["reference_category_number"] = primary
            other_checks = []
            for state, label in (("incomplete", "有未完成"), ("pass", "已通过"), ("unsupported", "平台暂不支持"), ("absent", "无对应结构"), ("unconfirmed", "无法确认"), ("not_applicable", "本次不适用")):
                other = [check for check in selected if check_states[check["check_id"]] == state]
                if not other:
                    continue
                other_ids = {check["check_id"] for check in other}
                count = sum(row["check_id"] in other_ids for row in rows)
                reasons = list(dict.fromkeys(gap["reason"] for gap, check_id in zip(gaps, gap_check_ids)
                    if check_id in other_ids))
                other_details = [{"name": check_name(check), "state": state,
                    "evaluation_count": sum(row["check_id"] == check["check_id"] for row in rows),
                    "reasons": list(dict.fromkeys(gap["reason"] for gap, check_id in zip(gaps, gap_check_ids)
                                                   if check_id == check["check_id"])),
                    "gap_group_numbers": list(gap_groups_by_check[check["check_id"]])}
                    for check in other]
                other_checks.append({"display_name":label, "state":state, "count":len(other),
                    "evaluation_count":count, "check_names":[item["name"] for item in other_details],
                    "checks":other_details, "reasons":reasons,
                    "gap_group_numbers":list(dict.fromkeys(number for item in other_details for number in item["gap_group_numbers"])),
                    "text":f"{len(other)} 项" + (f"，{count} 次判定" if state in {"pass", "not_applicable"} else "") +
                           ("；" + "；".join(reasons) if state == "incomplete" and reasons else "")})
            matrix_checks = []
            for check in selected:
                if check["check_id"] in absent or check["check_id"] in unconfirmed:
                    continue
                matching = [row for row in rows if row["check_id"] == check["check_id"]]
                counts = _counts(matching)
                state = check_states[check["check_id"]]
                matrix_checks.append({"display_name":check_name(check),"counts":counts,"state":state,
                    **({"gap_group_numbers": gap_groups_by_check[check["check_id"]]} if
                       state == "incomplete" and gap_groups_by_check[check["check_id"]] else {}),
                    "selection_key":check_order[check["check_id"]] + 1,
                    "issue_numbers":[issue_numbers[row["evaluation_id"]] for row in failures if row["check_id"] == check["check_id"]]})
            matrix_checks.sort(key=lambda item: ("fail", "incomplete", "pass", "unsupported", "not_applicable").index(item["state"]))
            public_categories.append({"number":category_number[key],"name":"未分类" if key == "__unclassified__" else clean(categories[key]["name"]),
                "check_count":len(matrix_checks), "configured_check_count":len(selected), "absent_check_count":len(selected_ids & absent),
                "issue_numbers":[issue_numbers[row["evaluation_id"]] for row in failures if row["check_id"] in selected_ids],
                **({"unconfirmed_check_count": len(selected_ids & unconfirmed)} if selected_ids & unconfirmed else {}),
                "checks":assigned_blocks,"other_checks":other_checks,"matrix_checks":matrix_checks,
                "interpretation":{"status":"not_enabled","text":"AI解读未启用。","provenance":"未生成"},"manual_note":"",
                "status_text":"本类别尚未关联检查。" if not selected else "本次检查情况如下。"})
        for issue in issues:
            primary = next(category for category in public_categories if category["number"] == issue["primary_category_number"])
            issue["check_block_index"] = next(index for index, block in enumerate(primary["checks"]) if block["index"] == issue["check_block_index"])
        display = metadata["display_name"]
        material = list(dict.fromkeys(clean(fact["value"]) for entry in presentation["snapshots"]
                                      for fact in entry.get("report_facts", []) if fact["name"] in {"material", "mat_family"}))
        disclosures = ["检查状态互斥；判定结果四态互斥，总和等于判定总数。", "AI解读未启用；本报告先交付已确定的工程事实。"]
        if display.get("preflight", {}).get("estimated"):
            disclosures.append("创建分析时封面名称采用保守长度预检；实际报告使用完整文字排版。")
        if display.get("preflight", {}).get("font_fallback", {}).get("possible_missing_characters"):
            disclosures.append("名称或封面字段含系统字体补字；个别罕字的字形覆盖需在阅读环境核对。")
        document = {"schema_version":PUBLIC_DOCUMENT_VERSION,
            "report":{"public_id":payload["report_id"],"display_name":display["text"],"display_name_tokens":list(display["tokens"]),
                "analysis_date":clean(display["cover_fields"]["analysis_date"]),"process":clean(display["cover_fields"]["process"]),
                "material":"、".join(material) or "未记录","ruleset_label":clean(metadata["source"].get("rule_set_version") or display["cover_fields"]["ruleset"]),
                "local_revision":0,"disclosures":disclosures,
                "cover_layout":{**{key:display[key] for key in ("font_size","line_count","title_margin_top")},"estimated":display.get("preflight", {}).get("estimated",False)},
                "conclusion":f"发现{len(failures)}个未通过问题。" + ("仍有未完成或覆盖缺口，请结合相关章节复核。" if incomplete or unsupported or unconfirmed else "本次已配置检查均形成判定。")},
            "counts":{"evaluations":_counts(rows),"checks":{"configured":len(checks),"evaluated":len(evaluated),"failed":len(failed),
                "incomplete":status_counts["incomplete"],"unsupported":status_counts["unsupported"],
                "absent":len(absent), "status_counts":status_counts,
                **({"unconfirmed": len(unconfirmed)} if unconfirmed else {}),
                **({"not_applicable":inapplicable_count} if inapplicable_count else {}),
                "overlap_note":"检查状态互斥；有未通过优先于未完成，" +
                    ("各类" if unconfirmed else "含本次不适用的六种" if inapplicable_count else "五种") + "状态合计等于配置检查总数。"}},
            "categories":public_categories,"issues":issues,"gaps":gaps,"gap_groups":gap_groups,
            "not_applicable_results":not_applicable_results,"evidence":[],
            "summary":{"ai":{"status":"not_enabled","text":"AI解读未启用。","provenance":"未生成"},"manual_note":"","actions":[]}}
        return FactProjection(document, {number:identifier for identifier,number in issue_numbers.items()})
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise _invalid("The fixed report input cannot be projected safely.") from exc
