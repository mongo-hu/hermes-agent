"""Render public v2 facts into offline HTML and PDF without reading live state.

The caller owns the child process, run deadline and artifact transaction. This
module only writes an isolated candidate directory, never a project manifest.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from copy import deepcopy
import hashlib
import base64
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from time import monotonic

from ..errors import DFMError
from .fact_fonts import build_font_css
from .report_text_audit import VISIBLE_TEXT_SCRIPT, scan_visible_text
from .report_preview import html_sha256
from .report_resources import choose_resource_tier, IMAGE_KEYS
from .report_viewer_geometry import validate_public_viewer

ASSETS = Path(__file__).with_name("assets") / "report"


# Check visible sibling boxes independently of scroll sizes, including older absolute layouts.
_OVERVIEW_OVERLAPS = """p => {
  const rows = [];
  const boxes = [];
  for (const e of p.querySelectorAll('.ovl .ovc, .ovl .ovd')) {
    if (!e.getClientRects().length || getComputedStyle(e).visibility === 'hidden') continue;
    const r = e.getBoundingClientRect();
    for (const [other, s] of boxes) {
      const width = Math.min(r.right,s.right) - Math.max(r.left,s.left);
      const height = Math.min(r.bottom,s.bottom) - Math.max(r.top,s.top);
      if (width > 1 && height > 1) rows.push({
        class:e.className, direction:'overlap', other:other.className,
        category:e.dataset.categoryNumber || other.dataset.categoryNumber,
        width, height
      });
    }
    boxes.push([e,r]);
  }
  return rows;
}"""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _validate_public_document(document: dict) -> str:
    if not isinstance(document, dict) or document.get("schema_version") != "dfm.report-document/v2":
        raise ValueError("Expected a public v2 report document")
    report = document.get("report", {})
    for name in ("public_id", "display_name", "analysis_date", "ruleset_label"):
        if not isinstance(report.get(name), str) or not report[name].strip():
            raise ValueError(f"Missing public report field: {name}")
    numbers = {x["number"] for x in document.get("issues", [])}
    if len(numbers) != len(document.get("issues", [])):
        raise ValueError("Duplicate public issue number")
    categories = {x["number"] for x in document.get("categories", [])}
    for issue in document.get("issues", []):
        if issue["primary_category_number"] not in categories:
            raise ValueError("Issue has no public category")
    image_assets = document.get("image_assets", [])
    if not isinstance(image_assets, list):
        raise ValueError("Invalid report image asset table")
    for uri in image_assets:
        if not isinstance(uri, str) or not any(uri.startswith(f"data:image/{mime};base64,") for mime in ("png", "jpeg", "webp")):
            raise ValueError("Report image assets must be embedded rasters")
    evidence_list = document.get("evidence", [])
    for image in evidence_list:
        for name in ('data_uri','data_uri_dark'):
            uri = image.get(name, "")
            if uri and not any(uri.startswith(f"data:image/{mime};base64,") for mime in ("png", "jpeg", "webp")):
                raise ValueError("Report images must be validated embedded raster data")
        for _, key in IMAGE_KEYS:
            if key in image and (type(image[key]) is not int or not 0 <= image[key] < len(image_assets)):
                raise ValueError("Report image references an unknown embedded raster")
        hover_map = image.get("hover_image_indices")
        if hover_map is not None:
            if not isinstance(hover_map, dict) or any(
                not isinstance(k, str) or type(v) is not int or not 0 <= v < len(evidence_list)
                for k, v in hover_map.items()
            ):
                raise ValueError("Report image hover map references an unknown embedded raster")
        hover_layers = image.get("hover_layers")
        if hover_layers is not None:
            if not isinstance(hover_layers, dict):
                raise ValueError("Report hover layers must be an object")
            vp = hover_layers.get("viewport")
            if not isinstance(vp, list) or len(vp) != 2 or any(type(v) is not int or v <= 0 for v in vp):
                raise ValueError("Report hover layers viewport is invalid")
            for ukey, akey in (("base_uri", "base_asset"), ("edge_uri", "edge_asset")):
                uval = hover_layers.get(ukey)
                aval = hover_layers.get(akey)
                if uval and (not isinstance(uval, str) or not any(uval.startswith(f"data:image/{mime};base64,") for mime in ("png", "jpeg", "webp"))):
                    raise ValueError("Report hover layer must be a validated embedded raster")
                if aval is not None and (type(aval) is not int or not 0 <= aval < len(image_assets)):
                    raise ValueError("Report hover layer references an unknown embedded raster")
            items = hover_layers.get("items")
            if not isinstance(items, dict):
                raise ValueError("Report hover layers items must be an object")
            for k, item in items.items():
                if not isinstance(k, str) or not isinstance(item, dict):
                    raise ValueError("Report hover layer item is invalid")
                bbox = item.get("bbox")
                if not isinstance(bbox, list) or len(bbox) != 4 or any(type(v) is not int or v < 0 for v in bbox):
                    raise ValueError("Report hover layer bbox is invalid")
                uval = item.get("data_uri")
                aval = item.get("asset")
                if uval and (not isinstance(uval, str) or not any(uval.startswith(f"data:image/{mime};base64,") for mime in ("png", "jpeg", "webp"))):
                    raise ValueError("Report hover layer mask must be a validated embedded raster")
                if aval is not None and (type(aval) is not int or not 0 <= aval < len(image_assets)):
                    raise ValueError("Report hover layer mask references an unknown embedded raster")
    if "viewer" in document:
        validate_public_viewer(document["viewer"])
        for model in document["viewer"]["models"]:
            if any(view["evidence_index"] >= len(document.get("evidence", [])) for view in model["views"]):
                raise ValueError("Report viewer references unknown fixed evidence")
            if any(h["issue_number"] not in numbers for h in model["highlights"]):
                raise ValueError("Report viewer references an unknown public issue")
    forbidden = {"run_id", "plan_id", "evaluation_id", "rule_id", "check_id", "snapshot_id", "content_hash", "artifact_path", "feature_id", "geometric_id", "sha256", "private_links", "source_gap_indices"}
    def walk(value):
        if isinstance(value, dict):
            if forbidden & set(value):
                raise ValueError("Private provenance is not part of the public report")
            for k, item in value.items():
                # viewer and image_assets are already strictly validated above with exact allowed keys/types.
                if k in ("viewer", "image_assets") and value is document:
                    continue
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(document)
    return _json(document)


def _public_document(document: dict) -> dict:
    """Keep grouping provenance in the engineering projection, not the HTML."""
    public = deepcopy(document)
    for group in public.get("gap_groups", []):
        group.pop("source_gap_indices", None)
    return public


def _blank_report_page(page) -> None:
    # The standard digest API needs a secure context. Fulfill this one
    # navigation in memory, with the context offline and all other requests
    # denied. Never navigate to a local file or start an HTTP server.
    origin = "https://dfm-report.invalid/"
    page.route(origin, lambda route: route.fulfill(
        status=200, content_type="text/html", body="<!doctype html><body></body>"), times=1)
    page.goto(origin, wait_until="domcontentloaded")


def _load_composed(page, raw: bytes, transfer: Path) -> None:
    """Give each layout its own offline page, even for large reports."""
    from playwright.sync_api import Error as PlaywrightError

    _blank_report_page(page)
    source = transfer / "input.tmp"
    try:
        # Only an inert blank page receives the file. Read and detach it before
        # running any report JS. A file:// navigation would grant a new origin.
        with source.open("xb") as stream:
            stream.write(raw)
        page.evaluate("""() => {
            const input = document.createElement('input');
            input.type = 'file';
            document.body.appendChild(input);
        }""")
        page.locator("input").set_input_files(source, timeout=30000)
        length = page.evaluate("""async () => {
            const input = document.querySelector('input'), file = input.files[0];
            window.__dfmInput = await file.text();
            input.remove();
            return file.size;
        }""")
        with source.open("rb") as stream:
            if length != len(raw) or html_sha256(stream) != hashlib.sha256(raw).hexdigest():
                raise ValueError("Report input changed during local transfer")
        source.unlink()
    except (OSError, PlaywrightError):
        # Some service accounts cannot share a temporary file with Chromium.
        # Only the transfer is retried. Never retry script, layout or audit failures.
        _blank_report_page(page)
        page.set_content(raw.decode("utf-8"), wait_until="domcontentloaded", timeout=30000)
        return
    page.evaluate("""() => {
        const html = window.__dfmInput;
        delete window.__dfmInput;
        document.open(); document.write(html); document.close();
    }""")
    page.wait_for_load_state("domcontentloaded", timeout=30000)


def _delivery_bytes(page, transfer: Path) -> bytes:
    """Move the editor's exact serialization out of Chromium without a large JSON response."""
    from playwright.sync_api import Error as PlaywrightError

    meta = page.evaluate("""async () => {
        const html = window.__dfmDelivery;
        const digest = await window.reportRuntime.editor.digest(html);
        const blob = new Blob([html], {type:'application/octet-stream'});
        window.__dfmURL = URL.createObjectURL(blob);
        return {size:blob.size, digest, url:window.__dfmURL};
    }""")
    try:
        with page.expect_download(timeout=30000) as pending:
            page.evaluate("""() => {
                const a = document.createElement('a');
                a.href = window.__dfmURL;
                a.download = 'delivery.tmp';
                a.click();
            }""")
        download = pending.value
        if download.url != meta["url"] or not download.url.startswith("blob:"):
            raise ValueError("Unexpected report download")
        path = download.path().resolve()
        if path.parent != transfer:
            raise ValueError("Report download outside the private transfer directory")
        data = path.read_bytes()
        if len(data) != meta["size"] or hashlib.sha256(data).hexdigest() != meta["digest"]:
            raise ValueError("Report bytes changed during local transfer")
        return data
    except (OSError, PlaywrightError):
        # The original serialized value stays live until the transfer completes.
        return page.evaluate("window.__dfmDelivery").encode("utf-8")
    finally:
        page.evaluate("""() => {
            if (window.__dfmURL) URL.revokeObjectURL(window.__dfmURL);
            delete window.__dfmURL;
            delete window.__dfmDelivery;
        }""")


