"""Exercise saved offline documents, real pagination and read-only boundaries."""
from copy import deepcopy
import base64
import json
from pathlib import Path

import pytest

from tests.tools.dfm.test_fact_renderer import public_document, assert_pdf
from tools.dfm.reporting.fact_renderer import render_fact_document


@pytest.fixture(scope="module")
def editable_report(tmp_path_factory):
    doc = public_document(3)
    doc["categories"][0]["interpretation"] = {"status":"generated","text":"本类有待处理问题。","provenance":"AI 生成 · 未经工程确认"}
    doc["categories"][0]["manual_note"] = "复核壁厚。"
    doc["summary"] = {"ai":{"status":"generated","text":"请结合图示核对。","provenance":"AI 生成 · 未经工程确认"}, "manual_note":"尚未经工程确认。", "actions":["复核问题 01", "核对问题 02"]}
    from PIL import Image
    import io
    pixels=io.BytesIO();Image.new('RGB',(60,40),'white').save(pixels,format='PNG')
    doc['evidence']=[{'data_uri':'data:image/png;base64,'+base64.b64encode(pixels.getvalue()).decode(),
                     'viewport':[60,40],'markers':[],'caption':'构造定位示意'}]
    doc['report']['cover_image_index']=0
    return render_fact_document(doc, tmp_path_factory.mktemp("editable-report"))


@pytest.fixture
def offline_page(editable_report):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width":1280,"height":900})
        requests=[]
        context.on("request",lambda request:requests.append(request.url) if not request.url.startswith(("file:","data:","blob:")) else None)
        page=context.new_page()
        page.goto(editable_report["html"].as_uri())
        page.wait_for_function("window.reportRuntime?.interactiveReady || window.reportRuntime?.error")
        assert page.evaluate("window.reportRuntime.error") is None
        yield page
        assert requests==[]
        context.close();browser.close()


def test_offscreen_decode_does_not_block_reading_but_blocks_save(offline_page):
    page = offline_page
    page.add_init_script("""
        const mount = Element.prototype.replaceChildren;
        Element.prototype.replaceChildren = function(...nodes) {
            mount.apply(this, nodes);
            if (this.id !== 'reportPages' || !this.lastElementChild) return;
            const img = document.createElement('img');
            img.src = this.querySelector('img').src;
            img.decode = () => new Promise(resolve => { window.finishImage = resolve; });
            this.lastElementChild.append(img);
        };
    """)
    page.reload()
    page.wait_for_function("window.finishImage && window.reportRuntime.interactiveReady")
    assert page.locator("#nextPage").is_enabled()
    page.evaluate("""() => {
        window.done = false;
        window.save = reportRuntime.editor.prepareSave().then(saved => { done = true; return saved.token; });
    }""")
    page.wait_for_function("document.getElementById('saveHtml').getAttribute('aria-busy') === 'true'")
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    assert not page.evaluate("window.done")
    page.evaluate("window.finishImage()")
    page.evaluate("async () => reportRuntime.editor.finishSave(await window.save, true)")
    assert page.evaluate("reportRuntime.ready && window.done")


def test_retries_a_transient_decode_failure_before_unlocking_delivery(offline_page):
    page = offline_page
    page.add_init_script("""
        const decode = HTMLImageElement.prototype.decode;
        HTMLImageElement.prototype.decode = function() {
            if (!this.closest('#reportPages')) return decode.call(this);
            if (!window.failedOnce) {
                window.failedOnce = this;
                return Promise.reject(new DOMException('Transient failure', 'EncodingError'));
            }
            if (this === window.failedOnce) window.retried = true;
            return decode.call(this);
        };
    """)
    page.reload()
    page.wait_for_function("window.reportRuntime?.interactiveReady || window.reportRuntime?.error")
    page.evaluate("reportRuntime.waitForImages()")
    assert page.evaluate("window.retried && reportRuntime.ready && !reportRuntime.error")
    assert page.locator("#print").is_enabled()
    assert page.locator("#saveHtml").is_enabled()
    assert page.evaluate("reportRuntime.editor.prepareSave().then(s => !!s.html)")


