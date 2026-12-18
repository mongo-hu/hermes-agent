"""Browser contracts for the production ring, using the real page/card renderer."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

ASSETS = Path(__file__).parents[3] / "tools/dfm/reporting/assets/report"


def _fixture(count: int, *, mixed: bool = False) -> tuple[dict, dict]:
    issues, cards, pages = [], [], []
    for index in range(count):
        number = 26 if mixed and index < 2 else (25 + index if mixed else index + 1)
        if not any(i["number"] == number for i in issues):
            issues.append({"number": number, "primary_category_number": 1,
                           "category_numbers": [1], "check_block_index": 0,
                           "part_name": f"主体壁 {number}", "check_name": "主体壁厚范围",
                           "location": {"kind": "unmarked", "text": "未标出"},
                           "measured": [{"text": "0.8 mm", "value": .8, "unit": "mm"}],
                           "requirement_text": "1.2–3.0 mm", "condition_groups": [], "notes": [],
                           "judgment": {"kind": "range", "axis": {"min": 0, "max": 4, "unit": "mm"},
                                        "bands": [{"from": 1.2, "to": 3}], "thresholds": [{"value": 1.2}, {"value": 3}],
                                        "points": [{"value": .8, "state": "fail", "issue_number": number}]}})
        span = ([3, 2, 1, 1][index % 4] if mixed else 1)
        slot = sum(c["span"] for c in cards)
        if slot + span > 3:
            pages.append({"kind": "issues", "category": 0, "cards": cards})
            cards, slot = [], 0
        cards.append({"issue_number": number, "span": span, "slot": slot,
                      "part": index + 1 if mixed and index < 2 else 1,
                      "total": 2 if mixed and index < 2 else 1,
                      "continued": mixed and index == 1, "columns": [], "rows": []})
    if cards:
        pages.append({"kind": "issues", "category": 0, "cards": cards})
    return ({"report": {"display_name": "卡片环构造验证", "public_id": "DFM-public", "analysis_date": "2026-11-27"},
             "categories": [{"number": 1, "name": "壁厚类风险", "checks": []}], "issues": issues, "evidence": []},
            {"format": "dfm.report-page-plan/v2", "pages": pages})


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        yield browser
        browser.close()


def _open(browser, count, *, mixed=False, reduced=True, fixture=None):
    document, plan = _fixture(count, mixed=mixed)
    if fixture:
        document, plan = fixture
    css = "\n".join((ASSETS / name).read_text(encoding="utf-8") for name in
                    ("components.css", "tokens.css", "layout.css", "card_ring.css"))
    runtime = (ASSETS / "runtime.js").read_text(encoding="utf-8")
    ring = (ASSETS / "card_ring.js").read_text(encoding="utf-8")
    html = (ASSETS / "shell.html").read_text(encoding="utf-8")
    for token, value in {"__REPORT_CSS__": css, "__REPORT_DOCUMENT__": json.dumps(document),
                         "__REPORT_PAGE_PLAN__": json.dumps(plan), "__REPORT_FONT_LICENSES__": "{}",
                         "__REPORT_RUNTIME__": ring + "\n" + runtime}.items():
        html = html.replace(token, value)
    context = browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce" if reduced else "no-preference")
    context.route("**/*", lambda route: route.abort())
    page = context.new_page()
    page.set_content(html)
    page.wait_for_function("window.reportRuntime?.ready || window.reportRuntime?.error")
    assert page.evaluate("reportRuntime.error") is None
    page.evaluate("""() => { if(!document.querySelector('#cardRing')) {const b=document.createElement('button');b.id='cardRing';b.textContent='卡片环';document.querySelector('.report-toolbar').append(b);}
      const ring=installReportCardRing(reportRuntime);ring.refresh(); }""")
    return context, page


def _idle(page):
    page.wait_for_function("!reportRuntime.cardRing.getState().animating")


@pytest.mark.parametrize("count", [0, 1, 2, 13, 14, 15])
def test_card_count_boundaries_use_actual_cards_and_close_without_retaining_dom(browser, count):
    context, page = _open(browser, count)
    try:
        if count == 0:
            assert page.locator("#cardRing").is_hidden()
            assert page.evaluate("reportRuntime.cardRing.open()") is False
            return
        page.locator("#cardRing").click()
        before = page.evaluate("reportRuntime.cardRing.getState()")
        assert before["actualCards"] == count
        assert before["closed"] == (count >= 14)
        assert before["finite"] and before["mounted"] <= count
        page.keyboard.press("ArrowLeft")
        _idle(page)
        after = page.evaluate("reportRuntime.cardRing.getState()")
        assert after["front"] == (count - 1 if count >= 14 else 0)
        if count == 1:
            assert page.locator(".ring-navigation button:disabled").count() == 2
            page.locator('[data-view="out"]').click()
            _idle(page)
            assert page.evaluate("reportRuntime.cardRing.getState().view") == "out"
        page.keyboard.press("Escape")
        assert page.locator(".report-ring-overlay").count() == 0
        assert page.evaluate("document.activeElement.id") == "cardRing"
        assert page.evaluate("reportRuntime.cardRing.getState().mounted") == 0
    finally:
        context.close()


def test_mixed_width_continuations_reuse_cards_and_spread_to_actual_slots(browser):
    context, page = _open(browser, 4, mixed=True)
    try:
        page.locator("#cardRing").click()
        state = page.evaluate("reportRuntime.cardRing.getState()")
        assert state["actualCards"] == 4 and state["uniqueProblems"] == 3
        assert state["widths"][0] > state["widths"][1] > state["widths"][2]
        sequence = [(state["issueNumber"], state["part"])]
        for _ in range(3):
            page.keyboard.press("ArrowRight")
            _idle(page)
            state = page.evaluate("reportRuntime.cardRing.getState()")
            sequence.append((state["issueNumber"], state["part"]))
        assert sequence == [(26, 1), (26, 2), (27, 1), (28, 1)]
        page.evaluate("reportRuntime.cardRing.close();reportRuntime.cardRing.open({issueNumber:26})")
        page.evaluate("reportRuntime.cardRing.setView('out')")
        _idle(page)
        page.locator(".dkscene").focus()
        page.keyboard.press("Enter")
        assert page.evaluate("reportRuntime.cardRing.getState().mode") == "spread"
        boxes = page.evaluate("""() => {const original=document.querySelector('#reportPages .issue-card'), clone=document.querySelector('.report-ring-page .issue-card');
          const a=original.getBoundingClientRect(),ap=original.closest('.rp').getBoundingClientRect(), b=clone.getBoundingClientRect(),bp=clone.closest('.rp').getBoundingClientRect();
          return {original:[(a.x-ap.x)*1280/ap.width,(a.y-ap.y)*1280/ap.width,a.width*1280/ap.width],clone:[(b.x-bp.x)*1280/bp.width,(b.y-bp.y)*1280/bp.width,b.width*1280/bp.width],text:original.innerText===clone.innerText};}""")
        assert boxes["clone"] == pytest.approx(boxes["original"], abs=.1)
        assert boxes["text"]
        page.keyboard.press("Escape")
        assert page.evaluate("reportRuntime.cardRing.getState().mode") == "ring"
        page.keyboard.press("Escape")
        assert page.locator(".report-ring-overlay").count() == 0
    finally:
        context.close()


def test_page_entry_selection_ctrl_wheel_print_and_idle_animation(browser):
    context, page = _open(browser, 15, mixed=True, reduced=False)
    try:
        last_page = page.locator("#reportPages .stage").last
        entry = last_page.locator('[data-deck-entry="page"]')
        entry.click()
        expected = int(last_page.locator(".issue-card").first.get_attribute("data-issue"))
        assert page.evaluate("reportRuntime.cardRing.getState().issueNumber") == expected
        page.evaluate("reportRuntime.cardRing.setView('out')")
        _idle(page)
        state = page.evaluate("reportRuntime.cardRing.getState()")
        assert state["finite"]
        page.wait_for_timeout(150)
        assert page.evaluate("reportRuntime.cardRing.getState().frames") == state["frames"]
        ctrl = page.evaluate("""() => {const e=new WheelEvent('wheel',{deltaY:100,ctrlKey:true,cancelable:true,bubbles:true});document.querySelector('.dkscene').dispatchEvent(e);return e.defaultPrevented;}""")
        assert ctrl is False
        page.keyboard.press("Escape")
        assert page.evaluate("document.activeElement.dataset.deckEntry") == "page"
        assert page.locator("#reportPages").evaluate("e=>e.inert") is False
        entry.click()
        page.evaluate("reportRuntime.preparePrint(false)")
        assert page.locator(".report-ring-overlay").count() == 0
        page.emulate_media(media="print")
        assert page.locator("#reportPages .issue-card").count() == 15
        page.emulate_media(media="screen")
        page.evaluate("reportRuntime.restoreReading()")
    finally:
        context.close()


def test_open_arc_overscroll_uses_half_normal_card_not_wide_end(browser):
    context, page = _open(browser, 4, mixed=True, reduced=False)
    try:
        page.locator("#cardRing").click()
        state = page.evaluate("reportRuntime.cardRing.getState()")
        assert state["edgeLimit"] == pytest.approx(((1168 - 32) / 3) * .7 / 2)
        page.evaluate("""() => document.querySelector('.dkscene').dispatchEvent(new WheelEvent('wheel',{deltaX:-10000.25,cancelable:true,bubbles:true}))""")
        overscroll = page.evaluate("reportRuntime.cardRing.getState()")
        assert -state["edgeLimit"] < overscroll["offset"] < 0
        _idle(page)
        page.wait_for_timeout(650)
        _idle(page)
        assert page.evaluate("reportRuntime.cardRing.getState().offset") == pytest.approx(0, abs=.01)
    finally:
        context.close()


def test_large_ring_mounts_visible_neighbors_only_and_does_not_run_when_idle(browser):
    context, page = _open(browser, 1000)
    try:
        page.locator("#cardRing").click()
        before = page.evaluate("reportRuntime.cardRing.getState()")
        assert before["actualCards"] == 1000
        assert before["mounted"] < 60
        page.evaluate("reportRuntime.cardRing.setView('out')")
        _idle(page)
        after = page.evaluate("reportRuntime.cardRing.getState()")
        assert after["mounted"] < 60 and after["finite"]
        page.wait_for_timeout(100)
        assert page.evaluate("reportRuntime.cardRing.getState().frames") == after["frames"]
    finally:
        context.close()


@pytest.mark.parametrize("count, logic, conclusion", [
    (1, "须同时满足", None),
    (2, "满足任一组", "两组都有未满足的条件"),
    (4, "满足任一组", "四组都有未满足的条件"),
])
def test_group_logic_uses_the_whole_issue_across_cards_and_ring(browser, count, logic, conclusion):
    document, plan = _fixture(2, mixed=True)
    issue = document["issues"][0]
    issue["judgment"] = {"kind": "conditions"}
    rows = []
    for index in range(count):
        row = {"label": "壁厚", "measured_text": "1 mm", "requirement_text": "≥ 2 mm", "state": "fail"}
        group = {"label": f"条件组{index + 1}", "logic_text": "组内同时满足",
                 "group_unmet_count": 2, "conditions": [row, row]}
        issue["condition_groups"].append(group)
        rows.extend({**row, "group": index, "group_label": group["label"],
                     "logic_text": group["logic_text"], "row": n} for n in range(2))
    plan["pages"][0]["cards"][0]["columns"] = [rows[:-1]]
    plan["pages"][1]["cards"][0]["rows"] = rows[-1:]
    context, page = _open(browser, 2, mixed=True, fixture=(document, plan))
    try:
        cards = page.locator("#reportPages .issue-card")
        if conclusion:
            assert conclusion in cards.first.locator(".card-summary").inner_text()
        assert cards.last.locator(".card-main").inner_text().startswith(
            f"{logic} › 条件组{count}（续） · 组内同时满足")
        page.locator("#cardRing").click()
        page.evaluate("reportRuntime.cardRing.setView('out')")
        _idle(page)
        backs = page.locator(".report-ring-page .dkb")
        assert backs.count() == 2
        for back in backs.all():
            assert back.locator(".dkm").inner_text() == "判定方式：" + logic
            if conclusion:
                assert back.locator(".dkcc").inner_text() == conclusion
    finally:
        context.close()


def test_overflowing_summary_keeps_group_and_part_counts_and_full_front(browser):
    document, plan = _fixture(4, mixed=True)
    issue = document["issues"][0]
    groups, columns = [], []
    for group in range(2):
        conditions = [{"label": "沿邻近结构对应范围确认局部要求" * 6,
                       "measured_text": "3.4 mm", "requirement_text": "≤ 2.0 mm", "state": "fail"}
                      for _ in range(5)]
        groups.append({"label": f"第 {group + 1} 组", "logic_text": "须同时满足",
                       "group_unmet_count": 5, "conditions": conditions})
        columns.append([{**row, "group": group, "group_label": f"第 {group+1} 组", "logic_text": "须同时满足", "row": i}
                        for i, row in enumerate(conditions[:3])])
    issue["condition_groups"] = groups
    issue["logic_text"] = "满足任一组即通过"
    first = plan["pages"][0]["cards"][0]
    first["columns"] = columns
    continuation = plan["pages"][1]["cards"][0]
    continuation["rows"] = [{**row, "group": group, "group_label": f"第 {group+1} 组", "logic_text": "须同时满足", "row": i}
                            for group, g in enumerate(groups) for i, row in enumerate(g["conditions"]) if i >= 3]
    context, page = _open(browser, 4, mixed=True, fixture=(document, plan))
    try:
        page.locator("#cardRing").click()
        page.evaluate("reportRuntime.cardRing.setView('out')")
        _idle(page)
        current = page.locator('.report-ring-page .dkc[data-ring-index="0"]')
        assert current.locator('.dkb[data-summary-simplified="true"]').count() == 1
        assert current.locator('.dkb .dkg').count() == 2
        for group in current.locator('.dkb .dkg').all():
            text = group.inner_text().replace('\u00a0', ' ')
            assert '5' in text and '本部分未满足 3 条' in text and '完整条件见正面' in text
            assert '1–3' in text and '共 5 条' in text
        assert current.locator('.dkf').inner_text() == page.locator('#reportPages .issue-card').first.inner_text()
        assert current.locator('.dkb').evaluate('(e)=>e.scrollHeight<=e.clientHeight+1')
        page.keyboard.press('ArrowRight')
        _idle(page)
        continuation_back = page.locator('.report-ring-page .dkc[data-ring-index="1"] .dkb')
        assert '本部分未满足\u00a02\u00a0条' in continuation_back.inner_text()
        assert '5' in continuation_back.inner_text()
    finally:
        context.close()


def test_spread_and_recall_use_page_order_and_reverse_stagger(browser):
    context, page = _open(browser, 15, reduced=False)
    try:
        page.locator("#cardRing").click()
        page.keyboard.press('Enter')
        spread = page.evaluate("""() => [...document.querySelectorAll('.report-ring-page .dkc')].filter(e=>+e.dataset.ringIndex<3).map(e=>({index:+e.dataset.ringIndex,delay:parseFloat(e.style.getPropertyValue('--dl')),duration:getComputedStyle(e).transitionDuration.split(',')[0]})).sort((a,b)=>a.index-b.index)""")
        assert [r['delay'] for r in spread] == [0, 55, 110]
        assert all(r['duration'] == '0.5s' for r in spread)
        page.wait_for_timeout(650)
        page.keyboard.press('Escape')
        recall = page.evaluate("""() => [...document.querySelectorAll('.report-ring-page .dkc')].filter(e=>+e.dataset.ringIndex<3).map(e=>({index:+e.dataset.ringIndex,delay:parseFloat(e.style.getPropertyValue('--dl'))})).sort((a,b)=>a.index-b.index)""")
        assert [r['delay'] for r in recall] == [110, 55, 0]
        page.wait_for_timeout(650)
        assert page.evaluate('reportRuntime.cardRing.getState().finite')
    finally:
        context.close()
