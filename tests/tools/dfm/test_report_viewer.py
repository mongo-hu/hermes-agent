"""Immutable public geometry and real offline browser selection behavior."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from tools.dfm.evidence.planner import prepare_scene
from tools.dfm.errors import DFMError
from tools.dfm.reporting.report_viewer_geometry import public_viewer, public_regions, validate_public_viewer

ROOT = Path(__file__).resolve().parents[3]
ASSETS = ROOT / "tools/dfm/reporting/assets/report"
VENDOR = ROOT / "tools/dfm/reporting/html/vendor"


def geometry_case():
    scene = prepare_scene({"primitives": [{"primitive_id": "private.primitive", "render_mesh_snapshot_id": "private.mesh",
        "vertices": [[-2,-2,0],[2,-2,0],[0,2,0]], "triangles": [[0,1,2]]}]})
    ref = {"primitive_id": "private.primitive", "render_mesh_snapshot_id": "private.mesh", "triangle_id": 0}
    patch = {"public_issue_number": 1, "coverage_mode": "contributing_regions", "triangle_refs": [ref], "field_ref": "private.field"}
    view = {"evidence_index": 0,"basis": {"basis_u": [1,0,0],"basis_v": [0,1,0],"basis_d": [0,0,1]},
        "target": [0,0,0],"scale": 50,"viewport": [400,300],"projected_center": [0,0]}
    doc = {"issues": [{"number": 1,"check_name": "壁厚范围","measured": [{"label":"厚度","unit":"mm"}]}]}
    field = {"unit":"mm","samples":[{"sample_id":"private.sample","value":0}],
        "cells":[{"triangle_ref":ref,"sample_ids":["private.sample"]}]}
    return scene,patch,view,doc,field


def test_public_mesh_and_zero_scalar_preserve_only_verified_geometry_and_public_identity():
    scene,patch,view,doc,field=geometry_case();before=deepcopy((patch,view,doc,field))
    result=public_viewer({"private.scene":scene},{"private.scene":[patch]},{"private.scene":[view]},doc,{"private.field":field})
    assert "private" not in json.dumps(result)
    assert result["models"][0]["positions"] == [-2,-2,0,2,-2,0,0,2,0]
    assert result["models"][0]["highlights"] == [{"issue_number":1,"kind":"range","triangles":[0]}]
    assert result["models"][0]["fields"][0]["values"] == [{"triangle":0,"value":0}]
    assert (patch,view,doc,field)==before
    region=public_regions(scene,view,[patch])[0]
    assert region["issue_number"]==1 and region["paths"]==["M100.000,250.000 L300.000,250.000 L200.000,50.000 Z"]


def test_mixed_scalar_samples_do_not_invent_an_average_or_fill_geometry():
    scene,patch,view,doc,field=geometry_case()
    field["samples"].append({"sample_id":"private.other","value":2})
    field["cells"][0]["sample_ids"].append("private.other")
    result=public_viewer({"s":scene},{"s":[patch]},{"s":[view]},doc,{"private.field":field})
    assert result["models"][0]["fields"]==[]


@pytest.mark.parametrize("change", ["nonfinite","foreign_triangle","unknown_field","wrong_bounds"])
def test_invalid_optional_geometry_fails_instead_of_becoming_an_absent_model(change):
    scene,patch,view,doc,field=geometry_case()
    result=public_viewer({"s":scene},{"s":[patch]},{"s":[view]},doc,{})
    model=result["models"][0]
    if change=="nonfinite":model["positions"][0]=float("nan")
    elif change=="foreign_triangle":model["highlights"][0]["triangles"]=[9]
    elif change=="unknown_field":model["scene_id"]="private.scene"
    else:model["bounds"]["maximum"][0]=0
    with pytest.raises(DFMError):validate_public_viewer(result)


def browser_document():
    scene,patch,view,doc,field=geometry_case()
    doc["issues"] = [{"number":n,"primary_category_number":1,"category_numbers":[1],"part_name":f"主体壁 {n}",
        "check_name":"壁厚范围","location":{"kind":"range" if n<3 else "unmarked","text":"所在范围" if n<3 else "未标出"},
        "measured":[{"label":"厚度","text":"0 mm","value":0,"unit":"mm"}],"requirement_text":"≥ 1 mm"} for n in (1,2,3)]
    doc["report"]={"display_name":"离线交互构造件"}
    doc["categories"]=[{"number":1,"name":"壁厚类风险","issue_numbers":[1,2,3],"matrix_checks":[
        {"display_name":"壁厚范围","selection_key":1,"state":"fail","issue_numbers":[1,2],"counts":{"fail":2,"pass":1,"total":3}},
        {"display_name":"圆角检查","selection_key":2,"state":"unsupported","issue_numbers":[],"counts":{},"gap_group_numbers":[1]}],"checks":[]}]
    doc["counts"]={"evaluations":{"fail":3,"pass":1,"indeterminate":0,"not_applicable":1,"total":5}}
    patches=[patch,{**patch,"public_issue_number":2}]
    doc["viewer"]=public_viewer({"s":scene},{"s":patches},{"s":[view,{**view,"evidence_index":1}]},doc,{"private.field":field})
    doc["evidence"]=[{"caption":"构造整件模型","viewport":[400,300],"issue_numbers":[1,2],"markers":[
        {"number":1,"kind":"range","anchor":[200,100],"label":[160,70]},
        {"number":2,"kind":"range","anchor":[200,100],"label":[240,70]}],"regions":public_regions(scene,view,patches)}]*2
    return doc


@pytest.fixture
def browser_case(tmp_path):
    from playwright.sync_api import sync_playwright
    document=browser_document();plan={"issue_pages":{"1":3,"2":3,"3":3},"category_pages":{"1":2},"pages":[{"kind":"cover"},{"kind":"overview"},{"kind":"issues"},{"kind":"gaps","rows":[{"number":1}]}]}
    scripts="".join("<script>"+(VENDOR/name).read_text(encoding="utf8")+"</script>" for name in ("three.r128.min.js","TrackballControls.r128.js"))
    image='<img data-evidence="0" class="image" style="width:100%;height:100%" src="data:image/svg+xml,%3Csvg xmlns=\'http://www.w3.org/2000/svg\' viewBox=\'0 0 400 300\'%3E%3Cpath d=\'M100 250L300 250L200 50Z\' fill=\'%23e0ad2e\'/%3E%3C/svg%3E"><svg class="marker-layer" viewBox="0 0 400 300">'+''.join('<path/><circle/><circle class="mk"/><text>'+str(n)+'</text>' for n in (1,2))+'</svg>'
    markup='''<style>:root{--u:1px;--ink:#17202a;--ink2:#55606c;--ink3:#8b95a1;--rule:#cfd6de;--hair:#e6eaef;--tint:#f4f6f8;--accent:#1f4e8c;--accent-t:#e9eff7;--exact:#d1242f;--pre:#e0ad2e}body{margin:0;font:13px sans-serif}#reportPages{width:1100px;margin:auto}.stage{position:relative}.rh{display:flex;justify-content:space-between;align-items:center}.image-box{position:relative;height:300px;width:400px}.ovwrap{position:relative;width:700px;height:380px}.ovl{position:relative}.ovc{position:absolute;display:block;width:28px;height:28px;background:#d4a330;cursor:pointer}.ovlab{position:absolute;left:0;top:32px;line-height:32px}.kp{display:inline-block;width:130px}.val{font-size:34px}.kb{width:100px;background:#ddd;height:4px;opacity:0}.kp.part .kb{opacity:1}.kb i{display:block;background:#333;height:4px}.marker-layer{position:absolute;inset:0;width:100%;height:100%}.tipc{position:absolute;left:0;top:0;width:250px;background:#fff;opacity:0;pointer-events:none}.tipc.on{opacity:1}.seg{display:inline-flex}.seg span{padding:4px 8px;cursor:pointer}.seg span.on{background:#17202a;color:#fff}section{margin-bottom:30px}</style>'''
    markup+='<button id="entry">三维查看</button><main id="reportPages"><section class="stage" id="report-page-1" data-page-kind="cover"><div id="coverModel" class="image-box">'+image+'</div></section><section class="stage" id="report-page-2" data-page-kind="overview"><div class="rh"><div>总览</div><span class="seg" id="ovView"><span data-v="cat" class="on">按风险类别</span><span data-v="st">按判定状态</span></span></div><div id="ovKpi">'+''.join(f'<div class="kp"><div class="val">{v}<span class="unit">次</span></div><div class="kb"><i style="width:50%"></i></div></div>' for v in (3,0,1,1))+'</div><div class="ovwrap"><div class="ovl"><div class="ovlab" data-category-number="1">壁厚类风险</div><i class="ovc f" data-category-number="1" data-check-index="0" style="transform:translate(196px,32px)">2</i><i class="ovc u" data-category-number="1" data-check-index="1" style="transform:translate(232px,32px)"></i></div></div><div id="ovModel" class="image-box">'+image+'</div></section><section class="stage" id="report-page-3" data-page-kind="issues"><div class="issue-card" data-issue="1">问题01</div><div class="image-box">'+image+'</div></section><section class="stage" id="report-page-4" data-page-kind="gaps">缺口</section></main>'
    markup=markup.replace('<div id="ovModel" class="image-box">'+image, '<div id="ovModel" class="image-box">'+image+'<div class="mcap">默认总览说明</div>')
    markup+='<style>'+(ASSETS/'report_viewer.css').read_text(encoding='utf8')+'</style>'+scripts
    markup+='<script>window.D='+json.dumps(document,ensure_ascii=False)+';window.P='+json.dumps(plan)+';</script><script>'+(ASSETS/'report_viewer.js').read_text(encoding='utf8')+'</script>'
    path=tmp_path/'viewer.html';path.write_text('<!doctype html><meta charset="utf-8">'+markup,encoding='utf8')
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,args=['--enable-unsafe-swiftshader'])
        page=browser.new_page(viewport={'width':1280,'height':900});errors=[];external=[]
        page.on('pageerror',lambda e:errors.append(str(e)));page.on('request',lambda r:external.append(r.url) if r.url.startswith(('http:','https:')) else None)
        page.goto(path.as_uri());page.evaluate('''() => {window.beforeD=JSON.stringify(D);window.viewer=ReportViewer.install({document:D,host:document.getElementById('reportPages'),getPagePlan:()=>P});document.getElementById('entry').onclick=()=>viewer.open({issueNumber:1,opener:document.getElementById('entry')});}''')
        yield page,errors,external
        assert page.evaluate('JSON.stringify(D)===beforeD')
        assert not errors and not external
        page.evaluate('viewer.destroy()');browser.close()


def test_one_real_webgl_moves_between_page_and_dialog_with_focus_and_no_network(browser_case):
    page,_,_=browser_case
    assert page.evaluate('viewer.state().allocatedWebGL')==1
    page.click('#entry');assert page.locator('.rv-modal').count()==1
    assert page.locator('canvas').count()==1 and page.evaluate('viewer.state().activeWebGL')==1
    assert page.locator('.rv-close').evaluate('(n)=>n===document.activeElement')
    page.keyboard.press('Escape');assert page.locator('.rv-modal').count()==0
    assert page.locator('#entry').evaluate('(n)=>n===document.activeElement')
    assert page.locator('canvas').count()<=1


def test_overview_hover_lock_static_mask_grouping_and_print_neutral(browser_case):
    page,_,_=browser_case
    page.locator('.ovc.f').hover();page.wait_for_function('document.querySelector("#ovTip")?.classList.contains("on")')
    assert '壁厚范围' in page.locator('#ovTip').inner_text()
    assert page.locator('#ovTip a').get_attribute('href')=='#report-page-3'
    assert '第 3 页' in page.locator('#ovTip a').inner_text()
    assert page.locator('.kp').first.locator('.val').inner_text().startswith('2 / 3')
    assert page.locator('.rv-static-selection').count()>0
    # Moving away without clicking must restore totals, tip card and model selection (Spec 5.3).
    page.mouse.move(10, 10)
    page.wait_for_function('!document.querySelector("#ovTip")?.classList.contains("on")')
    assert page.evaluate('viewer.selection.issueNumber') is None
    assert page.locator('.kp').first.locator('.val').inner_text()=='3次'
    # Clicking pins the selection; moving away preserves it; clicking blank area clears it.
    page.locator('.ovc.f').click()
    page.wait_for_function('document.querySelector("#ovTip")?.classList.contains("pin")')
    page.locator('#entry').hover();page.wait_for_timeout(180)
    assert page.evaluate('viewer.selection.issueNumber')==1
    page.locator('#ovView [data-v="st"]').click();assert page.evaluate('viewer.state().groupMode')
    assert page.locator('#ovView [data-v="st"].on').count()==1
    page.evaluate('viewer.preparePrint()');assert page.evaluate('viewer.state().activeWebGL')==0
    assert not page.evaluate('viewer.state().groupMode') and page.locator('.rv-static-selection').count()==0
    assert page.locator('.kp').first.locator('.val').inner_text()=='3次'
    page.evaluate('viewer.restoreReading()')


@pytest.mark.parametrize("numbers,caption,located", [
    ([], "壁厚范围 · 无未通过问题", 0),
    ([1], "壁厚范围 · 1\u00a0个问题", 1),
    ([1,2], "壁厚范围 · 2\u00a0个问题", 2),
    ([1,3], "壁厚范围 · 2\u00a0个问题\n其中 1\u00a0个未标出位置", 1),
    ([3], "壁厚范围 · 1\u00a0个问题\n暂无可信位置可高亮", 0),
])
@pytest.mark.parametrize("webgl", [True, False], ids=["webgl", "static-only"])
def test_overview_group_counts_and_unlocated_states_hide_labels_without_losing_regions(browser_case, numbers, caption, located, webgl):
    page,_,_=browser_case
    page.evaluate('''({numbers,webgl})=>{
      viewer.destroy();const copy=structuredClone(D);
      copy.categories[0].matrix_checks[0].issue_numbers=numbers;
      const original=THREE.WebGLRenderer;
      if(!webgl)THREE.WebGLRenderer=function(){throw Error('Unavailable')};
      viewer=ReportViewer.install({document:copy,host:document.getElementById('reportPages'),getPagePlan:()=>P});
      THREE.WebGLRenderer=original;
    }''', {"numbers":numbers,"webgl":webgl})
    assert page.evaluate('viewer.state().allocatedWebGL') == int(webgl)
    page.locator('.ovc.f').hover()
    page.wait_for_function('document.querySelector("#ovModel>.marker-layer").classList.contains("rv-group-unlabeled")')
    assert page.locator('#ovModel>.marker-layer').evaluate('(n)=>getComputedStyle(n).visibility') == 'hidden'
    assert page.locator('#ovModel .mcap').inner_text() == caption
    assert page.locator('#ovTip .tt-p,#ovTip .pn').count() == 0
    assert '壁厚范围' in page.locator('#ovTip').inner_text()
    assert '判定 3 次' in page.locator('#ovTip').inner_text()
    if numbers:
        assert page.locator('#ovTip a').get_attribute('href') == '#report-page-3'
    assert page.locator('#ovModel .rv-static-selection').count() == int(located > 0)
    if located:
        expected_paths=page.evaluate('(ns)=>D.evidence[0].regions.filter(r=>ns.includes(r.issue_number)).flatMap(r=>r.paths).join(" ")',numbers)
        assert page.locator('#ovModel .rv-static-selection clipPath path').get_attribute('d') == expected_paths
    # The single-issue and other page annotation layers must not inherit overview hiding.
    assert page.locator('#report-page-3 .marker-layer').evaluate('(n)=>getComputedStyle(n).visibility') == 'visible'
    assert page.locator('#report-page-3 .rv-group-unlabeled').count() == 0
    page.mouse.move(10,10)
    page.wait_for_function('!document.querySelector("#ovModel>.marker-layer").classList.contains("rv-group-unlabeled")')
    assert page.locator('#ovModel .mcap').inner_text() == '默认总览说明'
    assert page.locator('#ovModel>.marker-layer').evaluate('(n)=>getComputedStyle(n).visibility') == 'visible'


def test_overview_pinned_group_restores_after_hover_then_clears_on_repeat_blank_and_status(browser_case):
    page,_,_=browser_case
    # Separate cells so the fixture's pinned detail card cannot cover the next target.
    page.locator('.ovc.u').evaluate('(n)=>n.style.transform="translate(600px,32px)"')
    page.locator('.ovc.f').click()
    page.locator('.ovc.u').hover()
    page.wait_for_function('document.querySelector("#ovModel .mcap").textContent.includes("圆角检查")')
    assert '无未通过问题' in page.locator('#ovModel .mcap').inner_text()
    page.mouse.move(10,10)
    page.wait_for_function('document.querySelector("#ovModel .mcap").textContent.includes("壁厚范围")')
    assert page.locator('#ovModel .mcap').inner_text() == '壁厚范围 · 2\u00a0个问题'
    assert page.locator('#ovModel>.marker-layer').evaluate('(n)=>getComputedStyle(n).visibility') == 'hidden'
    page.locator('.ovc.f').click()
    assert page.locator('#ovModel .mcap').inner_text() == '默认总览说明'
    page.locator('.ovc.f').click()
    page.locator('#report-page-2 .rh').click(position={"x":10,"y":5})
    assert page.locator('#ovModel .mcap').inner_text() == '默认总览说明'
    page.locator('.ovlab').hover()
    page.wait_for_function('document.querySelector("#ovModel .mcap").textContent.includes("壁厚类风险")')
    assert page.locator('#ovModel .mcap').inner_text() == '壁厚类风险 · 3\u00a0个问题\n其中 1\u00a0个未标出位置'
    page.locator('#ovView [data-v="st"]').click()
    page.locator('.rv-status-heading[data-status-key="fail"]').hover()
    page.wait_for_function('document.querySelector("#ovModel .mcap").textContent.includes("有未通过")')
    assert page.locator('#ovModel .mcap').inner_text() == '有未通过 · 2\u00a0个问题'
    assert page.locator('#ovModel>.marker-layer').evaluate('(n)=>getComputedStyle(n).visibility') == 'hidden'
    page.locator('#ovView [data-v="cat"]').click()
    assert page.locator('#ovModel .mcap').inner_text() == '默认总览说明'
    assert page.locator('#ovModel>.marker-layer').evaluate('(n)=>getComputedStyle(n).visibility') == 'visible'


@pytest.mark.parametrize("operation", ["clearTransient", "refresh", "preparePrint", "destroy"])
def test_overview_group_transient_reset_preserves_default_markers_and_caption(browser_case, operation):
    page,_,_=browser_case
    marker_identity='(n)=>[...n.children].map(c=>[c.tagName,c.dataset.publicIssue,c.textContent,c.getAttribute("d")])'
    before_markers=page.locator('#ovModel>.marker-layer').evaluate(marker_identity)
    page.locator('.ovc.f').hover()
    page.wait_for_function('document.querySelector("#ovModel>.marker-layer").classList.contains("rv-group-unlabeled")')
    page.evaluate('(operation)=>viewer[operation]()',operation)
    assert page.locator('#ovModel>.marker-layer').evaluate('(n)=>getComputedStyle(n).visibility') == 'visible'
    if operation != 'destroy':
        assert page.locator('#ovModel .mcap').inner_text() == '默认总览说明'
        assert page.locator('#ovModel>.marker-layer').evaluate(marker_identity) == before_markers
        assert page.locator('#ovModel>.marker-layer .rv-dim,#ovModel>.marker-layer .rv-highlight').count() == 0
    if operation == 'preparePrint':
        assert page.locator('.rv-static-selection').count() == 0
        assert page.evaluate('viewer.state().activeWebGL') == 0
        page.emulate_media(media='print')
        assert page.locator('#ovModel>.marker-layer').evaluate('(n)=>getComputedStyle(n).visibility') == 'visible'
        page.emulate_media(media='screen');page.evaluate('viewer.restoreReading()')


def test_print_cancels_pending_overview_hover_before_it_can_restore_selection(browser_case):
    page,_,_=browser_case
    page.evaluate('''()=>{
      document.querySelector('.ovc.f').dispatchEvent(new PointerEvent('pointermove',{bubbles:true}));
      viewer.preparePrint();
    }''')
    page.evaluate('()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
    assert page.locator('#ovModel .mcap').inner_text() == '默认总览说明'
    assert page.locator('#ovModel>.marker-layer').evaluate('(n)=>getComputedStyle(n).visibility') == 'visible'
    assert page.locator('.rv-static-selection').count() == 0
    assert page.evaluate('viewer.selection.issueNumber') is None


@pytest.mark.parametrize('cancel_pinned', [False, True])
def test_overview_click_cancels_hover_frame_queued_before_explicit_cancellation(browser_case, cancel_pinned):
    page,_,_=browser_case
    page.evaluate('''cancelPinned=>{
      const cell=document.querySelector('.ovc.f');
      if(cancelPinned)cell.click();
      document.querySelector('.ovc.u').dispatchEvent(new PointerEvent('pointermove',{bubbles:true}));
      (cancelPinned?cell:document.querySelector('#report-page-2')).click();
    }''',cancel_pinned)
    page.evaluate('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
    assert page.evaluate('viewer.selection.issueNumber') is None
    assert page.locator('#ovModel .mcap').inner_text() == '默认总览说明'
    assert page.locator('#ovModel>.marker-layer').evaluate('(n)=>getComputedStyle(n).visibility') == 'visible'
    assert page.locator('.rv-static-selection').count() == 0


def test_overview_hiding_is_scoped_from_grouped_category_and_issue_markers(browser_case):
    page,_,_=browser_case
    page.evaluate('''()=>{
      viewer.destroy();const copy=structuredClone(D);
      copy.categories[0].checks=[copy.categories[0].matrix_checks[0]];
      const svg=document.querySelector('#report-page-3 .marker-layer');
      svg.innerHTML=[1,2].map(n=>`<g class="mkg" data-p="${n}"><path class="ldr" d="M10 10 L20 20"/><circle class="anc"/><circle class="mk"/><text class="mkt">${n}</text></g>`).join('');
      const cat=document.createElement('section');cat.id='category-fixture';cat.dataset.pageKind='category';
      cat.innerHTML='<div data-check-block="1:0">类别检查块</div>'+svg.parentElement.outerHTML;
      document.getElementById('reportPages').append(cat);
      viewer=ReportViewer.install({document:copy,host:document.getElementById('reportPages'),getPagePlan:()=>P});
    }''')
    page.locator('.ovc.f').hover()
    page.wait_for_function('document.querySelector("#ovModel>.marker-layer").classList.contains("rv-group-unlabeled")')
    assert page.locator('#category-fixture .marker-layer,#report-page-3 .marker-layer').evaluate_all('(ns)=>ns.every(n=>getComputedStyle(n).visibility==="visible"&&!n.classList.contains("rv-group-unlabeled"))')
    page.locator('#category-fixture [data-check-block]').hover()
    page.wait_for_function('!document.querySelector("#ovModel>.marker-layer").classList.contains("rv-group-unlabeled")')
    assert page.locator('#category-fixture .marker-layer .mkt.rv-highlight').count() == 2
    assert page.locator('#category-fixture .marker-layer').evaluate('(n)=>getComputedStyle(n).visibility') == 'visible'
    # A direct single-issue modal remains readable and keeps the existing details entry.
    page.evaluate('viewer.open({issueNumber:1})')
    assert page.evaluate('viewer.selection.issueNumber') == 1
    assert '01' in page.locator('.rv-info').inner_text()
    assert '第 3 页' in page.locator('.rv-info').inner_text()


def test_webgl_picking_lists_overlaps_without_claiming_an_unlocated_issue(browser_case):
    page,_,_=browser_case
    page.click('#entry')
    page.locator('.rv-toolbar .rv-button').filter(has_text='标准视图').click()
    page.locator('[data-std-view="top"]').click()
    page.wait_for_function('!viewer.state().cameraMoving')
    box=page.locator('canvas').bounding_box()
    page.mouse.click(box['x']+box['width']/2,box['y']+box['height']/2)
    assert page.locator('.rv-overlap .rv-overlap-item').count()==2
    page.locator('.rv-overlap .rv-overlap-item').nth(1).click();assert page.evaluate('viewer.selection.issueNumber')==2
    # Interactive x-ray toggle switches display without changing selected issue (Spec 5.5).
    xray_before=page.evaluate('viewer.state().xrayEnabled')
    page.locator('.rv-modal .rv-xray-toggle').click()
    assert page.evaluate('viewer.state().xrayEnabled') is (not xray_before)
    assert page.evaluate('viewer.selection.issueNumber')==2
    page.locator('.rv-list [data-issue-number="3"]').click()
    assert '未标出' in page.locator('.rv-info').inner_text()
    assert '第 3 页' in page.locator('.rv-info').inner_text()


def test_fixed_screenshot_camera_scalar_zero_wheel_and_refresh(browser_case):
    page,_,_=browser_case
    # Embedded host (#coverModel): plain wheel scrolls page; Ctrl+wheel zooms model (Spec Rev-4 §5.2).
    assert page.locator('#coverModel canvas').evaluate('n=>{const e=new WheelEvent("wheel",{deltaY:100,ctrlKey:false,bubbles:true,cancelable:true});n.dispatchEvent(e);return e.defaultPrevented;}') is False
    assert page.locator('#coverModel canvas').evaluate('n=>{const e=new WheelEvent("wheel",{deltaY:-100,ctrlKey:true,bubbles:true,cancelable:true});n.dispatchEvent(e);return e.defaultPrevented;}') is True
    page.evaluate('viewer.open({issueNumber:1,evidenceIndex:1})')
    assert page.evaluate('viewer.state().xrayEnabled') is False
    assert page.locator('.rv-compass-host .dfm-view-compass').count()==1
    page.locator('.rv-toolbar .rv-button').filter(has_text='数值分布').click()
    # Spec Rev-4 §5.5: constant scalar field paints no colors and prints "全部为 0 mm".
    assert '全部为 0 mm' in page.locator('.rv-field-legend').inner_text()
    # Inside 3D modal, plain wheel zooms model directly.
    assert page.locator('.rv-modal canvas').evaluate('n=>{const e=new WheelEvent("wheel",{deltaY:-100,ctrlKey:false,bubbles:true,cancelable:true});n.dispatchEvent(e);return e.defaultPrevented;}') is True
    page.evaluate('viewer.close();viewer.refresh();viewer.refresh()');assert page.locator('#ovView').count()==1
    assert page.locator('canvas').count()<=1


def test_no_webgl_still_links_the_static_overlay(browser_case):
    page,_,_=browser_case
    page.evaluate('''()=>{viewer.destroy();const original=THREE.WebGLRenderer;THREE.WebGLRenderer=function(){throw Error('Unavailable')};viewer=ReportViewer.install({document:D,host:document.getElementById('reportPages'),getPagePlan:()=>P});THREE.WebGLRenderer=original;}''')
    assert page.evaluate('viewer.state().activeWebGL')==0
    page.locator('.ovc.f').hover();page.wait_for_function('document.querySelectorAll(".rv-static-selection").length>0')
    assert page.evaluate('viewer.open({issueNumber:1})') is False
    assert '此浏览器无法显示三维' in page.locator('.rv-notice').inner_text()


def test_marker_uses_shared_one_based_page_number_without_an_extra_increment(browser_case):
    page,_,_=browser_case
    page.emulate_media(reduced_motion='reduce')
    page.evaluate('''()=>{window.scrolled=[];Element.prototype.scrollIntoView=function(){scrolled.push(this.id||this.dataset.issue)};
      document.querySelector('#report-page-3 .marker-layer [data-public-issue="1"]').dispatchEvent(new MouseEvent('click',{bubbles:true}));}''')
    assert page.evaluate('scrolled') in (['report-page-3'], ['1'])
    page.locator('.ovc.u').hover();page.wait_for_function('document.querySelector("#ovTip")?.classList.contains("on")')
    assert page.locator('#ovTip a').get_attribute('href')=='#report-page-4'


def test_public_regions_align_for_nonzero_origin_parts():
    scene = prepare_scene({"primitives": [{"primitive_id": "p", "render_mesh_snapshot_id": "m",
        "vertices": [[2000, -400, 200], [2100, -400, 200], [2050, -300, 200]], "triangles": [[0, 1, 2]]}]})
    ref = {"primitive_id": "p", "render_mesh_snapshot_id": "m", "triangle_id": 0}
    patch = {"public_issue_number": 1, "coverage_mode": "contributing_regions", "triangle_refs": [ref]}
    # Camera projected_center is in unshifted dot(point, basis_u/v) frame matching planner.project_scene.
    camera = {"basis": {"basis_u": [1, 0, 0], "basis_v": [0, 1, 0], "basis_d": [0, 0, 1]},
              "target": [2050, -350, 200], "scale": 2.0, "viewport": [400, 300], "projected_center": [2050, -350]}
    reg = public_regions(scene, camera, [patch], large_range_issues={1})[0]
    assert reg["large_range"] is True
    assert reg["paths"] == ["M100.000,250.000 L300.000,250.000 L200.000,50.000 Z"]


def test_reduced_motion_is_idle_and_all_recorded_scalar_fields_are_selectable(browser_case):
    page,_,_=browser_case
    page.emulate_media(reduced_motion='reduce')
    page.evaluate('''()=>{viewer.destroy();const copy=structuredClone(D),field=structuredClone(copy.viewer.models[0].fields[0]);
      field.name='另一处厚度';field.min=field.max=2;field.values.forEach(v=>v.value=2);copy.viewer.models[0].fields.push(field);
      viewer=ReportViewer.install({document:copy,host:document.getElementById('reportPages'),getPagePlan:()=>P});viewer.open({issueNumber:1});}''')
    page.wait_for_function('!viewer.state().renderPending && !viewer.state().cameraMoving')
    page.locator('.rv-toolbar .rv-button').filter(has_text='数值分布').click()
    assert page.locator('.rv-field-menu .rv-button').count()==3
    page.locator('.rv-field-menu .rv-button').filter(has_text='另一处厚度').click()
    assert '全部为 2 mm' in page.locator('.rv-field-legend').inner_text()
    page.evaluate('viewer.fit()')
    page.wait_for_function('!viewer.state().renderPending && !viewer.state().cameraMoving')
    page.evaluate('viewer.preparePrint()')
    assert not page.evaluate('viewer.state().renderPending')


def test_hermes_radial_menu_right_click_context_legend_toggle_and_disambiguation(browser_case):
    page,_,_=browser_case
    # Duplicate part_name + check_name must disambiguate via measured label (Spec Rev-4 §5.5).
    page.evaluate('''()=>{viewer.destroy();const copy=structuredClone(D);
      copy.issues[0].part_name='带孔BOSS柱 4';copy.issues[0].check_name='拔模角';copy.issues[0].measured=[{label:'外壁实际拔模角',text:'0°',value:0,unit:'°'}];
      copy.issues[1].part_name='带孔BOSS柱 4';copy.issues[1].check_name='拔模角';copy.issues[1].measured=[{label:'内孔实际拔模角',text:'0°',value:0,unit:'°'}];
      viewer=ReportViewer.install({document:copy,host:document.getElementById('reportPages'),getPagePlan:()=>P});
      viewer.open({issueNumber:1});}''')
    page.wait_for_function('!viewer.state().cameraMoving')
    items = page.locator('.rv-list .rv-list-item')
    assert '外壁实际拔模角' in items.nth(0).inner_text()
    assert '内孔实际拔模角' in items.nth(1).inner_text()
    # Clickable legend toggles hide/show highlight kinds.
    range_btn = page.locator('.rv-modal .rv-legend [data-rv-kind-toggle="range"]')
    range_btn.click()
    assert 'range' in page.evaluate('viewer.state().hiddenKinds')
    assert range_btn.get_attribute('aria-pressed') == 'false'
    range_btn.click()
    assert 'range' not in page.evaluate('viewer.state().hiddenKinds')
    # Right-drag on blank space opens 6-sector radial view menu and executes command.
    box = page.locator('.rv-modal canvas').bounding_box()
    bx, by = box['x'] + 40, box['y'] + 40
    page.mouse.move(bx, by)
    page.mouse.down(button='right')
    page.mouse.move(bx + 90, by, steps=6)
    assert page.locator('.dfm-view-menu .dfm-view-sector').count() == 6
    page.mouse.up(button='right')
    assert page.locator('.dfm-view-menu').count() == 0
    # Right-click on model opens context issue menu with "取消选中".
    page.evaluate('viewer.standard("top")')
    page.wait_for_function('!viewer.state().cameraMoving')
    cx, cy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    page.mouse.click(cx, cy, button='right')
    assert page.locator('.rv-overlap .rv-overlap-clear').count() == 1
    page.locator('.rv-overlap .rv-overlap-clear').click()
    assert page.evaluate('viewer.selection.issueNumber') is None


def test_rev5_top_view_flat_highlight_and_dark_xray_luminance(browser_case):
    """Spec Rev-5 §5.2 & §1.11: perpendicular flat face highlights stay 100% lit in Top View,
    and dark-theme x-ray keeps >=80% lit-surface luminance compared to x-ray OFF."""
    page, _, _ = browser_case
    page.evaluate('viewer.open({issueNumber:1})')
    page.wait_for_function('!viewer.state().cameraMoving && !viewer.state().renderPending')
    page.evaluate('viewer.standard("top")')
    page.wait_for_function('!viewer.state().cameraMoving && !viewer.state().renderPending')
    # Sample center pixel of the flat top face (dead-on +Z perpendicular view): must show highlight color, not bare gray!
    px = page.evaluate('''() => {
      const c = document.querySelector('.rv-modal canvas');
      const gl = c.getContext('webgl2') || c.getContext('webgl');
      const buf = new Uint8Array(4);
      gl.readPixels(Math.round(c.width / 2), Math.round(c.height / 2), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, buf);
      return Array.from(buf);
    }''')
    assert px[3] > 200 and (px[0] - px[2]) > 35, f"Flat top face lost highlight in top view: {px}"

    # Switch to dark theme and clear selection to measure bare lit surface luminance: x-ray ON >= 80% of x-ray OFF.
    page.evaluate('''() => {
      document.documentElement.dataset.theme = 'dark';
      viewer.setTheme(true);
      viewer.clearSelection();
      viewer.setXray(false);
    }''')
    page.wait_for_function('!viewer.state().renderPending')
    l_off = page.evaluate('''() => {
      const c = document.querySelector('.rv-modal canvas');
      const gl = c.getContext('webgl2') || c.getContext('webgl');
      const buf = new Uint8Array(4);
      gl.readPixels(Math.round(c.width / 2), Math.round(c.height / 2), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, buf);
      // Composite over dark panel background (#151917 -> 21,25,23)
      const a = buf[3] / 255;
      const r = buf[0] * a + 21 * (1 - a), g = buf[1] * a + 25 * (1 - a), b = buf[2] * a + 23 * (1 - a);
      return 0.299 * r + 0.587 * g + 0.114 * b;
    }''')
    page.evaluate('viewer.setXray(true)')
    page.wait_for_function('!viewer.state().renderPending')
    l_on = page.evaluate('''() => {
      const c = document.querySelector('.rv-modal canvas');
      const gl = c.getContext('webgl2') || c.getContext('webgl');
      const buf = new Uint8Array(4);
      gl.readPixels(Math.round(c.width / 2), Math.round(c.height / 2), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, buf);
      const a = buf[3] / 255;
      const r = buf[0] * a + 21 * (1 - a), g = buf[1] * a + 25 * (1 - a), b = buf[2] * a + 23 * (1 - a);
      return 0.299 * r + 0.587 * g + 0.114 * b;
    }''')
    assert l_off > 180 and l_on >= l_off * 0.80, f"Dark x-ray luminance too low: off={l_off:.1f}, on={l_on:.1f} ({100*l_on/max(l_off,1):.1f}%)"


def install_overlapping_highlights(page, count=40, *, exact=False, large=False, field=False):
    """Two real triangles: one selected region and many issues sharing the other."""
    page.emulate_media(reduced_motion='reduce')
    page.evaluate('''({count,exact,large,field})=>{
      viewer.destroy();const copy=structuredClone(D),template=copy.issues[0];
      copy.issues=Array.from({length:count},(_,i)=>({...structuredClone(template),number:i+1,part_name:`加强筋 ${i+1}`}));
      copy.categories[0].issue_numbers=copy.issues.map(i=>i.number);
      copy.categories.push({number:2,name:'另一类别',issue_numbers:copy.issues.filter(i=>i.number===3||i.number===4).map(i=>i.number),matrix_checks:[],checks:[]});
      const model=copy.viewer.models[0];
      model.positions=[-4,-1,0,-1,-1,0,-2.5,2,0,1,-1,0,4,-1,0,2.5,2,0];
      model.bounds={minimum:[-4,-1,0],maximum:[4,2,0]};
      model.highlights=copy.issues.map(i=>({issue_number:i.number,kind:exact&&i.number===2?'exact':'range',triangles:[i.number===1?0:1]}));
      model.fields=[];
      if(field){model.highlights[2].triangles=[0];model.fields=[{name:'构造厚度分布',unit:'mm',min:1,max:2,issue_numbers:[1],values:[{triangle:0,value:1},{triangle:1,value:2}]}];}
      for(const evidence of copy.evidence)for(const region of evidence.regions)region.large_range=large&&region.issue_number===1;
      window.highlightDocument=copy;window.highlightBefore=JSON.stringify(copy);
      const Original=THREE.WebGLRenderer;
      THREE.WebGLRenderer=function(...args){const renderer=new Original(...args),render=renderer.render;
        renderer.render=function(scene,camera){window.highlightScene=scene;window.highlightCamera=camera;return render.call(this,scene,camera)};return renderer;};
      try{viewer=ReportViewer.install({document:copy,host:document.getElementById('reportPages'),getPagePlan:()=>P});}
      finally{THREE.WebGLRenderer=Original;}
      viewer.open({issueNumber:1});viewer.fitWhole();viewer.standard('top');
      window.highlightDraws=()=>{const front=[],back=[];highlightScene.traverse(mesh=>{
        if(!mesh.isMesh||!mesh.userData.issueNumber||![2,3].includes(mesh.renderOrder))return;
        const geometry=mesh.geometry,index=geometry.index;
        const count=Math.min(geometry.drawRange.count,index?index.count:geometry.attributes.position.count),triangles=[];
        if(mesh.visible)for(let i=0;i<count;i+=3){const vertex=index?index.array[i]:i;
          triangles.push(geometry.attributes.position.array[vertex*3]<0?0:1);}
        (mesh.renderOrder===2?front:back).push({issue:mesh.userData.issueNumber,kind:mesh.userData.kind,opacity:mesh.material.opacity,triangles});
      });return {front,back};};
      window.highlightPixel=()=>{const canvas=document.querySelector('.rv-modal canvas'),gl=canvas.getContext('webgl2')||canvas.getContext('webgl');
        const point=new THREE.Vector3(2.5,0,0).project(highlightCamera),pixel=new Uint8Array(4);
        gl.readPixels(Math.round((point.x+1)*canvas.width/2),Math.round((point.y+1)*canvas.height/2),1,1,gl.RGBA,gl.UNSIGNED_BYTE,pixel);return [...pixel];};
    }''',dict(count=count,exact=exact,large=large,field=field))
    page.wait_for_function('!viewer.state().cameraMoving&&!viewer.state().renderPending')


def test_duplicate_backgrounds_do_not_accumulate_opacity_and_selection_changes_pixels(browser_case):
    page,_,_=browser_case
    pixels=[]
    for count in (2,40):
        install_overlapping_highlights(page,count)
        pixels.append(page.evaluate('highlightPixel()'))
        draws=page.evaluate('highlightDraws().front')
        assert [(d['issue'],d['opacity'],d['triangles']) for d in draws if d['triangles']]==[(1,.85,[0]),(2,.12,[1])]
    assert max(abs(a-b) for a,b in zip(*pixels))<=1, pixels
    page.locator('.rv-list [data-issue-number="40"]').click()
    page.evaluate('viewer.fitWhole();viewer.standard("top")')
    page.wait_for_function('!viewer.state().cameraMoving&&!viewer.state().renderPending')
    selected=page.evaluate('highlightPixel()')
    assert max(abs(a-b) for a,b in zip(selected,pixels[-1]))>30,(pixels[-1],selected)
    assert [(d['issue'],d['opacity'],d['triangles']) for d in page.evaluate('highlightDraws().front') if d['triangles']]==[(1,.12,[0]),(40,.85,[1])]
    # Occluded and front passes share the same selected-priority index, at half opacity.
    page.evaluate('viewer.setXray(true)')
    draws=page.evaluate('highlightDraws()')
    for front,back in zip(draws['front'],draws['back']):
        assert front['triangles']==back['triangles']
        if front['triangles']:assert back['opacity']==front['opacity']/2
    assert page.evaluate('JSON.stringify(highlightDocument)===highlightBefore')


def test_deduplicated_draw_indices_restore_on_clear_category_and_legend_change(browser_case):
    page,_,_=browser_case
    install_overlapping_highlights(page)
    page.evaluate('viewer.clearSelection()')
    assert [(d['issue'],d['opacity'],d['triangles']) for d in page.evaluate('highlightDraws().front') if d['triangles']]==[(1,.72,[0]),(2,.72,[1])]
    # A filtered-out owner cannot keep another category's triangle from rendering.
    page.locator('.rv-seg [data-cat="2"]').click()
    assert [(d['issue'],d['triangles']) for d in page.evaluate('highlightDraws().front') if d['triangles']]==[(3,[1])]
    page.locator('.rv-list [data-issue-number="4"]').click()
    assert [(d['issue'],d['opacity']) for d in page.evaluate('highlightDraws().front') if d['triangles']]==[(4,.85)]
    page.evaluate('viewer.toggleKind("range")')
    assert not any(d['triangles'] for d in page.evaluate('highlightDraws().front'))
    page.evaluate('viewer.toggleKind("range");viewer.clearSelection()')
    assert [(d['issue'],d['triangles']) for d in page.evaluate('highlightDraws().front') if d['triangles']]==[(3,[1])]
    page.locator('.rv-seg button').filter(has_text='全部').click()
    assert [(d['issue'],d['triangles']) for d in page.evaluate('highlightDraws().front') if d['triangles']]==[(1,[0]),(2,[1])]
    # Picking still sees all original issue associations, including meshes whose draw index was suppressed.
    page.evaluate('viewer.standard("top");viewer.fitWhole()')
    page.wait_for_function('!viewer.state().cameraMoving&&!viewer.state().renderPending')
    point=page.evaluate('''()=>{const p=new THREE.Vector3(2.5,0,0).project(highlightCamera),b=document.querySelector('.rv-modal canvas').getBoundingClientRect();return {x:b.x+(p.x+1)*b.width/2,y:b.y+(1-p.y)*b.height/2}}''')
    page.mouse.click(point['x'],point['y'])
    assert '40' in page.locator('.rv-overlap .rv-pn').all_text_contents()
    assert page.evaluate('JSON.stringify(highlightDocument)===highlightBefore')


def test_deduplication_respects_kind_large_range_and_scalar_visibility(browser_case):
    page,_,_=browser_case
    install_overlapping_highlights(page,exact=True,large=True)
    assert page.evaluate('viewer.state().largeRanges')==[1]
    draws=page.evaluate('highlightDraws().front')
    assert [(d['issue'],d['kind'],d['opacity']) for d in draws if d['triangles']]==[(1,'range',.62),(2,'exact',.12),(3,'range',.12)]
    page.evaluate('viewer.clearSelection()')
    draws=page.evaluate('highlightDraws().front')
    assert [(d['issue'],d['kind'],d['opacity']) for d in draws if d['triangles']]==[(2,'exact',.72),(3,'range',.72)]
    page.evaluate('viewer.toggleKind("exact")')
    assert [(d['issue'],d['kind']) for d in page.evaluate('highlightDraws().front') if d['triangles']]==[(3,'range')]
    install_overlapping_highlights(page,field=True)
    page.locator('.rv-toolbar .rv-button').filter(has_text='数值分布').click()
    # The selected issue is covered by the scalar layer; its hidden mesh must not claim triangle 0.
    assert [(d['issue'],d['opacity'],d['triangles']) for d in page.evaluate('highlightDraws().front') if d['triangles']]==[(2,.12,[1]),(3,.12,[0])]
    assert page.evaluate('JSON.stringify(highlightDocument)===highlightBefore')