def test_bitmap_fallback_validates_the_same_image_and_releases_it(offline_page):
    page = offline_page
    page.evaluate("""async () => {
        await reportRuntime.waitForImages();
        window.statsBefore = reportRuntime.imageStats;
        const bitmap = window.createImageBitmap;
        window.checks = [];
        await reportRuntime.repaginate(() => {
            const image = document.querySelector('#reportPages img');
            image.decode = () => {
                checks.push('decode');
                return Promise.reject(new DOMException('Pressure', 'EncodingError'));
            };
            window.createImageBitmap = async source => {
                if (source !== image) throw Error('Wrong image');
                const result = await bitmap(source);
                checks.push(result.width, result.height);
                return {close() { result.close(); checks.push(result.width); }};
            };
        });
        window.createImageBitmap = bitmap;
    }""")
    assert page.evaluate("window.checks") == ["decode", "decode", 60, 40, 0]
    assert page.evaluate("""() => {
        const {attempted, retried, bitmapChecks} = reportRuntime.imageStats;
        return attempted > statsBefore.attempted && retried === statsBefore.retried + 1 &&
            bitmapChecks === statsBefore.bitmapChecks + 1;
    }""")
    assert page.evaluate("reportRuntime.ready && !reportRuntime.error")
    assert page.locator("#print").is_enabled()


def test_suspended_frames_do_not_block_image_batches(offline_page):
    page = offline_page
    page.evaluate("""async () => {
        const frame = window.requestAnimationFrame;
        window.requestAnimationFrame = () => 0;
        try {
            await reportRuntime.repaginate(() => {
                const host = document.querySelector('#reportPages');
                for (let i = 0; i < 48; i++)
                    host.lastElementChild.append(host.querySelector('img').cloneNode());
            });
        } finally {
            window.requestAnimationFrame = frame;
        }
    }""")
    assert page.evaluate("reportRuntime.ready && !reportRuntime.error")


def test_corrupt_offscreen_image_reports_page_and_blocks_delivery(offline_page):
    page = offline_page
    error = page.evaluate("""() => reportRuntime.repaginate(() => {
        const image = document.createElement('img');
        image.src = 'data:image/png;base64,AAAA';
        document.querySelector('#reportPages').lastElementChild.append(image);
    }).then(() => '', e => e.message)""")
    assert page.evaluate("reportRuntime.waitForImages().then(() => '', e => e.message)") == error
    number = page.evaluate("reportRuntime.pagePlan.pages.length")
    assert f"第 {number} 页图片无法读取" in error
    assert error in page.locator("#reportNotice").inner_text()
    assert "重新打开报告" in error
    page.evaluate("reportRuntime.editor.refresh()")
    assert page.locator("#print").inner_text() == "无法导出 PDF"
    assert page.locator("#print").is_disabled()
    assert page.locator("#saveHtml").is_disabled()
    assert not page.evaluate("reportRuntime.ready || reportRuntime.interactiveReady")
    assert page.evaluate("reportRuntime.editor.prepareSave().then(() => false, () => true)")


def test_new_theme_waits_for_its_own_images(offline_page):
    page = offline_page
    page.evaluate("""() => {
        reportRuntime.document.evidence[0].data_uri_dark = 'data:image/png;base64,AAAA';
        reportRuntime.setTheme(true);
        reportRuntime.setTheme(false);
    }""")
    page.evaluate("reportRuntime.waitForImages()")
    assert page.evaluate("reportRuntime.ready && !reportRuntime.error")
    page.evaluate("reportRuntime.preparePrint(true)")
    assert "图片无法读取" in page.evaluate("reportRuntime.waitForImages().then(() => '', e => e.message)")
    assert page.locator("#print").is_disabled()