def _read_assets(document):
    runtime = "\n".join((ASSETS / name).read_text(encoding="utf-8") for name in ("editor.js", "card_ring.js", "report_viewer.js", "distribution.js", "issue_map.js", "runtime.js"))
    styles = "\n".join((ASSETS / name).read_text(encoding="utf-8") for name in ("components.css", "tokens.css", "layout.css", "editor.css", "card_ring.css", "report_viewer.css", "distribution.css", "issue_map.css"))
    vendor = ASSETS.parent.parent / "html" / "vendor"
    viewer_runtime = "\n".join((vendor / name).read_text(encoding="utf-8") for name in ("three.r128.min.js", "TrackballControls.r128.js")) if document.get("viewer", {}).get("models") else ""
    return runtime, styles, viewer_runtime


def _private_transfer(output_dir: Path):
    # Chromium appends a GUID and a temporary extension. On Windows it can
    # cancel a download before Python sees the completed file. Keep private
    # scratch alongside this run's UUID candidates, never outside the run.
    root = output_dir.parent
    if (os.name == "nt" and root.name == "report_candidates"
            and re.fullmatch(r"[0-9a-f]{32}", output_dir.name)):
        try:
            return TemporaryDirectory(dir=root, prefix=".x-")
        except OSError:
            pass  # A pre-created candidate can be writable even if its parent is not.
    return TemporaryDirectory(dir=output_dir)


