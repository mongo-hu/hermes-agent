import copy
import json

import pytest

from tools.dfm.errors import DFMError
from tools.dfm.reporting.html.editor_context import (
    REPORT_CONTEXT_MAX_CHARS, editor_runtime, report_editor_context,
)


def result_with(runtime, ids=()):
    return {'ok': True, 'project_id': 'project-a', 'ready': True,
            'run': {'run_id': 'run-a'}, 'runtime': runtime, 'required_issue_ids': list(ids)}


def collect(result):
    cursor, records, pages = None, [], []
    while True:
        page = report_editor_context(result, cursor=cursor)
        assert len(json.dumps(page, ensure_ascii=False)) <= REPORT_CONTEXT_MAX_CHARS
        assert page['report_page']['offset'] == len(records)
        pages.append(page)
        records.extend(page['context_records'])
        cursor = page['report_page']['next_cursor']
        if cursor is None:
            assert page['context_complete']
            assert page['next_action'] == 'render_html'
            break
        assert not page['context_complete']
        assert page['next_call']['arguments']['report_cursor'] == cursor
        assert page['next_action'] == 'report_context'
    return pages, records


def rebuild(records):
    root = {}
    for record in records:
        path, value = record['path'], record['value']
        target = root
        for position, key in enumerate(path[:-1]):
            empty = [] if isinstance(path[position + 1], int) else {}
            if isinstance(target, list):
                while len(target) <= key:
                    target.append(None)
                if target[key] is None:
                    target[key] = empty
            else:
                target.setdefault(key, empty)
            target = target[key]
        key = path[-1]
        if isinstance(target, list):
            while len(target) <= key:
                target.append(None)
        if 'text_offset' in record and record['text_offset']:
            assert len(target[key]) == record['text_offset']
            target[key] += value
        else:
            target[key] = value
    return root


def test_large_geometry_is_editorial_data_without_changing_render_runtime():
    faces = [{'geometry_ref': {'entity_id': f'face-{i}', 'input_sha256': 'a' * 64},
              'status': 'pending_review' if i % 2 else 'assigned',
              'reason': 'needs_confirmation' if i % 2 else 'confirmed',
              'pending_scope_ids': ['LOCAL'] if i % 2 else []} for i in range(10000)]
    runtime = {'resources': {'mesh': 'private-render-data'}, 'report': {
        'stats': {'failed_count': 0, 'indeterminate_count': 4},
        'analysis_coverage': {'status': 'partial', 'forming_assignment_gaps': [{
            'assignment': {'status': 'pending_review', 'faces': faces, 'evaluation_geometry_refs': faces}}]},
        'issues': [], 'result_manifest': {'result_refs': ['r'] * 10000}}}
    before = copy.deepcopy(runtime)
    pages, records = collect(result_with(runtime))
    projected = rebuild(records)['runtime']
    assert runtime == before
    assignment = projected['report']['analysis_coverage']['forming_assignment_gaps'][0]['assignment']
    assert assignment['evaluation_geometry_refs_count'] == 10000
    assert sum(row['face_count'] for row in assignment['face_assignments']) == 10000
    assert {row['status'] for row in assignment['face_assignments']} == {'assigned', 'pending_review'}
    assert projected['report']['analysis_coverage']['status'] == 'partial'
    assert projected['report']['stats']['indeterminate_count'] == 4
    assert 'resources' not in projected and 'result_manifest' not in projected['report']
    assert len(pages) < 4


def test_pages_preserve_every_issue_numeric_criterion_and_long_drawing_note():
    ids = [f'issue-{index}' for index in range(150)]
    note = '表面要求 \\" 保留完整技术注释。\n' * 1000
    runtime = {'drawing_semantics': {'observations': [{'kind': 'global_note', 'value': note}]},
               'report': {'issues': [{'issue_id': identity, 'metric': {
                   'actual': 0.17, 'expected': 0.5, 'operator': '>=', 'unit': 'mm',
                   'rule_id': 'R_TEST', 'outcome': 'failed'}} for identity in ids],
                   'indeterminate_checks': [{'rule_id': 'R_MISSING', 'actual': None, 'reason': 'partial'}]}}
    pages, records = collect(result_with(runtime, ids))
    assert len(pages) > 1
    assert rebuild(records) == {'runtime': editor_runtime(runtime), 'required_issue_ids': ids}
    assert all(page['required_issue_count'] == len(ids) for page in pages)