def test_revision_only_save_matches_full_pagination(offline_page):
    page = offline_page
    # Include a location map, whose footer uses a plain text revision suffix.
    page.evaluate("""async () => {
        const rt = reportRuntime, doc = rt.document;
        doc.report.display_name = '12个孔支架';
        doc.report.ruleset_label = '第2次检查';
        doc.evidence.push({...doc.evidence[0], location_kind:'issue_map', issue_numbers:[1]});
        doc.issues[0].image_index = doc.evidence.length - 1;
        await rt.repaginate();
        rt.setTheme(true);
    }""")
    page.locator('[data-edit-label="人工备注"]').first.fill("保留所有文字。")
    page.evaluate("reportRuntime.editor.flush()")
    result = page.evaluate("""async () => {
        const rt = reportRuntime, stages = () => [...rt.host.querySelectorAll('.stage')];
        const before = stages(), stats = rt.imageStats, saved = await rt.editor.prepareSave();
        const html = new DOMParser().parseFromString(saved.html, 'text/html');
        const content = id => JSON.parse(html.getElementById(id).textContent);
        const sameNodes = before.every((node,i) => node === stages()[i]);
        const decoded = rt.imageStats.attempted - stats.attempted;
        await rt.editor.finishSave(saved.token, true);
        const collect = () => stages().map(stage => ({
            kind:stage.dataset.pageKind,
            text:stage.textContent,
            revisionDOM:[...stage.querySelectorAll('.cover-column,.rf,[data-summary-record]')]
                .map(n => n.outerHTML)
        }));
        const fast = collect(), doc = JSON.stringify(rt.document), plan = JSON.stringify(rt.pagePlan);
        await rt.repaginate();
        return {
            sameNodes, decoded, rebuilt:before.every(n => !n.isConnected),
            sameDOM:JSON.stringify(fast) === JSON.stringify(collect()),
            sameDoc:doc === JSON.stringify(rt.document) && doc === JSON.stringify(content('reportDocument')),
            samePlan:plan === JSON.stringify(rt.pagePlan) && plan === JSON.stringify(content('pagePlan')),
            clean:!html.querySelector('#reportPages > *, #measure > *'),
            theme:document.documentElement.dataset.theme
        };
    }""")
    assert result == {
        "sameNodes": True, "decoded": 0, "rebuilt": True, "sameDOM": True,
        "sameDoc": True, "samePlan": True, "clean": True, "theme": "dark",
    }
    assert page.locator('[data-page-kind="issue-map"] .rf').count() == 1
    assert "本地修订 1" in page.locator('[data-page-kind="issue-map"] .rf').inner_text()


@pytest.mark.parametrize("cancel", [True, False], ids=["cancel", "serialization-error"])
def test_aborted_revision_restores_complete_document_and_allows_retry(offline_page, cancel):
    page = offline_page
    page.locator('[data-edit-label="人工备注"]').first.fill("取消或保存失败后继续。")
    page.evaluate("reportRuntime.editor.flush()")
    result = page.evaluate("""async cancel => {
        const rt = reportRuntime, editor = rt.editor;
        // Exercise the byte-count stabilization loop even on small test reports.
        rt.document.report.resource_grade = {
            ...rt.document.report.resource_grade, delivery_bytes:1,
            over_soft_limit:false, large_file:false
        };
        const snapshot = () => JSON.stringify([rt.document, rt.pagePlan,
            [...rt.host.querySelectorAll('.cover-column,.rf,[data-summary-record]')].map(n => n.outerHTML)]);
        const before = snapshot();
        let failure = null;
        if (cancel) {
            const saved = await editor.prepareSave();
            if (!await editor.finishSave(saved.token, false)) throw Error('cancel rejected');
        } else {
            const encode = TextEncoder.prototype.encode;
            TextEncoder.prototype.encode = function(text) {
                if (rt.document.report.resource_grade.delivery_bytes !== 1) throw Error('serialization stopped');
                return encode.call(this, text);
            };
            try { await editor.prepareSave(); }
            catch (e) { failure = e.message; }
            finally { TextEncoder.prototype.encode = encode; }
        }
        return {restored:snapshot() === before, failure, dirty:editor.dirty, saving:editor.saving};
    }""", cancel)
    assert result == {
        "restored": True, "failure": None if cancel else "serialization stopped",
        "dirty": True, "saving": False,
    }
    assert page.locator("#saveHtml").is_enabled()
    note = page.locator('[data-edit-label="人工备注"]').first
    assert note.is_editable()
    assert note.inner_text() == "取消或保存失败后继续。"
    page.evaluate("""async () => {
        const editor = reportRuntime.editor;
        const saved = await editor.prepareSave();
        await editor.finishSave(saved.token, true);
    }""")
    assert page.evaluate("reportRuntime.document.report.local_revision") == 1
    assert not page.evaluate("reportRuntime.editor.dirty")


