"""Bounded, fact-only context and optional plain-text AI interpretation.

The existing report_context / render_html exchange remains the model boundary.
Nothing here invokes a model, modifies an engineering decision, or accepts HTML.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation
import json
import re

from ..errors import DFMError
from .report_text_audit import scan_visible_text

CONTEXT_VERSION = "dfm.report-editor/v2"
CONTENT_VERSION = "dfm-html-llm/v2"
PROVENANCE = "AI生成，未经工程确认"
STATUS_TEXT = {
    "not_enabled": "AI解读未启用。",
    "failed": "AI解读生成失败；工程事实已保留。",
    "timeout": "AI解读未在时限内完成；工程事实已保留。",
}


def _criterion_summaries(graph: dict, label: str = "") -> list[dict]:
    if graph.get("kind") == "conditions":
        return [summary for row in graph.get("rows", [])
                for summary in _criterion_summaries(row.get("chart", {}), row.get("label", ""))]
    if graph.get("kind") != "range":
        return []
    values = [row["value"] for row in graph.get("points", [])]
    return [{"criterion": label, "unit": graph["axis"]["unit"], "requirement": graph["requirement_text"],
             "plotted_count": len(values), "observed_min": min(values) if values else None,
             "observed_max": max(values) if values else None,
             "note": "仅归纳同判据同单位的有效实测；缺口、不适用和无有效实测者不补零。"}]


def interpretation_context(document: dict) -> dict:
    """All coverage/statistics, context-separated groups, at most three samples.

    Public issue order is fixed before pictures/page numbers. Sampling that order
    is reproducible and never ranks measurements with incompatible dimensions.
    """
    issues = {row["number"]: row for row in document["issues"]}
    categories = []
    for category in document["categories"]:
        samples = []
        for number in category["issue_numbers"][:3]:
            issue = issues[number]
            samples.append({key: deepcopy(issue.get(key)) for key in (
                "number", "check_name", "part_name", "context", "applicability",
                "measured", "requirement_text", "condition_groups")})
        # A published block is already separated by rule and binding context.
        # Explicit units prevent the editor from comparing a millimetre group
        # against an angle or ratio group as a single "worst value".
        groups = []
        for block in category["checks"]:
            group = {key: deepcopy(block.get(key)) for key in (
                "display_name", "context", "requirement", "counts",
                "rule_explanation", "rule_advice", "issue_numbers")}
            group["criteria"] = _criterion_summaries(block.get("distribution", {}))
            group["units"] = sorted({row["unit"] for row in group["criteria"]})
            groups.append(group)
        categories.append({
            "number": category["number"], "name": category["name"],
            "configured_check_count": category.get("configured_check_count", category["check_count"]),
            "absent_check_count": category.get("absent_check_count", 0),
            "matrix_checks": deepcopy(category.get("matrix_checks", [])),
            "other_checks": deepcopy(category.get("other_checks", [])),
            "groups": groups, "issue_count": len(category["issue_numbers"]),
            "representative_issues": samples,
            "sample_note": "代表问题是按固定问题顺序抽取的样本，最多3个；不是全部问题或严重度排名。",
        })
    gaps = deepcopy(document.get("gap_groups", document.get("gaps", [])))
    for gap in gaps:
        gap.pop("source_gap_indices", None)
    return {"schema_version": CONTEXT_VERSION,
            "report": {key: document["report"][key] for key in ("public_id", "display_name", "ruleset_label", "material")},
            "counts": deepcopy(document["counts"]), "categories": categories,
            "coverage_gaps": gaps, "not_applicable_results": deepcopy(document.get("not_applicable_results", [])),
            "instruction": "仅解释已确定事实；不重新判定、分类、计算统计或阈值，不比较不同单位的最严重值。"
                "缺口和不适用不等于通过。不得输出内部字段、来源维护记录、HTML、批准结论或严重度。"
                "每段引用相关代表问题号；没有代表问题可引用时留空。统计、规则和覆盖必须以本上下文为准。"
                "使用dfm-html-llm/v2，categories内按category_number给出paragraphs，summary同为paragraphs。"
                "每段为{text,evidence_issue_numbers}；无需另生成问题事实、行动项或人工备注。"}


def _numbers(value: object) -> set:
    text = json.dumps(value, ensure_ascii=False).replace("−", "-")
    result = set()
    for number in re.findall(r"(?<![a-zA-Z0-9_])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text):
        try:
            # Decimal equality treats 2 and 2.0 alike without rounding long
            # factual values to the arithmetic context's default precision.
            result.add(Decimal(number))
        except InvalidOperation:
            result.add("invalid-number:" + number)
    return result


def _paragraphs(value: object, context: dict, allowed_issues: set[int]) -> list[dict]:
    """Drop invalid paragraphs individually, retaining valid explanations.

    This is a conservative boundary check, not an AI claim of engineering
    approval. The factual document is always retained alongside interpretations.
    """
    if not isinstance(value, list):
        return []
    known_numbers = _numbers(context)
    accepted = []
    for row in value[:3]:
        if not isinstance(row, dict) or set(row) != {"text", "evidence_issue_numbers"}:
            continue
        text, references = row["text"], row["evidence_issue_numbers"]
        if (not isinstance(text, str) or not text.strip() or len(text) > 1200
                or not isinstance(references, list) or any(type(number) is not int for number in references)
                or len(references) != len(set(references)) or not set(references) <= allowed_issues):
            continue
        text = text.strip()
        if (re.search(r"[<>\x00-\x08\x0b\x0c\x0e-\x1f]|https?://|批准|放行|审核通过|可(?:以)?(?:直接)?量产|保证(?:安全|合格)|严重度\s*[:：]", text)
                or scan_visible_text(text, allowed_public_labels=[context.get("report", {}).get("ruleset_label", "")])
                or not _numbers(text) <= known_numbers):
            continue
        accepted.append({"text": text, "evidence_issue_numbers": references})
    return accepted


def validate_interpretation(content: object, context: dict) -> dict:
    if not isinstance(content, dict) or content.get("schema_version") != CONTENT_VERSION:
        raise DFMError("report_content_invalid", "新版AI解读须使用dfm-html-llm/v2。")
    if set(content) - {"schema_version", "status", "categories", "summary"}:
        raise DFMError("report_content_invalid", "AI解读不能修改报告事实或人工内容。")
    if content.get("status", "generated") == "failed":
        return {"schema_version": CONTENT_VERSION, "status": "failed", "categories": [], "summary": []}
    if content.get("status", "generated") != "generated" or not isinstance(content.get("categories"), list):
        raise DFMError("report_content_invalid", "AI解读状态或类别结构无效。")
    by_number = {row["number"]: row for row in context["categories"]}
    seen, categories = set(), []
    for row in content["categories"]:
        if not isinstance(row, dict) or set(row) != {"category_number", "paragraphs"}:
            continue
        number = row["category_number"]
        if type(number) is not int or number not in by_number or number in seen:
            continue
        seen.add(number)
        category = by_number[number]
        paragraphs = _paragraphs(row["paragraphs"], {"report": context["report"], **category},
                                {item["number"] for item in category["representative_issues"]})
        if paragraphs:
            categories.append({"category_number": number, "paragraphs": paragraphs})
    allowed = {item["number"] for cat in context["categories"] for item in cat["representative_issues"]}
    summary = _paragraphs(content.get("summary"), context, allowed)
    return {"schema_version": CONTENT_VERSION, "status": "generated" if categories or summary else "failed",
            "categories": categories, "summary": summary}


def apply_interpretation(document: dict, *, status: str, content: dict | None = None) -> dict:
    result = deepcopy(document)
    if status not in {*STATUS_TEXT, "generated"}:
        raise ValueError("Invalid AI presentation status")
    by_number = {row["category_number"]: row["paragraphs"] for row in (content or {}).get("categories", [])}
    def value(paragraphs):
        if status == "generated" and paragraphs:
            return {"status": "generated", "text": "\n\n".join(row["text"] for row in paragraphs),
                    "provenance": PROVENANCE, "evidence_issue_numbers": list(dict.fromkeys(
                        number for row in paragraphs for number in row["evidence_issue_numbers"]))}
        local_status = "failed" if status == "generated" else status
        return {"status": local_status, "text": STATUS_TEXT[local_status], "provenance": "未生成"}
    for category in result["categories"]:
        category["interpretation"] = value(by_number.get(category["number"], []))
    result["summary"]["ai"] = value((content or {}).get("summary", []))
    disclosures = result["report"].get("disclosures", [])
    result["report"]["disclosures"] = [row for row in disclosures if not row.startswith("AI解读")]
    result["report"]["disclosures"].append(PROVENANCE + "；工程事实不受解读影响。" if status == "generated" else STATUS_TEXT[status])
    return result
