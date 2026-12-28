"""Bounded report-editor data; full rendering evidence stays in the Runtime.

This is a projection at the model-tool boundary, not a replacement report.
Numerical outcomes, uncertainty, issue identities and drawing notes are lossless.
Per-face display evidence is represented by counts and assignment classes.
"""
from collections import Counter
from hashlib import sha256
import json

from ...errors import DFMError
from ...geometry.gap_regions import group_gap_issues

REPORT_CONTEXT_MAX_CHARS = 6500
_RECORD_MAX_CHARS = 3200


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _editor_value(value):
    if isinstance(value, list):
        return [_editor_value(row) for row in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if isinstance(item, list) and (
            key in {"geometry_refs", "triangle_refs"} or key.endswith("_geometry_refs")
        ):
            result[key + "_count"] = len(item)
        elif key == "faces" and isinstance(item, list) and all(
            isinstance(row, dict) and "geometry_ref" in row for row in item
        ):
            # Keep each distinct status/reason/scope combination, including
            # overlapping pending scopes. Counts cover every source row.
            classes = Counter(_json({k: v for k, v in row.items() if k != "geometry_ref"}) for row in item)
            result["face_assignments"] = [
                {**json.loads(identity), "face_count": count}
                for identity, count in sorted(classes.items())
            ]
        else:
            result[key] = _editor_value(item)
    return result


def editor_runtime(runtime):
    result = {key: value for key, value in runtime.items() if key not in {"resources", "result_manifest"}}
    result["report"] = {key: value for key, value in runtime.get("report", {}).items() if key != "result_manifest"}
    report = result["report"]
    if isinstance(report.get("issues"), list):
        report["issues"] = [
            {key: value for key, value in issue.items() if key != "related_issues"}
            for issue in group_gap_issues(report["issues"])
        ]
        # The editorial list is already grouped. Raw sources and every Check's
        # numeric verdict remain in source_evaluation_ids and related_checks.
        report.pop("display_issues", None)
    return _editor_value(result)


def _records(path, value):
    record = {"path": path, "value": value}
    if len(_json(record)) <= _RECORD_MAX_CHARS:
        yield record
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _records([*path, key], item)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _records([*path, index], item)
    elif isinstance(value, str):
        # Long drawing notes are split without dropping or rewriting any text.
        for offset in range(0, len(value), 400):
            chunk = {"path": path, "value": value[offset:offset + 400],
                     "text_offset": offset, "text_length": len(value)}
            if len(_json(chunk)) > _RECORD_MAX_CHARS:
                raise DFMError("report_context_invalid", "Report data has an excessively deep path.")
            yield chunk
    else:
        raise DFMError("report_context_invalid", "Report data cannot fit a context record.")


def report_editor_context(result, *, cursor=None, overview=False):
    """Page one immutable report's editorial data, never a truncated JSON string."""
    if result.get("ready") and "interpretation_context" in result:
        if overview and cursor is None:
            page = _interpretation_overview(result)
            if page is not None:
                return page
        return _interpretation_pages(result, cursor=cursor)
    if not result.get("ready") or "runtime" not in result:
        return result
    project_id, run_id = result["project_id"], result["run"]["run_id"]
    runtime = editor_runtime(result["runtime"])
    issue_ids = result["required_issue_ids"]
    identity = sha256(_json([project_id, run_id, result["runtime"], issue_ids]).encode()).hexdigest()
    records = list(_records(["runtime"], runtime))
    # IDs are separate records so even a very large issue set remains bounded.
    records.extend(_records(["required_issue_ids"], issue_ids))
    offset = 0
    if cursor is not None:
        try:
            saved_identity, offset_text = cursor.split(":")
            offset = int(offset_text)
        except (AttributeError, ValueError):
            raise DFMError("report_cursor_invalid", "Use the returned report_page.next_cursor.") from None
        if saved_identity != identity:
            raise DFMError("report_cursor_stale", "Report changed; restart report_context without a cursor.")
        if offset < 0 or offset >= len(records):
            raise DFMError("report_cursor_invalid", "Report cursor is outside this context.")
    page = {
        "ok": True, "project_id": project_id, "run_id": run_id, "ready": True,
        "complete": False, "context_contract": "dfm.report-editor/v1",
        "required_issue_count": len(issue_ids), "context_records": [],
        "instruction": (
            "Read every page by following next_call before render_html. Records are subtrees at exact JSON paths; "
            "combine all required_issue_ids and all Runtime facts across pages. For split text, concatenate by text_offset. "
            "Geometry counts and face assignment classes summarize display evidence only; numerical outcomes, coverage, "
            "uncertainty, issue IDs and drawing notes are preserved. Full rendering evidence remains server-side. "
            "A thin-steel region is one issue; related_checks are its source checks, not extra issues. "
            "Do not use terminal/read-file. Partial or indeterminate checks never imply a pass."
        ),
    }

    def continuation(end):
        more = end < len(records)
        next_cursor = f"{identity}:{end}" if more else None
        page.update({
            "context_complete": not more,
            "next_action": "report_context" if more else "render_html",
            "next_call": ({"tool": "dfm_analysis", "arguments": {
                "action": "report_context", "project_id": project_id, "run_id": run_id,
                "report_cursor": next_cursor}} if more else None),
            "report_page": {"offset": offset, "returned": end - offset, "total": len(records),
                            "next_cursor": next_cursor},
        })

    end = offset
    for record in records[offset:]:
        page["context_records"].append(record)
        continuation(end + 1)
        if len(json.dumps(page, ensure_ascii=False)) > REPORT_CONTEXT_MAX_CHARS:
            page["context_records"].pop()
            break
        end += 1
    continuation(end)
    if end == offset:
        raise DFMError("report_context_invalid", "Report context cannot fit a bounded response.")
    return page


def _interpretation_overview(result):
    """Offer the frozen facts needed for a first reading, with lossless detail on demand."""
    context = result["interpretation_context"]
    # Older documents can have individual gap rows without grouping metadata.
    if any("statuses" not in gap for gap in context["coverage_gaps"]):
        return None
    from ..fact_interpretation import check_examples

    categories = []
    compact = []
    legacy = []
    for category in context["categories"]:
        checks = {}
        for check in category["matrix_checks"]:
            checks.setdefault(check["state"], []).append(check["display_name"])
        samples = []
        issues = {row["number"]: row for row in category["representative_issues"]}
        selected = check_examples(category, issues)
        if any(check.get("issue_numbers") and selected.keys().isdisjoint(check["issue_numbers"])
               for check in category["matrix_checks"]):
            # An older cached context may lack a sample for this check.
            return None
        if not selected:
            # Legacy matrix entries had no issue numbers.
            legacy.append(samples)
        for number in selected or issues:
            issue = issues[number]
            fields = ("number", "check_name", "context", "measured", "requirement_text")
            sample = {key: issue[key] for key in fields}
            samples.append(sample)
            if selected.get(number):
                conditions = [[c["label"], c["measured_text"], c["requirement_text"]]
                              for c in selected[number]]
                row = [number, issue["check_name"], issue["context"], conditions]
                compact.append((len(_json(sample)) - len(_json(row)), len(categories), sample, row))
        categories.append({
            "number": category["number"], "name": category["name"], "issue_count": category["issue_count"],
            "absent_check_count": category["absent_check_count"], "checks_by_state": checks,
            "examples": samples,
            **({"unconfirmed_check_count": category["unconfirmed_check_count"]}
               if category.get("unconfirmed_check_count") else {}),
        })
    gaps = [{key: gap[key] for key in ("category_numbers", "statuses", "reason", "next_step", "entry_count")}
            for gap in context["coverage_gaps"]]
    page = {
        "ok": True, "ready": True, "complete": False, "context_contract": context["schema_version"],
        "project_id": result["project_id"], "run_id": result["run"]["run_id"],
        "remaining_seconds": result["remaining_seconds"], "next_action": "render_html",
        "interpretation_overview": {
            "report": context["report"], "counts": context["counts"], "categories": categories,
            "gaps": gaps, "not_applicable_rows": len(context["not_applicable_results"]),
        },
        "detail_call": {"tool": "dfm_analysis", "arguments": {
            "action": "report_context", "project_id": result["project_id"], "run_id": result["run"]["run_id"],
        }},
        "instruction": context["instruction"] + " 按类别各写一段和一段总评，用render_html一次提交。"
            "各检查按同判据同单位优先取越界最多的实例，不是严重度排名。未列出不等于通过。"
            "如需完整明细可调用detail_call。翻页不延长时限。",
    }
    if len(_json(page)) <= REPORT_CONTEXT_MAX_CHARS:
        return page
    # Do not truncate examples or skip later checks to fit a category quota.
    # Preserve existing example objects where possible. For larger ones expose
    # only the relevant failed criteria, with verbatim values and requirements.
    if compact:
        page["instruction"] += (
            " example_rows也是实例，行格式为[问题号,检查,场景,[[判据,实测,要求],...]]。"
            "只列选中的未通过条件，不据此推断其余条件。"
        )
        for _, index, sample, row in sorted(compact, key=lambda value: -value[0]):
            category = categories[index]
            category["examples"].remove(sample)
            category.setdefault("example_rows", []).append(row)
            if len(_json(page)) <= REPORT_CONTEXT_MAX_CHARS:
                return page
    # With legacy matrices retain at least one sample per named check.
    for samples in legacy:
        unique = {}
        for sample in samples:
            unique.setdefault(sample["check_name"], sample)
        samples[:] = unique.values()
    return page if len(_json(page)) <= REPORT_CONTEXT_MAX_CHARS else None


def _interpretation_pages(result, *, cursor=None):
    """Reuse the bounded records protocol for optional v2 interpretations."""
    context = result["interpretation_context"]
    identity = sha256(_json([result["project_id"], result["run"]["run_id"], context]).encode()).hexdigest()
    records = list(_records(["context"], context))
    offset = 0
    if cursor is not None:
        try:
            token, index = cursor.split(":")
            offset = int(index)
        except (ValueError, AttributeError):
            raise DFMError("report_cursor_invalid", "Use the exact next_cursor.") from None
        if token != identity:
            raise DFMError("report_cursor_stale", "Report changed; restart report_context.")
        if offset < 0 or offset >= len(records):
            raise DFMError("report_cursor_invalid", "Report cursor is outside this context.")
    page = {"ok": True, "project_id": result["project_id"], "run_id": result["run"]["run_id"],
            "ready": True, "complete": False, "context_contract": "dfm.report-editor/v2",
            "remaining_seconds": result["remaining_seconds"], "context_records": [],
            "instruction": context["instruction"] + " 按next_call读完所有记录，按路径组合上下文；文本块按text_offset拼接。"
                "全部读完后通过原render_html提交dfm-html-llm/v2。AI时限不会随翻页重置；无法完成可提交status=failed立即交付事实。"}
    def continuation(end):
        more = end < len(records)
        next_cursor = f"{identity}:{end}" if more else None
        page.update(context_complete=not more, next_action="report_context" if more else "render_html",
                    next_call={"tool":"dfm_analysis", "arguments":{"action":"report_context",
                        "project_id":result["project_id"], "run_id":result["run"]["run_id"],
                        "report_cursor":next_cursor}} if more else None,
                    report_page={"offset":offset, "returned":end-offset, "total":len(records), "next_cursor":next_cursor})
    end = offset
    for record in records[offset:]:
        page["context_records"].append(record)
        continuation(end + 1)
        if len(json.dumps(page, ensure_ascii=False)) > REPORT_CONTEXT_MAX_CHARS:
            page["context_records"].pop()
            break
        end += 1
    continuation(end)
    if end == offset:
        raise DFMError("report_context_invalid", "Report context cannot fit a bounded response.")
    return page
