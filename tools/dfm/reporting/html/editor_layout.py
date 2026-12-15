"""Private offline layout worker. Invoked by editor.py, not an Agent tool."""
from pathlib import Path
from html.parser import HTMLParser
import json
import re
import sys


_SCRIPT_BLOCK = re.compile(r'<script\b[^>]*>.*?</script\s*>', re.IGNORECASE | re.DOTALL)
LAYOUT_PAGE_BATCH_SIZE = 80


class _SlideSlices(HTMLParser):
    """Locate complete slide roots without changing their embedded markup."""
    _VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link',
             'meta', 'param', 'source', 'track', 'wbr'}

    def __init__(self, markup):
        super().__init__(convert_charrefs=False)
        self.markup = markup
        self.offsets = [0]
        for line in markup.splitlines(keepends=True):
            self.offsets.append(self.offsets[-1] + len(line))
        self.stack, self.spans = [], []
        self.active = None

    def _character_position(self):
        line, column = self.getpos()
        return self.offsets[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag in self._VOID:
            return
        self.stack.append(tag)
        if self.active is None and 'slide' in dict(attrs).get('class', '').split():
            self.active = self._character_position(), len(self.stack)

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        if tag not in self.stack:
            return
        position = len(self.stack) - 1 - self.stack[::-1].index(tag)
        if self.active and position + 1 == self.active[1]:
            self.spans.append((self.active[0], self.markup.index('>', self._character_position()) + 1))
            self.active = None
        del self.stack[position:]


def slide_markup(markup):
    parser = _SlideSlices(markup)
    parser.feed(markup)
    parser.close()
    if parser.active or not parser.spans:
        raise ValueError('No complete report pages were found')
    return markup[:parser.spans[0][0]], [markup[a:b] for a, b in parser.spans]


def _append_layout(result, chunk, total):
    offset = len(result['slides'])
    if result['size'] != chunk['size'] or result['styles'] != chunk['styles']:
        raise ValueError('Report page layout changed between chunks')
    for local, slide in enumerate(chunk['slides']):
        index = offset + local
        slide.update(id=f'dfm-page-{index}', dfmPage=index,
                     name='报告封面' if index == 0 else '分析总览' if index == 1
                     else '综合评估' if index == total - 1 else f'问题证据 {index - 1}')
        for child, element in enumerate(slide['elements']):
            record = chunk['records'][element['id']]
            identity = f'dfm-{index}-{child}'
            element.update(id=identity, dfmKey=identity)
            record['baseline'].update(id=identity, dfmKey=identity)
            record['page'] = index
            result['records'][identity] = record
        result['slides'].append(slide)


def layout_markup(markup: str) -> str:
    """Remove executable payloads that do not contribute to fixed page geometry.

    The production source embeds the complete mesh, scalar fields, PDF and
    Three.js runtime inside scripts. Executing those resources in Playwright a
    second time made layout extraction scale with STEP complexity even though
    the extractor only reads the already-materialized slide DOM and CSS.
    """

    return _SCRIPT_BLOCK.sub('', markup)


def extract(source: Path, script: Path, *, page_batch_size=LAYOUT_PAGE_BATCH_SIZE) -> dict:
    from playwright.sync_api import sync_playwright

    prefix, slides = slide_markup(layout_markup(source.read_text(encoding='utf-8')))
    extractor = script.read_text(encoding='utf-8')
    result = None
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context(viewport={'width': 1600, 'height': 1000},
                                          reduced_motion='reduce', service_workers='block')
            # All source assets are embedded by the existing validated renderer.
            # Never fetch links from report prose or arbitrary local files.
            context.route('**/*', lambda route: route.abort())
            # A whole report can exceed Chromium's per-document/protocol budget.
            # Every page is still laid out; only the disposable DOM is bounded.
            for start in range(0, len(slides), page_batch_size):
                page = context.new_page()
                try:
                    page.set_default_timeout(30000)
                    page.set_content(prefix + ''.join(slides[start:start + page_batch_size]) + '</body></html>',
                                     wait_until='domcontentloaded')
                    page.evaluate('document.fonts.ready')
                    page.add_style_tag(content='.slide{zoom:1!important}')
                    chunk = page.evaluate(extractor)
                    if result is None:
                        result = {'styles': chunk['styles'], 'size': chunk['size'], 'slides': [], 'records': {}}
                    _append_layout(result, chunk, len(slides))
                    print(f'DFM editor layout pages={len(result["slides"])}/{len(slides)}', file=sys.stderr, flush=True)
                finally:
                    page.close()
            return result
        finally:
            browser.close()


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    source, script, output = map(Path, sys.argv[1:])
    output.write_text(json.dumps(extract(source, script), ensure_ascii=False, allow_nan=False), encoding='utf-8')