def test_save_flushes_long_text_and_rebuilds_when_revision_targets_are_missing(offline_page):
    page = offline_page
    summaries = page.locator('[data-page-kind="summary"]')
    total = summaries.count()
    note = "整段内容应保留。\n" * 95 + "结束。"
    page.locator('[data-edit-label="人工备注"]').first.fill(note)
    page.evaluate("reportRuntime.editor.flush()")
    assert summaries.count() > total
    # A missing target on the last page must trigger full layout, never a partial update.
    rebuilt = page.evaluate("""async () => {
        const rt = reportRuntime, nodes = [...rt.host.querySelectorAll('.stage')];
        [...rt.host.querySelectorAll('[data-summary-record]')].at(-1).remove();
        const saved = await rt.editor.prepareSave();
        await rt.editor.finishSave(saved.token, true);
        return nodes.every(n => !n.isConnected);
    }""")
    assert rebuilt
    assert page.locator("[data-summary-record]").count() == summaries.count()
    assert "".join(page.locator('[data-edit-label="人工备注"]').all_text_contents()) == note
    assert page.evaluate("reportRuntime.document.summary.manual_note") == note
    assert page.evaluate("reportRuntime.pagePlan.pages.length") == page.locator("#reportPages > .stage").count()


def test_two_rounds_keep_edits_only_and_reuse_revision_on_unchanged_download(offline_page,tmp_path):
    page=offline_page
    facts=page.evaluate("JSON.stringify([reportRuntime.document.issues,reportRuntime.document.counts])")
    for revision in (1,2):
        text=f"第{revision}轮人工复核\n</script><img src=x onerror=alert(1)> 𠮷"
        node=page.locator('[data-edit-label="本类解读"]').first
        node.fill(text)
        page.evaluate("reportRuntime.editor.flush()")
        assert page.evaluate("reportRuntime.document.categories[0].interpretation.provenance")=="AI 生成 · 人工修改 · 未经工程确认"
        saved=page.evaluate("reportRuntime.editor.prepareSave()")
        assert f"修订{revision}.html" in saved["filename"]
        assert "<img src=x onerror" not in saved["html"]
        path=tmp_path/f"round-{revision}.html";path.write_text(saved["html"],encoding="utf-8")
        page.evaluate("token=>reportRuntime.editor.finishSave(token,true)",saved["token"])
        page.goto(path.as_uri());page.wait_for_function("reportRuntime.interactiveReady")
        assert not page.evaluate("reportRuntime.editor.locked")
        assert page.evaluate("reportRuntime.document.categories[0].interpretation.text")==text
        assert page.evaluate("JSON.stringify([reportRuntime.document.issues,reportRuntime.document.counts])")==facts
        repeated=page.evaluate("reportRuntime.editor.prepareSave()")
        assert f"修订{revision}.html" in repeated["filename"]
        page.evaluate("token=>reportRuntime.editor.finishSave(token,true)",repeated["token"])


def test_save_shows_busy_until_write_finishes_and_never_persists_busy_state(offline_page):
    page = offline_page
    initial = page.evaluate("""() => {
      window.pendingSave=reportRuntime.editor.prepareSave();
      const b=document.getElementById('saveHtml');
      return {text:b.textContent,disabled:b.disabled,busy:b.getAttribute('aria-busy')};
    }""")
    assert initial == {'text': '正在另存…', 'disabled': True, 'busy': 'true'}
    saved = page.evaluate('pendingSave')
    assert page.locator('#saveHtml').inner_text() == '正在另存…'
    assert page.locator('#saveHtml').is_disabled()
    reopened = page.evaluate("html=>{const b=new DOMParser().parseFromString(html,'text/html').getElementById('saveHtml');return {text:b.textContent,busy:b.getAttribute('aria-busy')}}", saved['html'])
    assert reopened == {'text': '另存 HTML', 'busy': 'false'}
    page.evaluate('token=>reportRuntime.editor.finishSave(token,true)', saved['token'])
    assert page.locator('#saveHtml').is_enabled()
    assert page.locator('#saveHtml').inner_text() == '另存 HTML'
    failure = page.evaluate("""async()=>{
      reportRuntime.error='validation failed';
      try {await reportRuntime.editor.prepareSave();return false;}
      catch {return true;} finally {reportRuntime.error=null;}
    }""")
    assert failure
    assert page.locator('#saveHtml').is_enabled()
    assert page.locator('#saveHtml').get_attribute('aria-busy') == 'false'