@contextmanager
def _render_browser(output_dir):
    from playwright.sync_api import sync_playwright
    with _private_transfer(output_dir) as private, sync_playwright() as playwright:
        transfer = Path(private).resolve()
        browser = playwright.chromium.launch(headless=True, timeout=15000, downloads_path=transfer)
        try:
            yield browser, transfer
        finally:
            browser.close()


@contextmanager
def prepare_interpretation(document, output_dir):
    """One sealed document, one bounded rendering process, no loaded report pages."""
    assets = _read_assets(document)
    # Font subsetting is keyed by verified source and the exact requested glyphs.
    # Always resolve the real glyph set again after interpretation arrives.
    # The font inventory is read-only. The only engineering data omitted
    # by _public_document are the source indices on gap groups.
    public = dict(document)
    if "gap_groups" in public:
        public["gap_groups"] = [
            {key: value for key, value in row.items() if key != "source_gap_indices"}
            for row in document["gap_groups"]
        ]
    build_font_css({"document": public, "page_plan": None}, assets[0])
    with _render_browser(output_dir) as owned:
        yield owned, assets


def render_fact_document(document: dict, output_dir: Path, *, page_plan: dict | None = None,
                         include_black_pdf: bool = True,
                         progress_callback=None, preview_callback=None, prepared=None) -> dict[str, Path]:
    """Use one plan measured with both final themes, then print the same DOM."""
    document = _public_document(document)
    validated_json = _validate_public_document(document)
    new_delivery_grade = not document.get("report", {}).get("resource_grade", {}).get("fixed")
    # A fixed grade is already a detached snapshot. Its validated bytes
    # remain the exact input for the one forced layout below. New grades
    # can replace assets and metadata and must validate each new candidate.
    if new_delivery_grade:
        validated_json = None
    started = monotonic()
    if progress_callback is not None:
        progress_callback("report_rendering", 96)
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    html_path, pdf_path, black_path, plan_path = (output_dir / name for name in ("report.html", "report.pdf", "report-black.pdf", "page_plan.json"))
    runtime, styles, viewer_runtime = prepared[1] if prepared else _read_assets(document)
    font_css, font_evidence = build_font_css({"document": document, "page_plan": page_plan}, runtime)
    fonts_seconds = monotonic() - started
    shell = (ASSETS / "shell.html").read_text(encoding="utf-8")
    licenses = _json(font_evidence.pop("licenses"))
    def compose(candidate, doc_json):
        plan_json = _json(page_plan)
        values = {"__REPORT_CSS__": font_css + "\n" + styles, "__REPORT_DOCUMENT__": doc_json,
                  "__REPORT_PAGE_PLAN__": plan_json, "__REPORT_FONT_LICENSES__": licenses,
                  "__REPORT_RUNTIME__": (viewer_runtime + "\n" if candidate.get("viewer", {}).get("models") else "") + runtime}
        values["__REPORT_INTEGRITY__"] = _json({"algorithm":"sha256", "document":hashlib.sha256(doc_json.encode()).hexdigest(),
                                             "page_plan":hashlib.sha256(plan_json.encode()).hexdigest()})
        for token in values:
            if shell.count(token) != 1:
                raise ValueError("Invalid report template slot")
        return re.sub("|".join(map(re.escape, values)), lambda match: values[match.group()], shell)
    try:
        scope = nullcontext(prepared[0]) if prepared else _render_browser(output_dir)
        with scope as (browser, transfer):
            context = None
            try:
                context = browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce", service_workers="block", offline=True)
                # Skip software SwiftShader WebGL mounting during server-side pagination
                # and PDF export; serialized HTML still embeds full 3D viewer data/runtime.
                context.add_init_script("window.__DFM_HEADLESS_RENDER__ = true;")
                requests, errors = [], []
                def deny(route):
                    requests.append(route.request.url)
                    route.abort()
                context.route("**/*", deny)
                page = context.new_page()
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                plan, measured_once, measured_key = None, False, None
                budget_audit = []

                def _layout_key(candidate):
                    assets = candidate.get("image_assets") or ()
                    asset_sig = tuple((len(x), hash(x)) for x in assets) if isinstance(assets, list) else ()
                    rep = candidate.get("report") or {}
                    return (
                        asset_sig,
                        bool(candidate.get("viewer")),
                        rep.get("resource_note"),
                        rep.get("viewer_omitted"),
                        len(candidate.get("evidence") or ()),
                        sum(len(i.get("supplementary_image_indices") or ()) for i in (candidate.get("issues") or ())),
                    )

                # The editor already converges the byte count and both limit flags.
                # Retain that exact serialization in the private page until export.
                # A new document realm invalidates the cache on every layout change.
                def serialize_delivery():
                    return page.evaluate("""async () => {
                        const runtime = window.reportRuntime;
                        const html = await runtime.editor.serialize();
                        window.__dfmDelivery = html;
                        return [new TextEncoder().encode(html).length, runtime.document.report.resource_grade];
                    }""")

                measured_grade = None
                def measure_bytes(candidate, *, force_browser: bool = False):
                    nonlocal plan, measured_once, measured_key, measured_grade
                    key = _layout_key(candidate)
                    if key == measured_key:
                        # Numeric byte metadata cannot change layout. Avoid a
                        # full font/image decode when resolving its fixed point.
                        grade = candidate["report"].get("resource_grade")
                        if measured_grade == grade:
                            return budget_audit[-1]["bytes"]
                        page.evaluate("value => window.reportRuntime.document.report.resource_grade = value", grade)
                        size, measured_grade = serialize_delivery()
                        measured_once = True
                        budget_audit.append({"bytes": size, "grade": deepcopy(candidate["report"].get("resource_grade"))})
                        return size
                    raw = validated_json if validated_json is not None else _validate_public_document(candidate)
                    composed = compose(candidate, raw).encode("utf-8")
                    composed_len = len(composed)
                    grade = candidate.get("report", {}).get("resource_grade") or {}
                    soft_lim = grade.get("soft_limit_bytes")
                    if (
                        not force_browser
                        and isinstance(soft_lim, int)
                        and composed_len > soft_lim
                        and grade.get("supplementary_views", True) is not False
                    ):
                        # Serialized HTML adds #pagePlan and can never be smaller than composed HTML;
                        # skip full Chromium decode/layout on intermediate tiers already guaranteed over limit.
                        budget_audit.append({"bytes": composed_len, "grade": deepcopy(grade), "fast_over_limit": True})
                        return composed_len
                    page.evaluate("window.reportRuntime?.viewer?.destroy();window.reportRuntime?.cardRing?.destroy?.()")
                    # set_content alone retains the old Window and its
                    # event handlers. A fresh document realm avoids stale
                    # ready flags and duplicate print/editor callbacks.
                    _load_composed(page, composed, transfer)
                    page.wait_for_function("window.reportRuntime && (window.reportRuntime.interactiveReady || window.reportRuntime.error)", timeout=180000)
                    error = page.evaluate("window.reportRuntime.error")
                    if error or errors or requests:
                        raise ValueError(error or "Unexpected script or resource request")
                    page.evaluate("window.reportRuntime.waitForImages()")
                    plan = page.evaluate("window.reportRuntime.pagePlan")
                    measured_key = key
                    size, measured_grade = serialize_delivery()
                    measured_once = True
                    budget_audit.append({"bytes":size, "grade":deepcopy(candidate["report"].get("resource_grade"))})
                    return size
                if new_delivery_grade:
                    document = choose_resource_tier(document, measure_bytes=measure_bytes)
                if not measured_once or _layout_key(document) != measured_key:
                    grade = document.get("report", {}).get("resource_grade")
                    if new_delivery_grade and isinstance(grade, dict):
                        from .report_resources import _description
                        soft_lim = int(grade.get("soft_limit_bytes") or 0)
                        large_lim = int(grade.get("large_limit_bytes") or 0)
                        for _ in range(12):
                            note = _description(grade)
                            if note:
                                document["report"]["resource_note"] = note
                            else:
                                document["report"].pop("resource_note", None)
                            exact_size = measure_bytes(document, force_browser=True)
                            expected = (exact_size, exact_size > soft_lim, exact_size > large_lim)
                            old = (grade["delivery_bytes"], grade["over_soft_limit"], grade["large_file"])
                            grade["delivery_bytes"], grade["over_soft_limit"], grade["large_file"] = expected
                            if expected == old:
                                break
                    else:
                        measure_bytes(document, force_browser=True)  # Existing, fixed grade.
                if not plan.get("pages"):
                    raise ValueError("Empty report page plan")
                audit_script = """() => [...document.querySelectorAll('#reportPages>.stage')].map((p,i)=>({
                  page:i+1,kind:p.dataset.pageKind,
                  overflow:(()=>{
                    const rows=[...p.querySelectorAll('.report-body,.issue-card,.card-main')]
                      .filter(e=>e.scrollHeight>e.clientHeight+2)
                      .map(e=>({class:e.className,direction:'vertical',scroll:e.scrollHeight,available:e.clientHeight}));
                    // Text may paint over a neighbouring grid cell without
                    // changing scrollHeight. Check actual line boxes as well.
                    for(const e of p.querySelectorAll('.cv,.cn,.stat3>*,.card-notes,.basis-line,.rt>p')){
                      if(e.closest('.dkc,svg') || !e.getClientRects().length)continue;
                      const bounds=e.getBoundingClientRect(),walker=document.createTreeWalker(e,NodeFilter.SHOW_TEXT);
                      let failed=false;
                      while(walker.nextNode()&&!failed){
                        const node=walker.currentNode;
                        if(!node.textContent.trim())continue;
                        const range=document.createRange();range.selectNodeContents(node);
                        for(const rect of range.getClientRects()){
                          if(rect.width>0&&(rect.left<bounds.left-1.5||rect.right>bounds.right+1.5)){
                            rows.push({class:e.className,direction:'horizontal',available:bounds.width,
                              painted_left:rect.left-bounds.left,painted_right:rect.right-bounds.left,
                              text:node.textContent.slice(0,80)});failed=true;break;
                          }
                        }
                      }
                    }
                    if (p.dataset.pageKind === 'overview') {
                      rows.push(...(""" + _OVERVIEW_OVERLAPS + """)(p));
                    }
                    return rows;
                  })(),
                  small:[...p.querySelectorAll('.rp *')].filter(e=>e.textContent.trim()&&!e.children.length&&getComputedStyle(e).display!=='none'&&(()=>{let fs=parseFloat(getComputedStyle(e).fontSize);if(typeof e.getScreenCTM==='function'){const m=e.getScreenCTM();if(m)fs*=Math.hypot(m.c,m.d);}const scale=e.closest('.rp').getBoundingClientRect().width/1280;return !e.closest('.dkc')&&fs/scale<10.9;})()).map(e=>({class:e.className.baseVal??e.className,size:getComputedStyle(e).fontSize}))
                }))"""
                layout_audit = []
                text_audit = []
                for theme in (False, True):
                    page.evaluate("dark => { window.reportRuntime.setTheme(dark); return window.reportRuntime.waitForImages() }", theme)
                    layout_audit.extend({"theme": "dark" if theme else "light", **row} for row in page.evaluate(audit_script))
                    visible = page.evaluate(VISIBLE_TEXT_SCRIPT)
                    findings = scan_visible_text(visible['text'], allowed_public_labels=[document['report'][key] for key in ('public_id','ruleset_label')])
                    text_audit.append({'theme':'dark' if theme else 'light', 'visible_text':visible,'findings':findings})
                (output_dir / 'visible-text-audit.json').write_text(json.dumps(text_audit,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
                if any(row['findings'] for row in text_audit):
                    raise ValueError('Report-visible text contains internal provenance; see private visible-text-audit.json')
                page.evaluate("window.reportRuntime.setTheme(false)")
                page.locator("#pagePlan").evaluate("(node,value)=>node.textContent=value", _json(plan))
                html_bytes = _delivery_bytes(page, transfer)
                if new_delivery_grade and document["report"]["resource_grade"]["delivery_bytes"] != len(html_bytes):
                    raise ValueError("Report bytes changed after fixed delivery budget measurement")
                # Text-mode newline conversion on Windows would add bytes not
                # present in the measured UTF-8 document.
                html_path.write_bytes(html_bytes)
                plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
                # Both themes use this exact delivery. Publish only after the
                # page plan, bytes, image, text and resource checks have passed.
                if preview_callback is not None and not errors and not requests:
                    if not page.evaluate("window.reportRuntime.error"):
                        preview_callback(html_bytes, plan_path)
                layout_seconds = monotonic() - started - fonts_seconds
                page.emulate_media(media="print")
                print_session = context.new_cdp_session(page)
                def print_pdf(path: Path) -> None:
                    # Base64 avoids Chromium's temporary PDF stream, which is
                    # not readable in some isolated Windows service accounts.
                    result = print_session.send("Page.printToPDF", {"preferCSSPageSize": True, "printBackground": True, "generateTaggedPDF": True, "transferMode": "ReturnAsBase64"})
                    path.write_bytes(base64.b64decode(result["data"], validate=True))
                page.evaluate("window.reportRuntime.preparePrint(false);window.reportRuntime.waitForImages()")
                print_pdf(pdf_path)
                if include_black_pdf:
                    page.evaluate("window.reportRuntime.restoreReading();window.reportRuntime.preparePrint(true);window.reportRuntime.waitForImages()")
                    print_pdf(black_path)
                page.evaluate("window.reportRuntime.restoreReading()")
                verification = {"browser": browser.version, "pages": len(plan["pages"]), "external_requests": requests,
                                "script_errors": errors, "fonts": font_evidence, "warnings": plan.get("warnings", []),
                                "layout_audit": layout_audit,
                                "visible_text_audit": [{"theme":row['theme'],"findings":row['findings']} for row in text_audit],
                                "resources": {"grade":document["report"].get("resource_grade"),"measurements":budget_audit,"html_utf8_bytes":len(html_bytes)},
                                "seconds": {"fonts": fonts_seconds, "layout": layout_seconds, "pdf": monotonic() - started - fonts_seconds - layout_seconds}}
            finally:
                if context is not None:
                    context.close()
        required_paths = [html_path, pdf_path, plan_path] + ([black_path] if include_black_pdf else [])
        for path in required_paths:
            if not path.is_file() or not path.stat().st_size:
                raise ValueError("Incomplete report output")
        verification["outputs"] = {path.name: {"bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in required_paths}
        (output_dir / "render-verification.json").write_text(json.dumps(verification, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result = {"html": html_path, "pdf": pdf_path, "page_plan": plan_path}
        if include_black_pdf:
            result["pdf_black"] = black_path
        return result
    except DFMError:
        raise
    except Exception as exc:
        raise DFMError("report_generation_failed", "The complete fact report could not be rendered.", {"reason": str(exc)}) from exc
