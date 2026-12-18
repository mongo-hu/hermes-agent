from pathlib import Path

import pytest

from tools.dfm.reporting.html.editor import RUNTIME_DIR, validate_layout
from tools.dfm.reporting.html.editor_layout import extract, layout_markup, slide_markup


def test_slide_slices_preserve_nested_markup_void_elements_and_escaped_text():
    pages = ['<div id="cover" class="slide cover"><div><img src="data:a,b"><br>A &lt; B</div></div>',
             '<section class="slide finding"><div class="not-slide"><input value="x"></div></section>']
    prefix = '<!doctype html><html><head><style>.slide{width:100px}</style></head><body><nav></nav>'
    markup = prefix + '<script>const ignored="<div class=slide>";</script>' + ''.join(pages) + '</body></html>'
    head, actual = slide_markup(layout_markup(markup))
    assert head == prefix
    assert actual == pages
    with pytest.raises(ValueError, match='complete report pages'):
        slide_markup('<html><body><div class="slide">unclosed')


def test_chunked_browser_layout_keeps_every_page_record_and_geometry(tmp_path):
    pytest.importorskip('playwright.sync_api')
    source = tmp_path / 'report.html'
    source.write_text('''<!doctype html><html><head><style>
        body{margin:0}.slide{position:relative;width:1280px;height:720px;background:white}
        .element{position:absolute;left:25px;top:45px;width:300px;height:60px}
        </style></head><body>''' + ''.join(
            f'<div class="slide"><div class="element text-box">页面 {i}<b>文字</b></div></div>'
            for i in range(7)) + '</body></html>', encoding='utf-8')
    script = RUNTIME_DIR / 'extract.js'
    single = extract(source, script, page_batch_size=100)
    chunked = extract(source, script, page_batch_size=2)
    assert chunked == single
    validate_layout(chunked)
    assert [page['dfmPage'] for page in chunked['slides']] == list(range(7))
    assert chunked['slides'][3]['name'] == '问题证据 2'
    assert chunked['slides'][-1]['name'] == '综合评估'
    assert set(chunked['records']) == {f'dfm-{i}-0' for i in range(7)}
    assert chunked['records']['dfm-6-0']['page'] == 6
    assert chunked['records']['dfm-6-0']['baseline']['id'] == 'dfm-6-0'