def test_cancel_keeps_revision_pending_edits_and_facts_readonly(offline_page):
    page=offline_page
    assert page.locator('.issue-card [contenteditable]').count()==0
    assert page.locator('.ck [contenteditable]').count()==0
    assert page.locator('.gap-table [contenteditable]').count()==0
    page.locator('[data-edit-label="人工备注"]').first.fill("取消保存后仍可继续编辑")
    page.evaluate("reportRuntime.editor.flush()")
    prepared=page.evaluate("reportRuntime.editor.prepareSave()")
    page.evaluate("token=>reportRuntime.editor.finishSave(token,false)",prepared["token"])
    assert page.evaluate("reportRuntime.document.report.local_revision")==0
    assert page.evaluate("reportRuntime.editor.dirty")
    assert page.evaluate("reportRuntime.document.summary.manual_note")=="取消保存后仍可继续编辑"
    page.evaluate("reportRuntime.setTheme(true)")
    prepared=page.evaluate("reportRuntime.editor.prepareSave()")
    assert 'data-theme="light"' in prepared['html']
    page.evaluate("token=>reportRuntime.editor.finishSave(token,true)",prepared["token"])


def test_successful_save_preserves_pages_and_allows_next_revision_in_same_window(offline_page):
    page = offline_page
    for revision in (1, 2):
        note = f"同一窗口第{revision}轮修改"
        page.locator('[data-edit-label="人工备注"]').first.fill(note)
        prepared = page.evaluate("reportRuntime.editor.prepareSave()")
        assert f"修订{revision}.html" in prepared["filename"]
        page.evaluate("""() => {
          window.savedPageNodes = [...reportRuntime.host.querySelectorAll('.stage')];
          window.savedPagePlan = JSON.stringify(reportRuntime.pagePlan);
        }""")

        assert page.evaluate("token=>reportRuntime.editor.finishSave(token,true)", prepared["token"])
        state = page.evaluate("""() => {
          const nodes = [...reportRuntime.host.querySelectorAll('.stage')];
          return {
            samePages: nodes.length === savedPageNodes.length && nodes.every((node, i) => node === savedPageNodes[i]),
            samePlan: JSON.stringify(reportRuntime.pagePlan) === savedPagePlan,
            dirty: reportRuntime.editor.dirty,
            saving: reportRuntime.editor.saving,
            revision: reportRuntime.document.report.local_revision,
            note: reportRuntime.document.summary.manual_note,
            editable: document.querySelector('[data-edit-label="人工备注"]').contentEditable,
          };
        }""")
        # The saved bytes are already ready: acknowledgement must not rebuild
        # every page, even though further edits still require measured pagination.
        assert state["samePages"]
        assert state["samePlan"]
        assert state["dirty"] is False
        assert state["saving"] is False
        assert state["revision"] == revision
        assert state["note"] == note
        assert state["editable"] == "plaintext-only"


def test_tamper_is_readable_but_cannot_edit_or_export(offline_page,editable_report,tmp_path):
    source=editable_report['html'].read_text(encoding='utf-8').replace('本类有待处理问题。','未经授权改动的工程内容。')
    tampered=tmp_path/'tampered.html';tampered.write_text(source,encoding='utf-8')
    offline_page.goto(tampered.as_uri());offline_page.wait_for_function('reportRuntime.interactiveReady')
    assert offline_page.evaluate('reportRuntime.editor.locked')
    assert offline_page.locator('[contenteditable="plaintext-only"]').count()==0
    assert offline_page.locator('#print').is_disabled()
    assert '校验不一致' in offline_page.locator('#reportNotice').inner_text()


