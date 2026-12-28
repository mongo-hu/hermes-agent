"""Real offline layout/printing contracts for the public fact document."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from tools.dfm.reporting.fact_renderer import _validate_public_document, render_fact_document


def test_private_transfer_stays_under_the_run_and_is_unique(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from tools.dfm.reporting import fact_renderer as renderer

    monkeypatch.setattr(renderer, "os", SimpleNamespace(name="nt"))
    root = tmp_path / "artifacts" / "report_candidates"
    output = root / ("a" * 32)
    output.mkdir(parents=True)
    with renderer._private_transfer(output) as first, renderer._private_transfer(output) as second:
        assert Path(first).parent == Path(second).parent == root
        assert first != second and len(first) < len(str(output))
        assert not list(output.iterdir())
    assert not Path(first).exists() and not Path(second).exists()
    for other in (tmp_path / output.name, root / "standalone"):
        other.mkdir()
        with renderer._private_transfer(other) as private:
            assert Path(private).parent == other
    original = renderer.TemporaryDirectory
    def restricted(**kwargs):
        if kwargs["dir"] == root:
            raise PermissionError("Private candidate only")
        return original(**kwargs)
    monkeypatch.setattr(renderer, "TemporaryDirectory", restricted)
    with renderer._private_transfer(output) as private:
        assert Path(private).parent == output
    assert not Path(private).exists()


@pytest.mark.parametrize("changed", [False, True])
def test_offline_transfer_verifies_the_tail_without_file_digest(tmp_path, monkeypatch, changed):
    from unittest.mock import Mock
    from tools.dfm.reporting.fact_renderer import _load_composed

    monkeypatch.delattr(hashlib, "file_digest", raising=False)
    raw = b"<!doctype html><html>" + b" " * (1024 * 1024) + b"</html>"
    page = Mock()

    def transfer(source, **kwargs):
        assert source.read_bytes() == raw
        if changed:
            source.write_bytes(raw[:-1] + b"X")

    page.locator.return_value.set_input_files.side_effect = transfer
    page.evaluate.side_effect = [None, len(raw), None]
    if changed:
        with pytest.raises(ValueError, match="Report input changed"):
            _load_composed(page, raw, tmp_path)
        page.wait_for_load_state.assert_not_called()
    else:
        _load_composed(page, raw, tmp_path)
        page.wait_for_load_state.assert_called_once()
        assert not (tmp_path / "input.tmp").exists()
    page.set_content.assert_not_called()


def test_offline_report_transfer_and_audit_are_scoped_to_one_page(tmp_path, monkeypatch):
    from playwright.sync_api import Download, Locator, sync_playwright
    from tools.dfm.reporting.fact_renderer import _delivery_bytes, _load_composed, VISIBLE_TEXT_SCRIPT

    html = """<!doctype html><meta charset="utf-8"><style>
        .dark .group {visibility:hidden} .dark .restore {visibility:visible}
        .hidden {opacity:0}
        </style><div id="reportPages"><div class="stage">
        <details><summary>标题<b>摘要</b></summary><span>折叠正文</span></details>
        <div class="hidden"><b>透明</b></div>
        <div class="group">浅色<b class="restore">始终显示</b></div></div>
        <div class="stage">第二页</div></div><script>window.loaded=true;</script>"""
    transfer = tmp_path / "private"
    transfer.mkdir()
    data = "中文\r\n🙂" * 1024
    digest = hashlib.sha256(data.encode()).hexdigest()

    def unavailable(*args, **kwargs):
        raise PermissionError("Restricted browser profile")

    def stage(page, expected=digest):
        page.evaluate("""([text, digest]) => {
            window.__dfmDelivery=text;
            window.reportRuntime={editor:{digest:async () => digest}};
        }""", [data, expected])

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, downloads_path=transfer)
        try:
            context = browser.new_context(service_workers="block", offline=True)
            context.add_init_script("window.__DFM_HEADLESS_RENDER__ = true;")
            context.route("**/*", lambda route: route.abort())
            page = context.new_page()
            _load_composed(page, html.encode(), transfer)
            assert page.url == "https://dfm-report.invalid/"
            assert page.evaluate("window.isSecureContext && !!crypto.subtle && !navigator.onLine")
            assert page.evaluate("window.loaded && window.__DFM_HEADLESS_RENDER__ && !document.querySelector('input')")
            assert not (transfer / "input.tmp").exists()
            light = page.evaluate(VISIBLE_TEXT_SCRIPT)
            assert "标题" in light["text"] and "摘要" in light["text"] and "浅色" in light["text"]
            assert "透明" not in light["text"] and "折叠正文" not in light["text"]
            assert light["blocks"][-1]["page"] == 2
            page.evaluate("document.body.className='dark'")
            dark = page.evaluate(VISIBLE_TEXT_SCRIPT)
            assert "浅色" not in dark["text"] and "始终显示" in dark["text"]

            stage(page)
            assert _delivery_bytes(page, transfer) == data.encode()
            assert page.evaluate("!window.__dfmURL && !window.__dfmDelivery")
            stage(page, "0" * 64)
            with pytest.raises(ValueError, match="bytes changed"):
                _delivery_bytes(page, transfer)

            # Unavailable temp files may use the original in-memory path.
            monkeypatch.setattr(Locator, "set_input_files", unavailable)
            monkeypatch.setattr(Download, "path", unavailable)
            _load_composed(page, html.encode(), transfer)
            assert page.evaluate(VISIBLE_TEXT_SCRIPT) == light
            stage(page)
            assert _delivery_bytes(page, transfer) == data.encode()
        finally:
            browser.close()


def public_document(count: int = 1) -> dict:
    graph = {"kind": "range", "axis": {"min": 0, "max": 4, "unit": "mm"}, "bands": [{"from": 1.2, "to": 3}], "thresholds": [{"value": 1.2}, {"value": 3}], "points": [{"value": 0, "state": "fail", "part_name": "主体壁", "issue_number": 1}]}
    numbers = list(range(1, count + 1))
    return {"schema_version": "dfm.report-document/v2",
            "report": {"public_id": "DFM-1234567890abcdef12345678", "display_name": "构造排版验证件", "analysis_date": "2026-11-26", "process": "注塑成型", "ruleset_label": "V1.0.14 分类候选，未发布", "local_revision": 0, "disclosures": ["构造压力数据，不用于工程判断。"]},
            "counts": {"evaluations": {"pass": 1, "fail": count, "indeterminate": 1, "not_applicable": 1, "total": count + 3}, "checks": {"configured": 4, "evaluated": 3, "failed": int(bool(count)), "incomplete": 1, "unsupported": 1, "overlap_note": "检查覆盖列可能重叠。"}},
            "categories": [{"number": 1, "name": "壁厚类风险", "check_count": 4, "issue_numbers": numbers,
                            "checks": [{"display_name": "主体壁厚范围", "context": "非外观区域", "requirement": "1.2–3.0 mm", "counts": {"fail": count, "pass": 1, "indeterminate": 1, "not_applicable": 1, "total": count + 3}, "rule_explanation": "壁厚过薄易造成充填不足。", "rule_advice": "调整局部壁厚至要求范围。", "issue_numbers": numbers, "distribution": graph}],
                            "other_checks": [{"status": "not_applicable", "display_name": "孔底厚度", "reason": "通孔没有孔底"}], "interpretation": {"status": "disabled", "text": ""}, "manual_note": ""},
                           {"number": 2, "name": "产品脱模类风险", "check_count": 0, "issue_numbers": [], "checks": [], "other_checks": []}],
            "issues": [{"number": n, "primary_category_number": 1, "category_numbers": [1], "check_block_index": 0, "part_name": f"主体壁 {n}", "check_name": "主体壁厚范围", "context": "非外观区域", "location": {"kind": "unmarked", "text": "没有可信定位，未标出。"}, "measured": [{"label": "厚度", "value": 0, "text": "0 mm", "unit": "mm"}], "requirement_text": "1.2–3.0 mm", "judgment": graph, "condition_groups": [], "notes": []} for n in numbers],
            "gaps": [{"kind_label": "不适用", "status": "not_applicable", "check_name": "孔底厚度", "part_name": "通孔", "reason": "真实通孔不具有孔底厚度", "next_step": "无需补成数值0"}, {"kind_label": "缺少输入", "status": "indeterminate", "check_name": "材料适用范围", "part_name": "整件", "reason": "材料类别缺失", "next_step": "补充材料后重新分析"}],
            "summary": {"ai": {"status": "disabled", "text": ""}, "manual_note": "", "actions": []}, "evidence": []}


def assert_pdf(path: Path, pages: int) -> str:
    import fitz
    pdf = fitz.open(path)
    assert len(pdf) == pages
    assert all(abs(p.rect.width - 960) < 0.01 and abs(p.rect.height - 540) < 0.01 for p in pdf)
    assert not any("/Subtype /Type3" in pdf.xref_object(i) for i in range(1, pdf.xref_length()))
    assert all(pdf.extract_font(font[0])[3] for p in pdf for font in p.get_fonts())
    return "\n".join(p.get_text() for p in pdf)


def _assert_overview_motion(stage) -> None:
    # Seek the browser timeline instead of depending on a particular machine's frame rate.
    samples = stage.evaluate("""stage => {
        const matrix = stage.querySelector('.ovwrap');
        const original = [...matrix.querySelectorAll('.ovc')];
        const tracked = original.at(-1);
        const switchTo = view => stage.querySelector('#ovView [data-v=' + view + ']').click();
        const sample = ms => {
            const animations = matrix.getAnimations({subtree:true});
            if (ms !== undefined) for (const a of animations) { a.pause(); a.currentTime = ms; }
            const rect = tracked.getBoundingClientRect();
            const alpha = sel => {
                const el = matrix.querySelector(sel);
                return el ? Number(getComputedStyle(el).opacity) : 0;
            };
            return {x:rect.x, y:rect.y, cat:alpha('.ovlab'), st:alpha('.rv-status-heading')};
        };
        const start = sample();
        switchTo('st');
        const animations = matrix.getAnimations({subtree:true});
        const end = Math.max(...animations.map(a => a.effect.getComputedTiming().endTime));
        const moves = animations.filter(a => a.effect.target.matches(".ovc"));
        const timings = moves.map(a => a.effect.getTiming());
        const out = sample(60), middle = sample(250), incoming = sample(420);
        const status = sample(end);
        const first = matrix.querySelector('.ovchecks');
        const origin = first.getBoundingClientRect().left;
        const align = Math.abs(original[0].getBoundingClientRect().left - origin);
        switchTo('cat');
        const back = sample(220);
        switchTo('st');
        const again = sample(0);
        const final = sample(end);
        switchTo('cat');
        const restored = sample(end);
        return {start, out, middle, incoming, status, align, back, again, final, restored, end, timings,
            reused: original.every((n,i) => matrix.querySelectorAll('.ovc')[i] === n)};
    }""")
    assert samples["reused"] and samples["end"] == 500
    assert samples["timings"] and all(
        t["duration"] == 500 and t["delay"] == 0 for t in samples["timings"]
    )
    assert samples["align"] < 1
    # The previous hover can still be fading. Use its actual opacity at the click.
    assert samples["start"]["cat"] > 0
    assert samples["out"]["cat"] == pytest.approx(samples["start"]["cat"] / 2, abs=0.01)
    assert samples["out"]["st"] == 0
    assert samples["middle"]["st"] == samples["middle"]["cat"] == 0
    assert samples["incoming"]["st"] == pytest.approx(0.5, abs=0.01) and samples["incoming"]["cat"] == 0
    for key in ("x", "y"):
        for a, b in [("start", "restored"),
                     ("back", "again"), ("status", "final")]:
            assert abs(samples[a][key] - samples[b][key]) < 1
    for key in ("middle", "back"):
        assert min(samples["start"]["y"], samples["status"]["y"]) < samples[key]["y"] < max(
            samples["start"]["y"], samples["status"]["y"]
        )
    stage.evaluate("() => window.reportRuntime.viewer.clearTransient()")


def test_overview_check_rows_reserve_totals_and_page_links(tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright

    from tools.dfm.reporting.fact_renderer import _OVERVIEW_OVERLAPS

    doc = public_document()
    # Exercise both the current ruleset's longest row and a row that must wrap.
    for category, size in zip(doc["categories"], (13, 20)):
        category["matrix_checks"] = [
            {"display_name": f"检查 {i}", "state": "pass", "counts": {"pass": 1}}
            for i in range(size)
        ]
    result = render_fact_document(doc, tmp_path / "render")
    verification = json.loads((result["html"].parent / "render-verification.json").read_bytes())
    overview = [p for p in verification["layout_audit"] if p["kind"] == "overview"]
    assert {p["theme"] for p in overview} == {"light", "dark"}
    assert all(not p["overflow"] and not p["small"] for p in overview)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
            page.goto(result["html"].as_uri())
            page.wait_for_function("window.reportRuntime?.interactiveReady")
            stage = page.locator('.stage[data-page-kind=overview]')
            for mode in ("st", "cat"):
                # Reduced motion places checks immediately but retains both label fades.
                assert stage.evaluate("""(stage, view) => {
                    const wrap = stage.querySelector('.ovwrap');
                    stage.querySelector('#ovView [data-v=' + view + ']').click();
                    const anims = wrap.getAnimations({subtree:true});
                    const toggled = view === 'st';
                    const opacity = heading => {
                        const n = wrap.querySelector(heading ? '.rv-status-heading' : '.ovlab');
                        return Number(getComputedStyle(n).opacity);
                    };
                    const check = wrap.querySelector('.ovc');
                    const original = check.getBoundingClientRect();
                    for (const a of anims) { a.pause(); a.currentTime = 60; }
                    if (Math.abs(opacity(!toggled) - 0.5) > 0.01 || opacity(toggled) !== 0) return false;
                    for (const a of anims) a.currentTime = 200;
                    if (Math.abs(opacity(toggled) - 0.5) > 0.01 || opacity(!toggled) !== 0) return false;
                    const current = check.getBoundingClientRect();
                    for (const a of anims) a.finish();
                    return original.x === current.x && original.y === current.y &&
                        anims.every(a => !a.effect.getKeyframes().some(k => 'transform' in k));
                }""", mode)
                stage.locator(".ovwrap.switching").wait_for(state="detached")
                assert stage.locator(".ovwrap").get_attribute("data-view") == mode
                assert stage.locator(".ovc:visible").count() == 33
                assert not stage.locator(".ovwrap").evaluate(
                    "w => w.classList.contains('switching') || w.querySelector('.ovc').getAnimations().length"
                )
                assert not stage.evaluate(_OVERVIEW_OVERLAPS)
            assert stage.locator(".ovl a").first.is_visible()
            wrapped = stage.locator(".ovchecks").last
            assert wrapped.evaluate("""g => {
                const cells = [...g.children].map(n => n.getBoundingClientRect());
                const lines = new Set(cells.map(c => c.y));
                const area = g.closest(".ovwrap").getBoundingClientRect();
                return lines.size === 2 && cells.every(c => c.bottom <= area.bottom + 1);
            }""")
            stage.locator(".ovlab").last.hover()
            stage.locator(".ovstrip.on").wait_for()
            assert wrapped.evaluate("""g => {
                const strip = g.closest(".ovrow").querySelector(".ovstrip.on").getBoundingClientRect();
                return [...g.children].every(c => {
                    const r = c.getBoundingClientRect();
                    return r.top >= strip.top && r.bottom <= strip.bottom;
                });
            }""")
            last = wrapped.locator(".ovc").last
            last.hover()
            tip = stage.locator("#ovTip.on")
            tip.wait_for()
            assert "检查 19" in tip.inner_text()
            last.click()
            stage.locator("#ovTip.pin").wait_for()
            assert last.evaluate("""n => {
                const r = n.getBoundingClientRect(), page = n.closest('.stage').getBoundingClientRect();
                const tip = document.querySelector('#ovTip').getBoundingClientRect();
                return tip.left >= page.left && tip.right <= page.right && tip.bottom <= page.bottom &&
                    (tip.left >= r.right || tip.right <= r.left);
            }""")
            last.click()
            page.emulate_media(reduced_motion="no-preference")
            _assert_overview_motion(stage)
            # Place a cell over the page link without changing scroll dimensions.
            stage.evaluate("""stage => {
                const cell = stage.querySelector('.ovc');
                const a = cell.getBoundingClientRect(), b = stage.querySelector('.ovl a').getBoundingClientRect();
                cell.style.transition = 'none';
                cell.style.transform = `translate(${b.left-a.left}px, ${b.top-a.top}px)`;
            }""")
            assert any(item["direction"] == "overlap" for item in stage.evaluate(_OVERVIEW_OVERLAPS))
        finally:
            browser.close()


def test_card_range_combines_only_colliding_labels_above_the_band(tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright
    doc = public_document(2)
    for issue, maximum in zip(doc['issues'], (1.5, 0.7)):
        issue['judgment'] = {
            'kind': 'range', 'operator': 'between',
            'axis': {'min': 0, 'max': maximum, 'unit': '', 'display_decimals': 2},
            'bands': [{'from': .5, 'to': .6}],
            'thresholds': [{'value': .5, 'label': '0.50'}, {'value': .6, 'label': '0.60'}],
            'points': [{'value': .2, 'text': '0.20', 'state': 'fail', 'issue_number': issue['number']}],
        }
    result = render_fact_document(doc, tmp_path / 'ticks')
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(result['html'].as_uri())
            page.wait_for_function('window.reportRuntime?.ready')
            for dark in (False, True):
                page.evaluate('dark=>reportRuntime.setTheme(dark)', dark)
                crowded = page.locator('#reportPages .issue-card[data-issue="1"] .range-strip')
                tick = crowded.locator('[data-combined-range]')
                assert tick.text_content() == '0.50–0.60'
                assert tick.evaluate("n=>{const s=n.ownerSVGElement,b=[...s.querySelectorAll('rect')].find(r=>r.getAttribute('y')!=='14'&&r.getAttribute('y')!=='24.4');return Number(n.getAttribute('y'))<Number(b.getAttribute('y'))&&Math.abs(Number(n.getAttribute('x'))-(Number(b.getAttribute('x'))+Number(b.getAttribute('width'))/2))<.01}")
                clear = page.locator('#reportPages .issue-card[data-issue="2"] .range-strip')
                assert clear.locator('[data-combined-range]').count() == 0
                assert clear.locator('text').all_text_contents() == ['0.50', '0.60', '0.20']
        finally:
            browser.close()


@pytest.mark.parametrize("count", [0, 1, 200, 201])
def test_real_layout_preserves_every_issue_and_embeds_fonts(tmp_path: Path, count: int) -> None:
    doc = public_document(count)
    before = deepcopy(doc)
    delivered = []

    def preview(html, plan):
        directory = plan.parent
        audits = json.loads((directory / "visible-text-audit.json").read_bytes())
        assert [row["theme"] for row in audits] == ["light", "dark"]
        assert not any(row["findings"] for row in audits)
        assert not (directory / "report.pdf").exists()
        assert not (directory / "report-black.pdf").exists()
        delivered.append((html, plan.read_bytes()))

    result = render_fact_document(doc, tmp_path / "render", preview_callback=preview)
    assert delivered == [(result["html"].read_bytes(), result["page_plan"].read_bytes())]
    assert doc == before
    plan = json.loads(result["page_plan"].read_text(encoding="utf-8"))
    audit = json.loads((result["html"].parent / "render-verification.json").read_text(encoding="utf-8"))["layout_audit"]
    assert not [(p["page"], p["overflow"], p["small"]) for p in audit if p["overflow"] or p["small"]]
    cards = [card for page in plan["pages"] if page["kind"] == "issues" for card in page["cards"]]
    assert sorted({c["issue_number"] for c in cards}) == list(range(1, count + 1))
    assert set(map(int, plan["issue_pages"])) == set(range(1, count + 1))
    text = assert_pdf(result["pdf"], len(plan["pages"]))
    dark = assert_pdf(result["pdf_black"], len(plan["pages"]))
    for value in ("V1.0.14", "分类候选", "未发布", "不适用"):
        assert value in text and value in dark
    if count:
        assert "0 mm" in text and "0 mm" in dark
    else:
        assert "已覆盖范围内未发现未通过问题" not in text
        assert "已覆盖范围内未发现未通过问题" not in dark
    assert "缺少输入" in text
    assert "产品脱模类风险" in text
    assert "本次规则集未配置检查项" in text


def test_long_conditions_continue_without_changing_issue_identity(tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright
    doc = public_document()
    rows = [{"label": f"条件 {n:03}", "measured_text": f"{n} mm", "requirement_text": "≥ 1 mm", "state": "fail" if n % 2 else "pass", "text": ""} for n in range(1, 81)]
    for index, value in ((1, "0.45\u00a0mm"), (3, "0.35\u00a0mm")):
        rows[index]["measured_text"] = value
        rows[index]["requirement_text"] = "≥ 0.3 mm"
    rows[30]["text"] = "单条超页段落完整保留。" * 300
    doc["issues"][0]["condition_groups"] = [{"label": "第1组", "logic_text": "须同时满足", "group_unmet_count": 40, "conditions": rows}]
    issue = doc["issues"][0]
    range_graph = deepcopy(issue["judgment"])
    issue["measured"] = [{"label": f"测量 {n:03}", "text": f"{n} mm", "value": n, "unit": "mm"} for n in range(1, 81)]
    issue["judgment"] = {"kind": "conditions", "text": "各判据分别判断，须同时满足。", "rows": [
        {"label": f"判据 {n:03}", "chart": range_graph, "state": "fail" if n % 2 else "pass"} for n in range(1, 81)
    ]}
    result = render_fact_document(doc, tmp_path / "long")
    plan = json.loads(result["page_plan"].read_text(encoding="utf-8"))
    audit = json.loads((result["html"].parent / "render-verification.json").read_text(encoding="utf-8"))["layout_audit"]
    assert not [(p["page"], p["overflow"], p["small"]) for p in audit if p["overflow"] or p["small"]]
    cards = [c for p in plan["pages"] if p["kind"] == "issues" for c in p["cards"]]
    assert len(cards) > 1
    assert {c["issue_number"] for c in cards} == {1}
    flattened = [r for c in cards for r in c.get("rows", []) + [r for col in c.get("columns", []) for r in col]]
    conditions = [r for r in flattened if r["group"] == 0]
    assert {r["row"] for r in conditions} == set(range(80))
    assert "".join(r["text"] for r in conditions if r["row"] == 30) == rows[30]["text"]
    assert all(r["group_unmet_count"] == 40 for r in conditions)
    assert [r["label"] for r in flattened if r["group_label"] == "实测"] == [m["label"] for m in issue["measured"]]
    assert [r["label"] for r in flattened if r.get("chart")] == [r["label"] for r in issue["judgment"]["rows"]]
    text = assert_pdf(result["pdf"], len(plan["pages"]))
    assert "判据 080" in text and "测量 080" in text
    assert_pdf(result["pdf_black"], len(plan["pages"]))
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(result["html"].as_uri())
            page.wait_for_function("window.reportRuntime?.ready")
            for theme in (False, True):
                page.evaluate("v=>window.reportRuntime.setTheme(v)", theme)
                spacing = page.evaluate("""() => [...document.querySelectorAll('#reportPages .ckl.dn .cv')]
                  .filter(n=>['0.45\\u00a0mm','0.35\\u00a0mm'].includes(n.textContent)).map(n=>{
                    const range=document.createRange();range.selectNodeContents(n);
                    const text=range.getBoundingClientRect(),box=n.getBoundingClientRect();
                    return {fullRow:n.style.gridColumn==='1 / -1',width:box.width,
                      gapBefore:text.left-n.previousElementSibling.getBoundingClientRect().right,
                      gapAfter:n.nextElementSibling.getBoundingClientRect().left-text.right,
                      inside:text.left>=box.left-.1&&text.right<=box.right+.1};
                  })""")
                assert len(spacing) == 2
                assert all(not row["fullRow"] and row["width"] <= 56 and row["inside"] for row in spacing)
                assert all(row["gapBefore"] >= 2 and row["gapAfter"] >= 2 for row in spacing)
        finally:
            browser.close()


def test_public_document_rejects_private_provenance_and_external_resources() -> None:
    doc = public_document()
    doc["issues"][0]["evaluation_id"] = "private"
    with pytest.raises(ValueError, match="Private provenance"):
        _validate_public_document(doc)
    doc = public_document()
    doc["evidence"] = [{"data_uri": "https://example.invalid/image.png"}]
    with pytest.raises(ValueError, match="embedded raster"):
        _validate_public_document(doc)


def test_revision9_keeps_other_checks_with_blocks_and_resource_notice_in_footer(tmp_path: Path, monkeypatch) -> None:
    from tools.dfm.reporting import fact_renderer as renderer

    original = renderer._validate_public_document
    validated = []

    def observe(value):
        raw = original(value)
        validated.append(raw)
        return raw

    monkeypatch.setattr(renderer, "_validate_public_document", observe)
    from playwright.sync_api import sync_playwright
    doc=public_document(3)
    category=doc['categories'][0]
    first=category['checks'][0]
    category['checks']=[{**deepcopy(first),'display_name':f'构造厚度检查 {n}',
                         'issue_numbers':[n],'counts':{'fail':1,'total':1}}
                        for n in range(1,4)]
    for n,issue in enumerate(doc['issues']):issue['check_block_index']=n
    names=[f'需要补充材料的检查 {n}' for n in range(1,21)]
    category['other_checks']=[{'state':'incomplete','count':20,'gap_group_numbers':[1],
                              'checks':[{'name':name,'reasons':['补充适用材料后才能判定'],
                                         'gap_group_numbers':[1]} for name in names]}]
    doc['gap_groups']=[{'number':1,'status':'indeterminate','kind_label':'缺少输入',
                       'check_name':'、'.join(names),'part_name':'整件',
                       'reason':'未提供材料','next_step':'补充后新建分析','category_numbers':[1]}]
    doc['report']['resource_grade']={'fixed':True,'steps':['remove-optional-3d','remove-supplementary-views'],
                                     'optional_3d':False,'supplementary_views':False,
                                     'image_long_edge':None,'delivery_bytes':1,
                                     'over_soft_limit':False,'large_file':False}
    before=deepcopy(doc)
    result=render_fact_document(doc,tmp_path/'revision9')
    assert len(validated) == 1 and json.loads(validated[0]) == before
    assert doc==before
    plan=json.loads(result['page_plan'].read_text(encoding='utf-8'))
    categories=[p for p in plan['pages'] if p['kind']=='category']
    assert len(categories)==1 and categories[0]['compact_other']
    assert len(categories[0]['blocks'])==3
    for key in ('pdf','pdf_black'):
        text=assert_pdf(result[key],len(plan['pages']))
        assert '为控制文件体积，未收录补充视角图。' in text.replace('\n','')
        assert '未内嵌三维模型' not in text
        # PDF extraction may use NBSP for number/label pairs and soft line breaks.
        compact_text = ''.join(text.split())
        assert all(''.join(name.split()) in compact_text for name in names)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            page=browser.new_page(viewport={'width':1280,'height':900})
            page.goto(result['html'].as_uri());page.wait_for_function('window.reportRuntime?.ready')
            summary=page.locator('[data-compact-other]')
            assert '20\u00a0项' in summary.inner_text()
            assert summary.locator('a').count()==1 and summary.locator('a').get_attribute('href').startswith('#report-page-')
            assert summary.evaluate('(n)=>n.getBoundingClientRect().height')<=27
            note=page.locator('.resource-footer-note')
            assert note.locator('xpath=..').get_attribute('class')=='rf'
            assert note.inner_text()=='为控制文件体积，未收录补充视角图，未内嵌三维模型。'
            assert 'MiB' not in note.inner_text()
        finally:browser.close()


@pytest.mark.parametrize("count", [1, 3])
def test_two_alternative_conditions_fit_an_ordinary_card(tmp_path: Path, count: int) -> None:
    """Short OR criteria use the same measured component path as real reports."""
    doc = public_document(count)
    issue = doc["issues"][0]
    issue["logic_text"] = "满足任一组即通过"
    issue["judgment"] = {"kind": "conditions", "text": issue["logic_text"]}
    issue["condition_groups"] = [
        {"label": "第 1 组", "logic_text": "须同时满足", "group_unmet_count": 1,
         "conditions": [{"label": "孔径", "actual": 6, "expected": 5, "operator": "lt", "unit": "mm", "measured_text": "6 mm", "requirement_text": "< 5 mm", "state": "fail"}]},
        {"label": "第 2 组", "logic_text": "须同时满足", "group_unmet_count": 1,
         "conditions": [{"label": "孔芯深度 / 孔径", "actual": 3, "expected": 2, "operator": "le", "unit": "", "measured_text": "3", "requirement_text": "≤ 2", "state": "fail"}]},
    ]
    issue["measured"] = [{"label": "孔径", "text": "6 mm", "value": 6, "unit": "mm"},
                         {"label": "孔芯深度 / 孔径", "text": "3", "value": 3, "unit": ""}]
    doc["issues"] = [{**deepcopy(issue), "number": n, "part_name": f"孔 {n}"} for n in range(1, count + 1)]
    result = render_fact_document(doc, tmp_path / "short-or")
    plan = json.loads(result["page_plan"].read_text(encoding="utf-8"))
    cards = [c for p in plan["pages"] if p["kind"] == "issues" for c in p["cards"]]
    assert len(cards) == count
    assert all(card["span"] == 1 for card in cards)
    assert all(len(card["rows"]) == 2 for card in cards)
    assert all({r["group"] for r in card["rows"]} == {0, 1} for card in cards)
    assert len([p for p in plan["pages"] if p["kind"] == "issues"]) == 1
    assert [c["slot"] for c in cards] == list(range(count))
    text = assert_pdf(result["pdf"], len(plan["pages"]))
    assert "满足任一组即通过" in text and "孔芯深度 / 孔径" in text


def test_condition_measurements_deduplicate_only_identical_public_facts(tmp_path: Path) -> None:
    """Similar labels/values never conceal a different unit or applicability."""
    from playwright.sync_api import sync_playwright
    doc = public_document()
    issue = doc["issues"][0]
    issue["measured"] = [
        {"label": "厚度", "text": "2 mm", "unit": "mm", "value": 2},
        {"label": "厚度", "text": "2.01 mm", "unit": "mm"},
        {"label": "厚度", "text": "2 mm", "unit": "cm"},
        {"label": "厚度", "text": "2 mm", "unit": "mm", "context": {"surface": "另一面"}},
        {"label": "厚度", "text": "2 mm", "unit": "mm", "value": 2.001},
    ]
    issue["condition_groups"] = [{"label": "条件组1", "group_unmet_count": 1, "conditions": [
        {"label": "厚度", "measured_text": "2 mm", "actual": 2, "requirement_text": "≥ 3 mm", "unit": "mm", "state": "fail"}
    ]}]
    before = deepcopy(doc)
    result = render_fact_document(doc, tmp_path / "measure-identity")
    assert doc == before
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(result["html"].as_uri())
            page.wait_for_function("window.reportRuntime?.ready")
            text = page.locator("#reportPages .card-facts").inner_text()
            assert text.count("2 mm") == 3
            assert "2.01 mm" in text
            assert page.locator("#reportPages .condition-panel").inner_text().count("2 mm") == 1
        finally:
            browser.close()


def test_generated_page_numbers_link_checks_cross_categories_and_appendix(tmp_path: Path) -> None:
    """Resolve references from the final plan, including secondary categories."""
    import base64
    from io import BytesIO
    from PIL import Image
    from playwright.sync_api import sync_playwright

    doc = public_document()
    doc["issues"][0]["category_numbers"] = [1, 2]
    secondary = doc["categories"][1]
    secondary.update({"issue_numbers": [1], "check_count": 1,
                      "checks": [{**deepcopy(doc["categories"][0]["checks"][0]), "reference_category_number": 1}]})
    # This constructed image exercises appendix navigation only; it is never
    # presented as geometry or included in real engineering report evidence.
    image = BytesIO()
    Image.new("RGBA", (3, 2), (255, 255, 255, 0)).save(image, format="PNG")
    doc["evidence"] = [{"appendix": True, "issue_numbers": [1], "view_name": "侧视补充",
                        "data_uri": "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()}]
    before = deepcopy(doc)
    result = render_fact_document(doc, tmp_path / "references")
    assert doc == before
    plan = json.loads(result["page_plan"].read_text(encoding="utf-8"))
    cards = [c for page in plan["pages"] if page["kind"] == "issues" for c in page["cards"]]
    assert len(cards) == 1 and cards[0]["issue_number"] == 1
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(result["html"].as_uri())
            page.wait_for_function("window.reportRuntime?.ready")
            for theme in (False, True):
                page.evaluate("dark=>window.reportRuntime.setTheme(dark)", theme)
                labels = page.locator("#reportPages [data-card-page-issue]")
                assert labels.count() > 0
                for label in labels.all():
                    number = label.get_attribute("data-card-page-issue")
                    assert " ".join(label.inner_text().split()) == f"问题卡 第 {plan['issue_pages'][number]} 页"
                category = page.locator("#reportPages [data-category-details-page]")
                assert category.count() == 1
                assert f"第 {plan['category_pages']['1']} 页" in " ".join(category.inner_text().split())
                assert category.get_attribute("href") == f"#report-page-{plan['category_pages']['1']}"
                detail = page.locator("#reportPages [data-issue-details-page]")
                assert detail.count() == 1
                assert " ".join(detail.inner_text().split()) == f"详情 第 {plan['issue_pages']['1']} 页"
                assert detail.get_attribute("href") == f"#report-page-{plan['issue_pages']['1']}"
                assert page.locator(detail.get_attribute("href")).count() == 1
                assert "第 000 页" not in " ".join(page.locator("#reportPages").inner_text().split())
        finally:
            browser.close()


def test_visible_rule_provenance_is_rejected_before_delivery(tmp_path: Path) -> None:
    from tools.dfm.errors import DFMError
    doc = public_document()
    doc["categories"][0]["checks"][0]["rule_explanation"] = "要求主体壁厚均匀。来源：规则表.xlsx；rule_id=internal-01"
    with pytest.raises(DFMError) as error:
        render_fact_document(doc, tmp_path / "leak", preview_callback=lambda *_: pytest.fail("Unsafe preview"))
    assert "internal provenance" in str(error.value.__cause__)
    assert not (tmp_path / "leak" / "report.html").exists()
    assert not (tmp_path / "leak" / "report.pdf").exists()
    audit = json.loads((tmp_path / "leak" / "visible-text-audit.json").read_text(encoding="utf-8"))
    assert all(row["findings"] for row in audit)


def test_real_between_conditions_have_both_bounds_and_absent_has_no_status_cell(tmp_path: Path) -> None:
    """The real projection uses an expected object, unlike scalar golden examples."""
    from playwright.sync_api import sync_playwright
    doc = public_document(4)
    doc["categories"][0]["other_checks"].append({
        "state": "absent", "display_name": "无对应结构", "count": 8,
        "evaluation_count": 0, "check_names": [], "text": "8 项",
    })
    # Full Evaluation NA summary stays separate from outstanding coverage gaps.
    doc["gaps"] = [r for r in doc["gaps"] if r["status"] != "not_applicable"]
    doc["not_applicable_results"] = [{"kind_label": "不适用", "status": "not_applicable",
        "check_name": "外观拔模角", "part_name": "主体壁 5", "category_numbers": [1],
        "reason": "本次无对应外观范围。本项不适用，未执行后续判据。", "next_step": ""}]
    values = [(2, 0, "==", "mm"), (-1, {"lower": -.5, "upper": .5}, "between", "mm"),
              (.13, {"lower": .2, "upper": .25}, "between", ""),
              (-.35, {"lower": -.2, "upper": .2}, "between", "°")]
    rows = [{"label": "孔底厚度" if n == 0 else "厚度差" if n == 1 else "圆角比" if n == 2 else "拔模角",
             "actual": value, "expected": expected, "operator": operator, "unit": unit,
             "measured_text": f"{value}\u00a0{unit}" if unit else str(value),
             "requirement_text": (f"{expected['lower']}–{expected['upper']}" if isinstance(expected, dict) else f"= {expected}") + unit,
             "state": "fail", "text": "未通过"}
            for n, (value, expected, operator, unit) in enumerate(values)]
    rows.append({'label':'临界比值','actual':.6002,'expected':{'lower':.6,'upper':.6001},'operator':'between','unit':'',
                 'display_decimals':2,'threshold_labels':[{'value':.6,'label':'0.60'},{'value':.6001,'label':'6.001 × 10⁻¹'}],
                 'measured_text':'6.002 × 10⁻¹','requirement_text':'0.60–6.001 × 10⁻¹','state':'fail'})
    # Preserve the original compact two-condition capacity fixture. The close
    # threshold needs longer exact text and is an independent pressure problem.
    for issue, condition_rows in zip(doc["issues"], [rows[:2], rows[2:3], rows[3:4], [rows[0], rows[4]]]):
        issue["condition_groups"] = [{"label": f"条件组 {n+1}", "logic_text": "满足任一组" if len(condition_rows) == 2 else "须同时满足",
                                      "group_unmet_count": 1, "conditions": [row]}
                                     for n, row in enumerate(condition_rows)]
        issue["logic_text"] = "满足任一组" if len(condition_rows) == 2 else "须同时满足"
        issue["judgment"] = {"kind": "conditions", "text": issue["logic_text"], "rows": []}
        issue["measured"] = [{"label": r["label"], "text": r["measured_text"], "value": r["actual"], "unit": r["unit"]} for r in condition_rows]
    before = deepcopy(doc)
    result = render_fact_document(doc, tmp_path / "real-between")
    assert doc == before
    plan = json.loads(result["page_plan"].read_text(encoding="utf-8"))
    detail = [p for p in plan["pages"] if p["kind"] == "issues"]
    assert [c["issue_number"] for c in detail[0]["cards"]] == [1, 2, 3]
    assert [c["span"] for c in detail[0]["cards"]] == [1, 1, 1]
    assert {c["issue_number"] for p in detail for c in p["cards"]} == {1, 2, 3, 4}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(result["html"].as_uri())
            page.wait_for_function("window.reportRuntime?.ready")
            for theme in (False, True):
                page.evaluate("dark=>window.reportRuntime.setTheme(dark)", theme)
                absent = page.locator("#reportPages .ocs").filter(has_text="无对应结构")
                assert absent.count() == 1 and absent.locator(".sq").count() == 0
                assert "未提供状态说明" not in page.locator("#reportPages").inner_text()
                visible = "".join(page.locator("#reportPages").inner_text().split())
                assert "本次不适用1次判定" in visible
                assert "主体壁5" in visible and "本次无对应外观范围" in visible
                assert "本次没有不适用的判定" not in visible
                assert page.locator("#reportPages .condition-panels .ckl svg").count() == 4
                assert page.locator("#reportPages .issue-card .range-strip").count() == 2
                intervals = page.locator("#reportPages svg[data-range-lower]")
                assert intervals.count() == 4
                for interval, expected in zip(intervals.all(), [(-.5, .5), (.2, .25), (-.2, .2), (.6, .6001)]):
                    assert (float(interval.get_attribute("data-range-lower")), float(interval.get_attribute("data-range-upper"))) == expected
                    assert interval.locator("text").count() >= 2
                    assert interval.evaluate("e=>[...e.querySelectorAll('line')].every(l=>Number(l.getAttribute('x1'))>=0&&Number(l.getAttribute('x1'))<=e.viewBox.baseVal.width)")
                assert "6.001 × 10⁻¹" in intervals.last.text_content()
                assert "-0.2" in intervals.nth(2).text_content() and "0.2" in intervals.nth(2).text_content()
        finally:
            browser.close()
    for path in (result["pdf"], result["pdf_black"]):
        text = assert_pdf(path, len(plan["pages"]))
        assert "无对应结构" in text and "未提供状态说明" not in text
        assert "本次无对应外观范围" in text and "本次没有不适用的判定" not in text
        assert "-0.5" in text and "0.25" in text


def test_gap_continuations_keep_report_totals_and_never_claim_empty_report(tmp_path: Path) -> None:
    """A zero-length page column is not a zero count for the whole report."""
    import fitz
    from playwright.sync_api import sync_playwright
    doc = public_document(0)
    pending = [{"kind_label": "缺少输入", "status": "indeterminate", "check_name": f"检查 {n}",
                "part_name": "主体壁 2", "category_numbers": [1],
                "reason": "尚未提供本项检查需要的材料与加工条件，请核对并补充已确认的工程输入。" * 3,
                "next_step": "补充确认条件后建立独立新分析。"} for n in range(1, 7)]
    unsupported = [{"kind_label": "平台暂不支持", "status": "unsupported", "check_name": f"间距检查 {n}",
                    "part_name": "主体壁 2", "category_numbers": [1],
                    "reason": "当前版本尚不能自动计算。", "next_step": "人工复核。"} for n in range(1, 4)]
    na = {"kind_label": "不适用", "status": "not_applicable", "check_name": "外观拔模角",
          "part_name": "主体壁 2", "category_numbers": [1], "reason": "本次没有对应外观范围。", "next_step": ""}
    # Legacy fixtures do not have not_applicable_results; their full original
    # gaps still determine one NA, regardless of how many pages are generated.
    doc["gaps"] = pending + unsupported + [na]
    generated = render_fact_document(doc, tmp_path / "automatic-gaps")
    plan = json.loads(generated["page_plan"].read_text(encoding="utf-8"))
    gap_pages = [p for p in plan["pages"] if p["kind"] == "gaps"]
    assert len(gap_pages) >= 2 and any(not p["unsupported"] for p in gap_pages)
    assert sum(len(p["rows"]) for p in gap_pages) == 6
    assert sum(len(p["unsupported"]) for p in gap_pages) == 3
    assert sum(len(p["na"]) for p in gap_pages) == 1
    assert all((p["pending_count"], p["unsupported_count"], p["na_count"]) == (6, 3, 1) for p in gap_pages)

    assert gap_pages[0]["unsupported"] == unsupported and gap_pages[0]["na"] == [na]
    assert all(p.get("continued") and not p["unsupported"] and not p["na"] for p in gap_pages[1:])
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        try:
            page=browser.new_page(viewport={"width":1280,"height":900})
            page.goto(generated["html"].as_uri());page.wait_for_function("window.reportRuntime?.ready")
            for theme in (False,True):
                page.evaluate("dark=>window.reportRuntime.setTheme(dark)",theme)
                assert "见本章其他页" not in page.locator("#reportPages").inner_text()
                first=page.locator(".gap-first")
                text="".join(first.inner_text().split())
                assert "本次需要处理的事项6项" in text and "平台暂不支持的检查3项" in text and "本次不适用1次判定" in text
                continuations=page.locator(".gap-continuation")
                assert continuations.count()==len(gap_pages)-1
                assert all(c.locator("thead th").all_text_contents()==["类型","检查","部位","原因","下一步"] for c in continuations.all())
                for table in page.locator(".gap-table").all():
                    widths=table.locator("thead th").evaluate_all("xs=>{const w=xs[0].closest('table').getBoundingClientRect().width;return xs.map(x=>x.getBoundingClientRect().width/w)}")
                    assert all(abs(a-b)<.005 for a,b in zip(widths,[.11,.21,.18,.30,.20]))
                for continuation in continuations.all():
                    assert continuation.evaluate("e=>Math.abs(e.getBoundingClientRect().width-1168)<1")
                    assert "本次不适用" not in continuation.inner_text()
        finally:browser.close()
    for path in (generated["pdf"],generated["pdf_black"]):
        with fitz.open(path) as pdf:texts=["".join(pg.get_text().split()) for pg in pdf]
        gap_texts=[t for t in texts if "本次需要处理的事项" in t]
        assert len(gap_texts)==len(gap_pages)
        assert "平台暂不支持的检查3项" in gap_texts[0] and "本次不适用1次判定" in gap_texts[0]
        assert all("本次不适用" not in t and "平台暂不支持" not in t for t in gap_texts[1:])
        assert all("类型检查部位原因下一步" in t for t in gap_texts)
        assert not any("见本章其他页" in t or "本次没有需要处理" in t for t in gap_texts)


def test_controlled_font_sources_are_complete_static_instances() -> None:
    import hashlib
    from fontTools.ttLib import TTFont
    from tools.dfm.reporting.fact_fonts import FONT_DIR
    manifest = json.loads((FONT_DIR / "manifest.json").read_text(encoding="utf-8"))
    common = (FONT_DIR / "level1-3500.txt").read_text(encoding="utf-8")
    assert len(set(common)) == 3500
    assert {(x["family"], x["weight"]) for x in manifest["files"]} == {
        *(("Noto Sans SC", w) for w in (400, 500, 700)),
        *(("Outfit", w) for w in (300, 400, 500, 600)),
        *(("Barlow", w) for w in (400, 500, 600)),
    }
    for item in manifest["files"]:
        source = FONT_DIR / item["file"]
        assert hashlib.sha256(source.read_bytes()).hexdigest() == item["sha256"]
        font = TTFont(source)
        assert not {"fvar", "gvar", "avar", "HVAR", "VVAR", "MVAR", "cvar"} & set(font.keys())
        assert font["OS/2"].usWeightClass == item["weight"]
        if item["family"] == "Noto Sans SC":
            assert set(map(ord, common)) <= set(font.getBestCmap())
            assert ord("龘") in font.getBestCmap()


def test_script_like_public_text_stays_text_after_reopen(tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright
    doc = public_document()
    unsafe = '</script><script>window.injected=1</script> & "说明" __REPORT_RUNTIME__'
    doc["categories"][0]["checks"][0]["rule_explanation"] = unsafe
    result = render_fact_document(doc, tmp_path / "escape")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(result["html"].as_uri())
            page.wait_for_function("window.reportRuntime?.interactiveReady")
            assert page.evaluate("window.injected") is None
            assert unsafe in page.locator("#reportPages").inner_text()
            assert page.locator("#reportPages>.stage").count() == len(json.loads(result["page_plan"].read_text(encoding="utf-8"))["pages"])
            # Default white and explicit black exports are chosen in the Spec 5.7
            # export dialog, independent of the reading theme, and cancelled dialogs do not print.
            page.evaluate("localStorage.removeItem('dfm-report-hide-print-help');window.print = () => { window.dispatchEvent(new Event('beforeprint')); window.printThemeSeen = document.documentElement.dataset.theme; window.dispatchEvent(new Event('afterprint')); };void 0")
            page.evaluate("window.reportRuntime.setTheme(true)")
            before_status = page.locator("#readiness").inner_text()
            page.locator("#print").click()
            dialog = page.get_by_role("dialog", name="导出 PDF")
            assert dialog.is_visible()
            dialog.get_by_role("button", name="继续打印", exact=True).click()
            page.wait_for_function("window.printThemeSeen === 'light'")
            assert page.evaluate("window.printThemeSeen") == "light"
            assert page.locator("html").get_attribute("data-theme") == "dark"
            page.evaluate("window.reportRuntime.setTheme(false)")
            page.locator("#print").click()
            dialog = page.get_by_role("dialog", name="导出 PDF")
            dialog.get_by_role("checkbox").nth(0).check()
            dialog.get_by_role("button", name="继续打印", exact=True).click()
            page.wait_for_function("window.printThemeSeen === 'dark'")
            assert page.evaluate("window.printThemeSeen") == "dark"
            assert page.locator("html").get_attribute("data-theme") == "light"
            assert page.locator("#readiness").inner_text() == before_status
        finally:
            browser.close()


def test_category_check_reflows_after_the_wide_first_column(tmp_path: Path) -> None:
    """Long first checks move from 64% width into narrower two-column pages."""
    from playwright.sync_api import sync_playwright

    doc = public_document()
    category = doc["categories"][0]
    category["other_checks"] = []
    check = category["checks"][0]
    check["rule_explanation"] = "孔壁过薄会影响充填和强度，请结合局部壁厚及开孔方向调整结构。" * 96
    check["rule_advice"] = "建议加厚开孔周边，保持壁厚平缓过渡。" * 32
    result = render_fact_document(doc, tmp_path / "column-flow")
    layout = json.loads((result["html"].parent / "render-verification.json").read_bytes())["layout_audit"]
    plan = json.loads(result["page_plan"].read_bytes())
    pages = [(i, p) for i, p in enumerate(plan["pages"], 1) if p["kind"] == "category" and p["category"] == 0]
    assert len(pages) >= 2 and not pages[0][1]["continued"]
    assert all(p["continued"] for _, p in pages[1:])
    assert any(b["col"] == 1 for _, p in pages[1:] for b in p["blocks"])
    fragments = [row for _, p in pages for b in p["blocks"] for row in b["texts"]]
    for label, field in [("规则说明", "rule_explanation"), ("规则建议", "rule_advice")]:
        assert "".join(row["text"] for row in fragments if row["label"] == label) == check[field]
    for n, _ in pages:
        audits = [row for row in layout if row["page"] == n]
        assert {row["theme"] for row in audits} == {"light", "dark"}
        assert all(not row["overflow"] and not row["small"] for row in audits)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(result["html"].as_uri())
            page.wait_for_function("window.reportRuntime?.ready")
            for i, (n, _) in enumerate(pages):
                links = page.locator(f"#report-page-{n} .check-continuation")
                if i + 1 == len(pages):
                    assert links.count() == 0
                else:
                    assert links.count() == 1
                    assert links.get_attribute("href") == f"#report-page-{pages[i+1][0]}"
                    assert links.evaluate("a => a.closest('.ck') === [...a.closest('.stage').querySelectorAll('.ck')].at(-1)")
        finally:
            browser.close()


def test_long_check_graph_gap_and_note_flow_preserves_all_text(tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright
    doc = public_document()
    check = doc["categories"][0]["checks"][0]
    graph = deepcopy(check["distribution"])
    check["distribution"] = {"kind": "conditions", "text": "各判据分别列示。", "rows": [
        {"label": f"判据 {n:02}", "chart": graph} for n in range(30)
    ]}
    check["rule_explanation"] = "说明完整保留。\n" * 100
    doc["gaps"][0]["reason"] = "本条不适用的原因应完整保留。\n" * 130
    doc["gap_groups"] = [{**deepcopy(row), "number": i+1, "entry_count": 1, "source_gap_indices": [i]} for i,row in enumerate(doc["gaps"])]
    doc["not_applicable_results"] = [{**deepcopy(doc["gaps"][0]), "gap_group_numbers": [1]}]
    doc["categories"][0]["other_checks"] = [{"state": "not_applicable", "checks": [{"name": "孔底厚度", "state": "not_applicable", "gap_group_numbers": [1]}]}]
    doc["summary"]["manual_note"] = "龘字与长备注完整保留。\n" * 130
    exact_value = "-89.42875431673653 degree"
    issue = doc["issues"][0]
    issue["measured"] = [{"label": "实际拔模角", "text": exact_value, "value": -89.42875431673653, "unit": "degree"}]
    issue["condition_groups"] = [{"label": "条件组1", "logic_text": "组内条件同时满足", "group_unmet_count": 1,
                                  "conditions": [{"label": "实际拔模角", "measured_text": exact_value, "requirement_text": "≥ 1 degree", "state": "fail"}]}]
    result = render_fact_document(doc, tmp_path / "flows")
    plan = json.loads(result["page_plan"].read_text(encoding="utf-8"))
    audit = json.loads((result["html"].parent / "render-verification.json").read_text(encoding="utf-8"))["layout_audit"]
    assert not [(p["page"], p["overflow"], p["small"]) for p in audit if p["overflow"] or p["small"]]
    fragments = [b for p in plan["pages"] if p["kind"] == "category" and p["category"] == 0 for b in p["blocks"]]
    assert len([p for p in plan["pages"] if p["kind"] == "category" and p["category"] == 0]) > 1
    assert all(not p["wide"] for p in plan["pages"] if p["kind"] == "category" and p["category"] == 0)
    assert [row["label"] for b in fragments for row in b["check"]["distribution"]["rows"]] == [f"判据 {n:02}" for n in range(30)]
    assert "".join(t["text"] for b in fragments for t in b["texts"] if t["label"] == "规则说明") == check["rule_explanation"]
    assert "".join(row["reason"] for p in plan["pages"] if p["kind"] in ("gaps", "coverage-continuation") for row in p["na"]) == doc["gaps"][0]["reason"]
    assert "".join(p["content"]["manual_note"] for p in plan["pages"] if p["kind"] == "summary") == doc["summary"]["manual_note"]
    assert "龘" in assert_pdf(result["pdf"], len(plan["pages"]))
    assert plan["pages"][plan["gap_group_pages"]["1"]-1]["kind"] == "coverage-continuation"
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(result["html"].as_uri())
            page.wait_for_function("window.reportRuntime?.ready")
            assert "本次没有不适用的判定" not in page.locator("#reportPages").inner_text()
            visible = page.locator("#reportPages").inner_text()
            assert "材料类别缺失" in visible and "补充材料后重新分析" in visible
            assert "本页未列出，见本章节其他页。" not in visible
            assert "完整规则要求见本检查说明" not in visible
            continuations = page.locator("#reportPages .check-continuation")
            assert continuations.count() > 0
            for continuation in continuations.all():
                target = continuation.get_attribute("href")
                assert target and page.locator(target).count() == 1
                assert continuation.evaluate("e=>Number(e.getAttribute('href').split('-').pop())>Number(e.closest('.stage').id.split('-').pop())")
            for theme in (False, True):
                page.evaluate("dark=>window.reportRuntime.setTheme(dark)", theme)
                tokens = page.locator("#reportPages .number-unit").filter(has_text=exact_value)
                assert tokens.count() >= 2
                for token in tokens.all():
                    assert token.inner_text() == exact_value
                    assert token.evaluate("e=>e.getClientRects().length") == 1
                    assert token.evaluate("e=>e.getBoundingClientRect().right <= e.closest('.condition-panel,.card-facts').getBoundingClientRect().right + 1")
        finally:
            browser.close()


def test_category_layout_uses_real_content_density_and_both_theme_capacity(tmp_path: Path) -> None:
    """Complete single checks use a wide page when both themes fit.

    These are real graph, advice and manual-note contents, measured with the
    final fonts and actual category CSS. No layout heights or metrics are mocked.
    The December 3 review supersedes the old half-column cutoff for one check;
    two-check density and content-overflow safeguards remain unchanged.
    """
    from playwright.sync_api import sync_playwright

    cases = [
        ("单项简短检查", [9], 0, True, (.45, .5)),
        ("单项完整说明", [10], 0, True, (.5, 1)),
        ("双项简短检查", [5, 4], 0, True, (.6, .7)),
        ("双项完整说明", [6, 5], 0, False, (.7, 1)),
        ("三项简短检查", [0, 0, 0], 0, False, (0, 1)),
        ("含人工复核说明", [9], 6, False, (.45, .5)),
        ("长工程检查名称", [1], 0, False, (0, .5)),
    ]
    doc = public_document()
    sample_category, sample_check, sample_issue = (deepcopy(doc["categories"][0]),
        deepcopy(doc["categories"][0]["checks"][0]), deepcopy(doc["issues"][0]))
    doc["categories"], doc["issues"], doc["gaps"] = [], [], []
    for category_number, (name, line_counts, note_lines, _, _) in enumerate(cases, 1):
        category = {**deepcopy(sample_category), "number": category_number, "name": name,
                    "checks": [], "other_checks": [], "issue_numbers": [], "check_count": len(line_counts)}
        category["manual_note"] = "\n".join(f"人工复核第{n+1}处边界与测量依据。" for n in range(note_lines))
        for block_index, line_count in enumerate(line_counts):
            number = len(doc["issues"]) + 1
            check = deepcopy(sample_check)
            check.update(display_name=f"壁厚检查 {block_index+1}", issue_numbers=[number],
                         counts={"fail": 1, "pass": 0, "indeterminate": 0, "not_applicable": 0, "total": 1},
                         rule_explanation="\n".join(f"本项第{n+1}条要求：壁厚应均匀，薄壁部位需要复核。" for n in range(line_count)),
                         rule_advice="")
            if name == "长工程检查名称":
                check.update(display_name="MinimumWallThicknessAcrossSelectedMouldingSectionReinforcement",
                             context="", requirement="", rule_explanation="壁厚应均匀。")
                category["interpretation"] = None
            check["distribution"]["points"][0]["issue_number"] = number
            category["checks"].append(check)
            category["issue_numbers"].append(number)
            issue = deepcopy(sample_issue)
            issue.update(number=number, primary_category_number=category_number,
                         category_numbers=[category_number], check_block_index=block_index,
                         check_name=check["display_name"], part_name=f"主体壁 {number}")
            doc["issues"].append(issue)
        doc["categories"].append(category)
    total = len(doc["issues"])
    doc["counts"]["evaluations"] = {"pass": 0, "fail": total, "indeterminate": 0, "not_applicable": 0, "total": total}
    doc["counts"]["checks"] = {"configured": total, "evaluated": total, "failed": total, "incomplete": 0, "unsupported": 0}
    before = deepcopy(doc)
    result = render_fact_document(doc, tmp_path / "category-selection")
    assert doc == before
    plan = json.loads(result["page_plan"].read_text(encoding="utf-8"))
    categories = [p for p in plan["pages"] if p["kind"] == "category"]
    (tmp_path / "category-selection-measurements.json").write_text(json.dumps(categories,ensure_ascii=False,indent=2),encoding="utf-8")
    assert len(categories) == len(cases)
    for index, (_, line_counts, _, expected_wide, bounds) in enumerate(cases):
        selected = next(p for p in categories if p["category"] == index)
        selection = selected["layout_selection"]
        standard = selection["standard"]
        assert len(selected["blocks"]) == len(line_counts) and all("check" not in b for b in selected["blocks"])
        assert standard["fits"] and bounds[0] <= standard["right_fill_ratio"] < bounds[1], (index, selection)
        assert selected["wide"] is expected_wide, (index, selection)
        assert {m["theme"] for m in standard["themes"]} == {"light", "dark"}
        if expected_wide:
            assert selection["wide"]["fits"] and all(t["fits"] for t in selection["wide"]["themes"])
        if index == 5:
            assert selection["wide"] and not selection["wide"]["fits"]
            assert any(t["right_content_height"] > t["available_height"] for t in selection["wide"]["themes"])
        if index == 6:
            assert selection["wide"] and not selection["wide"]["fits"]
            assert all(t["horizontal_overflow"] <= .5 for t in standard["themes"])
            assert any(t["horizontal_overflow"] > .5 for t in selection["wide"]["themes"])
    for path in (result["pdf"],result["pdf_black"]):
        text=assert_pdf(path,len(plan["pages"]))
        assert all(name in text for name,*_ in cases)
        assert "本项第10条要求" in text and "人工复核第6处边界与测量依据" in text
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        try:
            page=browser.new_page(viewport={"width":1280,"height":900})
            page.goto(result["html"].as_uri())
            page.wait_for_function("window.reportRuntime?.ready")
            assert page.locator('html').get_attribute('data-theme') == 'light'
            assert page.locator('#measure>*').count() == 0
            for theme in (False, True, False):
                page.evaluate("dark=>window.reportRuntime.setTheme(dark)",theme)
                assert page.evaluate("window.reportRuntime.pagePlan") == plan
                assert page.locator('#measure>*').count() == 0
                assert page.locator('#reportPages .issue-card').count() == total
                rendered=page.locator('#reportPages>.stage[data-page-kind="category"]')
                assert rendered.count()==len(cases)
                for stage,(_,_,_,wide,_) in zip(rendered.all(),cases):
                    assert stage.locator('.rp.wide').count()==int(wide)
                name_bounds = rendered.nth(6).locator('.ckn').evaluate("""n=>{
                    const range=document.createRange();range.selectNodeContents(n);
                    const text=range.getBoundingClientRect();
                    const column=n.closest('.bd').lastElementChild.getBoundingClientRect();
                    return {left:text.left-column.left,right:column.right-text.right};
                }""")
                assert name_bounds["left"] >= -.5 and name_bounds["right"] >= -.5
                for label in page.locator('#reportPages [data-card-page-issue]').all():
                    number=label.get_attribute('data-card-page-issue')
                    assert ' '.join(label.inner_text().split()) == f"问题卡 第 {plan['issue_pages'][number]} 页"
        finally:
            browser.close()


def test_b2_titles_single_criteria_and_named_gap_links(tmp_path: Path) -> None:
    """Actual fonts/DOM/PDF share the scalar-card and named coverage contracts."""
    from playwright.sync_api import sync_playwright
    import base64
    import io
    from PIL import Image
    doc=public_document(3)
    check=doc['categories'][0]['checks'][0]
    check.update(display_name='带孔凸台与相邻主体壁之间最小距离检查',
                 requirement='孔芯深度与孔径的比值应小于等于 2.00，且邻近主体壁厚应满足本次适用要求')
    check['counts']={'total':1005,'fail':3,'pass':1000,'indeterminate':1,'not_applicable':1}
    image=Image.new('RGBA',(60,40),(210,215,220,255));out=io.BytesIO();image.save(out,format='PNG')
    doc['evidence']=[{'data_uri':'data:image/png;base64,'+base64.b64encode(out.getvalue()).decode(),
        'viewport':[60,40],'markers':[],'display_note':'穿透显示','caption':'构造定位示意'}]
    values=[(.1,.2,'ge','',2),(4,{'lower':1.2,'upper':3.0},'between','mm',None),(0,1,'ge','°',None)]
    for issue,(actual,expected,operator,unit,decimals) in zip(doc['issues'],values):
        interval=isinstance(expected,dict)
        requirement='1.2–3.0 mm' if interval else '≥ 0.20' if decimals==2 else '≥ 1°'
        row={'label':'圆角比' if decimals==2 else '厚度' if interval else '拔模角','actual':actual,
             'expected':expected,'operator':operator,'unit':unit,'measured_text':'0.10' if decimals==2 else f'{actual} {unit}',
             'requirement_text':requirement,'basis_text':'邻近主体壁厚','state':'fail'}
        if decimals is not None:row['display_decimals']=decimals
        issue.update(check_name='拔模角检查' if issue['number']==3 else '带孔凸台与相邻主体壁之间最小距离检查'+('，核对当前适用区域边界' if issue['number']==1 else ''),
          condition_groups=[{'label':'条件组1','logic_text':'须同时满足','group_unmet_count':1,'conditions':[row]}],
          judgment={'kind':'conditions','rows':[]},measured=[{'label':row['label'],'value':actual,'text':row['measured_text'],'unit':unit}],
          image_index=0,location={'kind':'range','text':'参与计算的面，穿透显示'})
    group={'number':1,'kind_label':'待人工复核','status':'indeterminate','check_name':'材料适用范围、孔芯间距',
           'check_names':['材料适用范围','孔芯间距'],'part_name':'加强筋 24–120（97 处）','reason':'材料类别缺失',
           'next_step':'补充材料后重新分析','entry_count':2,'source_gap_indices':[1],'category_numbers':[1]}
    doc['gap_groups']=[group]
    doc['categories'][0]['other_checks']=[{'state':'incomplete','count':2,'evaluation_count':2,'checks':[
        {'name':name,'state':'incomplete','evaluation_count':1,'gap_group_numbers':[1], 'reasons':['材料类别缺失']} for name in group['check_names']]}]
    for state,names in [('pass',['筋间距','孔芯孔径']),('unsupported',['筋夹角','十字交叉筋']),
                        ('absent',[f'无对应结构示例检查 {n}' for n in range(1,9)])]:
        doc['categories'][0]['other_checks'].append({'state':state,'count':len(names),
          'evaluation_count':4 if state=='pass' else 0,'checks':[
              {'name':name,'state':state,'evaluation_count':2 if state=='pass' else 0,'gap_group_numbers':[]} for name in names]})
    doc['not_applicable_results']=[doc['gaps'][0]]
    before=deepcopy(doc)
    result=render_fact_document(doc,tmp_path/'b2-components')
    assert doc==before
    plan=json.loads(result['page_plan'].read_text(encoding='utf-8'))
    assert len([r for r in plan['pages'] if r['kind']=='category'])==1
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        try:
            page=browser.new_page(viewport={'width':1280,'height':900})
            page.goto(result['html'].as_uri());page.wait_for_function('window.reportRuntime?.ready')
            for theme in (False,True):
                page.evaluate('dark=>window.reportRuntime.setTheme(dark)',theme)
                assert page.locator('[data-page-kind="overview"] .rh #ovView.seg').count()==1
                assert page.locator('[data-page-kind="overview"] #ovView [data-v="cat"].on').count()==1
                assert page.locator('.issue-card .condition-panels').count()==0
                assert page.locator('.issue-card .range-strip').count()==3
                assert '0.10' in page.locator('.issue-card[data-issue="1"] .range-strip').text_content()
                assert '0.20' in page.locator('.issue-card[data-issue="1"] .range-strip').text_content()
                assert all('邻近主体壁厚' in c.inner_text() for c in page.locator('.issue-card').all())
                assert all('穿透显示' not in c.inner_text() for c in page.locator('.card-head').all())
                assert page.locator('.issue-card .image-display-note').count()==3
                for head in page.locator('.card-head').all():
                    assert head.evaluate("e=>{const h=e.getBoundingClientRect(),a=e.querySelector('.card-identity').getBoundingClientRect(),b=e.querySelector('.card-location').getBoundingClientRect();return a.right<=b.left+1&&b.top>=h.top-.5&&b.bottom<=h.bottom+.5}")
                    assert head.locator('.card-check-name').evaluate("e=>{const r=document.createRange();r.selectNodeContents(e);return [...r.getClientRects()].every(x=>x.left>=e.getBoundingClientRect().left-.5&&x.right<=e.getBoundingClientRect().right+.5)}")
                    assert head.evaluate("e=>{const n=e.querySelector('.card-check-name'),line=parseFloat(getComputedStyle(n).lineHeight),wrapped=n.getBoundingClientRect().height>line+.5;const h=e.getBoundingClientRect(),p=e.querySelector('.card-location').getBoundingClientRect();return wrapped===e.classList.contains('wrapped')&&(wrapped?Math.abs(p.top-h.top)<.5:Math.abs((p.top+p.bottom)/2-(h.top+h.bottom)/2)<.5)}")
                assert page.locator('.issue-card[data-issue="1"] .card-head.wrapped').count()==1
                assert page.locator('.issue-card[data-issue="3"] .card-head.wrapped').count()==0
                for tag in page.locator('.gap-table .st').all():
                    assert tag.evaluate("e=>{const r=document.createRange();r.selectNodeContents(e);const b=r.getBoundingClientRect(),cell=e.closest('td').getBoundingClientRect();return b.height<18&&e.getBoundingClientRect().right<=cell.right+.5&&getComputedStyle(e).fontSize==='11px'}")
                for heading in page.locator('.ckh').all():
                    assert heading.locator('.cnt').evaluate("e=>e.getBoundingClientRect().height<25")
                    # Spec Rev-2 §3.3: a long requirement moves out of .pill into a sibling .rt row.
                    assert heading.locator('.pill').is_hidden()
                    req_row = heading.evaluate_handle("e=>e.nextElementSibling").as_element()
                    assert req_row is not None and req_row.evaluate("e=>e.classList.contains('ck-req-row') && !e.hidden && e.querySelector('.tag')?.textContent==='要求'")
                rows=page.locator('.named-other-checks .other-check-name').all_text_contents()
                assert len(rows)==4
                assert rows[0].startswith(group['check_names'][0]) and rows[0].index(group['check_names'][0])<rows[0].index(group['check_names'][1])
                assert '材料类别缺失' in rows[0] and '、' in rows[0]
                assert rows[1]=='筋间距、孔芯孔径' and rows[2]=='筋夹角、十字交叉筋'
                assert rows[3]=='无对应结构'
                assert '8\u00a0项' in page.locator('.named-other-checks .other-check-status').nth(3).inner_text()
                assert '判定 4\u00a0处' in page.locator('.named-other-checks .other-check-status').nth(1).inner_text()
                assert '无对应结构示例检查' not in page.locator('.named-other-checks').inner_text()
                for ref in page.locator('.other-check-refs a').all():
                    target=plan['gap_group_pages']['1']
                    assert ref.get_attribute('href')==f'#report-page-{target}'
                    assert str(target) in ref.inner_text()
                controls=page.locator('button[data-deck-entry]')
                page.wait_for_function('window.reportRuntime?.interactiveReady')
                assert controls.count()>0 and all(c.is_enabled() and '下一阶段提供' not in (c.get_attribute('aria-label') or '') for c in controls.all())
        finally:browser.close()
    for path in (result['pdf'],result['pdf_black']):
        text=assert_pdf(path,len(plan['pages']))
        assert '0.10' in text and '0.20' in text and '加强筋 24–120' in text
        assert '须同时满足' not in text and '下一阶段提供' not in text


def test_public_render_copy_removes_only_internal_gap_source_indices() -> None:
    from tools.dfm.reporting.fact_renderer import _public_document
    source=public_document()
    source['gap_groups']=[{'number':4,'entry_count':3,'check_names':['孔芯间距'],
        'reason':'材料类别缺失','source_gap_indices':[0,3,7]}]
    before=deepcopy(source)
    public=_public_document(source)
    assert source==before
    assert public is not source and public['gap_groups'] is not source['gap_groups']
    assert public['gap_groups']==[{k:v for k,v in source['gap_groups'][0].items() if k!='source_gap_indices'}]
    assert public['issues']==source['issues'] and public['gaps']==source['gaps']
    _validate_public_document(public)
    with pytest.raises(ValueError,match='Private provenance'):_validate_public_document(source)


def test_merged_platform_coverage_keeps_each_checks_category(tmp_path: Path) -> None:
    """Merging the cause must not form the Cartesian product of names/categories."""
    from playwright.sync_api import sync_playwright
    doc=public_document(0)
    category=deepcopy(doc['categories'][0])
    names={1:'壁厚类风险',2:'拔模类风险',3:'圆角类风险',5:'注射成型类风险'}
    doc['categories']=[{**deepcopy(category),'number':number,'name':name,'checks':[],
                        'other_checks':[],'matrix_checks':[],'issue_numbers':[]} for number,name in names.items()]
    entries=[{'check_name':name,'category_numbers':[number]} for name,number in [
        ('筋—夹角',3),('筋—十字交叉筋',1),('筋—筋高/主体壁厚比',5),
        ('筋—拔模角',2),('主体壁—夹角',3),('主体壁—壁厚过渡',1)]]
    group={'number':1,'kind_label':'平台暂不支持','status':'unsupported','entry_count':6,
           'reason':'当前版本尚不能自动计算。','next_step':'人工复核。','part_name':'—',
           'check_name':'、'.join(e['check_name'] for e in entries),
           'check_names':[e['check_name'] for e in entries],'category_numbers':[1,2,3,5],
           'check_entries':entries}
    doc['gap_groups']=[group]
    doc['gaps']=[{**{k:v for k,v in group.items() if k not in ('check_entries','check_names','entry_count','number')},**e} for e in entries]
    doc['not_applicable_results']=[]
    doc['counts']['evaluations']={'pass':0,'fail':0,'indeterminate':0,'not_applicable':0,'total':0}
    doc['counts']['checks'].update(configured=6,failed=0,incomplete=0,unsupported=6)
    before=deepcopy(doc)
    generated=render_fact_document(doc,tmp_path/'fixed-platform-categories')
    assert doc==before
    plan=json.loads(generated['page_plan'].read_text(encoding='utf-8'))
    gaps=[p for p in plan['pages'] if p['kind']=='gaps']
    assert len(gaps)==1 and gaps[0]['unsupported_count']==6
    assert [(x['check_name'],x['category_numbers']) for x in gaps[0]['unsupported']]==[(x['check_name'],x['category_numbers']) for x in entries]
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        try:
            page=browser.new_page(viewport={'width':1280,'height':900})
            page.goto(generated['html'].as_uri());page.wait_for_function('window.reportRuntime?.ready')
            for theme in (False,True):
                page.evaluate('dark=>window.reportRuntime.setTheme(dark)',theme)
                coverage=page.locator('.gap-coverage')
                assert '平台暂不支持的检查6项' in ''.join(coverage.inner_text().split())
                rows=coverage.locator('table tr')
                assert rows.count()==4
                for row,number in zip(rows.all(),names):
                    expected=[e['check_name'] for e in entries if number in e['category_numbers']]
                    assert row.locator('.idx').inner_text()==f'{number:02d}'
                    assert row.locator('td').nth(1).inner_text().split('、')==expected
                    assert row.locator('td').first.locator('.num').last.inner_text()==str(len(expected))
        finally:browser.close()
    for pdf in (generated['pdf'],generated['pdf_black']):
        text=assert_pdf(pdf,len(plan['pages']))
        assert all(e['check_name'] in text for e in entries)

def test_preparing_fonts_uses_public_characters_and_preserves_gap_sources(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from tools.dfm.reporting import fact_renderer as renderer

    doc = {"gap_groups": [{"source_gap_indices": [3, 4], "name": "图例"}], "issues": []}
    expected = deepcopy(doc)
    seen = []
    monkeypatch.setattr(renderer, "_read_assets", lambda _: ("runtime", "", ""))
    monkeypatch.setattr(renderer, "_render_browser", lambda _: nullcontext("private"))
    monkeypatch.setattr(renderer, "build_font_css", lambda data, _: seen.append(deepcopy(data["document"])))
    with renderer.prepare_interpretation(doc, tmp_path):
        assert seen == [renderer._public_document(expected)]
    assert doc == expected
