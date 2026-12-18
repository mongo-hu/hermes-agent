from tools.dfm.reporting.report_text_audit import VISIBLE_TEXT_SCRIPT, scan_visible_text


def test_public_analysis_date_and_local_revision_are_not_maintenance() -> None:
    assert not scan_visible_text("分析日期 2026\n-11\n-26\n\n本地修订 0")
    assert not scan_visible_text("本地修订 2 · 2026-11-26 保存")
    assert any(row["rule"] == "maintenance_date" for row in scan_visible_text("2026-11-26 确认"))
    assert any(row["rule"] == "maintenance_date" for row in scan_visible_text("规则库修订 2026-11-26"))


def test_single_sheet_cell_is_provenance_without_rejecting_material_or_ratio():
    leaked = "03_规则库_主体壁_壁厚范围!U6；V1.3.0指标确认问卷"
    assert "source_cell_reference" in {row["rule"] for row in scan_visible_text(leaked)}
    assert "source_cell_reference" in {row["rule"] for row in scan_visible_text("'带孔 凸台'!$A$19")}
    assert not scan_visible_text("材料 A1，要求 R ≥ 0.3 mm，比例 1:3")


def test_visible_dom_scan_covers_svg_pseudo_and_offscreen_pages_not_hidden_payload():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width":1280,"height":720})
            page.set_content('''<style>.stage{height:900px}.note::after{content:"Excel"}</style>
              <script type="application/json">{"rule_id":"private payload"}</script>
              <div id="reportPages"><section class="stage"><p>工程事实</p>
              <svg width="300" height="100"><text x="0" y="20">sha256</text></svg></section>
              <section class="stage"><p class="note">第二页</p><p>第 19 行</p></section></div>
              <div style="display:none">hidden.xlsx</div>''')
            visible=page.evaluate(VISIBLE_TEXT_SCRIPT)
            assert "private payload" not in visible["text"] and "hidden.xlsx" not in visible["text"]
            assert any(row["tag"]=="text" and row["page"]==1 for row in visible["blocks"])
            assert any(row["page"]==2 and "19" in row["text"] for row in visible["blocks"])
            assert any(row["tag"]=="::after" for row in visible["blocks"])
            assert {row["rule"] for row in scan_visible_text(visible["text"])} >= {"digest_label","source_excel","source_row"}
        finally:
            browser.close()


def test_actual_b_rule_citation_leak_is_detected_without_known_private_ids():
    text = ('规则说明 V1.3.0 (1) 24!A6:W6；2026-11-24确认；Excel来源：'
            'V1.3.0_受控修订2.xlsx / 24_规则库_带孔BOSS柱_孔底厚度 / 第6行 / '
            'rule_id=A6、check_id=B6、citation=R6 / sha256=')
    rules = {finding['rule'] for finding in scan_visible_text(text)}
    assert {'source_file', 'source_excel', 'digest_label', 'internal_field',
            'source_row', 'source_cells', 'source_version', 'maintenance_date',
            'maintenance_record'} <= rules


def test_pdf_split_fields_hashes_and_filenames_are_detected():
    text = ('rule_\nid= A6 check_ id=B6 s h a 2 5 6 =\n'
            + 'a1b2' * 16 + '\n图.st\np；源.xl\nsx；第 12 行')
    rules = {finding['rule'] for finding in scan_visible_text(text)}
    assert {'internal_field', 'digest_label', 'digest_value', 'source_file', 'source_row'} <= rules


def test_exact_public_labels_are_allowed_but_provenance_is_not():
    public_id = 'DFM-20261126-' + 'A' * 12
    label = 'V1.0.14 分类候选，未发布'
    assert scan_visible_text(f'{public_id}\n{label}\n分析日期 2026-11-26\n≥ 1.5 mm',
                             allowed_public_labels=[public_id, label]) == []
    findings = scan_visible_text(f'{label}；2026-11-24确认；第6行',
                                 allowed_public_labels=[public_id, label])
    assert {item['rule'] for item in findings} >= {'maintenance_date', 'source_row'}