def test_long_note_keeps_all_text_page_references_and_print(offline_page,tmp_path):
    page=offline_page
    text='复核问题01，确认局部壁厚与固定判据的关系。\n'*150
    page.locator('[data-edit-label="本类人工备注"]').first.fill(text)
    page.evaluate('reportRuntime.editor.flush()')
    assert page.locator('[data-page-kind="category-narrative"]').count()>0
    rendered=page.locator('[data-edit-label^="本类人工备注"]').all_text_contents()
    assert ''.join(rendered)==text
    assert not page.evaluate("[...document.querySelectorAll('.report-body')].some(n=>n.scrollHeight>n.clientHeight+2)")
    page.evaluate('reportRuntime.preparePrint(false)')
    # Match the production renderer: the Chromium streaming PDF transport is
    # unreadable under isolated Windows service accounts; the actual PDF is
    # returned as Base64 and then reopened/inspected below.
    result=page.context.new_cdp_session(page).send('Page.printToPDF',{'preferCSSPageSize':True,'printBackground':True,'transferMode':'ReturnAsBase64'})
    pdf=tmp_path/'edited.pdf';pdf.write_bytes(base64.b64decode(result['data'],validate=True))
    text_pdf=assert_pdf(pdf,len(page.evaluate('reportRuntime.pagePlan.pages')))
    assert text_pdf.count('复核问题01')==150
    page.evaluate('reportRuntime.restoreReading()')


def test_checksum_known_vectors(offline_page):
    assert offline_page.evaluate("reportRuntime.editor.digest('abc')")=='ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'


def test_multiline_summary_is_measured_with_the_editing_style(offline_page,tmp_path):
    page=offline_page
    text='总体备注逐行完整保留。\n'*100
    page.locator('[data-edit-label="人工备注"]').first.fill(text)
    page.evaluate('reportRuntime.editor.flush()')
    assert ''.join(page.locator('[data-edit-label="人工备注"]').all_text_contents())==text
    assert not page.evaluate("[...document.querySelectorAll('.report-body')].some(n=>n.scrollHeight>n.clientHeight+2)")
    page.evaluate('reportRuntime.preparePrint(false)')
    result=page.context.new_cdp_session(page).send('Page.printToPDF',{'preferCSSPageSize':True,'printBackground':True,'transferMode':'ReturnAsBase64'})
    pdf=tmp_path/'multiline-summary.pdf';pdf.write_bytes(base64.b64decode(result['data'],validate=True))
    assert assert_pdf(pdf,len(page.evaluate('reportRuntime.pagePlan.pages'))).count('总体备注逐行完整保留。')==100
    page.evaluate('reportRuntime.restoreReading()')


def test_debounced_pagination_preserves_caret_and_black_images(offline_page):
    page=offline_page
    page.evaluate("""() => {
      const image=reportRuntime.document.evidence[0];
      image.data_uri_dark='data:image/svg+xml,'+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="3" height="3"><rect width="3" height="3" fill="black"/></svg>');
      reportRuntime.setTheme(true);
    }""")
    node=page.locator('[data-edit-label="人工备注"]').first
    node.fill('前后')
    node.press('ArrowLeft')
    page.keyboard.insert_text('中')
    page.wait_for_timeout(1600)
    page.wait_for_function('reportRuntime.ready || reportRuntime.error')
    assert page.evaluate('reportRuntime.error') is None
    assert page.evaluate('document.activeElement.dataset.editLabel')=='人工备注'
    page.keyboard.insert_text('继续')
    page.evaluate('reportRuntime.editor.flush()')
    assert page.evaluate('reportRuntime.document.summary.manual_note')=='前中继续后'
    assert page.evaluate("document.documentElement.dataset.theme")=='dark'
    assert page.evaluate("document.querySelector('img[data-evidence=\"0\"]').src === reportRuntime.document.evidence[0].data_uri_dark")
    assert '\u00a0处' in page.locator('.ckh .cnt').first.text_content()


