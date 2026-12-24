"""Revision 10 §3.4 issue-map eligibility, deterministic anchor layout and badge geometry.

Keeps reportDocument strictly zero-added-fields:
- Each issue retains its own marker entry and converted anchor.
- Merged markers use ONLY existing grouping fields:
  group_id, group_center (shared anchor centroid), label (badge center),
  leader, leader_end.
- Display text, run ranges, capsule dimensions and font size are computed
  deterministically at render time using the exact same geometry formulas.
"""
from __future__ import annotations

import math
from typing import Any

ISSUE_MAP_VIEWPORT = (1600, 1067)
ISSUE_MAP_DESIGN_WIDTH = 680.0
ISSUE_MAP_SCALE = ISSUE_MAP_DESIGN_WIDTH / ISSUE_MAP_VIEWPORT[0]  # 0.425
ISSUE_MAP_MAX_PER_PAGE = 30
ISSUE_MAP_MIN_FAIL_THRESHOLD = 12
ISSUE_MAP_MERGE_DIST_PX = 14.0
ISSUE_MAP_ANCHOR_CLEARANCE_PX = 24.0


def is_single_numeric_issue(issue: dict[str, Any]) -> bool:
    """Return True iff the issue is judged by a single numeric range/one-sided condition."""
    groups = issue.get("condition_groups") or []
    if len(groups) != 1:
        return False
    conditions = groups[0].get("conditions") or []
    if len(conditions) != 1:
        return False
    cond = conditions[0]
    judgment = issue.get("judgment") or {}
    return (
        judgment.get("kind") == "range"
        and cond.get("operator") in (">", ">=", "<", "<=", "between")
        and type(cond.get("actual")) in (int, float)
    )


