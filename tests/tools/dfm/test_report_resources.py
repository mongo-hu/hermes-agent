"""Exact delivery budgets preserve required facts, images and fixed offline tiers."""
from copy import deepcopy
import base64
from io import BytesIO
import json
from pathlib import Path
import runpy

import pytest

from tools.dfm.reporting.report_resources import MIB, SOFT_LIMIT, LARGE_LIMIT, choose_resource_tier, pack_images
from tools.dfm.reporting.fact_renderer import render_fact_document, _validate_public_document
from tools.dfm.reporting.report_viewer_geometry import validate_public_viewer


def raster(color, width=1800):
    from PIL import Image
    stream=BytesIO()
    Image.new("RGB",(width,width//2),color).save(stream,format="PNG")
    return "data:image/png;base64,"+base64.b64encode(stream.getvalue()).decode()


def measured(value):
    return len(("<html>"+json.dumps(value,ensure_ascii=False,separators=(",",":"))+"</html>").encode("utf8"))


def valid_viewer():
    return {"schema_version":"dfm.report-viewer/v1","models":[{
        "positions":[-2,-2,0,2,-2,0,0,2,0],
        "bounds":{"minimum":[-2,-2,0],"maximum":[2,2,0]},
        "highlights":[{"issue_number":1,"kind":"range","triangles":[0]}],
        "views":[{"evidence_index":0,"basis":{"basis_u":[1,0,0],"basis_v":[0,1,0],"basis_d":[0,0,1]},
                  "target":[0,0,0],"scale":50,"viewport":[400,300],"projected_center":[0,0]}],
        "fields":[]}]}


def document():
    light,dark=raster("white"),raster("black")
    return {"report":{},"counts":{"evaluations":{"fail":1}},"categories":[{"overview_image_index":0}],
      "issues":[{"number":1,"image_index":0,"condition_groups":[{"actual":0,"expected":1}],"supplementary_image_indices":[1]}],
      "evidence":[{"data_uri":light,"data_uri_dark":dark,"raster_text_free":True,"raster_min_long_edge":960},
                  {"data_uri":raster("red"),"appendix":True}],"viewer":valid_viewer()}


def test_pack_is_idempotent_and_merges_references_without_losing_theme_images():
    light,dark=raster("white"),raster("black")
    doc={"image_assets":[raster("green"),dark,light],"evidence":[{"image_asset":2,"dark_image_asset":1},{"data_uri":light},{"data_uri":dark,"image_asset":1}]}
    before=deepcopy(doc);packed=pack_images(doc)
    assert doc==before and pack_images(packed)==packed
    assert packed["image_assets"]==[light,dark]
    assert packed["evidence"]==[{"image_asset":0,"dark_image_asset":1},{"image_asset":0},{"image_asset":1}]


@pytest.mark.parametrize("case",["outside","boolean","conflict"])
def test_bad_packed_references_are_rejected(case):
    value={"image_assets":[raster("white")],"evidence":[{"image_asset":0}]}
    if case=="outside":value["evidence"][0]["image_asset"]=2
    elif case=="boolean":value["evidence"][0]["image_asset"]=False
    else:value["evidence"][0]["data_uri"]=raster("black")
    with pytest.raises(ValueError):pack_images(value)


def test_actual_byte_budget_runs_ordered_tiers_and_keeps_facts_and_necessary_images():
    source=document();before=deepcopy(source);seen=[]
    def measure(d):
        seen.append(deepcopy(d["report"]["resource_grade"]))
        return measured(d)
    result=choose_resource_tier(source,measure_bytes=measure,soft_limit=1,large_limit=2)
    assert source==before
    grade=result["report"]["resource_grade"]
    assert grade["steps"]==["images-1600","images-1200","images-960","remove-supplementary-views"]
    assert grade["delivery_bytes"]==measured(result) and grade["large_file"]
    assert result["issues"][0]["condition_groups"]==source["issues"][0]["condition_groups"]
    assert result["counts"]==source["counts"] and result["categories"]==source["categories"]
    assert len(result["image_assets"])==2 and len(result["evidence"])==2
    assert result["issues"][0]["supplementary_image_indices"]==[]
    assert "大文件" in result["report"]["resource_note"]
    assert result["viewer"]==source["viewer"] and grade["optional_3d"]
    assert "viewer_omitted" not in result["report"]
    assert all(x["optional_3d"] and "remove-optional-3d" not in x["steps"] for x in seen)


@pytest.mark.parametrize("fixed_html_bytes,large",[(51*MIB,False),(101*MIB,True)])
def test_50_and_100_mib_limits_keep_valid_viewer_and_deliver_all_facts(fixed_html_bytes,large):
    source=document();before=deepcopy(source)
    # Account for fixed HTML/font/script bytes separately without allocating 100 MiB in a unit test.
    measure=lambda value:fixed_html_bytes+measured(value)
    result=choose_resource_tier(source,measure_bytes=measure)
    grade=result["report"]["resource_grade"]
    assert source==before and result["viewer"]==source["viewer"]
    validate_public_viewer(result["viewer"])
    assert grade["optional_3d"] and grade["over_soft_limit"]
    assert grade["large_file"] is large
    assert grade["soft_limit_bytes"]==SOFT_LIMIT and grade["large_limit_bytes"]==LARGE_LIMIT
    assert grade["delivery_bytes"]==measure(result)
    assert "remove-optional-3d" not in grade["steps"] and "viewer_omitted" not in result["report"]
    assert result["counts"]==source["counts"]
    assert result["issues"][0]["condition_groups"]==source["issues"][0]["condition_groups"]
    assert "image_asset" in result["evidence"][0]
    if large:
        assert "大文件" in result["report"]["resource_note"]


def test_historical_fixed_grade_without_3d_is_preserved_without_reselection():
    source=document();source.pop("viewer")
    source["report"].update({"viewer_omitted":True,"manual_note":"新增离线备注","resource_note":"原交付说明",
        "resource_grade":{"fixed":True,"optional_3d":False,"supplementary_views":True,
                          "steps":["remove-optional-3d"],"delivery_bytes":123,
                          "future_metadata":{"nested":["preserve",{"value":0}]}}})
    before=deepcopy(source)
    result=choose_resource_tier(source,measure_bytes=lambda _:pytest.fail("Historical grades must not be measured or reselected"))
    assert result==before and source==before and result is not source
    assert "viewer" not in result and result["report"]["viewer_omitted"] is True


def test_unknown_shared_raster_protects_verified_use_and_fixed_grade_is_not_reselected():
    source=document();source["evidence"].append({"data_uri":source["evidence"][0]["data_uri"]})
    result=choose_resource_tier(source,measure_bytes=measured,soft_limit=1)
    assert result["image_assets"][result["evidence"][0]["image_asset"]]==source["evidence"][0]["data_uri"]
    result["report"]["manual_note"]="新增离线备注"*1000
    assert choose_resource_tier(result,measure_bytes=lambda _:pytest.fail("Fixed grade must not be recalculated"),soft_limit=0)==result


def test_tiny_highlight_readability_floor_retains_original_pixels():
    source=document();source["evidence"][0]["raster_min_long_edge"]=1800
    result=choose_resource_tier(source,measure_bytes=measured,soft_limit=1)
    assert result["image_assets"][result["evidence"][0]["image_asset"]]==source["evidence"][0]["data_uri"]
    assert result["report"]["resource_grade"]["image_long_edge"] is None


def test_protected_image_is_not_removed_merely_because_also_marked_appendix():
    source=document();source["evidence"][0]["appendix"]=True
    result=choose_resource_tier(source,measure_bytes=measured,soft_limit=1)
    assert "image_asset" in result["evidence"][0]


def test_small_report_stops_after_lossless_pack_without_visible_degradation_note():
    result=choose_resource_tier(document(),measure_bytes=measured,soft_limit=10**9)
    assert not result["report"]["resource_grade"]["steps"]
    assert result["report"]["resource_grade"]["delivery_bytes"]==measured(result)
    assert "resource_note" not in result["report"] and "viewer" in result


def test_budget_keeps_static_selection_layers_and_valid_embedded_3d():
    source = document()
    base, mask = raster("gray", 64), raster("orange", 64)
    source["evidence"][0]["hover_layers"] = {
        "base_uri": base, "items": {"1": {"data_uri": mask}}
    }
    source["evidence"].append({"data_uri": mask})
    source["evidence"][0]["hover_image_indices"] = {"1": 2}
    before = deepcopy(source)
    result = choose_resource_tier(source, measure_bytes=measured, soft_limit=1)
    assert source == before and result["viewer"] == source["viewer"]
    validate_public_viewer(result["viewer"])
    layers = result["evidence"][0]["hover_layers"]
    assert result["image_assets"][layers["base_asset"]] == base
    assert result["image_assets"][layers["items"]["1"]["asset"]] == mask
    index = result["evidence"][0]["hover_image_indices"]["1"]
    assert result["image_assets"][result["evidence"][index]["image_asset"]] == mask
    assert result["issues"][0]["supplementary_image_indices"] == []


@pytest.mark.parametrize("force_budget",[False,True])
def test_real_serialized_html_budget_theme_assets_and_fixed_reopen(tmp_path,monkeypatch,force_budget):
    from playwright.sync_api import sync_playwright
    import tools.dfm.reporting.report_resources as resources
    factory=runpy.run_path(str(Path(__file__).with_name("test_fact_renderer.py")))["public_document"]
    doc=factory(1);doc["evidence"]=[{"data_uri":raster("white",64),"data_uri_dark":raster("black",64),"caption":"必要模型图"}]
    doc["report"]["overview_image_index"]=0;doc["issues"][0]["image_index"]=0
    doc["viewer"]=valid_viewer()
    doc["issues"][0]["location"]={"kind":"range","text":"所在范围"}
    if force_budget:
        monkeypatch.setattr(resources,"SOFT_LIMIT",1);monkeypatch.setattr(resources,"LARGE_LIMIT",2)
    before=deepcopy(doc)
    result=render_fact_document(doc,tmp_path/"render")
    assert doc==before
    html=result["html"].read_text(encoding="utf8")
    import re
    delivered=json.loads(re.search(r'<script id="reportDocument" type="application/json">(.*?)</script>',html,re.S)[1])
    grade=delivered["report"]["resource_grade"]
    assert grade["delivery_bytes"]==len(html.encode("utf8"))==result["html"].stat().st_size
    assert grade["large_file"]==force_budget and len(delivered["image_assets"])==2
    assert grade["optional_3d"] and delivered["viewer"]==doc["viewer"]
    assert "remove-optional-3d" not in grade["steps"] and "viewer_omitted" not in delivered["report"]
    _validate_public_document(delivered)
    audit=json.loads((result["html"].parent/"render-verification.json").read_text(encoding="utf8"))
    assert audit["resources"]["html_utf8_bytes"]==grade["delivery_bytes"]
    assert not any(row["overflow"] or row["small"] for row in audit["layout_audit"])
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        page=browser.new_page();page.goto(result["html"].as_uri());page.wait_for_function("window.reportRuntime?.interactiveReady")
        assert page.locator("img[data-evidence]").first.get_attribute("src")==doc["evidence"][0]["data_uri"]
        page.evaluate("reportRuntime.setTheme(true)")
        assert page.locator("img[data-evidence]").first.get_attribute("src")==doc["evidence"][0]["data_uri_dark"]
        after=page.evaluate("reportRuntime.document.report.resource_grade")
        assert after==grade
        assert not page.evaluate("reportRuntime.editor.locked")
        edited=page.evaluate("""async()=>{const d=reportRuntime.document;d.summary.manual_note='新增人工备注，保持必要图和资源。'.repeat(120);
          await reportRuntime.repaginate();return await reportRuntime.editor.serialize();}""")
        edited_doc=json.loads(re.search(r'<script id="reportDocument" type="application/json">(.*?)</script>',edited,re.S)[1])
        assert edited_doc["report"]["resource_grade"]["delivery_bytes"]==len(edited.encode("utf8"))
        for key in ("image_long_edge","optional_3d","supplementary_views","steps"):
            assert edited_doc["report"]["resource_grade"][key]==grade[key]
        assert edited_doc["image_assets"]==delivered["image_assets"]
        assert edited_doc["viewer"]==delivered["viewer"]
        assert edited_doc["report"].get("resource_note")==delivered["report"].get("resource_note")
        assert edited_doc["report"]["local_revision"]==delivered["report"]["local_revision"]
        browser.close()
