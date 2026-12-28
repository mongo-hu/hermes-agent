"""Detect engineering provenance accidentally exposed in reader-visible text.

This is a validation gate, not a text cleaner: a failed audit must be fixed at
the public-field projection. PDF QA passes extracted text through the same
rules, including a whitespace-compacted view for broken PDF text runs.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable


RULES = (
    ("source_file", r"(?:[\w\u3400-\u9fff()（） -]+\.)?(?:xlsx?|xlsm|csv|step|stp)(?![a-z0-9_])"),
    ("source_excel", r"excel"),
    ("digest_label", r"sha[-_]?256"),
    ("internal_field", r"(?<![a-z0-9_])[a-z][a-z0-9_]*_id\s*[:=]"),
    ("source_row", r"第\s*\d+\s*行"),
    ("source_cells", r"(?:[\w\u3400-\u9fff()（）]+!)?\$?[A-Z]{1,3}\$?\d+\s*[:：]\s*\$?[A-Z]{1,3}\$?\d+"),
    ("source_cell_reference", r"(?:[\w\u3400-\u9fff()（）]+|'[^'\n]+'|\"[^\"\n]+\")!\$?[A-Z]{1,3}\$?\d+"),
    ("source_version", r"(?<![a-z0-9_])V\d+\.\d+(?:\.\d+)?(?:\s*\(\d+\))?"),
    ("maintenance_date", r"(?:20\d{2}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}\s*日?[^\n。；;]{0,12}(?:确认|维护|(?<!本地)修订|导入|发布)|(?:确认|维护|(?<!本地)修订|导入|源表)[^\n。；;]{0,12}20\d{2}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2})"),
    ("maintenance_record", r"(?:确认问卷|补充裁决|受控修订|维护备注|Excel来源|工作表\s*[:：]|sheet\s*[:=]|row\s*[:=])"),
    ("internal_code", r"(?<![a-z0-9_])(?:RULE|CHECK|CHK|G|F|FEATURE|FACTOR)_[A-Z0-9_]+(?![a-z0-9_])"),
    ("digest_value", r"(?<![0-9a-f])[0-9a-f]{32,128}(?![0-9a-f])"),
    ("internal_path", r"(?:(?<![a-z0-9_])[A-Z]:[\\/]|file://|\\\\[A-Za-z0-9_.-]+\\|/(?:Users|home|workspace|artifacts)/)"),
    ("debug_output", r"(?:Traceback\s*\(most recent call last\)|artifact_id|evaluation_id|plan_snapshot|report_input\.json)"),
)
COMPILED = [(name, re.compile(pattern, re.IGNORECASE)) for name, pattern in RULES]


def _normal(text: str) -> str:
    # Removing PDF's discretionary separators must not remove engineering
    # punctuation, numbers, or signs. Only the matching view is normalized.
    return unicodedata.normalize("NFKC", text).replace("\u00ad", "").replace("\u200b", "")


def scan_visible_text(text: str, *, allowed_public_labels: Iterable[str] = ()) -> list[dict[str, str]]:
    """Return findings; only version matches within fixed public labels are exempt.

    The caller supplies frozen report number and ruleset display label, not
    arbitrary rule text. Every other rule scans the complete original label as
    well, so a filename, internal ID, or maintenance record in a Snapshot label
    cannot bypass this gate. No content is modified for rendering.
    """
    normalized = _normal(text)
    views = [("text", normalized), ("pdf_joined", re.sub(r"\s+", "", normalized))]
    labels = {_normal(label) for label in allowed_public_labels if label}
    findings: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for view, value in views:
        public_spans: list[tuple[int, int]] = []
        for label in labels:
            label = re.sub(r"\s+", "", label)
            if label:
                # PDF glyph runs may split any part of the exact public label.
                # Match its span without suppressing the text inside that span.
                label_pattern = r"\s*".join(re.escape(char) for char in label)
                public_spans.extend((match.start(), match.end())
                                    for match in re.finditer(label_pattern, value))
        for rule, pattern in COMPILED:
            for match in pattern.finditer(value):
                if rule == "source_version" and any(
                    start <= match.start() and match.end() <= end
                    for start, end in public_spans
                ):
                    continue
                needle = match.group()
                if rule == "digest_value" and view == "pdf_joined" and needle.isdigit():
                    # Consecutive numeric callout badges (e.g. >=16 two-digit SVG
                    # issue numbers "01\n02\n...") concatenate into >=32 pure digits
                    # when whitespace is stripped; real hex digests still trigger
                    # via a-f letters, and contiguous digits in raw text still trigger.
                    continue
                identity = (rule, re.sub(r"\s+", "", needle).lower())
                if identity in seen:
                    continue
                seen.add(identity)
                findings.append({"rule": rule, "match": needle, "view": view,
                                 "context": value[max(0, match.start()-60):match.end()+80]})
    return findings


# DOM textContent would include hidden engineering JSON; innerText alone omits
# SVG labels. Walk in rendered order (including generated prefixes/suffixes),
# and collect reader-accessible control labels and hover hints. Offscreen pages
# count; payload scripts, hidden controls and password values do not. Local SVG
# references are followed only from a displayed <use>, never by scanning defs.
VISIBLE_TEXT_SCRIPT = r"""() => {
  // Snapshot only this scan. Themes, edits and print mode can all change visibility.
  const blockedState = new WeakMap();
  const firstSummary = details => [...details.children].find(child=>child.tagName==='SUMMARY');
  const blocked = element => {
    if (!element) return true;
    if (blockedState.has(element)) return blockedState.get(element);
    const parent=element.parentElement;
    let hidden=element.matches('script,style,template,noscript') ||
      Boolean(parent && blocked(parent)) ||
      Boolean(parent && parent.tagName==='DETAILS' && !parent.open && firstSummary(parent)!==element) ||
      Boolean(element.tagName==='DETAILS' && !element.open && !firstSummary(element));
    if (!hidden) {
      const style=getComputedStyle(element);
      hidden=style.display==='none' || Number(style.opacity)===0 || style.contentVisibility==='hidden';
    }
    blockedState.set(element,hidden);
    return hidden;
  };
  const visible = element => {
    if (!element.getClientRects().length) return false;
    // Visibility is inherited but a child can explicitly restore visibility.
    const style=getComputedStyle(element);
    return style.visibility!=='hidden' && style.visibility!=='collapse';
  };
  const blocks=[];
  const stageNumbers = new Map([...document.querySelectorAll('#reportPages>.stage')].map((e,i)=>[e,i+1]));
  const record = (element,text,tag) => {
    if (text===undefined || text===null) return;
    text=String(text);
    if (!text || !text.trim()) return;
    const stage=element.closest('[data-page-kind],.stage');
    blocks.push({text, page:stage?.dataset.pageNumber ||
      (stageNumbers.get(stage) || 0),
      tag:tag || element.tagName.toLowerCase()});
  };
  const pseudoText = (element,pseudo) => {
    const style=getComputedStyle(element,pseudo),value=style.content;
    if (style.display==='none' || style.visibility==='hidden' ||
        style.visibility==='collapse' || Number(style.opacity)===0 ||
        !value || value==='none' || value==='normal' || value.startsWith('url(')) return;
    const parts=value.match(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'/g) || [];
    const text=parts.map(part=>part.slice(1,-1).replace(/\\([0-9a-f]{1,6})\s?|\\([^\r\n])/gi,
      (_,hex,char)=>hex?String.fromCodePoint(parseInt(hex,16)):char)).join('');
    record(element,text,pseudo);
  };
  const referencedText = (use,seen=new Set(),owner=use) => {
    const href=use.getAttribute('href') || use.getAttribute('xlink:href') || '';
    if (!href.startsWith('#') || seen.has(href)) return;
    const root=document.getElementById(href.slice(1));
    if (!root) return;
    const nextSeen=new Set(seen);nextSeen.add(href);
    const visitReference = node => {
      if (node.nodeType!==1 || node.matches('script,style,template,desc,title')) return;
      const style=getComputedStyle(node);
      if (style.display==='none' || Number(style.opacity)===0) return;
      if (node.tagName.toLowerCase()==='use') { referencedText(node,nextSeen,owner);return; }
      for (const child of node.childNodes) {
        if (child.nodeType===1) visitReference(child);
        else if (child.nodeType===3 && ['text','tspan','textPath'].includes(node.localName) &&
                 style.visibility!=='hidden' && style.visibility!=='collapse')
          record(owner,child.textContent,'svg-use');
      }
    };
    visitReference(root);
  };
  const visit = element => {
    if (blocked(element)) return;
    const shown=visible(element);
    if (shown) {
      pseudoText(element,'::before');
      if (element.title) record(element,element.title,'title');
      if (element.matches('input,textarea')) {
        if (element.value && element.type!=='password') record(element,element.value,element.localName);
        else if (!element.value && element.placeholder) record(element,element.placeholder,'placeholder');
      }
      if (element.matches('select')) {
        // The displayed label may differ from the private option value. The
        // dropdown can expose every non-hidden option without changing data.
        for (const option of element.options) {
          const style=getComputedStyle(option);
          if (!option.hidden && !blocked(option) && style.display!=='none' &&
              style.visibility!=='hidden' && style.visibility!=='collapse')
            record(element,option.label || option.text,'option-label');
        }
      }
      if (element.matches('img') && element.complete && !element.naturalWidth)
        record(element,element.alt,'image-alt');
      if (element.localName==='use') referencedText(element);
    }
    // Form values are captured above; stale textarea children and hidden option
    // text must not be treated as the currently displayed control value.
    if (!element.matches('input,textarea,select')) {
      for (const child of element.childNodes) {
        if (child.nodeType===1) visit(child);
        else if (shown && child.nodeType===3) record(element,child.textContent);
      }
    }
    if (shown) pseudoText(element,'::after');
  };
  visit(document.body);
  return {blocks, text:blocks.map(row=>row.text).join('\n')};
}"""