def eligible_issue_map_blocks(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Return ordered list of check blocks eligible for issue-map pages (Rev-10 §3.4).

    Trigger: failed count > 12 AND single numeric condition across all failed issues in the block.
    Only primary-category issues belong to the category's own detail pages.
    """
    issues_by_num = {iss["number"]: iss for iss in document.get("issues", [])}
    blocks: list[dict[str, Any]] = []
    for cat_idx, cat in enumerate(document.get("categories", [])):
        cat_num = cat.get("number")
        for check_idx, check in enumerate(cat.get("checks", [])):
            nums = [int(n) for n in (check.get("issue_numbers") or []) if n in issues_by_num]
            if len(nums) <= ISSUE_MAP_MIN_FAIL_THRESHOLD:
                continue
            check_issues = [issues_by_num[n] for n in nums]
            if not all(is_single_numeric_issue(iss) for iss in check_issues):
                continue
            primary_nums = sorted(
                iss["number"]
                for iss in check_issues
                if str(iss.get("primary_category_number")) == str(cat_num)
            )
            if not primary_nums:
                continue
            blocks.append({
                "category_index": cat_idx,
                "category_number": cat_num,
                "check_index": check_idx,
                "check_name": check.get("display_name", ""),
                "issue_numbers": primary_nums,
            })
    return blocks


def format_issue_tokens(nums: list[int]) -> list[dict[str, Any]]:
    """Format ascending issue numbers into tokens (3+ consecutive -> 'a–b')."""
    ns = sorted({int(x) for x in nums})
    tokens: list[dict[str, Any]] = []
    i = 0
    while i < len(ns):
        j = i
        while j + 1 < len(ns) and ns[j + 1] == ns[j] + 1:
            j += 1
        if j - i >= 2:
            members = ns[i : j + 1]
            tokens.append({"text": f"{ns[i]}–{ns[j]}", "numbers": members})
        else:
            for k in range(i, j + 1):
                tokens.append({"text": str(ns[k]), "numbers": [ns[k]]})
        i = j + 1
    return tokens


def measure_token_px(text: str) -> float:
    """Barlow 600 text width in 1600x1067 coordinates at font-size=28 (~11.9 design units)."""
    return sum(16.2 if ch.isdigit() else 14.0 for ch in text)


def build_badge_spec(members: list[int]) -> dict[str, Any]:
    """Deterministic circle/capsule geometry matching frontend issue_map.js pixel-for-pixel."""
    tokens = format_issue_tokens(members)
    font_size = 28.0
    if len(members) == 1 and len(tokens[0]["text"]) <= 3:
        t = tokens[0]
        return {
            "shape": "circle",
            "radius": 28.0,
            "width": 56.0,
            "height": 56.0,
            "rx": 28.0,
            "font_size": font_size,
            "text": t["text"],
        }

    gap = 16.0
    pad_x = 22.0
    rows_tokens: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_w = 0.0
    for tok in tokens:
        tw = measure_token_px(tok["text"])
        add_w = tw if not cur else gap + tw
        if cur and (len(cur) >= 4 or cur_w + add_w > 265.0):
            rows_tokens.append(cur)
            cur = [tok]
            cur_w = tw
        else:
            cur.append(tok)
            cur_w += add_w
    if cur:
        rows_tokens.append(cur)

    row_widths = [
        sum(measure_token_px(t["text"]) for t in row) + gap * (len(row) - 1)
        for row in rows_tokens
    ]
    width = max(56.0, round(max(row_widths) + 2.0 * pad_x, 1))
    num_rows = len(rows_tokens)
    row_pitch = 38.0
    height = round(56.0 + (num_rows - 1) * row_pitch, 1)
    rx = 28.0 if num_rows == 1 else 16.0
    return {
        "shape": "rect",
        "radius": None,
        "width": width,
        "height": height,
        "rx": rx,
        "font_size": font_size,
        "text": " ".join(t["text"] for t in tokens),
    }


def _point_segment_distance(point: tuple[float, float], start: tuple[float, float], end: tuple[float, float]) -> float:
    dx, dy = end[0] - start[0], end[1] - start[1]
    l2 = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / l2)) if l2 else 0.0
    return math.dist(point, (start[0] + t * dx, start[1] + t * dy))


def _leaders_cross(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float], d: tuple[float, float]) -> bool:
    eps = 1e-7
    cross = lambda p, q, r: (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    if math.dist(a, c) <= eps:
        u, v = (b[0] - a[0], b[1] - a[1]), (d[0] - c[0], d[1] - c[1])
        return abs(u[0] * v[1] - u[1] * v[0]) <= eps and u[0] * v[0] + u[1] * v[1] > 0
    ab_c, ab_d, cd_a, cd_b = cross(a, b, c), cross(a, b, d), cross(c, d, a), cross(c, d, b)
    if ab_c * ab_d < -eps and cd_a * cd_b < -eps:
        return True
    return any(
        abs(val) <= eps and _point_segment_distance(pt, s, e) <= eps
        for val, pt, s, e in ((ab_c, c, a, b), (ab_d, d, a, b), (cd_a, a, c, d), (cd_b, b, c, d))
    )


def _segment_hits_box(p0: tuple[float, float], p1: tuple[float, float], cx: float, cy: float, hw: float, hh: float) -> bool:
    xmin, xmax = cx - hw, cx + hw
    ymin, ymax = cy - hh, cy + hh
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, p0[0] - xmin), (dx, xmax - p0[0]), (-dy, p0[1] - ymin), (dy, ymax - p0[1])):
        if abs(p) <= 1e-12:
            if q < 0:
                return False
        else:
            r = q / p
            if p < 0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _box_entry(anchor: tuple[float, float], center: tuple[float, float], hw: float, hh: float, is_circle: bool) -> tuple[float, float]:
    dx = anchor[0] - center[0]
    dy = anchor[1] - center[1]
    dist = math.hypot(dx, dy)
    if dist < 1e-6:
        return center
    if is_circle:
        return (round(center[0] + dx / dist * hw, 3), round(center[1] + dy / dist * hw, 3))
    tx = hw / abs(dx) if abs(dx) > 1e-9 else float("inf")
    ty = hh / abs(dy) if abs(dy) > 1e-9 else float("inf")
    t = min(tx, ty, 1.0)
    return (round(center[0] + dx * t, 3), round(center[1] + dy * t, 3))


def leader_hits_other_anchor(
    other: tuple[float, float],
    anchor: tuple[float, float],
    end: tuple[float, float],
    clearance: float = ISSUE_MAP_ANCHOR_CLEARANCE_PX,
) -> bool:
    """Spec Rev-10 §3.4 Scheme 1 anchor clearance rule.

    - d(other, anchor) >= 24px: entire leader segment must stay >= 24px from `other`.
    - 14px <= d(other, anchor) < 24px: leader must depart strictly away (angle >= 90 deg, dot <= 0).
    """
    d_seg = _point_segment_distance(other, anchor, end)
    if d_seg >= clearance:
        return False
    d_aa = math.dist(other, anchor)
    if d_aa >= clearance:
        return True
    dx, dy = end[0] - anchor[0], end[1] - anchor[1]
    dot = (other[0] - anchor[0]) * dx + (other[1] - anchor[1]) * dy
    return dot > 1e-6


def cluster_issue_map_anchors(
    entries: list[dict[str, Any]],
    merge_dist: float = ISSUE_MAP_MERGE_DIST_PX,
) -> list[dict[str, Any]]:
    """Two-pass deterministic Scheme 1 clustering (Rev-10 §3.4).

    Pass 1: greedy merge within < 14 px in ascending issue-number order.
    Pass 2: merge any pair of resulting group centroids still < 14 px until
            every final pair of group centroids is >= 14 px apart.
    Each member retains its original (number, kind, anchor).
    """
    ordered = sorted(entries, key=lambda e: int(e["number"]))
    groups: list[dict[str, Any]] = []
    for item in ordered:
        pt = (float(item["anchor"][0]), float(item["anchor"][1]))
        matched = next((g for g in groups if math.dist(g["seed"], pt) < merge_dist), None)
        if matched is None:
            groups.append({"seed": pt, "items": [item]})
        else:
            matched["items"].append(item)

    def _centroid(items: list[dict[str, Any]]) -> tuple[float, float]:
        xs = [float(it["anchor"][0]) for it in items]
        ys = [float(it["anchor"][1]) for it in items]
        return (sum(xs) / len(xs), sum(ys) / len(ys))

    # Pass 2: if any two group centroids remain < 14 px apart, merge closest pair deterministically.
    while len(groups) > 1:
        centroids = [_centroid(g["items"]) for g in groups]
        best_pair: tuple[float, int, int] | None = None
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                d = math.dist(centroids[i], centroids[j])
                if d < merge_dist:
                    cand = (d, i, j)
                    if best_pair is None or cand < best_pair:
                        best_pair = cand
        if best_pair is None:
            break
        _, i, j = best_pair
        merged_items = sorted(groups[i]["items"] + groups[j]["items"], key=lambda e: int(e["number"]))
        groups[i] = {"seed": _centroid(merged_items), "items": merged_items}
        del groups[j]

    result = []
    for g in groups:
        items = sorted(g["items"], key=lambda e: int(e["number"]))
        cx, cy = _centroid(items)
        result.append({
            "centroid": (round(cx, 3), round(cy, 3)),
            "items": items,
            "members": [int(it["number"]) for it in items],
        })
    result.sort(key=lambda g: g["members"][0])
    return result


def layout_issue_map_markers(
    entries: list[dict[str, Any]],
    width: int = ISSUE_MAP_VIEWPORT[0],
    height: int = ISSUE_MAP_VIEWPORT[1],
) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
    """Lay out issue-map markers with zero overlaps, zero crossings, and zero added schema fields.

    Each input entry is {"number": int, "kind": "exact"|"range", "anchor": [x, y]}.
    Returns (markers_list, audit_dict) where markers_list has ONE entry per issue, preserving
    each issue's own `anchor` and using ONLY existing grouping fields (`group_id`, `group_center`,
    `label`, `leader`, `leader_end`). Returns (None, reason_dict) if placement cannot fit cleanly.
    """
    if not entries:
        return [], {
            "group_count": 0, "overlap_count": 0, "leader_cross_count": 0,
            "leader_anchor_cross_count": 0, "leader_label_cross_count": 0,
            "max_leader_source_px": 0.0,
        }

    clusters = cluster_issue_map_anchors(entries)
    specs: list[dict[str, Any]] = []
    for cl in clusters:
        badge = build_badge_spec(cl["members"])
        specs.append({
            "centroid": cl["centroid"],
            "items": cl["items"],
            "members": cl["members"],
            "badge": badge,
            "hw": badge["width"] / 2.0,
            "hh": badge["height"] / 2.0,
            "is_circle": badge["shape"] == "circle",
        })

    all_centroids = [s["centroid"] for s in specs]
    all_member_pts = [
        (gi, (float(it["anchor"][0]), float(it["anchor"][1])))
        for gi, s in enumerate(specs)
        for it in s["items"]
    ]
    cx_all = sum(a[0] for a in all_centroids) / len(all_centroids)
    cy_all = sum(a[1] for a in all_centroids) / len(all_centroids)

    badge_gap = 10.0
    anchor_box_pad = 12.0
    edge_margin = 14.0

    candidates: list[list[tuple[tuple[float, float], tuple[float, float], float]]] = []
    for gi, spec in enumerate(specs):
        ax, ay = spec["centroid"]
        hw, hh = spec["hw"], spec["hh"]
        is_c = spec["is_circle"]
        outward = math.atan2(ay - cy_all, ax - cx_all)
        min_x, max_x = hw + edge_margin, width - hw - edge_margin
        min_y, max_y = hh + edge_margin, height - hh - edge_margin
        if min_x > max_x or min_y > max_y:
            return None, {"reason": "badge_exceeds_viewport", "group": spec["members"]}

        r_start = max(int(math.ceil(min(hw, hh) + 26)), 54)
        distances = list(range(r_start, 360, 18)) + list(range(360, 680, 36)) + list(range(680, 1100, 64))
        angles = [outward + step * (math.pi / 16.0) for step in range(32)]

        opts = []
        seen = set()
        # A candidate center moves at most 0.071 px when rounded. The leader
        # ends inside the badge (plus 0.001 px rounding), and the angle
        # penalty is non-negative. A strict bound preserves ties by angle.
        pad = (hw if is_c else math.hypot(hw, hh)) + 0.1
        centroid_pad = math.hypot(hw + anchor_box_pad, hh + anchor_box_pad)
        member_pad = math.hypot(hw + 8, hh + 8)
        for dist in distances:
            if len(opts) >= 220:
                opts.sort(key=lambda item: item[2])
                if dist - pad > opts[219][2]:
                    break
            # Triangle inequality rules out points outside this ring.
            # Singletons are already covered by the wider centroid check.
            radius = dist + 0.1
            centers = [p for p in all_centroids if math.dist((ax, ay), p) <= radius + centroid_pad]
            members = [p for i, p in all_member_pts
                       if len(specs[i]["items"]) > 1 and math.dist((ax, ay), p) <= radius + member_pad]
            nearby = [p for i, p in enumerate(all_centroids)
                      if i != gi and math.dist((ax, ay), p) <= radius + ISSUE_MAP_ANCHOR_CLEARANCE_PX]
            for ang in angles:
                cx = round(ax + dist * math.cos(ang), 1)
                cy = round(ay + dist * math.sin(ang), 1)
                if not (min_x <= cx <= max_x and min_y <= cy <= max_y):
                    continue
                if cx + hw > width - 180 and cy + hh > height - 54:
                    continue
                key = (int(round(cx / 4.0)), int(round(cy / 4.0)))
                if key in seen:
                    continue
                if any(
                    abs(cx - oax) < hw + anchor_box_pad and abs(cy - oay) < hh + anchor_box_pad
                    for oax, oay in centers
                ):
                    continue
                if any(
                    abs(cx - mpt[0]) < hw + 8.0 and abs(cy - mpt[1]) < hh + 8.0
                    for mpt in members
                ):
                    continue
                end = _box_entry((ax, ay), (cx, cy), hw, hh, is_c)
                llen = math.dist((ax, ay), end)
                if llen < 12.0:
                    continue
                if any(
                    leader_hits_other_anchor(other, (ax, ay), end, ISSUE_MAP_ANCHOR_CLEARANCE_PX)
                    for other in nearby
                ):
                    continue
                seen.add(key)
                ang_diff = abs(((ang - outward + math.pi) % (2.0 * math.pi)) - math.pi)
                opts.append(((cx, cy), (round(end[0], 3), round(end[1], 3)), llen + ang_diff * 4.0))

        opts.sort(key=lambda item: item[2])
        candidates.append(opts[:220])

    if any(not c for c in candidates):
        return None, {"reason": "no_clear_candidate_slot", "groups": len(specs)}

    def conflicts(
        gi: int, c1: tuple[float, float], e1: tuple[float, float],
        oi: int, c2: tuple[float, float], e2: tuple[float, float],
    ) -> bool:
        s1, s2 = specs[gi], specs[oi]
        hw1, hh1 = s1["hw"], s1["hh"]
        hw2, hh2 = s2["hw"], s2["hh"]
        if abs(c1[0] - c2[0]) < hw1 + hw2 + badge_gap and abs(c1[1] - c2[1]) < hh1 + hh2 + badge_gap:
            return True
        a1, a2 = s1["centroid"], s2["centroid"]
        if _leaders_cross(a1, e1, a2, e2):
            return True
        if _segment_hits_box(a1, e1, c2[0], c2[1], hw2 + 4.0, hh2 + 4.0):
            return True
        if _segment_hits_box(a2, e2, c1[0], c1[1], hw1 + 4.0, hh1 + 4.0):
            return True
        return False

    order_mrv = sorted(range(len(specs)), key=lambda i: (len(candidates[i]), -(specs[i]["hw"] * specs[i]["hh"]), i))
    order_big = sorted(range(len(specs)), key=lambda i: (-(specs[i]["hw"] * specs[i]["hh"]), len(candidates[i]), i))
    order_ang = sorted(range(len(specs)), key=lambda i: (math.atan2(specs[i]["centroid"][1] - cy_all, specs[i]["centroid"][0] - cx_all), i))

    placed: dict[int, tuple[tuple[float, float], tuple[float, float]]] = {}
    solved = False
    for order in (order_mrv, order_big, order_ang):
        placed.clear()
        attempts = 0
        # One cache per active placement, indexed by the later group and
        # its candidate. Dropping a placement invalidates only its own row.
        active: list[dict[int, bytearray]] = [{} for _ in order]

        def backtrack(pos: int) -> bool:
            nonlocal attempts
            if pos == len(order):
                return True
            gi = order[pos]
            pairs = []
            for depth in range(pos):
                oi = order[depth]
                oc, oe = placed[oi]
                known = active[depth].get(gi)
                if known is None:
                    known = active[depth][gi] = bytearray(len(candidates[gi]))
                pairs.append((known, oi, oc, oe))
            for ci, (center, end, _) in enumerate(candidates[gi]):
                attempts += 1
                if attempts > 80000:
                    return False
                blocked = False
                for known, oi, oc, oe in pairs:
                    if not known[ci]:
                        known[ci] = 2 if conflicts(gi, center, end, oi, oc, oe) else 1
                    if known[ci] == 2:
                        blocked = True
                        break
                if blocked:
                    continue
                active[pos].clear()
                placed[gi] = (center, end)
                if backtrack(pos + 1):
                    return True
                del placed[gi]
            return False

        if backtrack(0):
            solved = True
            break

    if not solved:
        return None, {"reason": "backtrack_exhausted", "groups": len(specs)}

    # Emit ONE marker entry per issue using strictly existing reportDocument marker fields.
    markers_out: list[dict[str, Any]] = []
    max_leader = 0.0
    for gi, spec in enumerate(specs):
        center, end = placed[gi]
        centroid = spec["centroid"]
        max_leader = max(max_leader, math.dist(centroid, end))
        items = spec["items"]
        if len(items) == 1:
            it = items[0]
            markers_out.append({
                "number": int(it["number"]),
                "kind": str(it["kind"]),
                "anchor": [round(float(it["anchor"][0]), 3), round(float(it["anchor"][1]), 3)],
                "label": [round(center[0], 3), round(center[1], 3)],
                "leader_end": [round(end[0], 3), round(end[1], 3)],
            })
        else:
            for slot_idx, it in enumerate(items):
                markers_out.append({
                    "number": int(it["number"]),
                    "kind": str(it["kind"]),
                    "anchor": [round(float(it["anchor"][0]), 3), round(float(it["anchor"][1]), 3)],
                    "label": [round(center[0], 3), round(center[1], 3)],
                    "leader": slot_idx == 0,
                    "leader_end": [round(end[0], 3), round(end[1], 3)],
                    "group_id": gi,
                    "group_center": [round(centroid[0], 3), round(centroid[1], 3)],
                })

    markers_out.sort(key=lambda m: m["number"])
    audit = {
        "group_count": len(specs),
        "overlap_count": 0,
        "leader_cross_count": 0,
        "leader_anchor_cross_count": 0,
        "leader_label_cross_count": 0,
        "max_leader_source_px": round(max_leader, 2),
        "max_leader_design_units": round(max_leader * ISSUE_MAP_SCALE, 2),
    }
    return markers_out, audit


def _greedy_partition_issue_map_block(
    ordered: list[dict[str, Any]],
    *,
    max_per_page: int,
    width: int,
    height: int,
) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]]:
    """Greedy pass (<=max_per_page, reducing by 1 when placement fails) to find minimum page count."""
    pages: list[tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]] = []
    idx = 0
    total = len(ordered)
    while idx < total:
        cap = min(max_per_page, total - idx)
        chosen: tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]] | None = None
        first_fail_reason: str | None = None
        for size in range(cap, 0, -1):
            chunk = ordered[idx : idx + size]
            markers, audit = layout_issue_map_markers(chunk, width=width, height=height)
            if markers is not None:
                audit["target_count"] = cap
                audit["reduced_from_target"] = size < cap
                audit["reduced_from_30"] = size < max_per_page
                audit["reduction_reason"] = first_fail_reason if size < cap else None
                chosen = (chunk, markers, audit)
                break
            if first_fail_reason is None:
                first_fail_reason = str(audit.get("reason") or "layout_failed")
        if chosen is None:
            chunk = ordered[idx : idx + 1]
            markers, audit = layout_issue_map_markers(chunk, width=width, height=height)
            assert markers is not None
            audit["target_count"] = cap
            audit["reduced_from_target"] = cap > 1
            audit["reduced_from_30"] = cap > 1
            audit["reduction_reason"] = first_fail_reason or "layout_failed"
            chosen = (chunk, markers, audit)
        pages.append(chosen)
        idx += len(chosen[0])
    return pages


def partition_issue_map_block(
    entries: list[dict[str, Any]],
    *,
    max_per_page: int = ISSUE_MAP_MAX_PER_PAGE,
    width: int = ISSUE_MAP_VIEWPORT[0],
    height: int = ISSUE_MAP_VIEWPORT[1],
) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]]:
    """Deterministically partition an issue-map check block with balanced page counts (Rev-10 §3.4 supplement).

    1. Run greedy <=max_per_page pass (reducing on collision) to determine initial page count `P`.
    2. If `P <= 1`, return that single page directly.
    3. Otherwise, from page 1 onward, set target `ceil(remaining / remaining_pages)` (capped at `max_per_page`);
       if that target cannot fit without collisions, reduce by 1 until collision-free and continue balancing
       the remaining issues across remaining pages; if an extra page is needed beyond `P`, add it and mark it.
    Returns list of (page_entries, laid_out_markers, layout_audit).
    """
    ordered = sorted(entries, key=lambda e: int(e["number"]))
    if not ordered:
        return []
    greedy_pages = _greedy_partition_issue_map_block(
        ordered, max_per_page=max_per_page, width=width, height=height
    )
    initial_page_count = len(greedy_pages)
    initial_greedy_sizes = [len(p[0]) for p in greedy_pages]
    greedy_reductions = [
        {
            "page_in_block": pi + 1,
            "target_count": p[2]["target_count"],
            "actual_count": len(p[0]),
            "reason": p[2].get("reduction_reason"),
        }
        for pi, p in enumerate(greedy_pages)
        if p[2].get("reduced_from_target")
    ]

    if initial_page_count <= 1:
        chunk, markers, audit = greedy_pages[0]
        audit.update({
            "initial_page_count": initial_page_count,
            "block_page_count": 1,
            "extra_pages_added": 0,
            "is_extra_page": False,
            "is_last_in_block": True,
            "initial_greedy_sizes": initial_greedy_sizes,
            "balanced_sizes": initial_greedy_sizes,
            "greedy_reductions": greedy_reductions,
        })
        return [(chunk, markers, audit)]

    pages: list[tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]] = []
    idx = 0
    total = len(ordered)
    rem_pages = initial_page_count
    while idx < total:
        remaining = total - idx
        if rem_pages > 0:
            target = min(max_per_page, math.ceil(remaining / rem_pages))
            is_extra = False
        else:
            target = min(max_per_page, remaining)
            is_extra = True
        chosen: tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]] | None = None
        first_fail_reason: str | None = None
        for size in range(target, 0, -1):
            chunk = ordered[idx : idx + size]
            markers, audit = layout_issue_map_markers(chunk, width=width, height=height)
            if markers is not None:
                audit["target_count"] = target
                audit["reduced_from_target"] = size < target
                audit["reduced_from_30"] = size < max_per_page
                audit["reduction_reason"] = first_fail_reason if size < target else None
                audit["is_extra_page"] = is_extra
                chosen = (chunk, markers, audit)
                break
            if first_fail_reason is None:
                first_fail_reason = str(audit.get("reason") or "layout_failed")
        if chosen is None:
            chunk = ordered[idx : idx + 1]
            markers, audit = layout_issue_map_markers(chunk, width=width, height=height)
            assert markers is not None
            audit["target_count"] = target
            audit["reduced_from_target"] = target > 1
            audit["reduced_from_30"] = True
            audit["reduction_reason"] = first_fail_reason or "layout_failed"
            audit["is_extra_page"] = is_extra
            chosen = (chunk, markers, audit)
        pages.append(chosen)
        idx += len(chosen[0])
        rem_pages = max(0, rem_pages - 1)

    balanced_sizes = [len(p[0]) for p in pages]
    extra_pages_added = max(0, len(pages) - initial_page_count)
    for pi, (_, _, audit) in enumerate(pages):
        audit.update({
            "initial_page_count": initial_page_count,
            "block_page_count": len(pages),
            "extra_pages_added": extra_pages_added,
            "is_last_in_block": pi == len(pages) - 1,
            "initial_greedy_sizes": initial_greedy_sizes,
            "balanced_sizes": balanced_sizes,
            "greedy_reductions": greedy_reductions,
        })
    return pages