def test_simultaneous_save_only_one_transaction_can_advance_revision(offline_page):
    page=offline_page
    page.locator('[data-edit-label="人工备注"]').first.fill('两个入口同时另存')
    outcomes=page.evaluate("async()=>Promise.allSettled([reportRuntime.editor.prepareSave(),reportRuntime.editor.prepareSave()]).then(xs=>xs.map(x=>({status:x.status,token:x.value?.token,error:x.reason?.message})))")
    assert [x['status'] for x in outcomes].count('fulfilled')==1
    assert [x.get('error') for x in outcomes].count('另存正在进行')==1
    token=next(x['token'] for x in outcomes if x['status']=='fulfilled')
    page.evaluate('token=>reportRuntime.editor.finishSave(token,false)',token)
    assert page.evaluate('reportRuntime.document.report.local_revision')==0
    assert page.evaluate('reportRuntime.editor.dirty')


def test_save_drains_edits_made_while_images_decode(offline_page, tmp_path):
    page = offline_page
    page.evaluate("""() => {
        const proto = HTMLImageElement.prototype, decode = proto.decode;
        proto.decode = async function() {
            if (this.closest('#reportPages') && !window.resumeDecode) {
                proto.decode = decode;
                await new Promise(resolve => { window.resumeDecode = resolve; });
            }
            return decode.call(this);
        };
    }""")
    note = page.locator('[data-edit-label="本类人工备注"]').first
    note.fill("第一次修改。")
    page.evaluate("() => {window.pendingSave = reportRuntime.editor.prepareSave()}")
    page.wait_for_function("window.resumeDecode && !reportRuntime.ready")
    note.fill("保存中补充的第二次修改。")
    page.evaluate("window.resumeDecode()")
    output = tmp_path / "edited.html"
    output.write_text(page.evaluate("""async () => {
        const result = await window.pendingSave;
        await reportRuntime.editor.finishSave(result.token, true);
        return result.html;
    }"""), encoding="utf-8")
    page.goto(output.as_uri())
    page.wait_for_function("reportRuntime.interactiveReady || reportRuntime.error")
    assert page.evaluate("reportRuntime.document.categories[0].manual_note") == "保存中补充的第二次修改。"
    assert page.evaluate("reportRuntime.pagePlan.pages.find(p => p.narrative).narrative.manual_note") == "保存中补充的第二次修改。"
    assert note.inner_text() == "保存中补充的第二次修改。"


def test_typing_while_images_decode_does_not_fall_outside_editor(offline_page):
    page=offline_page
    page.evaluate("""() => {
      const decode=HTMLImageElement.prototype.decode;
      HTMLImageElement.prototype.decode=async function(){await decode.call(this);window.imageDecodePending=true;await new Promise(resolve=>setTimeout(resolve,1000));};
    }""")
    node=page.locator('[data-edit-label="人工备注"]').first
    node.fill('前后');node.press('ArrowLeft');page.keyboard.insert_text('中')
    page.wait_for_function('window.imageDecodePending && !reportRuntime.ready')
    assert page.evaluate('document.activeElement.dataset.editLabel')=='人工备注'
    page.keyboard.insert_text('期间')
    page.evaluate('reportRuntime.editor.flush()')
    assert page.evaluate('reportRuntime.document.summary.manual_note')=='前中期间后'


def test_composition_does_not_rebuild_until_complete_and_adjacent_actions_keep_offsets(offline_page):
    page=offline_page
    node=page.locator('[data-edit-label="人工备注"]').first
    node.dispatch_event('compositionstart')
    node.fill('中文输入尚未结束')
    page.wait_for_timeout(1200)
    assert node.inner_text()=='中文输入尚未结束'
    node.dispatch_event('compositionend')
    page.evaluate('reportRuntime.editor.flush()')
    actions=page.locator('[data-edit-label="行动项"]')
    actions.nth(0).fill('第一项已加长，重新复核问题 01')
    actions.nth(1).fill('第二项独立保留')
    page.evaluate('reportRuntime.editor.flush()')
    assert page.evaluate('reportRuntime.document.summary.actions')==['第一项已加长，重新复核问题 01','第二项独立保留']
    assert page.evaluate('reportRuntime.document.summary.manual_note')=='中文输入尚未结束'