def test_engineering_conditions_and_page_references_are_not_provenance():
    text = ('孔底厚度 ≤ 0.6 × 邻近主体壁厚\n本项未满足；由工程人员确认规则适用范围。'
            '\n第 6 页，问题 03，主体壁 23\n实测 -89.43°；0.001 mm；比值 0.71\n'
            'ABS；PC/ABS；材料已确认。')
    assert scan_visible_text(text) == []
    # >=16 consecutive SVG issue callout badges (01..20) must not false-positive as digest_value
    badges = "\n".join(f"{i:02d}" for i in range(1, 25))
    assert scan_visible_text(f"全部问题的位置\n{badges}\n穿透显示") == []
    # Contiguous 64-digit string or split hex digest with a-f must still be flagged
    assert any(r["rule"] == "digest_value" for r in scan_visible_text("0" * 64))
    assert any(r["rule"] == "digest_value" for r in scan_visible_text("a1b2\nc3d4" * 8))


def test_workbook_maintenance_version_is_not_exempted_as_snapshot_version():
    findings = scan_visible_text('V1.3.0确认问卷28、29项及补充裁决',
                                 allowed_public_labels=['V1.0.14 分类候选，未发布'])
    assert {'source_version', 'maintenance_record'} <= {item['rule'] for item in findings}


def test_public_label_only_exempts_its_version_not_embedded_provenance():
    for suffix, expected in [
        (' (check_id=secret)', 'internal_field'),
        (' 源表.xlsx', 'source_file'),
        (' 2026-11-24确认', 'maintenance_date'),
        (' sha256=' + 'a1b2' * 16, 'digest_value'),
        (' 工作表：24', 'maintenance_record'),
    ]:
        label = 'V1.0.14' + suffix
        for text in [label, label.replace('check_id', 'check_\nid')]:
            findings = scan_visible_text(text, allowed_public_labels=iter([label]))
            rules = {row['rule'] for row in findings}
            assert expected in rules
            assert 'source_version' not in rules


def test_chinese_prefixes_do_not_hide_ascii_provenance_tokens():
    for text, rule in [
        ('规则check_id=A6', 'internal_field'),
        ('说明V1.3.0来源', 'source_version'),
        ('内部CHECK_ABC', 'internal_code'),
        ('源表.xlsx来源', 'source_file'),
        ('来源D:/private/规则', 'internal_path'),
    ]:
        assert rule in {row['rule'] for row in scan_visible_text(text)}
    assert scan_visible_text('材料 A1，PC/ABS；比值 0.71，正文 STPES，AV1.3.0') == []


def test_visible_controls_use_reader_labels_and_hints_not_private_values():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content('''<input placeholder="输入源表.xlsx">
                <select><option value="private-secret" selected>显示源表.xlsx</option>
                <option value="another-secret">check_id=dropdown</option>
                <option hidden>hidden-option.xlsx</option>
                <optgroup style="display:none" label="不可见"><option>hidden-group.xlsx</option></optgroup></select>
                <span title="悬停源表.xlsx">壁厚检查</span>
                <textarea>old-hidden.xlsx</textarea>
                <input type="password" value="password-secret.xlsx">
                <input type="hidden" value="hidden-value.xlsx">
                <div style="display:none" title="hidden-title.xlsx">hidden-body.xlsx</div>''')
            page.locator('textarea').evaluate("node=>node.value='当前备注'")
            captured = page.evaluate(VISIBLE_TEXT_SCRIPT)
            assert all(value in captured['text'] for value in [
                '输入源表.xlsx', '显示源表.xlsx', 'check_id=dropdown', '悬停源表.xlsx', '当前备注'])
            assert all(value not in captured['text'] for value in [
                'private-secret', 'another-secret', 'hidden-option', 'hidden-group', 'old-hidden',
                'password-secret', 'hidden-value', 'hidden-title', 'hidden-body'])
            assert {'placeholder', 'option-label', 'title', 'textarea'} <= {
                row['tag'] for row in captured['blocks']}
        finally:
            browser.close()


