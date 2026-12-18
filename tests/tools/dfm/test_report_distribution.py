"""Real Chromium checks for transient distribution views, independent of live profiles."""
from copy import deepcopy
from pathlib import Path

import pytest

from tests.tools.dfm.test_fact_document import _seal, fact_input
from tests.tools.dfm.test_report_input import report_case
from tools.dfm.reporting.fact_document import project_fact_document

ASSETS = Path(__file__).resolve().parents[3] / "tools/dfm/reporting/assets/report"


def model(values, *, lower=0, upper=100, decimals=1, unit="°", thresholds=(50,)):
    return {"kind": "range", "axis": {"min": lower, "max": upper, "unit": unit, "display_decimals": decimals},
            "thresholds": [{"value": v} for v in thresholds], "bands": [{"from": thresholds[0], "to": None}],
            "points": [{"state": "fail", "value": v, "issue_number": i + 1} for i, v in enumerate(values)]}


@pytest.fixture
def page(tmp_path):
    from playwright.sync_api import sync_playwright
    html = """<!doctype html><meta charset="utf-8"><style>
      :root{--u:1px;--num:Arial;--sans:Arial;--chart-mark:#17202a;--chart-axis:#acb4be;
        --chart-band-soft:#d4dce8;--chart-limit:#59636f;--chart-tick:#59636f;--chart-tick-soft:#8993a0;
        --chart-dot-pass:#a9b3bf;--rule:#cfd6de;--accent:#1f4e8c;--page:#fff;--ink2:#55606c}
      body{margin:0;height:2000px}#reportPages{margin:50px;width:600px}svg.dp{width:504px;display:block}
      .cp{display:inline-block;margin:5px}.issue-card{height:50px}
      </style><main id="reportPages"><section data-page-kind="category"><div data-check-block="1:0" id="charts"></div></section>
      <section data-page-kind="issues" id="report-page-2"><div data-issue="1" class="issue-card">问题01</div>
      <div data-issue="2" class="issue-card">问题02</div></section></main>"""
    for name in ("report_viewer.css", "distribution.css"):
        html += "<style>" + (ASSETS / name).read_text(encoding="utf8") + "</style>"
    for name in ("distribution.js", "report_viewer.js"):
        html += "<script>" + (ASSETS / name).read_text(encoding="utf8") + "</script>"
    runtime = (ASSETS / "runtime.js").read_text(encoding="utf8")
    chart = runtime[runtime.index("  function chart("):runtime.index("  function countLabel(")]
    html += """<script>(()=>{
      const arr=v=>Array.isArray(v)?v:[],finite=Number.isFinite,num=n=>String(n).padStart(2,'0');
      const issueByNumber=n=>(window.chartIssues||[]).find(issue=>issue.number===n);
      const E=(tag,cls,text)=>{const e=document.createElement(tag);e.className=cls||'';if(text!==undefined)e.textContent=text;return e;};
      const append=(node,...children)=>{node.append(...children);return node;};
      """ + chart + """
      window.mountRuntime=model=>{const svg=chart(model,true);document.querySelector('#charts').append(svg);return svg;};
      })();</script>"""
    html += """<script>
      window.mount=(model,height=82)=>{
        const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.classList.add('dp');
        svg.setAttribute('viewBox',`0 0 504 ${height}`);svg.dataset.dpHeight=String(height);
        // Initial <=12-point geometry normally comes from the approved runtime chart component.
        svg.innerHTML=model.points.filter(p=>p.state==='fail').map(p=>`<g class="dot f" data-p="${p.issue_number}"><circle cx="${12+(p.value-model.axis.min)/(model.axis.max-model.axis.min)*480}" cy="40" r="9.5"/><text>${p.issue_number}</text></g>`).join('');
        svg.innerHTML+=model.points.filter(p=>p.state==='pass').map(p=>`<circle class="dot p" cx="${12+(p.value-model.axis.min)/(model.axis.max-model.axis.min)*480}" cy="40" r="4.6"/>`).join('');
        document.querySelector('#charts').append(svg);DFMReportDistribution.mount(svg,model);return svg;
      };
      window.wheelAt=(selector,dy,dx=0,ctrl=false)=>{
        const n=document.querySelector(selector),r=n.getBoundingClientRect();
        const e=new WheelEvent('wheel',{bubbles:true,cancelable:true,deltaY:dy,deltaX:dx,ctrlKey:ctrl,clientX:r.left+r.width/2,clientY:r.top+30});
        n.dispatchEvent(e);return e.defaultPrevented;
      };
      </script>"""
    path = tmp_path / "distribution.html"
    path.write_text(html, encoding="utf8")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        tab = browser.new_page(viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
        errors = []
        tab.on("pageerror", lambda e: errors.append(str(e)))
        tab.goto(path.as_uri())
        yield tab
        assert not errors
        browser.close()


def mount(page, data, height=82):
    page.evaluate("([data,height])=>{window.input=data;window.before=JSON.stringify(data);window.svg=mount(data,height)}", [data, height])


def test_dense_bins_use_rounded_values_and_split_at_requirement_not_screen_distance(page):
    data = model([89.9999] * 7 + [90] * 6 + [90.1] * 4, lower=0, upper=100, thresholds=(90,))
    mount(page, data)
    assert page.locator(".distribution-bar").count() == 2
    marks = page.locator(".distribution-mark").evaluate_all("ns=>ns.map(n=>({ids:n.dataset.p,tip:n.dataset.distributionTip,x:Number(n.firstChild.getAttribute('x')),width:Number(n.firstChild.getAttribute('width'))}))")
    assert len(marks[0]["ids"].split()) == 13
    assert "都是\u00a090°" in marks[0]["tip"]
    assert "90.1" in marks[1]["tip"]
    assert marks[0]["x"] + marks[0]["width"] < marks[1]["x"]
    # Adjacent labels collide, so only the larger count is printed.
    assert page.locator(".distribution-count").all_text_contents() == ["×13"]
    assert page.evaluate("JSON.stringify(input)===before")
    assert page.evaluate("Number(svg.dataset.distributionStep)") == 5


def test_projected_dense_distribution_hides_labels_but_keeps_selection_and_zoom_identity(page, fact_input):
    source = deepcopy(fact_input["evaluations"]["evaluations"][1])
    fact_input["evaluations"]["evaluations"] = []
    fact_input["evaluations"]["provenance"] = {}
    for index in range(13):
        row = deepcopy(source)
        row["evaluation_id"] = f"evaluation.repeat.{index:02d}"
        row["actual"] = 2 + index * .05
        fact_input["evaluations"]["evaluations"].append(row)
        fact_input["evaluations"]["provenance"][row["evaluation_id"]] = {"binding_id": "binding.1"}
    doc = project_fact_document(_seal(fact_input)).document
    graph = doc["categories"][0]["checks"][0]["distribution"]
    assert {point["issue_number"] for point in graph["points"]} == set(range(1, 14))
    mount(page, graph)
    assert page.locator("svg").get_attribute("data-distribution-mode") == "bars"
    assert page.locator(".distribution-point-label").count() == 0
    members = page.locator(".distribution-mark").evaluate_all("ns=>ns.flatMap(n=>n.dataset.p.split(/\\s+/).map(Number))")
    assert set(members) == set(range(1, 14))
    page.evaluate("svg._distribution.target(1.99,.22)")
    assert page.locator("svg").get_attribute("data-distribution-mode") == "points"
    assert page.locator(".distribution-point-label").all_text_contents() == ["01", "02", "03", "04", "05"]
    assert page.evaluate("JSON.stringify(input)===before")


def test_zoom_visible_small_batch_numbers_and_grouped_identical_value(page):
    mount(page, model([10] * 6 + [60 + i for i in range(14)]))
    page.evaluate("svg._distribution.target(8,5)")
    assert page.locator("svg").get_attribute("data-distribution-mode") == "points"
    assert page.locator(".distribution-point-label").all_text_contents() == ["×6"]
    assert page.locator(".distribution-mark").get_attribute("data-p") == "1 2 3 4 5 6"
    assert "另\u00a014\u00a0处" in page.locator(".distribution-edge").text_content()
    page.evaluate("svg._distribution.target(59,5)")
    assert page.locator(".distribution-point-label").all_text_contents() == ["07", "08", "09", "10", "11"]
    assert page.locator("svg").get_attribute("viewBox").endswith(" 82")


def test_zoom_limits_pan_and_no_visible_fail_keeps_facts(page):
    mount(page, model(list(range(20)), decimals=2, unit="", thresholds=(50,)))
    page.evaluate("svg._distribution.target(49,0.001)")
    assert page.evaluate("svg._distribution.state.hi-svg._distribution.state.lo") == pytest.approx(.16)
    assert "这一段没有未通过" in page.locator(".distribution-empty").text_content()
    assert "界限" in page.locator(".distribution-edge").all_text_contents()[-1]
    page.evaluate("svg._distribution.target(-999,10)")
    assert page.evaluate("svg._distribution.state.lo") == 0
    page.evaluate("svg._distribution.target(999,10)")
    assert page.evaluate("svg._distribution.state.hi") == 100
    assert page.evaluate("JSON.stringify(input)===before")


def test_wheel_sequence_owner_stays_with_page_or_chart(page):
    mount(page, model(list(range(20))))
    assert not page.evaluate("wheelAt('body',100)")
    assert not page.evaluate("wheelAt('svg',-100)")
    assert page.evaluate("svg._distribution.state.hi-svg._distribution.state.lo") == 100
    page.wait_for_timeout(310)
    assert not page.evaluate("wheelAt('svg',100)")  # Full view downward scroll belongs to the page.
    page.wait_for_timeout(310)
    assert page.evaluate("wheelAt('svg',-100)")
    first = page.evaluate("svg._distribution.state.hi-svg._distribution.state.lo")
    assert 100 / 1.8 <= first <= 100 / 1.3
    assert page.evaluate("wheelAt('body',-100)")  # Owner is held even after pointer leaves.
    assert page.evaluate("svg._distribution.state.hi-svg._distribution.state.lo") < first
    page.wait_for_timeout(310)
    assert not page.evaluate("wheelAt('body',-100)")


def test_multirow_same_unit_axes_and_zoom_stay_aligned(page):
    page.evaluate("ds=>ds.forEach(d=>mount(d))", [model([3], upper=10, thresholds=(5,)), model([80] * 13, lower=20, upper=100)])
    page.evaluate("DFMReportDistribution.link(document.querySelector('#charts'))")
    assert page.locator("svg").evaluate_all("ns=>ns.map(n=>[n._distribution.state.fullLo,n._distribution.state.fullHi])") == [[0, 100], [0, 100]]
    page.evaluate("document.querySelector('svg')._distribution.target(40,20)")
    assert page.locator("svg").evaluate_all("ns=>ns.map(n=>[n._distribution.state.lo,n._distribution.state.hi])") == [[40, 60], [40, 60]]
    page.evaluate("DFMReportDistribution.resetAll()")
    assert page.locator("svg").evaluate_all("ns=>ns.map(n=>[n._distribution.state.lo,n._distribution.state.hi])") == [[0, 100], [0, 100]]


def test_small_distribution_zooms_pinch_and_horizontal_pan_keep_owner(page):
    mount(page, model([20, 40, 60]))
    assert page.locator('.distribution-bar').count() == 0
    assert not page.evaluate("wheelAt('svg',0,100)")
    page.wait_for_timeout(310)
    assert page.evaluate("wheelAt('svg',-30,0,true)")
    first = page.evaluate("svg._distribution.state.lo")
    assert first > 0
    assert page.evaluate("wheelAt('svg',0,50)")
    assert page.evaluate("svg._distribution.state.lo") > first
    page.evaluate("DFMReportDistribution.resetAll()")
    assert page.locator('.distribution-control.hint').count() == 0


def test_pass_dots_do_not_dilute_fail_bars_and_tooltip_survives_small_chart_resize(page):
    dense = model([10] * 13)
    dense['points'] += [{'value': 80, 'state': 'pass', 'part_name': '主体壁'}] * 100
    mount(page, dense)
    assert page.locator('.distribution-bar').count() == 1
    assert page.locator('.distribution-count').all_text_contents() == ['×13']
    assert page.locator('.dot.p').count() == 1
    assert page.locator('.dot.p').get_attribute('data-pass-count') == '100'
    assert page.locator('.dot.p').get_attribute('data-pass-tip') == '通过\u00a0100\u00a0处；显示值\u00a080°'
    small = model([20])
    small['points'].append({'value': 80, 'state': 'pass', 'part_name': '主体壁'})
    page.evaluate('d=>{window.small=mount(d);small._distribution.resize(600)}', small)
    assert page.locator('svg').last.locator('.dot.p').get_attribute('data-pass-tip') == '主体壁\u00a080°\u00a0通过'


def passing_rib_distribution():
    # Same rounded-value counts as the reviewed 32-pass/74-fail rib-ratio chart;
    # synthetic values avoid bringing any project or analysis data into tests.
    data = model([.4] * 74, lower=.11953913073043518, upper=3.108274128259912,
                 decimals=2, unit="", thresholds=(.5, .6))
    values = [.501 + i * .0001 for i in range(16)] + [.551 + i * .0001 for i in range(6)]
    values += [.5552, .5553] + [.582 + i * .0001 for i in range(8)]
    data['points'] += [{'value': v, 'state': 'pass', 'part_name': f'加强筋 {i + 1}'}
                       for i, v in enumerate(values)]
    return data


def pass_dot_counts(page):
    return page.locator('.dot.p').evaluate_all('ns=>ns.map(n=>Number(n.dataset.passCount))')


def test_aggregated_pass_dots_account_for_every_pass_across_zoom_pan_and_resize(page):
    data = passing_rib_distribution()
    mount(page, data)
    original = page.locator('.dot.p').evaluate_all("ns=>ns.map(n=>[n.getAttribute('cx'),n.getAttribute('cy'),n.getAttribute('r')])")
    assert pass_dot_counts(page) == [16, 8, 8]
    assert page.locator('.dot.p').all_text_contents() == ['', '', '']
    assert page.locator('.dot.p').evaluate_all('ns=>ns.map(n=>n.dataset.passTip)') == [
        '通过\u00a016\u00a0处；显示值\u00a00.50',
        '通过\u00a08\u00a0处；显示值\u00a00.55–0.56',
        '通过\u00a08\u00a0处；显示值\u00a00.58',
    ]
    height = page.locator('svg').bounding_box()['height']
    page.evaluate('svg._distribution.target(.49,.16)')
    assert pass_dot_counts(page) == [16, 6, 2, 8]
    for width in (200, 960, 504):
        page.evaluate('w=>svg._distribution.resize(w)', width)
        assert sum(pass_dot_counts(page)) == 32
    page.evaluate('svg._distribution.target(.54,.16)')
    assert sum(pass_dot_counts(page)) == 16
    page.evaluate('svg._distribution.target(.70,.16)')
    assert pass_dot_counts(page) == []
    page.evaluate('DFMReportDistribution.resetAll()')
    assert pass_dot_counts(page) == [16, 8, 8]
    assert page.locator('.dot.p').evaluate_all("ns=>ns.map(n=>[n.getAttribute('cx'),n.getAttribute('cy'),n.getAttribute('r')])") == original
    assert page.locator('svg').bounding_box()['height'] == height
    assert page.evaluate('JSON.stringify(input)===before')


def test_legacy_pass_dots_keep_individual_tips_geometry_and_counts(page):
    data = model([20])
    data['points'] += [{'value': v, 'state': 'pass', 'part_name': f'主体壁 {i + 1}'}
                       for i, v in enumerate((80, 80, 90))]
    mount(page, data)
    original = page.locator('.dot.p').evaluate_all("ns=>ns.map(n=>[n.getAttribute('cx'),n.getAttribute('cy'),n.getAttribute('r')])")
    assert pass_dot_counts(page) == [1, 1, 1]
    assert page.locator('.dot.p').evaluate_all('ns=>ns.map(n=>n.dataset.passTip)') == [
        '主体壁 1\u00a080°\u00a0通过', '主体壁 2\u00a080°\u00a0通过',
        '主体壁 3\u00a090°\u00a0通过',
    ]
    page.evaluate('svg._distribution.target(75,20)')
    assert pass_dot_counts(page) == [2, 1]
    page.evaluate('svg._distribution.resize(960);DFMReportDistribution.resetAll();svg._distribution.resize(504)')
    assert pass_dot_counts(page) == [1, 1, 1]
    assert page.locator('.dot.p').evaluate_all("ns=>ns.map(n=>[n.getAttribute('cx'),n.getAttribute('cy'),n.getAttribute('r')])") == original
    assert page.evaluate('JSON.stringify(input)===before')


@pytest.mark.parametrize("fail_value,width,height", [(.4,504,82), (.47,439.2,68)])
def test_aggregated_pass_on_threshold_has_real_mouse_tip_without_failure_navigation(page, fail_value, width, height):
    data = passing_rib_distribution()
    for point in data['points']:
        if point['state'] == 'fail':
            point['value'] = fail_value
    mount(page, data, height)
    page.evaluate('w=>svg._distribution.resize(w)', width)
    page.evaluate("""()=>{
      const numbers=Array.from({length:74},(_,i)=>i+1);
      const D={report:{display_name:'构造件'},issues:numbers.map(number=>({number,primary_category_number:1,category_numbers:[1]})),
        categories:[{number:1,name:'壁厚',checks:[{issue_numbers:numbers,distribution:input}]}],evidence:[],viewer:{models:[],views:[]}};
      window.viewer=ReportViewer.install({document:D,host:document.querySelector('#reportPages'),getPagePlan:()=>({issue_pages:{1:2},pages:[]})});
      window.scrolls=[];Element.prototype.scrollIntoView=function(){scrolls.push(this.dataset.issue)};
    }""")
    dot = page.locator('.dot.p').first
    # The 0.50 pass dot is directly under the requirement line, which is drawn
    # later in the SVG. Real hover must reach the dot instead of that decoration.
    assert dot.evaluate("n=>[...n.ownerSVGElement.querySelectorAll('line')].some(l=>l.getAttribute('x1')===n.getAttribute('cx')&&l.getAttribute('stroke')==='var(--chart-limit)')")
    if fail_value == .47:
        # At the real chart width, the adjacent 0.47 bar's transparent hit box
        # covers the 0.50 pass dot. The visible pass dot must win hit testing.
        assert dot.evaluate("""n=>[...n.ownerSVGElement.querySelectorAll('.distribution-mark rect[fill="transparent"]')].some(r=>{
          const x=Number(r.getAttribute('x')),y=Number(r.getAttribute('y'));
          return x<Number(n.getAttribute('cx'))&&x+Number(r.getAttribute('width'))>Number(n.getAttribute('cx'))
            &&y<Number(n.getAttribute('cy'))&&y+Number(r.getAttribute('height'))>Number(n.getAttribute('cy'));
        })""")
    assert sum(pass_dot_counts(page)) == 32
    dot.hover()
    assert page.locator('.rv-dtip.on').text_content() == '通过\u00a016\u00a0处；显示值\u00a00.50'
    assert dot.get_attribute('data-p') is None and dot.get_attribute('data-distribution-tip') is None
    dot.click()
    dot.dispatch_event('keydown', {'key': 'Enter'})
    assert page.evaluate('scrolls') == []
    assert page.evaluate('viewer.selection.issueNumber') is None
    assert page.locator('.dot.f.rv-highlight').count() == 0
    assert page.evaluate('JSON.stringify(input)===before')
    page.evaluate('viewer.destroy()')


@pytest.mark.parametrize("event", ["beforeprint", "reset"])
def test_output_restores_full_range_without_changing_height_or_facts(page, event):
    mount(page, model(list(range(20))))
    before = page.locator("svg").bounding_box()["height"]
    page.evaluate("svg._distribution.target(8,10)")
    assert page.locator(".distribution-control.on").count() == 1
    if event == "beforeprint":
        page.evaluate("dispatchEvent(new Event('beforeprint'))")
    else:
        page.evaluate("DFMReportDistribution.resetAll()")
    assert page.evaluate("[svg._distribution.state.lo,svg._distribution.state.hi]") == [0, 100]
    assert page.locator("svg").bounding_box()["height"] == before
    assert page.locator(".distribution-control.on").count() == 0
    assert page.evaluate("JSON.stringify(input)===before")


def test_bar_hover_highlights_all_members_and_clicks_smallest_issue(page):
    mount(page, model([10] * 14 + [70] * 5))
    page.evaluate("""()=>{
      const numbers=Array.from({length:19},(_,i)=>i+1);
      const D={report:{display_name:'构造件'},issues:numbers.map(number=>({number,primary_category_number:1,category_numbers:[1]})),
        categories:[{number:1,name:'壁厚',checks:[{issue_numbers:numbers,distribution:input}]}],evidence:[],viewer:{models:[],views:[]}};
      window.viewer=ReportViewer.install({document:D,host:document.querySelector('#reportPages'),getPagePlan:()=>({issue_pages:Object.fromEntries(numbers.map(n=>[n,2])),pages:[]})});
      document.querySelector('#charts').insertAdjacentHTML('beforeend',numbers.map(n=>`<a class="cp" data-ref-index="${n}" data-ref-kind="issue">${n}</a>`).join(''));
      window.scrolls=[];Element.prototype.scrollIntoView=function(){scrolls.push(this.dataset.issue)};
    }""")
    page.locator(".distribution-mark").first.dispatch_event("pointerover")
    assert page.locator(".rv-dtip.on").count() == 1
    assert page.locator(".cp.rv-highlight").count() == 14
    assert page.locator(".distribution-mark.rv-highlight").count() == 1
    assert not page.locator(".distribution-mark").first.evaluate("n=>n.classList.contains('rv-dim')")
    page.locator(".distribution-mark").first.dispatch_event("click")
    assert page.evaluate("scrolls") == ["1"]
    page.evaluate("viewer.destroy()")


def test_smoothing_converges_and_tooltip_is_paused_until_settled(page):
    page.emulate_media(reduced_motion="no-preference")
    mount(page, model(list(range(20))))
    page.evaluate("svg._distribution.target(5,20)")
    assert page.locator(".distribution-busy").count() == 1
    page.wait_for_function("!svg.classList.contains('distribution-busy')")
    assert page.evaluate("[svg._distribution.state.lo,svg._distribution.state.hi]") == [5, 25]
    assert float(page.locator(".distribution-marks").evaluate("n=>n.style.opacity")) == 1


def test_drag_pan_and_doubleclick_reset_do_not_change_page_slot(page):
    mount(page, model(list(range(20))))
    page.evaluate("svg._distribution.target(20,20)")
    box = page.locator("svg").bounding_box()
    page.mouse.move(box["x"] + 200, box["y"] + 40)
    page.mouse.down()
    page.mouse.move(box["x"] + 300, box["y"] + 40, steps=3)
    page.mouse.up()
    assert page.evaluate("svg._distribution.state.lo") < 20
    page.locator("svg").dispatch_event("dblclick")
    assert page.evaluate("[svg._distribution.state.lo,svg._distribution.state.hi]") == [0, 100]


def test_full_view_small_failure_batch_grows_rows_despite_many_passes(page):
    data = model([0] * 3, lower=-10, upper=40, thresholds=(2,))
    for number, point in enumerate(data['points'], 16):
        point['issue_number'] = number
    data['points'] += [{'value': 20, 'state': 'pass', 'part_name': f'主体壁 {i}'} for i in range(37)]
    page.evaluate("d=>{window.input=d;window.before=JSON.stringify(d);window.svg=mountRuntime(d)}", data)
    assert page.locator('.distribution-bar').count() == 0
    assert page.locator('.dot.f text').all_text_contents() == ['16', '17', '18']
    assert len(set(page.locator('.dot.f circle').evaluate_all("ns=>ns.map(n=>n.getAttribute('cy'))"))) == 3
    assert sum(pass_dot_counts(page)) == 37
    height = float(page.locator('svg').get_attribute('data-dp-height'))
    assert height > 42
    page.evaluate('svg._distribution.target(-1,5);DFMReportDistribution.resetAll()')
    assert page.locator('.distribution-bar').count() == 0
    assert page.locator('.dot.f text').all_text_contents() == ['16', '17', '18']
    assert float(page.locator('svg').get_attribute('data-dp-height')) == height
    assert page.evaluate('JSON.stringify(input)===before')


def test_close_full_view_points_use_at_most_four_rows_and_keep_exact_anchors(page):
    data = model([20 + i * .01 for i in range(12)], lower=0, upper=100, thresholds=(50,))
    data['points'] += [{'value': 80, 'state': 'pass', 'part_name': '主体壁'}] * 30
    page.evaluate("d=>{window.input=d;window.before=JSON.stringify(d);window.svg=mountRuntime(d)}", data)
    assert page.locator('.distribution-bar').count() == 0
    assert sorted(page.locator('.dot.f text').all_text_contents()) == [f'{n:02d}' for n in range(1, 13)]
    assert len(set(page.locator('.dot.f text').evaluate_all("ns=>ns.map(n=>n.getAttribute('y'))"))) == 4
    anchors = page.locator('.dot.f line').evaluate_all("ns=>ns.map(n=>({number:Number(n.parentElement.dataset.p),x:Number(n.getAttribute('x1'))}))")
    assert anchors
    for anchor in anchors:
        assert anchor['x'] == pytest.approx(12 + data['points'][anchor['number'] - 1]['value'] / 100 * 480)
    assert page.locator('.dot.f').evaluate_all("""nodes=>nodes.every((n,i)=>{
      const a=n.querySelector('circle,rect').getBBox();
      return nodes.slice(i+1).every(other=>{const b=other.querySelector('circle,rect').getBBox();
        return a.x+a.width<=b.x||b.x+b.width<=a.x||a.y+a.height<=b.y||b.y+b.height<=a.y;
      });
    })""")
    assert sum(pass_dot_counts(page)) == 30
    page.evaluate('svg._distribution.resize(439.2);DFMReportDistribution.resetAll()')
    assert page.locator('.distribution-bar').count() == 0
    assert page.evaluate('JSON.stringify(input)===before')


@pytest.mark.parametrize('zoomed', [False, True])
def test_three_digit_point_number_fits_its_rounded_marker(page, zoomed):
    data = model([10, 11, 12, 13] + ([70] * 13 if zoomed else []))
    for number, point in enumerate(data['points'], 333):
        point['issue_number'] = number
    page.evaluate("d=>{window.input=d;window.before=JSON.stringify(d);window.svg=mountRuntime(d)}", data)
    if zoomed:
        page.evaluate('svg._distribution.target(9,5)')
    assert page.locator('.dot.f text').all_text_contents() == ['333', '334', '335', '336']
    assert page.locator('.dot.f').evaluate_all("""nodes=>nodes.every(n=>{
      const t=n.querySelector('text').getBBox(),r=n.querySelector('rect').getBBox();
      return t.x>=r.x+2&&t.x+t.width<=r.x+r.width-2&&t.y>=r.y&&t.y+t.height<=r.y+r.height;
    })""")
    assert page.evaluate('JSON.stringify(input)===before')


@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_same_value_pill_hover_uses_accent_and_keeps_all_issue_members(page, theme):
    page.evaluate("theme=>{document.documentElement.dataset.theme=theme;document.querySelector('section').classList.add('rp')}", theme)
    data = model([10] * 12)
    page.evaluate("d=>{window.input=d;window.before=JSON.stringify(d);window.svg=mountRuntime(d)}", data)
    page.evaluate("""()=>{
      const numbers=Array.from({length:12},(_,i)=>i+1);
      const D={report:{display_name:'构造件'},issues:numbers.map(number=>({number,primary_category_number:1,category_numbers:[1]})),
        categories:[{number:1,name:'拔模',checks:[{issue_numbers:numbers,distribution:input}]}],evidence:[],viewer:{models:[],views:[]}};
      window.viewer=ReportViewer.install({document:D,host:document.querySelector('#reportPages'),getPagePlan:()=>({issue_pages:{1:2},pages:[]})});
      window.scrolls=[];Element.prototype.scrollIntoView=function(){scrolls.push(this.dataset.issue)};
    }""")
    assert page.locator('.dot.f text').text_content() == '×12'
    page.locator('.dot.f').hover()
    assert page.locator('.dot.f').get_attribute('data-p') == ' '.join(str(n) for n in range(1, 13))
    assert page.locator('.dot.f rect').evaluate("n=>getComputedStyle(n).fill") == 'rgb(31, 78, 140)'
    assert '都是\u00a010°' in page.locator('.rv-dtip.on').text_content()
    page.locator('.dot.f').click()
    assert page.evaluate('scrolls') == ['1']
    assert page.evaluate('JSON.stringify(input)===before')
    page.evaluate('viewer.destroy()')


@pytest.mark.parametrize('dense', [False, True])
def test_thresholds_trim_angle_zeroes_and_merge_ratio_with_equal_precision(page, dense):
    angular = model([0] * (13 if dense else 3), lower=-10, upper=150, thresholds=(2, 120))
    page.evaluate("d=>{window.svg=mountRuntime(d)}", angular)
    assert '120.0' not in page.locator('svg').text_content()
    assert '120\u00a0°' in page.locator('svg').text_content()
    assert '2.0' not in page.locator('svg').text_content()
    page.evaluate("document.querySelector('#charts').replaceChildren()")
    ratio = model([.3] * (13 if dense else 3), lower=0, upper=10, decimals=2, unit='', thresholds=(.5, .6))
    ratio['thresholds'][0]['label'] = '0.5'
    ratio['points'][0]['text'] = '0.30'
    page.evaluate("d=>{window.svg=mountRuntime(d)}", ratio)
    assert '0.50–0.60' in page.locator('svg').text_content()
    assert '0.5–0.60' not in page.locator('svg').text_content()
    assert '0.30' in page.locator('.dot.f').first.get_attribute('data-distribution-tip')
    page.evaluate("document.querySelector('#charts').replaceChildren()")
    tiny = model([.3] * (13 if dense else 3), lower=0, upper=10, decimals=2, unit='', thresholds=(.0001, .0002))
    tiny['thresholds'][0]['label'] = '1×10⁻⁴'
    tiny['thresholds'][1]['label'] = '2×10⁻⁴'
    page.evaluate("d=>{window.svg=mountRuntime(d)}", tiny)
    assert '1×10⁻⁴–2×10⁻⁴' in page.locator('svg').text_content()
    page.evaluate("document.querySelector('#charts').replaceChildren();window.chartIssues=[{number:1,measured:[{value:.04,unit:'°',text:'0.04°'}]}]")
    precise = model([.04] + [0] * (12 if dense else 2), lower=-10, upper=100, thresholds=(2,))
    page.evaluate("d=>{window.input=d;window.before=JSON.stringify(d);window.svg=mountRuntime(d)}", precise)
    tips = page.locator('.dot.f').evaluate_all("ns=>ns.map(n=>n.dataset.distributionTip)")
    assert any('0.04°' in tip for tip in tips)
    if dense:
        assert tips == ['0°–0.04°；未通过\u00a013\u00a0处']
    assert page.evaluate('JSON.stringify(input)===before')