def test_print_help_flushes_edits_defaults_white_and_cancellation_is_not_success(offline_page):
    page=offline_page
    page.evaluate("localStorage.removeItem('dfm-report-hide-print-help');window.printCalls=[];window.print=()=>printCalls.push({theme:document.documentElement.dataset.theme,note:reportRuntime.document.summary.manual_note});void 0")
    page.locator('[data-edit-label="人工备注"]').first.fill('打印前的最新备注')
    assert page.evaluate('printCalls')==[]
    page.keyboard.press('Control+p')
    dialog=page.get_by_role('dialog',name='导出 PDF')
    assert dialog.is_visible()
    assert not dialog.get_by_role('checkbox').nth(0).is_checked()
    dialog.get_by_role('button',name='取消',exact=True).click()
    assert page.evaluate('printCalls')==[]
    page.locator('#print').click()
    # A change after opening print help must also be committed before printing.
    page.locator('[data-edit-label="人工备注"]').first.evaluate("node=>{node.textContent='帮助框打开后的最新备注';node.dispatchEvent(new Event('input',{bubbles:true}));}")
    dialog.get_by_role('button',name='继续打印',exact=True).click()
    page.wait_for_function('printCalls.length===1')
    assert page.evaluate('printCalls')==[{'theme':'light','note':'帮助框打开后的最新备注'}]
    assert '导出成功' not in page.locator('body').inner_text()


def test_toolbar_navigation_theme_segment_and_inline_add_without_modal(tmp_path):
    from playwright.sync_api import sync_playwright
    document=public_document(3)
    document['summary']={'ai':{'status':'disabled','text':''},'manual_note':'','actions':[]}
    document['categories'][0]['manual_note']=''
    html_path=render_fact_document(document,tmp_path/'r')['html']
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        page=browser.new_page(viewport={'width':1280,'height':900})
        page.goto(html_path.as_uri(),wait_until='domcontentloaded')
        page.wait_for_function('window.reportRuntime?.interactiveReady')
        assert page.locator('#printTheme').count()==0
        assert page.locator('#unsavedBadge').is_hidden()
        # Spec 5.4: TOC dropdown, page navigation, jump-to-issue, two-segment theme switch.
        total=int(page.locator('#totalPages').inner_text())
        assert total>=4
        page.locator('#tocBtn').click()
        assert page.locator('#tocMenu').is_visible()
        assert page.locator('#tocMenu button').count()>=3
        page.locator('#tocMenu button').last.click()
        assert page.locator('#tocMenu').is_hidden()
        page.locator('#prevPage').click()
        page.locator('#jumpIssueBtn').click()
        assert page.locator('#jumpIssuePop').is_visible()
        page.locator('#jumpIssueInput').fill('2')
        page.locator('#jumpIssueGo').click()
        assert page.locator('#jumpIssuePop').is_hidden()
        page.locator('#themeSeg button[data-t="dark"]').click()
        assert page.evaluate("document.documentElement.dataset.theme")=='dark'
        assert page.evaluate("localStorage.getItem('dfm-report-theme')")=='dark'
        # Spec 5.6: Empty manual note / action item expands in-place with zero modal popups.
        add_btn=page.locator('[data-add-edit]').first
        add_btn.scroll_into_view_if_needed()
        add_btn.click()
        assert page.locator('.report-add-editor').count()==0
        draft=page.locator('[data-edit-path][contenteditable="plaintext-only"]').first
        draft.fill('原位展开新增内容')
        page.evaluate('reportRuntime.editor.flush()')
        assert page.locator('#unsavedBadge').is_visible()
        prepared=page.evaluate('reportRuntime.editor.prepareSave()')
        assert 'data-theme="light"' in prepared['html']
        page.evaluate('token=>reportRuntime.editor.finishSave(token,true)',prepared['token'])
        assert page.locator('#unsavedBadge').is_hidden()
        browser.close()