def test_displayed_svg_uses_resolve_labels_without_scanning_unused_definitions():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content('''<div id="reportPages"><section class="stage">
                <svg width="300" height="100"><defs>
                <text id="label" x="0" y="20">sha256</text>
                <g id="nested"><use href="#label"/></g>
                <text id="unused" x="0" y="40">unused.xlsx</text>
                <g id="cycle"><use href="#cycle"/></g></defs>
                <use href="#nested"/><use href="#cycle"/></svg>
                </section></div>''')
            captured = page.evaluate(VISIBLE_TEXT_SCRIPT)
            assert 'sha256' in captured['text'] and 'unused.xlsx' not in captured['text']
            assert any(row['tag'] == 'svg-use' and row['page'] == 1 for row in captured['blocks'])
            assert 'digest_label' in {row['rule'] for row in scan_visible_text(captured['text'])}
        finally:
            browser.close()


def test_visibility_override_and_generated_text_keep_display_order_and_page():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content('''<style>.prefix::before{content:"check_"}
                .prefix::after{content:"；"}.quiet::after{content:"hidden.xlsx";display:none}</style>
                <div id="reportPages"><section class="stage">
                <div style="visibility:hidden">invisible.xlsx
                  <span style="visibility:visible">visible.xlsx</span></div>
                <p class="prefix">id=SECRET</p><p class="quiet">工程说明</p>
                <details><summary>更多</summary><p>closed.xlsx</p></details>
                <script type="application/json">{"rule_id":"private JSON"}</script>
                </section></div>''')
            captured = page.evaluate(VISIBLE_TEXT_SCRIPT)
            assert 'visible.xlsx' in captured['text']
            assert all(value not in captured['text'] for value in [
                'invisible.xlsx', 'hidden.xlsx', 'closed.xlsx', 'private JSON'])
            before = next(i for i, row in enumerate(captured['blocks']) if row['tag'] == '::before')
            assert captured['blocks'][before]['page'] == 1
            assert captured['blocks'][before + 1]['text'] == 'id=SECRET'
            page_text = '\n'.join(row['text'] for row in captured['blocks'] if row['page'] == 1)
            assert 'internal_field' in {row['rule'] for row in scan_visible_text(page_text)}
            page.locator('details').evaluate('node=>node.open=true')
            assert 'closed.xlsx' in page.evaluate(VISIBLE_TEXT_SCRIPT)['text']
        finally:
            browser.close()


def test_audit_cannot_pass_missing_artifact_surfaces_or_empty_text_pages():
    import importlib.util
    from pathlib import Path
    import pytest
    # Some isolated dependency bundles also contain a `scripts` package.
    # Load this repository's audit entry point without relying on that namespace.
    audit_path = Path(__file__).resolve().parents[3] / 'scripts' / 'audit_dfm_report_text.py'
    spec = importlib.util.spec_from_file_location('dfm_report_text_audit_entry', audit_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    require_text_pages, validate_manifest = module.require_text_pages, module.validate_manifest

    for manifest in [
        {'reports': []},
        {'reports': [{'html': 'report.html', 'pdfs': {}, 'public_labels': []}]},
        {'reports': [{'html': 'report.html', 'pdfs': {'white': 'white.pdf'}, 'public_labels': []}]},
    ]:
        with pytest.raises(ValueError):
            validate_manifest(manifest)
    validate_manifest({'reports': [{'html': 'report.html',
                                   'pdfs': {'white': 'white.pdf', 'black': 'black.pdf'},
                                   'public_labels': ['V1.0.14 分类候选，未发布']}]})
    for pages in [{}, {1: ''}, {1: '工程事实', 2: ' \n'}]:
        with pytest.raises(ValueError, match='cannot certify'):
            require_text_pages(pages, 'pdf-white')
    require_text_pages({1: '工程事实', 2: '规则说明'}, 'pdf-white')