def test_cursor_is_bound_to_the_report_content_and_run():
    result = result_with({'report': {'issues': [{'issue_id': str(i), 'text': 'x' * 1000} for i in range(10)]}})
    cursor = report_editor_context(result)['report_page']['next_cursor']
    assert cursor
    changed = copy.deepcopy(result)
    changed['runtime']['report']['issues'][0]['text'] = 'modified'
    with pytest.raises(DFMError, match='Report changed'):
        report_editor_context(changed, cursor=cursor)
    changed = copy.deepcopy(result)
    changed['run']['run_id'] = 'other-run'
    with pytest.raises(DFMError, match='Report changed'):
        report_editor_context(changed, cursor=cursor)
    for malformed in ('broken', 'hash:no-number', cursor.rsplit(':', 1)[0] + ':-1'):
        with pytest.raises(DFMError):
            report_editor_context(result, cursor=malformed)


def test_pending_and_terminal_report_context_keep_their_state():
    for result in ({'ready': False, 'next_action': 'report_context'},
                   {'ready': False, 'complete': True, 'next_action': 'result'}):
        assert report_editor_context(result) is result


def test_model_tool_dispatches_all_context_pages(monkeypatch):
    from tools import dfm_tool
    result = result_with({'report': {'issues': [{'issue_id': str(i), 'text': 'x' * 1000} for i in range(20)]}})
    class Service:
        def analysis(self, action, **params):
            assert action == 'report_context'
            return result
    monkeypatch.setattr(dfm_tool, 'get_dfm_service', lambda: Service())
    args = {'action': 'report_context', 'project_id': 'project-a', 'run_id': 'run-a'}
    records = []
    while True:
        output = dfm_tool._call('analysis', args)
        assert len(output) <= REPORT_CONTEXT_MAX_CHARS
        page = json.loads(output)
        records.extend(page['context_records'])
        if page['context_complete']:
            break
        args = page['next_call']['arguments']
    assert rebuild(records)['runtime'] == result['runtime']


def _overview_result():
    category = {
        "number": 2, "name": "拔模", "issue_count": 1200, "absent_check_count": 1,
        "matrix_checks": [{"display_name": "外壁", "state": "fail"},
                          {"display_name": "内壁", "state": "incomplete"}],
        "representative_issues": [
            {"number": n, "check_name": "外壁", "context": "外观面", "requirement_text": "至少 2°",
             "measured": [{"value": 1, "unit": "°"}], "condition_groups": ["a" * 8000]}
            for n in range(1, 4)
        ],
        "groups": [{"issue_numbers": list(range(1, 1201))}],
    }
    context = {
        "schema_version": "dfm.report-editor/v2", "instruction": "只解释事实",
        "report": {"ruleset_label": "test"}, "categories": [category],
        "counts": {"evaluations": {"fail": 1200}}, "not_applicable_results": [{"number": 1}],
        "coverage_gaps": [{"category_numbers": [2], "statuses": ["incomplete", "indeterminate"],
                           "reason": "缺少条件", "next_step": "确认条件", "entry_count": 3}],
    }
    return {"ok": True, "ready": True, "project_id": "project-a", "run": {"run_id": "run-a"},
            "remaining_seconds": 43.5, "interpretation_context": context}


