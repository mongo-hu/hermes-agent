"""Audit actual rendered HTML and exported PDFs, without modifying reports.

Input JSON: {reports: [{label, html, pdfs: {white, black}, public_labels: []}]}.
The public labels are fixed report identity and Snapshot label. Only their
version matches are exempt; source/maintenance markers are always scanned.
They must never be populated from arbitrary explanation or citation text.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz
from playwright.sync_api import sync_playwright

from tools.dfm.reporting.report_text_audit import RULES, VISIBLE_TEXT_SCRIPT, scan_visible_text


def identity(path):
    path = Path(path).resolve()
    raw = path.read_bytes()
    return {"path": str(path), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def scan_pages(pages, labels):
    result = []
    for number, value in sorted(pages.items()):
        findings = scan_visible_text(value, allowed_public_labels=labels)
        result.append({"page": number, "characters": len(value), "findings": findings})
    return result


def validate_manifest(manifest):
    reports = manifest.get("reports")
    if not isinstance(reports, list) or not reports:
        raise ValueError("Text audit requires at least one report")
    for report in reports:
        if not isinstance(report, dict) or not report.get("html"):
            raise ValueError("Every report requires an HTML artifact")
        pdfs = report.get("pdfs")
        if not isinstance(pdfs, dict) or not all(pdfs.get(theme) for theme in ("white", "black")):
            raise ValueError("Every report requires actual white and black PDF artifacts")
        if not isinstance(report.get("public_labels"), list) or not all(
            isinstance(label, str) for label in report["public_labels"]
        ):
            raise ValueError("Public labels must be an explicit list of fixed identity strings")


def require_text_pages(pages, surface):
    if not pages or any(not value.strip() for value in pages.values()):
        raise ValueError(f"{surface}: missing or empty extracted page text; cannot certify no leakage")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    validate_manifest(manifest)
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        version = browser.version
        try:
            for index, report in enumerate(manifest["reports"], 1):
                labels = report["public_labels"]
                folder = args.output / f"{index:02d}"
                folder.mkdir()
                network = []
                errors = []
                context = browser.new_context(viewport={"width": 1280, "height": 720},
                                              reduced_motion="reduce", service_workers="block")
                def handle(route):
                    if route.request.url.startswith(("file:", "data:", "blob:")):
                        route.continue_()
                    else:
                        network.append(route.request.url)
                        route.abort()
                context.route("**/*", handle)
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                record = {"label": report["label"], "html": identity(report["html"]),
                          "public_labels": labels, "surfaces": [], "external_requests": network,
                          "page_errors": errors}
                try:
                    page.goto(Path(report["html"]).resolve().as_uri(), wait_until="load", timeout=120000)
                    page.wait_for_function("window.reportRuntime?.ready || window.reportRuntime?.error", timeout=180000)
                    error = page.evaluate("window.reportRuntime.error || null")
                    if error:
                        raise RuntimeError(str(error))
                    page_count = page.locator("#reportPages > .stage").count()
                    if not page_count:
                        raise ValueError("HTML has no report pages to audit")
                    for theme in ("white", "black"):
                        page.evaluate("theme => window.reportRuntime.setTheme(theme === 'black')", theme)
                        page.evaluate("async()=>{await document.fonts.ready; await Promise.all([...document.images].map(i=>i.decode().catch(()=>{}))); await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));}")
                        captured = page.evaluate(VISIBLE_TEXT_SCRIPT)
                        save(folder / f"html-{theme}-visible-blocks.json", captured)
                        pages = defaultdict(list)
                        for block in captured["blocks"]:
                            pages[int(block["page"])].append(block["text"])
                        joined = {number: "\n".join(texts) for number, texts in pages.items()}
                        require_text_pages({number: joined.get(number, "")
                                            for number in range(1, page_count + 1)}, f"html-{theme}")
                        (folder / f"html-{theme}-visible-text.txt").write_text(captured["text"], encoding="utf-8")
                        record["surfaces"].append({"surface": f"html-{theme}",
                            "pages": scan_pages(joined, labels), "blocks": len(captured["blocks"]),
                            "svg_text_blocks": sum(row["tag"] in {"text", "tspan"} for row in captured["blocks"])})
                finally:
                    context.close()
                for theme, pdf_path in report["pdfs"].items():
                    pdf = fitz.open(pdf_path)
                    try:
                        texts = {i + 1: item.get_text("text", sort=True) for i, item in enumerate(pdf)}
                        require_text_pages(texts, f"pdf-{theme}")
                        if len(texts) != page_count:
                            raise ValueError(f"pdf-{theme}: page count differs from the rendered HTML")
                        fonts = sorted({tuple(font[:6]) for item in pdf for font in item.get_fonts(full=True)}, key=str)
                        (folder / f"pdf-{theme}-visible-text.txt").write_text(
                            "\n".join(f"--- page {number} ---\n{text}" for number, text in texts.items()), encoding="utf-8")
                        record["surfaces"].append({"surface": f"pdf-{theme}", "file": identity(pdf_path),
                            "pages": scan_pages(texts, labels), "fonts": fonts,
                            "type3_count": sum(font[2] == "Type3" for font in fonts),
                            "page_sizes_pt": sorted({tuple(item.rect) for item in pdf})})
                    finally:
                        pdf.close()
                record["findings"] = sum(len(item["findings"]) for surface in record["surfaces"] for item in surface["pages"])
                record["passed"] = not record["findings"] and not network and not errors
                rows.append(record)
                save(folder / "result.json", record)
        finally:
            browser.close()
    result = {"passed": all(row["passed"] for row in rows), "manifest": identity(args.manifest),
              "browser_version": version, "rules": dict(RULES), "reports": rows,
              "scope": "All currently rendered report pages in both themes: text nodes, local SVG-use labels, generated CSS text in DOM order, control display labels/placeholders and available title hints; every nonempty extracted page of both actual PDFs. This does not certify unopened dynamic interaction states or text baked into raster images/vector outlines; those require separate state-driven and resource-derivation evidence."}
    save(args.output / "visible-text-audit.json", result)
    lines = ["报告可见文字泄漏扫描", "", "扫描对象：实际HTML的白黑主题可见文字（含SVG、CSS文本、可见控件）及实际白黑PDF每页文字。", ""]
    for row in rows:
        lines.append(f"{row['label']}：{'通过' if row['passed'] else '不通过'}；命中 {row['findings']} 处（不同载体分别记录）。")
        for surface in row["surfaces"]:
            failed = [p for p in surface["pages"] if p["findings"]]
            lines.append(f"  {surface['surface']}：扫描 {len(surface['pages'])} 页/区域；命中页 {[p['page'] for p in failed]}")
    lines += ["", "详细命中及上下文见visible-text-audit.json；这些扫描证据不嵌入工程报告。", "白名单仅豁免已固定公开标签中的版本匹配；标签内外的来源、文件名、内部字段和维护记录仍全部扫描。"]
    lines += ["范围边界：已扫描白黑主题当前挂载的全部报告页、可展开选择项文字和可用悬停提示；尚未打开的动态交互状态、栅格图或向量轮廓中的文字须另有状态验证与资源派生证据。PDF空白提取页或页数不符不会判为通过。"]
    (args.output / "泄漏扫描结果.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"passed": result["passed"], "reports": len(rows), "findings": sum(row["findings"] for row in rows)}, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
