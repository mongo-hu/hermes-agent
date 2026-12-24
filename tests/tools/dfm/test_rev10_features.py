"""Revision 10 regression tests: issue-map, aggregate faint + contour, neutral cover, single-dot tip & post-scroll flash."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from PIL import Image
import pytest

from tools.dfm.evidence.planner import prepare_scene
from tools.dfm.reporting.fact_evidence import _ISO, _draw
from tools.dfm.reporting.fact_renderer import render_fact_document
from tools.dfm.reporting.issue_map import (
    build_badge_spec,
    cluster_issue_map_anchors,
    eligible_issue_map_blocks,
    layout_issue_map_markers,
    partition_issue_map_block,
)

ALLOWED_MARKER_KEYS = {"number", "kind", "anchor", "label", "leader", "leader_end", "group_id", "group_center"}
FORBIDDEN_SAMPLE_KEYS = {"numbers", "text", "tspans", "shape", "radius", "rx", "bbox", "font_size", "font_size_design"}


def _box_scene(x0=0.0, x1=10.0, y0=0.0, y1=10.0, z0=0.0, z1=4.0):
    verts = [
        [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
        [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ]
    tris = [
        [0, 2, 1], [0, 3, 2],  # bottom (-Z)
        [4, 5, 6], [4, 6, 7],  # top (+Z)
        [0, 1, 5], [0, 5, 4],  # front (-Y)
        [2, 3, 7], [2, 7, 6],  # back (+Y)
        [0, 4, 7], [0, 7, 3],  # left (-X)
        [1, 2, 6], [1, 6, 5],  # right (+X)
    ]
    return prepare_scene({
        "primitives": [{
            "primitive_id": "box",
            "render_mesh_snapshot_id": "mesh-1",
            "vertices": verts,
            "triangles": tris,
        }]
    })


def _tref(tid: int) -> dict:
    return {"render_mesh_snapshot_id": "mesh-1", "primitive_id": "box", "triangle_id": tid}


def test_issue_map_two_pass_merge_departing_leaders_and_zero_added_fields():
    # Pass 1 chains: (800,500)+(812,500) -> centroid (806,500); (818,500) starts new group since dist(800,818)=18>=14,
    # yet dist(centroid=(806,500), (818,500)) = 12 < 14 -> Pass 2 MUST merge them!
    # Plus an unmerged 14-24px neighbor at (832,500) (dist from 818 is 14>=14, dist from merged centroid (810,500) = 22px in [14, 24)).
    entries = [
        {"number": 1, "kind": "range", "anchor": [800.0, 500.0]},
        {"number": 2, "kind": "range", "anchor": [812.0, 500.0]},
        {"number": 3, "kind": "range", "anchor": [818.0, 500.0]},
        {"number": 4, "kind": "range", "anchor": [832.0, 500.0]},
        {"number": 5, "kind": "range", "anchor": [650.0, 450.0]},
    ]
    clusters = cluster_issue_map_anchors(entries)
    assert len(clusters) == 3
    assert sorted(c["members"] for c in clusters) == [[1, 2, 3], [4], [5]]
    for i, a in enumerate(clusters):
        for b in clusters[i + 1 :]:
            assert math.dist(a["centroid"], b["centroid"]) >= 14.0

    markers, audit = layout_issue_map_markers(entries)
    assert markers is not None
    assert len(markers) == 5
    assert audit["overlap_count"] == 0
    assert audit["leader_cross_count"] == 0
    assert audit["leader_anchor_cross_count"] == 0

    by_num = {m["number"]: m for m in markers}
    for e in entries:
        m = by_num[e["number"]]
        assert set(m.keys()) <= ALLOWED_MARKER_KEYS
        assert not (set(m.keys()) & FORBIDDEN_SAMPLE_KEYS)
        # Every issue retains its exact own anchor!
        assert m["anchor"] == e["anchor"]

    # Check the 14-24px pair ({1,2,3} centroid vs 4): leaders depart strictly away (angle >= 90 deg, dot <= 0)
    g_leader = next(m for m in markers if m.get("group_id") == by_num[1]["group_id"] and m.get("leader"))
    a1, e1 = g_leader["group_center"], g_leader["leader_end"]
    a2, e2 = by_num[4]["anchor"], by_num[4]["leader_end"]
    assert 14.0 <= math.dist(a1, a2) < 24.0
    dot1 = (a2[0] - a1[0]) * (e1[0] - a1[0]) + (a2[1] - a1[1]) * (e1[1] - a1[1])
    dot2 = (a1[0] - a2[0]) * (e2[0] - a2[0]) + (a1[1] - a2[1]) * (e2[1] - a2[1])
    assert dot1 <= 1e-6 and dot2 <= 1e-6


def test_issue_map_dense_clusters_keep_original_candidate_order():
    # Frozen placements from the exhaustive candidate search, including
    # non-consecutive members whose leader is emitted only once.
    points = [{"number": i + 1, "kind": "range", "anchor": [312 + i * 67 % 407, 266 + i * 43 % 261]}
              for i in range(24)]
    points[2]["anchor"] = [315, 267]
    [(entries, markers, audit)] = partition_issue_map_block(list(reversed(points)))
    assert entries == points
    assert [m["label"] for m in markers if m.get("leader", True)] == [
        [253.0, 227.5], [430.6, 263.4], [379.9, 400.8], [695.6, 406.8],
        [765.5, 474.2], [739.8, 565.3], [241.0, 311.4],
    ]
    assert audit["group_count"] == 7 and audit["max_leader_source_px"] == 118.32


def test_issue_map_balanced_partition_and_non_last_reduction_metadata():
    # 52 well-spaced points -> greedy [30, 22] (2 pages) -> balanced [26, 26], extra=0.
    pts_52 = [
        {"number": i + 1, "kind": "range", "anchor": [260.0 + (i % 13) * 85.0, 220.0 + (i // 13) * 190.0]}
        for i in range(52)
    ]
    parts_52 = partition_issue_map_block(pts_52)
    assert [len(p[0]) for p in parts_52] == [26, 26]
    assert parts_52[0][2]["initial_greedy_sizes"] == [30, 22]
    assert parts_52[0][2]["balanced_sizes"] == [26, 26]
    assert parts_52[0][2]["extra_pages_added"] == 0
    assert parts_52[0][2]["is_last_in_block"] is False
    assert parts_52[1][2]["is_last_in_block"] is True
    # Issue numbers strictly ascending and 1-to-1 partitioned
    assert [e["number"] for p in parts_52 for e in p[0]] == list(range(1, 53))

    # 74 well-spaced points -> greedy [30, 30, 14] (3 pages) -> balanced [25, 25, 24], extra=0.
    pts_74 = [
        {"number": i + 1, "kind": "range", "anchor": [220.0 + (i % 15) * 80.0, 180.0 + (i // 15) * 160.0]}
        for i in range(74)
    ]
    parts_74 = partition_issue_map_block(pts_74)
    assert [len(p[0]) for p in parts_74] == [25, 25, 24]
    assert parts_74[0][2]["extra_pages_added"] == 0
    assert [e["number"] for p in parts_74 for e in p[0]] == list(range(1, 75))


def test_faint_contour_nonzero_and_aggregate_faint_triggers(tmp_path: Path):
    prepared = _box_scene(z1=10.0)
    # On a 10x10x10 cube from _ISO, top (~30%) and front (~41%) are each <50% individually,
    # while combined (~71%) > 50% -> triggers aggregate_faint and unified yellow contour!
    patches = [
        {
            "patch_id": "p1",
            "public_issue_number": 1,
            "coverage_mode": "contributing_regions",
            "triangle_refs": [_tref(2), _tref(3)],  # top (+Z)
        },
        {
            "patch_id": "p2",
            "public_issue_number": 2,
            "coverage_mode": "contributing_regions",
            "triangle_refs": [_tref(4), _tref(5)],  # front (-Y)
        },
    ]
    out_png = tmp_path / "agg_faint.png"
    camera, _ = _draw(prepared, _ISO, patches, out_png, 1, whole_model=True, include_markers=False)
    assert camera["aggregate_faint"] is True
    assert set(camera["large_range_issues"]) == {1, 2}
    assert camera["contour_pixel_count"] > 100

    # Verify yellow contour color (216, 158, 22) is actually composited into the PNG
    arr = np.asarray(Image.open(out_png).convert("RGBA"))
    r, g, b, a = arr[:, :, 0].astype(int), arr[:, :, 1].astype(int), arr[:, :, 2].astype(int), arr[:, :, 3]
    contour_mask = (a > 200) & (np.abs(r - 216) <= 20) & (np.abs(g - 158) <= 20) & (np.abs(b - 22) <= 25)
    assert int(np.count_nonzero(contour_mask)) > 100


def test_rev10_cover_single_dot_tip_and_issue_map_browser(tmp_path: Path):
    from playwright.sync_api import sync_playwright

    # Create a tiny valid PNG for cover/overview/issue-map images
    im_path = tmp_path / "blank.png"
    Image.new("RGBA", (1600, 1067), (230, 234, 240, 255)).save(im_path)
    import base64
    uri = "data:image/png;base64," + base64.b64encode(im_path.read_bytes()).decode("ascii")

    # 15 single-numeric issues in check 0 (triggers issue-map); 1 single-numeric issue in check 1 (card + single-dot tip)
    map_nums = list(range(1, 16))
    card_num = 16
    all_nums = map_nums + [card_num]
    markers = [
        {"number": n, "kind": "range", "anchor": [400.0 + (n % 5) * 140.0, 300.0 + (n // 5) * 140.0]}
        for n in map_nums
    ]
    laid_markers, _ = layout_issue_map_markers(markers)
    assert laid_markers is not None

    graph_many = {
        "kind": "range", "operator": ">=",
        "axis": {"min": 0, "max": 5, "unit": "°"},
        "bands": [{"from": 1.0, "to": None}],
        "thresholds": [{"value": 1.0}],
        "points": [{"value": 0.0, "state": "fail", "part_name": f"加强筋 {n}", "issue_number": n} for n in map_nums],
    }
    graph_one = {
        "kind": "range", "operator": ">=",
        "axis": {"min": 0, "max": 5, "unit": "°"},
        "bands": [{"from": 1.0, "to": None}],
        "thresholds": [{"value": 1.0}],
        "points": [{"value": 0.0, "state": "fail", "part_name": "侧壁 1", "issue_number": card_num}],
    }
    doc = {
        "schema_version": "dfm.report-document/v2",
        "report": {
            "public_id": "DFM-20261209-K7Q2M9X4T8PA",
            "display_name": "构造定位图验证件",
            "analysis_date": "2026-12-09",
            "process": "注塑成型",
            "ruleset_label": "V1.0.15 正式规则集",
            "local_revision": 0,
            "cover_image_index": 0,
            "overview_image_index": 1,
            "disclosures": [],
        },
        "counts": {
            "evaluations": {"pass": 0, "fail": len(all_nums), "indeterminate": 0, "not_applicable": 0, "total": len(all_nums)},
            "checks": {"configured": 2, "evaluated": 2, "failed": 2, "incomplete": 0, "unsupported": 0, "overlap_note": ""},
        },
        "categories": [{
            "number": 1, "name": "脱模类风险", "check_count": 2, "issue_numbers": all_nums,
            "overview_image_index": 1,
            "checks": [
                {
                    "display_name": "加强筋拔模角", "context": "外观面", "requirement": "≥ 1°",
                    "counts": {"fail": len(map_nums), "pass": 0, "indeterminate": 0, "not_applicable": 0, "total": len(map_nums)},
                    "rule_explanation": "加强筋需留拔模角。", "rule_advice": "加大拔模角。",
                    "issue_numbers": map_nums, "distribution": graph_many,
                },
                {
                    "display_name": "外壁拔模角", "context": "外观面", "requirement": "≥ 1°",
                    "counts": {"fail": 1, "pass": 0, "indeterminate": 0, "not_applicable": 0, "total": 1},
                    "rule_explanation": "外壁需留拔模角。", "rule_advice": "加大拔模角。",
                    "issue_numbers": [card_num], "distribution": graph_one,
                },
            ],
            "other_checks": [], "interpretation": {"status": "disabled", "text": ""}, "manual_note": "",
        }],
        "issues": [
            {
                "number": n, "primary_category_number": 1, "category_numbers": [1],
                "check_block_index": 0 if n in map_nums else 1,
                "part_name": f"加强筋 {n}" if n in map_nums else "侧壁 1",
                "check_name": "加强筋拔模角" if n in map_nums else "外壁拔模角",
                "context": "外观面",
                "location": {"kind": "range", "text": "所在范围（穿透显示）"},
                "image_index": 2 if n in map_nums else 3,
                "measured": [{"label": "拔模角", "value": 0.0, "text": "0°", "unit": "°"}],
                "requirement_text": "≥ 1°",
                "judgment": graph_one if n == card_num else {**graph_many, "points": [graph_many["points"][n - 1]]},
                "condition_groups": [{
                    "label": "第1组", "logic_text": "须同时满足", "group_unmet_count": 1,
                    "conditions": [{
                        "label": "拔模角", "operator": ">=", "actual": 0.0, "expected": 1.0,
                        "unit": "°", "measured_text": "0°", "requirement_text": "≥ 1°", "state": "fail", "text": "",
                    }],
                }],
                "notes": [],
            }
            for n in all_nums
        ],
        "gaps": [],
        "summary": {"ai": {"status": "disabled", "text": ""}, "manual_note": "", "actions": []},
        "evidence": [
            {"data_uri": uri, "mime": "image/png", "caption": "整件模型；固定等轴视图。", "display_note": "", "view_name": "整件视图", "issue_numbers": [], "location_kind": "overview", "viewport": [1600, 1067], "markers": []},
            {"data_uri": uri, "mime": "image/png", "caption": "整件模型；穿透显示。黄色为所在范围。", "display_note": "穿透显示", "view_name": "整件视图", "issue_numbers": all_nums, "location_kind": "overview", "viewport": [1600, 1067], "markers": []},
            {"data_uri": uri, "mime": "image/png", "caption": "黄色是问题所在范围，不是准确的问题区域。", "display_note": "穿透显示", "view_name": "问题定位视图", "issue_numbers": map_nums, "location_kind": "issue_map", "viewport": [1600, 1067], "markers": laid_markers},
            {"data_uri": uri, "mime": "image/png", "caption": "穿透显示；黄色为参与计算的所在范围，不表示准确缺陷区域。", "display_note": "穿透显示", "view_name": "问题位置", "issue_numbers": [card_num], "location_kind": "range", "viewport": [1600, 1067], "markers": []},
        ],
    }

    rendered = render_fact_document(doc, tmp_path / "out", include_black_pdf=False)
    plan = json.loads(rendered["page_plan"].read_text(encoding="utf-8"))
    kinds = [p["kind"] for p in plan["pages"]]
    assert "issue-map" in kinds
    assert "issues" in kinds

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(rendered["html"].as_uri())
            page.wait_for_function("window.reportRuntime?.interactiveReady")

            # 1) Cover has ZERO location legend and ZERO x-ray toggle (Rev-10 §2.1.3)
            assert page.locator("#coverModel .lg").count() == 0
            assert page.locator("#coverModel .rv-xray-wrap").count() == 0

            # 2) Single-issue distribution dot tooltip omits "都是" (Rev-10 §2.1.4)
            single_tip = page.locator('[data-check-block="1:1"] .dot.f[data-p="16"]').get_attribute("data-distribution-tip")
            assert single_tip is not None
            assert "都是" not in single_tip
            assert "0°" in single_tip and "未通过" in single_tip

            # 3) Category check-block tail label references "定位图" for map block
            map_block_cpg = page.locator('[data-check-block="1:0"] .cpg').text_content()
            assert "定位图" in map_block_cpg

            # 4) Issue-map page has exact Rev-10 caption, 15 table rows, and zero-added-fields SVG markers
            map_stage = page.locator('#reportPages .stage[data-page-kind="issue-map"]').first
            assert map_stage.locator(".issue-map-row").count() == 15
            assert map_stage.locator(".issue-map-legend .i3").text_content() == "黄色是问题所在范围，不是准确的问题区域。"
            assert map_stage.locator(".marker-layer [data-map-issues]").count() == 15

            # 5) Jump to issue 5 scrolls to issue-map page and flashes row 5 AFTER entering viewport
            page.evaluate("window.scrollTo(0, 0)")
            page.evaluate("window.reportRuntime.jumpToIssue(5)")
            page.wait_for_function("document.querySelector('.issue-map-row[data-issue=\"5\"]')?.classList.contains('issue-map-flash')", timeout=3000)
            in_vp = page.evaluate("""() => {
              const r = document.querySelector('.issue-map-row[data-issue="5"]').getBoundingClientRect();
              return r.bottom > 0 && r.top < window.innerHeight;
            }""")
            assert in_vp is True
        finally:
            browser.close()