def test_overview_has_anchored_examples_and_an_exact_full_detail_route(monkeypatch):
    from tools import dfm_tool

    result = _overview_result()
    before = copy.deepcopy(result)

    class Service:
        def analysis(self, action, **params):
            assert action == "report_context" and "report_view" not in params
            return result

    monkeypatch.setattr(dfm_tool, "get_dfm_service", lambda: Service())
    args = {"action": "report_context", "project_id": "project-a", "run_id": "run-a"}
    raw = dfm_tool._call("analysis", dict(args, report_view="overview"))
    assert len(raw) <= REPORT_CONTEXT_MAX_CHARS
    page = json.loads(raw)
    assert page["remaining_seconds"] == result["remaining_seconds"]
    assert page["next_action"] == "render_html" and not page["complete"]
    assert "context_complete" not in page and "context_records" not in page
    assert page["detail_call"]["arguments"] == args
    overview = page["interpretation_overview"]
    assert overview["counts"] == result["interpretation_context"]["counts"]
    assert overview["gaps"][0]["statuses"] == ["incomplete", "indeterminate"]
    assert overview["not_applicable_rows"] == 1
    category, = overview["categories"]
    assert category["checks_by_state"] == {"fail": ["外壁"], "incomplete": ["内壁"]}
    assert category["issue_count"] == 1200 and category["absent_check_count"] == 1
    assert [example["number"] for example in category["examples"]] == [1, 2, 3]
    assert category["examples"][0]["measured"] == [{"value": 1, "unit": "°"}]
    assert result == before

    records = []
    call = page["detail_call"]
    while call:
        detail = json.loads(dfm_tool._call("analysis", call["arguments"]))
        records.extend(detail["context_records"])
        call = detail["next_call"]
    assert rebuild(records)["context"] == before["interpretation_context"]


def test_overview_preserves_pagination_when_the_summary_cannot_fit_or_has_an_older_shape():
    result = _overview_result()
    category = result["interpretation_context"]["categories"][0]
    for example in category["representative_issues"]:
        example["context"] = "外观" * 1000
    overview = report_editor_context(result, overview=True)["interpretation_overview"]
    assert 0 < len(overview["categories"][0]["examples"]) < 3
    assert overview["categories"][0]["examples"][0]["context"] == "外观" * 1000
    category["name"] = "a" * REPORT_CONTEXT_MAX_CHARS
    first = report_editor_context(result, overview=True)
    assert first == report_editor_context(result)
    cursor = first["report_page"]["next_cursor"]
    assert report_editor_context(result, cursor=cursor, overview=True) == report_editor_context(result, cursor=cursor)
    category["name"] = "拔模"
    del result["interpretation_context"]["coverage_gaps"][0]["statuses"]
    assert report_editor_context(result, overview=True) == report_editor_context(result)


def test_overview_flag_leaves_legacy_and_pending_responses_intact():
    for result in (result_with({"report": {"issues": []}}), {"ready": False, "next_action": "report_context"}):
        assert report_editor_context(result, overview=True) == report_editor_context(result)


def test_compact_examples_keep_every_check_and_verbatim_measured_requirements():
    result = _overview_result()
    category = result["interpretation_context"]["categories"][0]
    category.update(unconfirmed_check_count=4, issue_count=17, matrix_checks=[], representative_issues=[])
    for n in range(1, 18):
        check = f"检查{n}"
        category["matrix_checks"].append({"display_name": check, "state": "fail", "issue_numbers": [n]})
        criterion = {"label": "角度", "state": "fail", "unit": "°", "operator": ">=",
                     "actual": 0.12, "expected": 1, "measured_text": "0.12°", "requirement_text": "至少 1°"}
        category["representative_issues"].append({
            "number": n, "check_name": check, "context": "外壁", "measured": [{"value": 0.12}],
            "requirement_text": "完整规则" * 250, "condition_groups": [{"conditions": [criterion]}],
        })
    before = copy.deepcopy(result)
    page = report_editor_context(result, overview=True)
    assert len(json.dumps(page, ensure_ascii=False)) <= REPORT_CONTEXT_MAX_CHARS
    assert page["next_action"] == "render_html" and page["detail_call"]["arguments"]["action"] == "report_context"
    c, = page["interpretation_overview"]["categories"]
    assert c["unconfirmed_check_count"] == 4 and c["example_rows"]
    numbers = [x["number"] for x in c["examples"]]
    for n, name, context, criteria in c["example_rows"]:
        assert (name, context, criteria) == (f"检查{n}", "外壁", [["角度", "0.12°", "至少 1°"]])
        numbers.append(n)
    assert sorted(numbers) == list(range(1, 18))
    assert result == before
    assert rebuild(collect(result)[1])["context"] == before["interpretation_context"]

    # If even a compact overview cannot fit, or a cached context lacks
    # examples for a check, return the existing lossless pages.
    category["representative_issues"][0]["context"] = "长" * REPORT_CONTEXT_MAX_CHARS
    assert report_editor_context(result, overview=True) == report_editor_context(result)
    category["representative_issues"].pop(0)
    assert report_editor_context(result, overview=True) == report_editor_context(result)
