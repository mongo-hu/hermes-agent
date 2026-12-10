"""Private offline Chromium worker for cover-name preflight, not an Agent tool."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import sys
import time


def _escape(text: str) -> str:
    # Text nodes only. Avoid importing stdlib html when this private script's
    # directory also contains the existing reporting/html package.
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def measure(payload: dict) -> dict:
    started = time.perf_counter()
    try:
        import budoux
        parser = budoux.load_default_simplified_chinese_parser()
        tokens = parser.parse(payload["text"])
        if not tokens or "".join(tokens) != payload["text"]:
            return {"error": "word_break_failed"}
    except ImportError:
        return {"error": "word_break_unavailable"}
    except Exception:
        return {"error": "word_break_failed"}
    try:
        from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
    except ImportError:
        return {"error": "chromium_missing"}
    parsed = time.perf_counter()

    fonts = Path(__file__).with_name("assets") / "display_name"
    font_data = base64.b64encode((fonts / "noto-sans-sc-700.woff2").read_bytes()).decode("ascii")
    body_font = base64.b64encode((fonts / "noto-sans-sc-400.woff2").read_bytes()).decode("ascii")
    number_font = base64.b64encode((fonts / "barlow-400.woff2").read_bytes()).decode("ascii")
    title = "<wbr>".join(_escape(token) for token in tokens)
    fields = payload["cover_fields"]
    rows = "".join(
        '<div class="field"><span class="label">' + label + '</span><span class="value'
        + (' number' if key in ("analysis_date", "report_number") else '') + '">'
        + _escape(fields[key]) + "</span></div>"
        for key, label in (("process", "工艺"), ("analysis_date", "分析日期"), ("ruleset", "规则集"), ("report_number", "报告号"))
    )
    markup = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>
    @font-face{{font-family:ReportCover;src:url(data:font/woff2;base64,{font_data}) format('woff2');font-weight:700;font-display:block}}
    @font-face{{font-family:ReportCover;src:url(data:font/woff2;base64,{body_font}) format('woff2');font-weight:400;font-display:block}}
    @font-face{{font-family:ReportNumbers;src:url(data:font/woff2;base64,{number_font}) format('woff2');font-weight:400;font-display:block}}
    *{{box-sizing:border-box}}body{{margin:0;font-family:ReportCover,"Microsoft YaHei","PingFang SC","Noto Sans CJK SC","Segoe UI Symbol","Segoe UI Emoji",sans-serif;font-synthesis:none}}
    #page{{width:1280px;height:720px;padding:32px 56px 24px;font-size:13px;line-height:1.55}}
    #column{{width:537.28px;height:664px;padding:12px 36px 4px 0;display:flex;flex-direction:column}}
    #column>*{{flex:none}}#eyebrow{{font-size:11px;letter-spacing:.18em;font-weight:700}}
    #name{{font-size:48px;line-height:1.18;margin-top:68px;letter-spacing:.01em;font-weight:700;
      word-break:keep-all;overflow-wrap:anywhere;text-wrap:balance}}
    #subtitle{{font-size:15px;margin-top:8px}}
    #fields{{display:grid;grid-template-columns:1fr 1fr;gap:16px 24px;margin-top:44px}}
    .field{{display:flex;flex-direction:column;min-width:0;gap:4px}}.label{{font-size:11px;letter-spacing:.12em}}
    .value{{font-size:14px;overflow-wrap:anywhere}}.number{{font-family:ReportNumbers,ReportCover,"Microsoft YaHei","PingFang SC","Noto Sans CJK SC","Segoe UI Symbol","Segoe UI Emoji",sans-serif;font-variant-numeric:tabular-nums}}
    </style></head><body><div id="page"><div id="column"><div id="eyebrow">DFM 可制造性分析报告</div>
    <div id="name">{title}</div><div id="subtitle">{_escape(fields['subtitle'])}</div><div id="fields">{rows}</div>
    </div></div></body></html>"""
    with sync_playwright() as p:
        launch_started = time.perf_counter()
        try:
            browser = p.chromium.launch(headless=True, timeout=2500)
        except PlaywrightTimeout:
            return {"error": "chromium_timeout"}
        except Exception as exc:
            # Return a stable code only, never a browser path or traceback.
            return {"error": "chromium_missing" if "Executable doesn't exist" in str(exc) else "chromium_launch_failed"}
        launched = time.perf_counter()
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 720}, reduced_motion="reduce", service_workers="block")
            context.route("**/*", lambda route: route.abort())
            page = context.new_page()
            page.set_default_timeout(2000)
            page.set_content(markup, wait_until="domcontentloaded")
            page.evaluate("""() => Promise.race([
              Promise.all([document.fonts.load('700 48px ReportCover'),document.fonts.load('400 14px ReportCover'),document.fonts.load('400 14px ReportNumbers')]).then(()=>document.fonts.ready),
              new Promise((_,reject)=>setTimeout(()=>reject(new Error('font deadline')),1800))
            ])""")
            result = page.evaluate("""() => {
              const name=document.getElementById('name'),column=document.getElementById('column'),last=document.getElementById('fields');
              for(const [size,max] of [[48,6],[36,8]]) {
                name.style.fontSize=size+'px'; name.style.marginTop='68px';
                const height=name.getBoundingClientRect().height;
                const lines=Math.round(height / parseFloat(getComputedStyle(name).lineHeight));
                if(lines>max) continue;
                let overflow=last.getBoundingClientRect().bottom - (column.getBoundingClientRect().bottom - 4);
                const top=Math.max(8,68-Math.max(0,overflow)); name.style.marginTop=top+'px';
                overflow=last.getBoundingClientRect().bottom - (column.getBoundingClientRect().bottom - 4);
                if(overflow<=0.5 && name.scrollWidth<=name.clientWidth+1) return {
                  valid:true,font_size:size,line_count:lines,title_margin_top:top,title_height:height,
                  content_bottom:last.getBoundingClientRect().bottom,column_bottom:column.getBoundingClientRect().bottom-4,
                  field_height:last.getBoundingClientRect().height};
              }
              return {valid:false};
            }""")
            result.update(tokens=tokens, word_break_version="budoux/" + budoux.__version__)
            families = set()
            if payload.get("fallback_characters"):
                # This is diagnostic only. Chromium can select a system font yet
                # show its missing-glyph box; the parent records coverage as
                # unverified rather than promising that every rare glyph exists.
                try:
                    session = context.new_cdp_session(page)
                    session.send("DOM.enable")
                    session.send("CSS.enable")
                    root = session.send("DOM.getDocument")["root"]["nodeId"]
                    for selector in ("#name", "#subtitle", ".value"):
                        for node in session.send("DOM.querySelectorAll", {"nodeId": root, "selector": selector})["nodeIds"]:
                            for font in session.send("CSS.getPlatformFontsForNode", {"nodeId": node})["fonts"]:
                                if not font.get("isCustomFont") and font.get("glyphCount", 0):
                                    families.add(font["familyName"])
                    session.detach()
                except Exception:
                    pass
            finished = time.perf_counter()
            result.update(system_families=sorted(families), timings_ms={
                "imports_and_word_break": round((parsed - started) * 1000, 3),
                "browser_launch": round((launched - launch_started) * 1000, 3),
                "layout_and_font_observation": round((finished - launched) * 1000, 3),
                "worker_total": round((finished - started) * 1000, 3),
            })
            return result
        except PlaywrightTimeout:
            return {"error": "chromium_timeout"}
        except Exception:
            return {"error": "layout_failed"}
        finally:
            browser.close()


if __name__ == "__main__":
    # The sibling reporting/html package must not shadow stdlib html.parser
    # while BudouX is imported in this bounded subprocess.
    if sys.path and Path(sys.path[0]).resolve() == Path(__file__).resolve().parent:
        sys.path.pop(0)
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(measure(json.load(sys.stdin)), ensure_ascii=False, allow_nan=False))
