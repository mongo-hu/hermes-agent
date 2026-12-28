"""Large embedded evidence must decode in the actual Desktop report webview."""

import base64
import json
from io import BytesIO
import os

import pytest

from tests.tools.dfm.desktop_acceptance import electron_runtime, review_http_server
from tests.tools.dfm.test_desktop_review_report_handoff import (
    _dismiss_provider,
    _prepare_profile,
    _seed_report_history,
)
from tests.tools.dfm.test_fact_renderer import public_document
from tools.dfm.config import DFMConfig
from tools.dfm.reporting.fact_renderer import render_fact_document
from tools.dfm.service import DFMService


pytestmark = pytest.mark.skipif(
    os.environ.get("DFM_DESKTOP_E2E") != "1",
    reason="explicit real Desktop acceptance is not enabled",
)


def _report_with_many_images(tmp_path):
    from PIL import Image, ImageDraw

    # Distinct pixels and URLs defeat image sharing. A two-color palette keeps
    # the fixture small on disk, while decoded RGBA totals over one GiB.
    document = public_document(177)
    for index, issue in enumerate(document["issues"]):
        image = Image.new("P", (1600, 1067))
        image.putpalette([index, 190, 220, 40, 50, 60])
        ImageDraw.Draw(image).rectangle((220 + index, 200, 1250, 860), fill=1)
        data = BytesIO()
        image.save(data, format="PNG", bits=1)
        issue["image_index"] = index
        document["evidence"].append({
            "caption": issue["part_name"],
            "data_uri": "data:image/png;base64," + base64.b64encode(data.getvalue()).decode("ascii"),
        })
    return render_fact_document(document, tmp_path / "report", include_black_pdf=False)["html"]


def test_large_report_decodes_every_evidence_image_in_desktop(tmp_path, monkeypatch):
    from playwright.sync_api import expect
    from tui_gateway import server as gateway

    _prepare_profile(tmp_path, monkeypatch)
    report = _report_with_many_images(tmp_path)
    service = DFMService(config=DFMConfig(), reconcile_jobs=False)
    try:
        project_id = service.project("create", name="多图报告验收")["project_id"]
        # A completed report can be reopened without a 3D viewer or a Worker.
        history = _seed_report_history(gateway, project_id, "", report)
        with review_http_server(service, monkeypatch) as backend, \
                electron_runtime(tmp_path, backend=backend) as (main, _browser):
            _dismiss_provider(main)
            main.goto(main.url.split("#", 1)[0] + "#/" + history)
            tab = main.get_by_role("tab", name="报告", exact=True)
            expect(tab).to_be_enabled(timeout=45000)
            tab.click()
            expect(tab).to_have_attribute("aria-selected", "true")
            webview = main.locator("webview")
            expect(webview).to_have_count(1)
            main.wait_for_function(
                "document.querySelector('webview')?.getURL?.().endsWith('.html')"
            )
            # Observe the guest's own image barrier. Never intercept decode or
            # start a second all-images request in the test.
            result = webview.evaluate(
                """(el, script) => el.executeJavaScript(script)""",
                """(async () => {
                    const start = performance.now();
                    while (!window.reportRuntime?.interactiveReady && !window.reportRuntime?.error) {
                        if (performance.now() - start > 45000) throw Error('Report did not become ready');
                        await new Promise(resolve => setTimeout(resolve, 50));
                    }
                    const rt = window.reportRuntime;
                    if (rt.error) throw Error(rt.error);
                    await rt.waitForImages?.();
                    const images = [...document.querySelectorAll('#reportPages img[data-evidence]')];
                    return {
                        ready: rt.ready && rt.interactiveReady && !rt.error,
                        editable: !rt.editor.locked,
                        printable: !document.getElementById('print').disabled,
                        imageStats: rt.imageStats,
                        distinct: new Set(images.map(img => img.currentSrc)).size,
                        indices: images.map(img => Number(img.dataset.evidence)),
                        broken: images.filter(img => !img.complete || img.naturalWidth !== 1600
                            || img.naturalHeight !== 1067).map(img => img.dataset.evidence),
                    };
                })()""",
                timeout=90000,
            )
            assert result["ready"] and result["editable"] and result["printable"], result
            assert result["distinct"] == 177
            assert sorted(result["indices"]) == list(range(177))
            assert result["broken"] == []
            stats = result["imageStats"]
            (tmp_path / "image-stats.json").write_text(json.dumps(stats), encoding="utf-8")
            assert all(type(stats[k]) is int for k in ("attempted", "retried", "bitmapChecks"))
            assert stats["attempted"] >= len(result["indices"])
            assert 0 <= stats["bitmapChecks"] <= stats["retried"] <= stats["attempted"]
    finally:
        service.close()
