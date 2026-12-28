"""Derive public, transparent evidence images from the sealed report sources.

The original geometry, evidence images and their registrations are immutable.
Only criterion-linked sample cells are red; contributing geometry is yellow.
An isolated sample is never expanded to its parent face.
"""
from __future__ import annotations

import base64
from array import array
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import hashlib
from io import BytesIO
import json
import math
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .issue_map import eligible_issue_map_blocks, partition_issue_map_block
from .report_viewer_geometry import public_regions
from ..contracts import ArtifactRecord
import operator
from ..errors import DFMError
from ..evidence.planner import prepare_scene, project_scene
from ..geometry.wall_field import expand_wall_field
from .report_input import _verified_bytes


def _between(value: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        lower, upper = expected.get("lower"), expected.get("upper")
    elif isinstance(expected, (list, tuple)) and len(expected) == 2:
        lower, upper = expected
    else:
        return False
    return bool(lower <= value <= upper)


_OPERATORS = {
    ">=": operator.ge,
    "<=": operator.le,
    ">": operator.gt,
    "<": operator.lt,
    "==": operator.eq,
    "!=": operator.ne,
    "between": _between,
}


# Right-handed Hermes default camera pose: from front-right-top (1.25, -1.55, 1.05), Z-up.
_ISO = {"basis_u": [0.778498944161523, 0.6278217291625185, 0.0],
        "basis_v": [-0.2928388961599716, 0.3631202312383648, 0.8845526468382397],
        "basis_d": [0.5552814141840387, -0.688548953588208, 0.4664363879145925]}


def _invalid(message):
    return DFMError("report_evidence_invalid", message)


def _key(ref):
    try:
        index = ref["triangle_id"]
        if type(index) is not int or index < 0:
            raise ValueError()
        return str(ref["render_mesh_snapshot_id"]), str(ref["primitive_id"]), index
    except (KeyError, TypeError, ValueError) as exc:
        raise _invalid("A fixed evidence triangle is invalid.") from exc


def _point(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or any(type(x) not in {int, float} or not math.isfinite(x) for x in value)):
        raise _invalid("A fixed evidence coordinate is invalid.")
    return tuple(value)


def _precise_patch(patch, evaluation, field, measurements):
    """Prove location precision from the recorded criterion, never alter a verdict.

    Old evidence producers apply a representative threshold to all linked fields.
    Their coverage_mode alone cannot certify a multi-operand/OR criterion region.
    Comparing existing sample values below validates that existing location claim;
    it neither computes a new measurement nor changes the Evaluation outcome.
    """
    # A display field may fill unsampled triangles from the nearest physical
    # sample. Its thresholded mesh is useful as a range, but does not establish
    # a geometrically computed failing region. The aggregate count cannot tell
    # us which individual cells are direct, so do not selectively guess.
    if (field.get("quality") or {}).get("nearest_fill_triangle_count", 0):
        return False
    criteria = evaluation.get("criterion_results", [])
    if len(criteria) != 1 or not isinstance(criteria[0], dict):
        return False
    criterion = criteria[0]
    expression = criterion.get("expression")
    if (criterion.get("outcome") != "fail" or not isinstance(expression, dict)
            or set(expression) != {"operand"} or not isinstance(expression["operand"], str)):
        return False
    operand = (evaluation.get("operand_values") or {}).get(expression["operand"])
    if not isinstance(operand, dict):
        return False
    expected, unit = criterion.get("expected"), criterion.get("unit")
    comparison = _OPERATORS.get(criterion.get("operator"))
    if (comparison is None or evaluation.get("expression") != expression
            or evaluation.get("operator") != criterion.get("operator")
            or evaluation.get("expected") != expected or evaluation.get("actual_unit") != unit
            or evaluation.get("actual") != criterion.get("actual") or operand.get("value") != criterion.get("actual")
            or operand.get("unit") != unit or field.get("unit") != unit):
        return False
    criterion_ids, operand_ids = criterion.get("measurement_ids", []), operand.get("measurement_ids", [])
    if (not criterion_ids or set(criterion_ids) != set(operand_ids)
            or not set(patch["measurement_ids"]).issubset(criterion_ids)
            or any(measurements[key].get("unit") != unit for key in patch["measurement_ids"])):
        return False
    sample_ids = patch.get("sample_ids", [])
    samples = {row["sample_id"]: row for row in field.get("samples", [])}
    if not sample_ids or any(key not in samples for key in sample_ids):
        return False
    expected_numbers = expected if isinstance(expected, (list, tuple)) else [expected]
    if any(type(value) not in {int, float} or not math.isfinite(value) for value in expected_numbers):
        return False
    for key in sample_ids:
        value = samples[key].get("value")
        if type(value) not in {int, float} or not math.isfinite(value) or comparison(value, expected):
            return False
    cells = {_key(cell["triangle_ref"]): set(cell.get("sample_ids", [])) for cell in field.get("cells", [])}
    return all(cells.get(_key(ref), set()).intersection(sample_ids) for ref in patch.get("triangle_refs", []))


_HIGHLIGHT_PAL_RGBA = np.array([
    (0, 0, 0, 0),
    (224, 173, 46, 30),
    (209, 36, 47, 34),
    (224, 173, 46, 38),
    (224, 173, 46, 126),
    (209, 36, 47, 116),
    (224, 173, 46, 158),
    (209, 36, 47, 145),
    (216, 158, 22, 242),
], dtype=np.uint8)
_EDGE_PAL_RGBA = np.array([
    (0, 0, 0, 0),
    (44, 60, 76, 86),
    (34, 48, 64, 114),
    (23, 35, 46, 124),
], dtype=np.uint8)


def _precompute_view_arrays(prepared, rows, view, boundary_edges):
    """Precompute view-projected NumPy arrays and O(1) key maps once per (scene, view)."""
    n = len(rows)
    bd0, bd1, bd2 = view["basis_d"]
    bu0, bu1, bu2 = view["basis_u"]
    bv0, bv1, bv2 = view["basis_v"]
    ld0, ld1, ld2 = (0.2805756455829245, -0.48098682099929915, 0.8317063779779548)
    ramp_steps = 63
    tri_map = prepared.triangle_by_key

    u0 = np.empty(n, dtype=np.float64)
    v0 = np.empty(n, dtype=np.float64)
    u1 = np.empty(n, dtype=np.float64)
    v1 = np.empty(n, dtype=np.float64)
    u2 = np.empty(n, dtype=np.float64)
    v2 = np.empty(n, dtype=np.float64)
    z0 = np.empty(n, dtype=np.float32)
    z1 = np.empty(n, dtype=np.float32)
    z2 = np.empty(n, dtype=np.float32)
    shade = np.empty(n, dtype=np.uint8)
    row_by_key = {}
    row_idx_by_key = {}
    edge_list = []

    for idx, row in enumerate(rows):
        k = row.key
        row_by_key[k] = row
        row_idx_by_key[k] = idx
        pts = tri_map[k].points
        p0, p1, p2 = row.projected
        u0[idx], v0[idx] = p0
        u1[idx], v1[idx] = p1
        u2[idx], v2[idx] = p2
        z0[idx] = pts[0][0] * bd0 + pts[0][1] * bd1 + pts[0][2] * bd2
        z1[idx] = pts[1][0] * bd0 + pts[1][1] * bd1 + pts[1][2] * bd2
        z2[idx] = pts[2][0] * bd0 + pts[2][1] * bd1 + pts[2][2] * bd2
        rn = row.normal
        light = abs(rn[0] * ld0 + rn[1] * ld1 + rn[2] * ld2)
        frac = max(0.0, min(1.0, (light - 0.22) / (0.84 - 0.22)))
        shade[idx] = 1 + round(frac * ramp_steps)
        be = boundary_edges.get(k)
        if be:
            for ea, eb in be:
                edge_list.append((
                    ea[0] * bu0 + ea[1] * bu1 + ea[2] * bu2,
                    ea[0] * bv0 + ea[1] * bv1 + ea[2] * bv2,
                    ea[0] * bd0 + ea[1] * bd1 + ea[2] * bd2,
                    eb[0] * bu0 + eb[1] * bu1 + eb[2] * bu2,
                    eb[0] * bv0 + eb[1] * bv1 + eb[2] * bv2,
                    eb[0] * bd0 + eb[1] * bd1 + eb[2] * bd2,
                ))

    if edge_list:
        earr = np.asarray(edge_list, dtype=np.float64)
        eu0, ev0, ez0 = earr[:, 0], earr[:, 1], earr[:, 2].astype(np.float32)
        eu1, ev1, ez1 = earr[:, 3], earr[:, 4], earr[:, 5].astype(np.float32)
    else:
        eu0 = ev0 = eu1 = ev1 = np.empty(0, dtype=np.float64)
        ez0 = ez1 = np.empty(0, dtype=np.float32)

    if n > 0:
        min_u = float(min(u0.min(), u1.min(), u2.min()))
        max_u = float(max(u0.max(), u1.max(), u2.max()))
        min_v = float(min(v0.min(), v1.min(), v2.min()))
        max_v = float(max(v0.max(), v1.max(), v2.max()))
        scene_span = max(max_u - min_u, max_v - min_v, 1e-6)
    else:
        scene_span = 1e-6

    return {
        "u0": u0, "v0": v0, "u1": u1, "v1": v1, "u2": u2, "v2": v2,
        "z0": z0, "z1": z1, "z2": z2, "shade": shade,
        "eu0": eu0, "ev0": ev0, "ez0": ez0, "eu1": eu1, "ev1": ev1, "ez1": ez1,
        "row_by_key": row_by_key, "row_idx_by_key": row_idx_by_key,
        "scene_span": scene_span,
    }


def _surface_image(prepared, rows, view, screen, width, height, boundary_edges, *,
                   view_arrays=None, screen_params=None):
    """Vectorized orthographic z-buffer for immutable meshes; zero GPU dependency.

    Smooth 64-level CAD ramp anchored at the 3 planar tones (#96A2B1 / #B9C4D0 / #DCE4EC)
    avoids stepped banding on curved surfaces while keeping flat faces identical.
    """
    from PIL import Image

    pixels = np.zeros((height, width), dtype=np.uint8)
    depth = np.full((height, width), -np.inf, dtype=np.float32)
    owner_idx = np.full((height, width), -1, dtype=np.int32)
    edge_vis = np.zeros((height, width), dtype=np.uint8)
    edge_occ = np.zeros((height, width), dtype=np.uint8)

    c_low, c_mid, c_top = (150, 162, 177), (185, 196, 208), (220, 228, 236)
    ramp_steps = 63
    palette = [(0, 0, 0)]
    for idx_step in range(ramp_steps + 1):
        t = idx_step / ramp_steps
        s = 0.22 + t * (0.84 - 0.22)
        if s <= 0.50:
            k = (s - 0.22) / (0.50 - 0.22)
            rgb = tuple(round(c_low[c] + (c_mid[c] - c_low[c]) * k) for c in range(3))
        else:
            k = (s - 0.50) / (0.84 - 0.50)
            rgb = tuple(round(c_mid[c] + (c_top[c] - c_mid[c]) * k) for c in range(3))
        palette.append(rgb)
    edge_pal_idx = len(palette)
    palette.append((104, 119, 136))

    tolerance = float(max(prepared.spans) * 1e-5)
    if view_arrays is not None and screen_params is not None:
        hw, hh, cx, cy, sc = screen_params
        u0, v0 = view_arrays["u0"], view_arrays["v0"]
        u1, v1 = view_arrays["u1"], view_arrays["v1"]
        u2, v2 = view_arrays["u2"], view_arrays["v2"]
        z0a, z1a, z2a = view_arrays["z0"], view_arrays["z1"], view_arrays["z2"]
        shades = view_arrays["shade"]
        if u0.size:
            x0a = hw + (u0 - cx) * sc
            y0a = hh - (v0 - cy) * sc
            x1a = hw + (u1 - cx) * sc
            y1a = hh - (v1 - cy) * sc
            x2a = hw + (u2 - cx) * sc
            y2a = hh - (v2 - cy) * sc
            denoma = (x1a - x0a) * (y2a - y0a) - (x2a - x0a) * (y1a - y0a)
            xmin = np.minimum(np.minimum(x0a, x1a), x2a)
            xmax = np.maximum(np.maximum(x0a, x1a), x2a)
            ymin = np.minimum(np.minimum(y0a, y1a), y2a)
            ymax = np.maximum(np.maximum(y0a, y1a), y2a)
            x_lo_a = np.maximum(0, np.ceil(xmin - 0.5).astype(np.int32))
            x_hi_a = np.minimum(width, np.ceil(xmax - 0.5).astype(np.int32))
            y_lo_a = np.maximum(0, np.ceil(ymin - 0.5).astype(np.int32))
            y_hi_a = np.minimum(height, np.ceil(ymax - 0.5).astype(np.int32))
            keep = (np.abs(denoma) >= 1e-9) & (x_lo_a < x_hi_a) & (y_lo_a < y_hi_a)
            for row_idx in np.flatnonzero(keep).tolist():
                x_lo = int(x_lo_a[row_idx])
                x_hi = int(x_hi_a[row_idx])
                y_lo = int(y_lo_a[row_idx])
                y_hi = int(y_hi_a[row_idx])
                inv_d = np.float32(1.0 / float(denoma[row_idx]))
                xs = np.arange(x_lo, x_hi, dtype=np.float32) + np.float32(0.5)
                ys = np.arange(y_lo, y_hi, dtype=np.float32) + np.float32(0.5)
                x0f = np.float32(x0a[row_idx]); y0f = np.float32(y0a[row_idx])
                x1f = np.float32(x1a[row_idx]); y1f = np.float32(y1a[row_idx])
                x2f = np.float32(x2a[row_idx]); y2f = np.float32(y2a[row_idx])
                w2 = ((x1f - x0f) * (ys[:, None] - y0f) - (y1f - y0f) * (xs[None, :] - x0f)) * inv_d
                w0 = ((x2f - x1f) * (ys[:, None] - y1f) - (y2f - y1f) * (xs[None, :] - x1f)) * inv_d
                w1 = np.float32(1.0) - w0 - w2
                inside = (w0 >= np.float32(-1e-6)) & (w1 >= np.float32(-1e-6)) & (w2 >= np.float32(-1e-6))
                if inside.any():
                    z = w0 * z0a[row_idx] + w1 * z1a[row_idx] + w2 * z2a[row_idx]
                    d_sub = depth[y_lo:y_hi, x_lo:x_hi]
                    upd = inside & (z > d_sub)
                    if upd.any():
                        d_sub[upd] = z[upd]
                        pixels[y_lo:y_hi, x_lo:x_hi][upd] = shades[row_idx]
                        owner_idx[y_lo:y_hi, x_lo:x_hi][upd] = row_idx
        eu0 = view_arrays["eu0"]
        if eu0.size:
            ax_a = hw + (eu0 - cx) * sc
            ay_a = hh - (view_arrays["ev0"] - cy) * sc
            bx_a = hw + (view_arrays["eu1"] - cx) * sc
            by_a = hh - (view_arrays["ev1"] - cy) * sc
            ez0_a = view_arrays["ez0"]
            ez1_a = view_arrays["ez1"]
            ekeep = (
                (np.maximum(ax_a, bx_a) >= -1) & (np.minimum(ax_a, bx_a) <= width)
                & (np.maximum(ay_a, by_a) >= -1) & (np.minimum(ay_a, by_a) <= height)
            )
            for eidx in np.flatnonzero(ekeep).tolist():
                ax = float(ax_a[eidx]); ay = float(ay_a[eidx])
                bx = float(bx_a[eidx]); by = float(by_a[eidx])
                az = float(ez0_a[eidx]); bz = float(ez1_a[eidx])
                steps = max(1, math.ceil(max(abs(ax - bx), abs(ay - by))))
                t = np.linspace(0.0, 1.0, steps + 1, dtype=np.float64)
                ex = np.rint(ax + (bx - ax) * t).astype(np.int32)
                ey = np.rint(ay + (by - ay) * t).astype(np.int32)
                valid = (ex >= 0) & (ex < width) & (ey >= 0) & (ey < height)
                if not valid.any():
                    continue
                ex = ex[valid]
                ey = ey[valid]
                ez = (az + (bz - az) * t[valid]).astype(np.float32)
                d_at = depth[ey, ex]
                vis = ez >= d_at - tolerance
                if vis.any():
                    pixels[ey[vis], ex[vis]] = edge_pal_idx
                    edge_vis[ey[vis], ex[vis]] = 1
                occ = (~vis) & (d_at > -np.inf)
                if occ.any():
                    edge_occ[ey[occ], ex[occ]] = 1
    else:
        bd = view["basis_d"]
        bu, bv = view["basis_u"], view["basis_v"]
        bd0, bd1, bd2 = bd
        bu0, bu1, bu2 = bu
        bv0, bv1, bv2 = bv
        ld0, ld1, ld2 = (0.2805756455829245, -0.48098682099929915, 0.8317063779779548)
        tri_map = prepared.triangle_by_key
        edge_rows = []
        for row_idx, row in enumerate(rows):
            triangle = tri_map[row.key]
            pts = triangle.points
            p0, p1, p2 = row.projected
            x0, y0 = screen(p0)
            x1, y1 = screen(p1)
            x2, y2 = screen(p2)
            z0 = pts[0][0] * bd0 + pts[0][1] * bd1 + pts[0][2] * bd2
            z1 = pts[1][0] * bd0 + pts[1][1] * bd1 + pts[1][2] * bd2
            z2 = pts[2][0] * bd0 + pts[2][1] * bd1 + pts[2][2] * bd2
            denominator = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
            if abs(denominator) >= 1e-9:
                x_lo = max(0, math.ceil(min(x0, x1, x2) - 0.5))
                x_hi = min(width, math.ceil(max(x0, x1, x2) - 0.5))
                y_lo = max(0, math.ceil(min(y0, y1, y2) - 0.5))
                y_hi = min(height, math.ceil(max(y0, y1, y2) - 0.5))
                if x_lo < x_hi and y_lo < y_hi:
                    rn = row.normal
                    light = abs(rn[0] * ld0 + rn[1] * ld1 + rn[2] * ld2)
                    frac = max(0.0, min(1.0, (light - 0.22) / (0.84 - 0.22)))
                    shade = 1 + round(frac * ramp_steps)
                    inv_d = np.float32(1.0 / denominator)
                    xs = np.arange(x_lo, x_hi, dtype=np.float32) + np.float32(0.5)
                    ys = np.arange(y_lo, y_hi, dtype=np.float32) + np.float32(0.5)
                    x0f, y0f = np.float32(x0), np.float32(y0)
                    x1f, y1f = np.float32(x1), np.float32(y1)
                    x2f, y2f = np.float32(x2), np.float32(y2)
                    w2 = ((x1f - x0f) * (ys[:, None] - y0f) - (y1f - y0f) * (xs[None, :] - x0f)) * inv_d
                    w0 = ((x2f - x1f) * (ys[:, None] - y1f) - (y2f - y1f) * (xs[None, :] - x1f)) * inv_d
                    w1 = np.float32(1.0) - w0 - w2
                    inside = (w0 >= np.float32(-1e-6)) & (w1 >= np.float32(-1e-6)) & (w2 >= np.float32(-1e-6))
                    if inside.any():
                        z = w0 * np.float32(z0) + w1 * np.float32(z1) + w2 * np.float32(z2)
                        d_sub = depth[y_lo:y_hi, x_lo:x_hi]
                        upd = inside & (z > d_sub)
                        if upd.any():
                            d_sub[upd] = z[upd]
                            pixels[y_lo:y_hi, x_lo:x_hi][upd] = shade
                            owner_idx[y_lo:y_hi, x_lo:x_hi][upd] = row_idx
            for edge in boundary_edges[row.key]:
                ea, eb = edge
                ax, ay = screen((ea[0] * bu0 + ea[1] * bu1 + ea[2] * bu2, ea[0] * bv0 + ea[1] * bv1 + ea[2] * bv2))
                bx, by = screen((eb[0] * bu0 + eb[1] * bu1 + eb[2] * bu2, eb[0] * bv0 + eb[1] * bv1 + eb[2] * bv2))
                az = ea[0] * bd0 + ea[1] * bd1 + ea[2] * bd2
                bz = eb[0] * bd0 + eb[1] * bd1 + eb[2] * bd2
                edge_rows.append((ax, ay, az, bx, by, bz))

        for ax, ay, az, bx, by, bz in edge_rows:
            if max(ax, bx) < -1 or min(ax, bx) > width or max(ay, by) < -1 or min(ay, by) > height:
                continue
            steps = max(1, math.ceil(max(abs(ax - bx), abs(ay - by))))
            t = np.linspace(0.0, 1.0, steps + 1, dtype=np.float64)
            ex = np.rint(ax + (bx - ax) * t).astype(np.int32)
            ey = np.rint(ay + (by - ay) * t).astype(np.int32)
            valid = (ex >= 0) & (ex < width) & (ey >= 0) & (ey < height)
            if not valid.any():
                continue
            ex = ex[valid]
            ey = ey[valid]
            ez = (az + (bz - az) * t[valid]).astype(np.float32)
            d_at = depth[ey, ex]
            vis = ez >= d_at - tolerance
            if vis.any():
                pixels[ey[vis], ex[vis]] = edge_pal_idx
                edge_vis[ey[vis], ex[vis]] = 1
            occ = (~vis) & (d_at > -np.inf)
            if occ.any():
                edge_occ[ey[occ], ex[occ]] = 1

    image = Image.frombytes("P", (width, height), pixels.tobytes())
    image.putpalette([channel for color in palette for channel in color] + [0] * (768 - len(palette) * 3))
    image.info["transparency"] = 0
    return image.convert("RGBA"), depth, owner_idx, edge_vis, edge_occ


def _detect_occluded_features(prepared, rows, depth, owner_idx, issue_triangles, view, screen, width, height, *,
                              row_idx_by_key=None):
    """Identify per-issue internal/occluded geometry components hidden behind other structures."""
    bd0, bd1, bd2 = view["basis_d"]
    tol = float(max(prepared.spans) * 2.5e-4 if getattr(prepared, "spans", None) else 1e-4)
    row_by_key = row_idx_by_key if row_idx_by_key is not None else {row.key: idx for idx, row in enumerate(rows)}
    n_rows = len(rows)
    if not issue_triangles or not any(issue_triangles.values()):
        return {}, set()
    tri_map = prepared.triangle_by_key

    # Pre-rasterize each unique referenced triangle ONCE (saving huge work when issues overlap).
    unique_keys = set().union(*issue_triangles.values())
    tri_vis = {}
    tri_occ_owners = {}
    for key in unique_keys:
        ridx = row_by_key.get(key)
        if ridx is None:
            continue
        row = rows[ridx]
        pts = tri_map[key].points
        p0, p1, p2 = row.projected
        x0, y0 = screen(p0)
        x1, y1 = screen(p1)
        x2, y2 = screen(p2)
        if max(x0, x1, x2) < 0 or min(x0, x1, x2) > width or max(y0, y1, y2) < 0 or min(y0, y1, y2) > height:
            tri_vis[key] = 0
            continue
        denom = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
        if abs(denom) < 1e-9:
            tri_vis[key] = 0
            continue
        x_lo = max(0, math.ceil(min(x0, x1, x2) - 0.5))
        x_hi = min(width, math.ceil(max(x0, x1, x2) - 0.5))
        y_lo = max(0, math.ceil(min(y0, y1, y2) - 0.5))
        y_hi = min(height, math.ceil(max(y0, y1, y2) - 0.5))
        if x_lo >= x_hi or y_lo >= y_hi:
            tri_vis[key] = 0
            continue
        xs = np.arange(x_lo, x_hi, 2, dtype=np.float32) + np.float32(0.5)
        ys = np.arange(y_lo, y_hi, 2, dtype=np.float32) + np.float32(0.5)
        if xs.size == 0 or ys.size == 0:
            tri_vis[key] = 0
            continue
        inv_d = np.float32(1.0 / denom)
        x0f, y0f = np.float32(x0), np.float32(y0)
        x1f, y1f = np.float32(x1), np.float32(y1)
        x2f, y2f = np.float32(x2), np.float32(y2)
        w2 = ((x1f - x0f) * (ys[:, None] - y0f) - (y1f - y0f) * (xs[None, :] - x0f)) * inv_d
        w0 = ((x2f - x1f) * (ys[:, None] - y1f) - (y2f - y1f) * (xs[None, :] - x1f)) * inv_d
        w1 = np.float32(1.0) - w0 - w2
        inside = (w0 >= np.float32(-1e-6)) & (w1 >= np.float32(-1e-6)) & (w2 >= np.float32(-1e-6))
        if not inside.any():
            tri_vis[key] = 0
            continue
        z0 = np.float32(pts[0][0] * bd0 + pts[0][1] * bd1 + pts[0][2] * bd2)
        z1 = np.float32(pts[1][0] * bd0 + pts[1][1] * bd1 + pts[1][2] * bd2)
        z2 = np.float32(pts[2][0] * bd0 + pts[2][1] * bd1 + pts[2][2] * bd2)
        z = w0 * z0 + w1 * z1 + w2 * z2
        d_sub = depth[y_lo:y_hi:2, x_lo:x_hi:2]
        vis = inside & (z >= d_sub - tol)
        tri_vis[key] = int(np.count_nonzero(vis))
        occ = inside & (~vis)
        if occ.any():
            own = owner_idx[y_lo:y_hi:2, x_lo:x_hi:2][occ]
            own = own[own >= 0]
            if own.size:
                tri_occ_owners[key] = own

    occluded_by_issue = {}
    all_occluded_keys = set()
    for inum, keys in issue_triangles.items():
        if not keys:
            continue
        in_issue = np.zeros(n_rows, dtype=bool)
        for k in keys:
            ridx = row_by_key.get(k)
            if ridx is not None:
                in_issue[ridx] = True

        def _stats_for(klist):
            vp = 0
            oo = 0
            for k in klist:
                vp += tri_vis.get(k, 0)
                own = tri_occ_owners.get(k)
                if own is not None:
                    oo += int(np.count_nonzero(~in_issue[own]))
            return vp, oo

        occ_keys = set()
        if len(keys) <= 1000:
            by_prim = defaultdict(list)
            for k in keys:
                by_prim[k[:2]].append(k)
            for prim_keys in by_prim.values():
                if len(prim_keys) < 20:
                    continue
                vp, oo = _stats_for(prim_keys)
                if oo >= 25 and oo / max(1, vp + oo) >= 0.72:
                    occ_keys.update(prim_keys)
        v_to_k = defaultdict(list)
        for k in keys:
            for pt in tri_map[k].points:
                v_to_k[(round(pt[0] * 100), round(pt[1] * 100), round(pt[2] * 100))].append(k)
        seen = set()
        for k in keys:
            if k in seen:
                continue
            stack = [k]
            seen.add(k)
            comp = []
            while stack:
                cur = stack.pop()
                comp.append(cur)
                for pt in tri_map[cur].points:
                    for nb in v_to_k[(round(pt[0] * 100), round(pt[1] * 100), round(pt[2] * 100))]:
                        if nb not in seen:
                            seen.add(nb)
                            stack.append(nb)
            if len(comp) >= 20:
                vp, oo = _stats_for(comp)
                if oo >= 25 and oo / max(1, vp + oo) >= 0.72:
                    occ_keys.update(comp)
        if occ_keys:
            occluded_by_issue[inum] = occ_keys
            all_occluded_keys.update(occ_keys)
    return occluded_by_issue, all_occluded_keys


def _extract_contour_edges(prepared, keys, bd):
    """Outer boundary (range vs non-range) + current-view silhouette edges (Spec Rev-10 §1.8).

    Quantizes vertex coordinates to 1e-4 when matching shared edges so adjacent B-Rep faces
    inside a combined faint union never leak false internal seam lines.
    """
    edge_normals = defaultdict(list)
    edge_coords = {}
    tri_map = prepared.triangle_by_key

    def _vkey(pt):
        return (round(pt[0], 4), round(pt[1], 4), round(pt[2], 4))

    # Quantized edges can collapse distinct points. Resolve ties in a stable order.
    for k in sorted(keys):
        tri = tri_map[k]
        pts = tri.points
        vks = (_vkey(pts[0]), _vkey(pts[1]), _vkey(pts[2]))
        for a, b in ((0, 1), (1, 2), (2, 0)):
            va, vb = vks[a], vks[b]
            if va <= vb:
                ek = (va, vb)
                pair = (pts[a], pts[b])
            else:
                ek = (vb, va)
                pair = (pts[b], pts[a])
            edge_normals[ek].append(tri.normal)
            if ek not in edge_coords:
                edge_coords[ek] = pair
    edges = []
    bd0, bd1, bd2 = bd
    for ek, normals in edge_normals.items():
        draw_edge = len(normals) == 1
        if not draw_edge and len(normals) == 2:
            n0, n1 = normals
            d0 = n0[0] * bd0 + n0[1] * bd1 + n0[2] * bd2
            d1 = n1[0] * bd0 + n1[1] * bd1 + n1[2] * bd2
            if (d0 >= 0) != (d1 >= 0):
                draw_edge = True
        if draw_edge:
            edges.append(edge_coords[ek])
    return edges


def _rasterize_highlight_codes(depth, prepared, rows, view, screen, width, height, tri_styles, contour_edges, *,
                               bounds=None, row_by_key=None):
    """Rasterize priority-ordered highlight codes against an existing z-buffer.

    When ``bounds=(bx0, by0, bx1, by1)`` is given, allocates and fills ONLY
    that tight cropped rectangle (used for compact z-buffered hover masks).
    """
    bx0, by0, bx1, by1 = bounds if bounds is not None else (0, 0, width, height)
    bw, bh = bx1 - bx0, by1 - by0
    ov_pix = np.zeros((bh, bw), dtype=np.uint8)
    occ_drawn = False
    bd0, bd1, bd2 = view["basis_d"]
    bu0, bu1, bu2 = view["basis_u"]
    bv0, bv1, bv2 = view["basis_v"]
    tol = float(max(prepared.spans) * 1.5e-4 if getattr(prepared, "spans", None) else 1e-4)
    tri_map = prepared.triangle_by_key

    iter_rows = (
        [row_by_key[k] for k in tri_styles if k in row_by_key]
        if row_by_key is not None
        else rows
    )
    for row in iter_rows:
        style = tri_styles.get(row.key)
        if style is None:
            continue
        vis_code, occ_code = style
        if vis_code == 0 and occ_code == 0:
            continue
        p0, p1, p2 = row.projected
        x0, y0 = screen(p0)
        x1, y1 = screen(p1)
        x2, y2 = screen(p2)
        if max(x0, x1, x2) < bx0 or min(x0, x1, x2) > bx1 or max(y0, y1, y2) < by0 or min(y0, y1, y2) > by1:
            continue
        denom = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
        if abs(denom) < 1e-9:
            continue
        x_lo = max(bx0, math.ceil(min(x0, x1, x2) - 0.5))
        x_hi = min(bx1, math.ceil(max(x0, x1, x2) - 0.5))
        y_lo = max(by0, math.ceil(min(y0, y1, y2) - 0.5))
        y_hi = min(by1, math.ceil(max(y0, y1, y2) - 0.5))
        if x_lo >= x_hi or y_lo >= y_hi:
            continue
        pts = tri_map[row.key].points
        z0 = np.float32(pts[0][0] * bd0 + pts[0][1] * bd1 + pts[0][2] * bd2)
        z1 = np.float32(pts[1][0] * bd0 + pts[1][1] * bd1 + pts[1][2] * bd2)
        z2 = np.float32(pts[2][0] * bd0 + pts[2][1] * bd1 + pts[2][2] * bd2)
        inv_d = np.float32(1.0 / denom)
        xs = np.arange(x_lo, x_hi, dtype=np.float32) + np.float32(0.5)
        ys = np.arange(y_lo, y_hi, dtype=np.float32) + np.float32(0.5)
        x0f, y0f = np.float32(x0), np.float32(y0)
        x1f, y1f = np.float32(x1), np.float32(y1)
        x2f, y2f = np.float32(x2), np.float32(y2)
        w2 = ((x1f - x0f) * (ys[:, None] - y0f) - (y1f - y0f) * (xs[None, :] - x0f)) * inv_d
        w0 = ((x2f - x1f) * (ys[:, None] - y1f) - (y2f - y1f) * (xs[None, :] - x1f)) * inv_d
        w1 = np.float32(1.0) - w0 - w2
        inside = (w0 >= np.float32(-1e-6)) & (w1 >= np.float32(-1e-6)) & (w2 >= np.float32(-1e-6))
        if not inside.any():
            continue
        z = w0 * z0 + w1 * z1 + w2 * z2
        d_sub = depth[y_lo:y_hi, x_lo:x_hi]
        ov_sub = ov_pix[y_lo - by0:y_hi - by0, x_lo - bx0:x_hi - bx0]
        vis_m = inside & (z >= d_sub - np.float32(tol))
        if vis_code > 0:
            m = vis_m & (vis_code > ov_sub)
            if m.any():
                ov_sub[m] = vis_code
        if occ_code > 0:
            occ_m = inside & (~vis_m)
            if occ_m.any():
                occ_drawn = True
                m = occ_m & (occ_code > ov_sub)
                if m.any():
                    ov_sub[m] = occ_code

    if contour_edges:
        contour_tol = float(max(prepared.spans) * 4e-3 if getattr(prepared, "spans", None) else 1e-3)
        for pa, pb in contour_edges:
            ax, ay = screen((pa[0] * bu0 + pa[1] * bu1 + pa[2] * bu2, pa[0] * bv0 + pa[1] * bv1 + pa[2] * bv2))
            bx, by = screen((pb[0] * bu0 + pb[1] * bu1 + pb[2] * bu2, pb[0] * bv0 + pb[1] * bv1 + pb[2] * bv2))
            if max(ax, bx) < bx0 - 1 or min(ax, bx) > bx1 + 1 or max(ay, by) < by0 - 1 or min(ay, by) > by1 + 1:
                continue
            az = pa[0] * bd0 + pa[1] * bd1 + pa[2] * bd2
            bz = pb[0] * bd0 + pb[1] * bd1 + pb[2] * bd2
            steps = max(1, math.ceil(max(abs(ax - bx), abs(ay - by))))
            t = np.linspace(0.0, 1.0, steps + 1, dtype=np.float64)
            ex = np.rint(ax + (bx - ax) * t).astype(np.int32)
            ey = np.rint(ay + (by - ay) * t).astype(np.int32)
            valid = (ex >= bx0) & (ex < bx1) & (ey >= by0) & (ey < by1)
            if not valid.any():
                continue
            ex = ex[valid]
            ey = ey[valid]
            ez = (az + (bz - az) * t[valid]).astype(np.float32)
            keep = ez >= depth[ey, ex] - contour_tol
            if not keep.any():
                continue
            ex, ey, ez = ex[keep], ey[keep], ez[keep]
            for dy in (-1, 0, 1):
                ny = ey + dy
                for dx in (-1, 0, 1):
                    nx = ex + dx
                    inb = (nx >= bx0) & (nx < bx1) & (ny >= by0) & (ny < by1)
                    if not inb.any():
                        continue
                    nxv, nyv, ezv = nx[inb], ny[inb], ez[inb]
                    ok = depth[nyv, nxv] <= ezv + contour_tol
                    if ok.any():
                        ly, lx = nyv[ok] - by0, nxv[ok] - bx0
                        ov_pix[ly, lx] = np.maximum(ov_pix[ly, lx], 8)
    return ov_pix, occ_drawn


def _composite_highlights(surface_rgba, depth, edge_vis, edge_occ, prepared, rows, view, screen, width, height,
                          tri_styles, contour_edges, *, xray_contour_edges=None, show_internal_edges=False,
                          row_by_key=None):
    """Per-pixel z-buffered highlight + outer-boundary contour + edges-above-highlights compositing."""
    from PIL import Image

    if not tri_styles and not contour_edges and not xray_contour_edges:
        return surface_rgba.copy(), False, 0
    bu0, bu1, bu2 = view["basis_u"]
    bv0, bv1, bv2 = view["basis_v"]

    # Tight-bbox fast path when no full-frame internal/x-ray edge pass is needed:
    # allocates and alpha-blends only the highlighted region instead of full 1600x1067 RGBA frames.
    if not show_internal_edges and not xray_contour_edges:
        min_x, min_y = float(width), float(height)
        max_x, max_y = 0.0, 0.0
        iter_rows = (
            [row_by_key[k] for k in tri_styles if k in row_by_key]
            if row_by_key is not None
            else rows
        )
        for row in iter_rows:
            style = tri_styles.get(row.key)
            if style is None or (style[0] == 0 and style[1] == 0):
                continue
            for pt in row.projected:
                sx, sy = screen(pt)
                if sx < min_x: min_x = sx
                if sx > max_x: max_x = sx
                if sy < min_y: min_y = sy
                if sy > max_y: max_y = sy
        for pa, pb in contour_edges or ():
            for p in (pa, pb):
                sx, sy = screen((p[0] * bu0 + p[1] * bu1 + p[2] * bu2, p[0] * bv0 + p[1] * bv1 + p[2] * bv2))
                if sx < min_x: min_x = sx
                if sx > max_x: max_x = sx
                if sy < min_y: min_y = sy
                if sy > max_y: max_y = sy
        bx0 = max(0, math.floor(min_x) - 3)
        by0 = max(0, math.floor(min_y) - 3)
        bx1 = min(width, math.ceil(max_x) + 3)
        by1 = min(height, math.ceil(max_y) + 3)
        if bx0 >= bx1 or by0 >= by1:
            return surface_rgba.copy(), False, 0
        ov_pix, occ_drawn = _rasterize_highlight_codes(
            depth, prepared, rows, view, screen, width, height, tri_styles, contour_edges,
            bounds=(bx0, by0, bx1, by1), row_by_key=row_by_key,
        )
        result = surface_rgba.copy()
        if not ov_pix.any():
            return result, occ_drawn, 0
        crop = result.crop((bx0, by0, bx1, by1))
        crop = Image.alpha_composite(crop, Image.fromarray(_HIGHLIGHT_PAL_RGBA[ov_pix], "RGBA"))
        ev_sub = edge_vis[by0:by1, bx0:bx1]
        ec_mask = (ev_sub > 0) & (ov_pix > 0) & (ov_pix != 8)
        if ec_mask.any():
            ecodes = np.zeros(ov_pix.shape, dtype=np.uint8)
            ecodes[ec_mask] = 3
            crop = Image.alpha_composite(crop, Image.fromarray(_EDGE_PAL_RGBA[ecodes], "RGBA"))
        result.paste(crop, (bx0, by0))
        return result, occ_drawn, int(np.count_nonzero(ov_pix == 8))

    ov_pix, occ_drawn = _rasterize_highlight_codes(
        depth, prepared, rows, view, screen, width, height, tri_styles, contour_edges,
        row_by_key=row_by_key,
    )
    overlay = Image.fromarray(_HIGHLIGHT_PAL_RGBA[ov_pix], "RGBA")
    result = Image.alpha_composite(surface_rgba, overlay)

    edge_codes = np.zeros((height, width), dtype=np.uint8)
    edge_codes[(edge_vis > 0) & (ov_pix > 0) & (ov_pix != 8)] = 3
    if show_internal_edges:
        edge_codes[(edge_codes == 0) & (edge_occ > 0) & (edge_vis == 0)] = 1
    if xray_contour_edges:
        for pa, pb in xray_contour_edges:
            ax, ay = screen((pa[0] * bu0 + pa[1] * bu1 + pa[2] * bu2, pa[0] * bv0 + pa[1] * bv1 + pa[2] * bv2))
            bx, by = screen((pb[0] * bu0 + pb[1] * bu1 + pb[2] * bu2, pb[0] * bv0 + pb[1] * bv1 + pb[2] * bv2))
            steps = max(1, math.ceil(max(abs(ax - bx), abs(ay - by))))
            t = np.linspace(0.0, 1.0, steps + 1, dtype=np.float64)
            ex = np.rint(ax + (bx - ax) * t).astype(np.int32)
            ey = np.rint(ay + (by - ay) * t).astype(np.int32)
            valid = (ex >= 0) & (ex < width) & (ey >= 0) & (ey < height)
            if not valid.any():
                continue
            occ_drawn = True
            ex, ey = ex[valid], ey[valid]
            for dy in (0, 1):
                ny = ey + dy
                for dx in (0, 1):
                    nx = ex + dx
                    inb = (nx >= 0) & (nx < width) & (ny >= 0) & (ny < height)
                    if inb.any():
                        nyv, nxv = ny[inb], nx[inb]
                        cur = edge_codes[nyv, nxv]
                        edge_codes[nyv, nxv] = np.maximum(cur, 2)
    if edge_codes.any():
        edge_ov = Image.fromarray(_EDGE_PAL_RGBA[edge_codes], "RGBA")
        result = Image.alpha_composite(result, edge_ov)
    return result, occ_drawn, int(np.count_nonzero(ov_pix == 8))


def _encode_png_data_uri(image, *, compress_level: int = 3) -> str:
    buf = BytesIO()
    image.save(buf, format="PNG", compress_level=compress_level)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _build_hover_layers(prepared, view, patches, selected_numbers, surface_cache, *, use_xray: bool,
                        large_range_issues: set, occluded_by_issue: dict, edge_cache: dict):
    """Build client-side Canvas hover layers from the SAME z-buffer render (zero triangle projection)."""
    from PIL import Image

    width, height = 1600, 1067
    cache_key = (id(prepared), tuple(view["basis_u"]), tuple(view["basis_v"]), tuple(view["basis_d"]))
    cached = surface_cache.get(cache_key)
    if cached is None:
        return None
    projected, rows, scale, center_x, center_y, screen, surface_rgba, depth, owner_idx, edge_vis, edge_occ = cached
    row_by_key = {row.key: row for row in rows}
    bd = view["basis_d"]
    bu0, bu1, bu2 = view["basis_u"]
    bv0, bv1, bv2 = view["basis_v"]

    # 1) Shared dimmed CAD base image for this category scope.
    base_key = ("hover_base", cache_key, tuple(sorted(selected_numbers)), bool(use_xray))
    base_uri = edge_cache.get(base_key)
    if base_uri is None:
        dim_styles = {}
        for p in patches:
            kind = "exact" if p["coverage_mode"] == "failed_samples" else "range"
            code = (2, 0) if kind == "exact" else (1, 0)
            for ref in p["triangle_refs"]:
                k = _key(ref)
                if k not in dim_styles or kind == "exact":
                    dim_styles[k] = code
        base_img, _, _ = _composite_highlights(
            surface_rgba, depth, edge_vis, edge_occ, prepared, rows, view, screen, width, height,
            dim_styles, [], show_internal_edges=False, row_by_key=row_by_key,
        )
        base_uri = _encode_png_data_uri(base_img, compress_level=3)
        edge_cache[base_key] = base_uri

    # 2) Shared transparent CAD edge overlay (always composited ON TOP of highlights).
    edge_key = ("hover_edge", cache_key, bool(use_xray))
    edge_uri = edge_cache.get(edge_key)
    if edge_uri is None:
        ecodes = np.zeros((height, width), dtype=np.uint8)
        ecodes[edge_vis > 0] = 3
        if use_xray:
            ecodes[(ecodes == 0) & (edge_occ > 0)] = 1
        edge_uri = _encode_png_data_uri(Image.fromarray(_EDGE_PAL_RGBA[ecodes], "RGBA"), compress_level=3)
        edge_cache[edge_key] = edge_uri

    # 3) Per-issue tightly cropped z-buffered RGBA highlight masks.
    by_issue_patches = defaultdict(list)
    for p in patches:
        inum = p.get("public_issue_number")
        if inum in selected_numbers:
            by_issue_patches[inum].append(p)

    items = {}
    for inum in sorted(selected_numbers):
        ipatches = by_issue_patches.get(inum)
        if not ipatches:
            continue
        exact_keys = set()
        range_keys = set()
        for p in ipatches:
            target = exact_keys if p["coverage_mode"] == "failed_samples" else range_keys
            for ref in p["triangle_refs"]:
                target.add(_key(ref))
        all_keys = exact_keys | range_keys
        if not all_keys:
            continue
        issue_rows = [row_by_key[k] for k in all_keys if k in row_by_key]
        if not issue_rows:
            continue
        # Compute tight projected screen bounding box for this issue.
        xs_all, ys_all = [], []
        for r in issue_rows:
            for pt in r.projected:
                sx, sy = screen(pt)
                xs_all.append(sx)
                ys_all.append(sy)
        bx0 = max(0, math.floor(min(xs_all)) - 3)
        by0 = max(0, math.floor(min(ys_all)) - 3)
        bx1 = min(width, math.ceil(max(xs_all)) + 3)
        by1 = min(height, math.ceil(max(ys_all)) + 3)
        if bx0 >= bx1 or by0 >= by1:
            continue

        # Reuse cached cropped mask if another issue has identical geometry + style.
        occ_keys = occluded_by_issue.get(inum) if use_xray else None
        geom_sig = (
            "hover_mask", cache_key, bool(use_xray), inum in large_range_issues,
            frozenset(exact_keys), frozenset(range_keys - exact_keys),
            frozenset(occ_keys) if occ_keys else None,
        )
        cached_item = edge_cache.get(geom_sig)
        if cached_item is not None:
            items[str(inum)] = dict(cached_item)
            continue

        tri_styles = {}
        for k in all_keys:
            if k in exact_keys:
                tri_styles[k] = (7, 5 if use_xray else 0)
            else:
                tri_styles[k] = (6, 4 if use_xray else 0)
        contour_edges = []
        ov_pix, _ = _rasterize_highlight_codes(
            depth, prepared, issue_rows, view, screen, width, height, tri_styles, contour_edges,
            bounds=(bx0, by0, bx1, by1),
        )
        rgba = _HIGHLIGHT_PAL_RGBA[ov_pix].copy()
        if occ_keys:
            xray_edges = _extract_contour_edges(prepared, occ_keys, bd)
            bh_c, bw_c = by1 - by0, bx1 - bx0
            xcodes = np.zeros((bh_c, bw_c), dtype=np.uint8)
            for pa, pb in xray_edges:
                ax, ay = screen((pa[0] * bu0 + pa[1] * bu1 + pa[2] * bu2, pa[0] * bv0 + pa[1] * bv1 + pa[2] * bv2))
                bx, by = screen((pb[0] * bu0 + pb[1] * bu1 + pb[2] * bu2, pb[0] * bv0 + pb[1] * bv1 + pb[2] * bv2))
                steps = max(1, math.ceil(max(abs(ax - bx), abs(ay - by))))
                t = np.linspace(0.0, 1.0, steps + 1, dtype=np.float64)
                ex = np.rint(ax + (bx - ax) * t).astype(np.int32)
                ey = np.rint(ay + (by - ay) * t).astype(np.int32)
                valid = (ex >= bx0) & (ex < bx1) & (ey >= by0) & (ey < by1)
                if not valid.any():
                    continue
                ex, ey = ex[valid] - bx0, ey[valid] - by0
                for dy in (0, 1):
                    ny = ey + dy
                    for dx in (0, 1):
                        nx = ex + dx
                        inb = (nx >= 0) & (nx < bw_c) & (ny >= 0) & (ny < bh_c)
                        if inb.any():
                            xcodes[ny[inb], nx[inb]] = 2
            if xcodes.any():
                mask_img = Image.alpha_composite(
                    Image.fromarray(rgba, "RGBA"),
                    Image.fromarray(_EDGE_PAL_RGBA[xcodes], "RGBA"),
                )
            else:
                mask_img = Image.fromarray(rgba, "RGBA")
        else:
            mask_img = Image.fromarray(rgba, "RGBA")
        if not ov_pix.any() and not occ_keys:
            continue
        item_entry = {
            "data_uri": _encode_png_data_uri(mask_img, compress_level=3),
            "bbox": [bx0, by0, bx1 - bx0, by1 - by0],
        }
        edge_cache[geom_sig] = item_entry
        items[str(inum)] = item_entry

    return {
        "viewport": [width, height],
        "base_uri": base_uri,
        "edge_uri": edge_uri,
        "items": items,
    }


def _clip_polygon(points, bounds):
    """Clip a projected triangle to the visible label-safe viewport."""
    result = list(points)
    for axis, boundary, keep_above in ((0,bounds[0],True),(0,bounds[2],False),
                                        (1,bounds[1],True),(1,bounds[3],False)):
        before, result = result, []
        for start, end in zip(before, before[1:]+before[:1]):
            inside_start = start[axis] >= boundary if keep_above else start[axis] <= boundary
            inside_end = end[axis] >= boundary if keep_above else end[axis] <= boundary
            if inside_start != inside_end:
                fraction = (boundary-start[axis])/(end[axis]-start[axis])
                result.append(tuple(start[k]+fraction*(end[k]-start[k]) for k in (0,1)))
            if inside_end:
                result.append(end)
    return result


def _point_segment_distance(point, start, end):
    dx, dy = end[0]-start[0], end[1]-start[1]
    length_squared = dx*dx+dy*dy
    fraction = max(0., min(1., ((point[0]-start[0])*dx+(point[1]-start[1])*dy)/length_squared)) if length_squared else 0.
    return math.dist(point, (start[0]+fraction*dx, start[1]+fraction*dy))


def _leaders_cross(a, b, c, d):
    """Allow a shared true starting point, never a shared leader segment."""
    epsilon = 1e-7
    cross = lambda p, q, r: (q[0]-p[0])*(r[1]-p[1])-(q[1]-p[1])*(r[0]-p[0])
    if math.dist(a, c) <= epsilon:
        u, v = (b[0]-a[0], b[1]-a[1]), (d[0]-c[0], d[1]-c[1])
        return abs(u[0]*v[1]-u[1]*v[0]) <= epsilon and u[0]*v[0]+u[1]*v[1] > 0
    ab_c, ab_d, cd_a, cd_b = cross(a,b,c), cross(a,b,d), cross(c,d,a), cross(c,d,b)
    if ab_c*ab_d < -epsilon and cd_a*cd_b < -epsilon:
        return True
    return any(abs(value) <= epsilon and _point_segment_distance(point,start,end) <= epsilon
               for value,point,start,end in ((ab_c,c,a,b),(ab_d,d,a,b),(cd_a,a,c,d),(cd_b,b,c,d)))


def _segment_hits_box(p0, p1, cx, cy, hw, hh):
    """Exact Liang-Barsky segment vs axis-aligned box intersection test."""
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


def _leader_box_entry(anchor, center, hw, hh):
    """Return where the ray from anchor to box center enters the group footprint."""
    dx, dy = center[0] - anchor[0], center[1] - anchor[1]
    if abs(dx) <= 1e-9 and abs(dy) <= 1e-9:
        return center
    # Clip along the inward direction from center toward anchor to reach box edge.
    tx = hw / abs(dx) if abs(dx) > 1e-9 else float("inf")
    ty = hh / abs(dy) if abs(dy) > 1e-9 else float("inf")
    t = min(tx, ty, 1.0)
    return (round(center[0] - dx * t, 3), round(center[1] - dy * t, 3))


def _layout_markers(markers, width, height):
    """Place public labels without changing their geometry anchors (Rev-7 §3.2 & §3.3).

    Issues sharing the same anchor (within 28px in 1600x1067 space) share ONE
    anchor and ONE leader line, with their numbered badges grouped neatly at
    the leader endpoint instead of fanning multiple crossing leaders. Single
    anchors keep their exact legacy single-circle placement unless their leader
    would cover a different anchor. Only those conflicts are moved locally.
    At most 30 labels are shown, as specified.
    """
    if len(markers) > 30:
        return []
    if not markers:
        return []
    radius, clearance = 65.0, 8.0
    margin_single = 73.0
    group_merge_dist = 28.0

    # Cluster coincident/near-coincident anchors in deterministic issue-number order.
    indexed = sorted(
        range(len(markers)),
        key=lambda i: (
            0 if isinstance(markers[i].get("number"), int) else 1,
            markers[i].get("number") if isinstance(markers[i].get("number"), int) else str(markers[i].get("number")),
            i,
        ),
    )
    groups = []  # list of {"anchor": (x, y), "members": [marker_indices]}
    for idx in indexed:
        anchor = tuple(markers[idx]["anchor"])
        matched = None
        for grp in groups:
            if math.dist(anchor, grp["anchor"]) <= group_merge_dist:
                matched = grp
                break
        if matched is not None:
            matched["members"].append(idx)
        else:
            groups.append({"anchor": anchor, "members": [idx]})

    step_px = 104.0
    group_specs = []
    for grp in groups:
        k = len(grp["members"])
        if k == 1:
            cols, rows = 1, 1
            hw, hh = radius, radius
            edge_hw, edge_hh = 0.0, 0.0
        else:
            cols = min(k, 4) if k <= 8 else min(k, 5)
            rows = math.ceil(k / cols)
            hw = (cols - 1) * step_px / 2.0 + 58.0
            hh = (rows - 1) * step_px / 2.0 + 58.0
            edge_hw = (cols - 1) * step_px / 2.0 + 36.0
            edge_hh = (rows - 1) * step_px / 2.0 + 36.0
        group_specs.append({
            "anchor": grp["anchor"],
            "members": grp["members"],
            "k": k,
            "cols": cols,
            "rows": rows,
            "hw": hw,
            "hh": hh,
            "edge_hw": edge_hw,
            "edge_hh": edge_hh,
        })

    all_anchors = [g["anchor"] for g in group_specs]
    trig32 = [(math.cos(-math.pi / 4 + step * math.pi / 16), math.sin(-math.pi / 4 + step * math.pi / 16))
              for step in range(32)]
    trig64 = [(math.cos(-math.pi / 4 + step * math.pi / 32), math.sin(-math.pi / 4 + step * math.pi / 32))
              for step in range(64)]
    candidates = []
    cand_ends = []
    for g in group_specs:
        anchor = g["anchor"]
        ax, ay = anchor
        hw, hh = g["hw"], g["hh"]
        min_x = margin_single if g["k"] == 1 else hw + 14.0
        max_x = width - (margin_single if g["k"] == 1 else hw + 14.0)
        min_y = margin_single if g["k"] == 1 else hh + 14.0
        max_y = height - (margin_single if g["k"] == 1 else hh + 14.0)
        if min_x > max_x or min_y > max_y:
            return []
        perimeter = []
        stride_x = max(60, math.ceil(hw + clearance))
        stride_y = max(60, math.ceil(hh + clearance))
        xs = list(range(math.ceil(min_x), math.floor(max_x) + 1, stride_x))
        if not xs or xs[-1] < math.floor(max_x):
            xs.append(math.floor(max_x))
        ys = list(range(math.ceil(min_y), math.floor(max_y) + 1, stride_y))
        if not ys or ys[-1] < math.floor(max_y):
            ys.append(math.floor(max_y))
        for x in xs:
            perimeter.extend(((float(x), min_y), (float(x), max_y)))
        for y in ys:
            perimeter.extend(((min_x, float(y)), (max_x, float(y))))
        options = []
        min_dist = 160 if g["k"] == 1 else max(180, math.ceil(max(hw, hh) + 70))
        hw_c, hh_c = hw + clearance, hh + clearance
        for distance in range(min_dist, math.ceil(math.hypot(width, height)), 80):
            for ca, sa in trig32:
                px = round(ax + distance * ca, 3)
                py = round(ay + distance * sa, 3)
                if not (min_x <= px <= max_x and min_y <= py <= max_y):
                    continue
                if any(abs(px - ox) < hw_c and abs(py - oy) < hh_c for ox, oy in all_anchors):
                    continue
                options.append((px, py))
        options.extend(
            point for point in sorted(perimeter, key=lambda pt: math.dist(pt, anchor))
            if all(abs(point[0] - ox) >= hw_c or abs(point[1] - oy) >= hh_c for ox, oy in all_anchors)
        )
        options = list(dict.fromkeys(options))
        candidates.append(options)
        if g["k"] == 1:
            cand_ends.append(options)
        else:
            ehw, ehh = g["edge_hw"], g["edge_hh"]
            cand_ends.append([_leader_box_entry(anchor, pt, ehw, ehh) for pt in options])

    if any(not options for options in candidates):
        return []

    order = sorted(range(len(group_specs)), key=lambda idx: (len(candidates[idx]), -group_specs[idx]["k"], idx))
    placed = {}  # group_idx -> (center, end)
    attempts = 0
    check_anchors = False
    nearby_ready = set()
    conflict_cache = {}
    anchor_hit_cache = {}

    def placements_conflict(gidx, center, end, oidx, ocenter, oend):
        key = (gidx, center, oidx, ocenter) if gidx < oidx else (oidx, ocenter, gidx, center)
        cached = conflict_cache.get(key)
        if cached is not None:
            return cached
        spec, ospec = group_specs[gidx], group_specs[oidx]
        anchor, oanchor = spec["anchor"], ospec["anchor"]
        hw, hh, ohw, ohh = spec["hw"], spec["hh"], ospec["hw"], ospec["hh"]
        if spec["k"] == 1 and ospec["k"] == 1:
            dx = center[0] - ocenter[0]
            dy = center[1] - ocenter[1]
            if dx * dx + dy * dy < (2 * radius + clearance) ** 2:
                res = True
            elif (_point_segment_distance(ocenter, anchor, end) < radius + clearance or
                    _point_segment_distance(center, oanchor, oend) < radius + clearance):
                res = True
            else:
                res = _leaders_cross(anchor, end, oanchor, oend)
        else:
            if abs(center[0] - ocenter[0]) < hw + ohw + clearance and abs(center[1] - ocenter[1]) < hh + ohh + clearance:
                res = True
            elif (_segment_hits_box(anchor, end, ocenter[0], ocenter[1], ohw + clearance, ohh + clearance) or
                    _segment_hits_box(oanchor, oend, center[0], center[1], hw + clearance, hh + clearance)):
                res = True
            else:
                res = _leaders_cross(anchor, end, oanchor, oend)
        conflict_cache[key] = res
        return res

    def _hits_other_anchor(gidx, center, end):
        if gidx in nearby_ready:
            return False
        key = (gidx, center)
        cached = anchor_hit_cache.get(key)
        if cached is not None:
            return cached
        anchor = group_specs[gidx]["anchor"]
        res = any(_point_segment_distance(other, anchor, end) < 24.0
                  for idx, other in enumerate(all_anchors) if idx != gidx)
        anchor_hit_cache[key] = res
        return res

    def place(position):
        nonlocal attempts
        if position == len(order):
            return True
        gidx = order[position]
        cands = candidates[gidx]
        ends = cand_ends[gidx]
        do_anchor_check = check_anchors and (gidx not in nearby_ready)
        for ci in range(len(cands)):
            attempts += 1
            if attempts > 60000:
                return False
            center = cands[ci]
            end = ends[ci]
            if do_anchor_check and _hits_other_anchor(gidx, center, end):
                continue
            hit = False
            for oidx, (ocenter, oend) in placed.items():
                if placements_conflict(gidx, center, end, oidx, ocenter, oend):
                    hit = True
                    break
            if hit:
                continue
            placed[gidx] = (center, end)
            if place(position + 1):
                return True
            del placed[gidx]
        return False

    if not place(0):
        # Dense anchor groups may not fit the original directional order. Try
        # alternate ordering, but never prioritize the distant frame perimeter.
        angular = sorted(range(len(group_specs)), key=lambda idx: (
            math.atan2(group_specs[idx]["anchor"][1] - height / 2,
                       group_specs[idx]["anchor"][0] - width / 2), idx))
        for order in (angular, list(reversed(angular))):
            placed.clear()
            attempts = 0
            if place(0):
                break
        else:
            # Seed only local preferred positions. Their conflicts are resolved
            # below rather than falling back to moving the whole set outward.
            placed = {idx: (candidates[idx][0], cand_ends[idx][0])
                      for idx in range(len(candidates))}

    # Preserve every clear established placement. Move a group only when its
    # leader covers another anchor or it directly blocks a necessary repair.
    conflicting = {gidx for gidx, (center, end) in placed.items() if any(
        _point_segment_distance(other, group_specs[gidx]["anchor"], end) < 24.0
        for idx, other in enumerate(all_anchors) if idx != gidx
    )}
    for gidx, (center, end) in placed.items():
        for oidx, (ocenter, oend) in placed.items():
            if oidx > gidx and placements_conflict(gidx, center, end, oidx, ocenter, oend):
                conflicting.update((gidx, oidx))
    if conflicting:
        original = dict(placed)

        def nearby_candidates(gidx):
            if gidx in nearby_ready:
                return
            spec = group_specs[gidx]
            anchor = spec["anchor"]
            ax, ay = anchor
            hw, hh = spec["hw"], spec["hh"]
            is_single = spec["k"] == 1
            ehw, ehh = spec["edge_hw"], spec["edge_hh"]
            margin_x = margin_single if is_single else hw + 14.0
            margin_y = margin_single if is_single else hh + 14.0
            max_mx, max_my = width - margin_x, height - margin_y
            hw_c, hh_c = hw + clearance, hh + clearance
            other_anchors = [other for idx, other in enumerate(all_anchors) if idx != gidx]
            nearby = {}
            for distance in range(math.ceil(min(hw, hh) + clearance), math.ceil(math.hypot(width, height)), 8):
                for ca, sa in trig64:
                    px = round(ax + distance * ca, 3)
                    py = round(ay + distance * sa, 3)
                    if not (margin_x <= px <= max_mx and margin_y <= py <= max_my):
                        continue
                    pt = (px, py)
                    if pt in nearby:
                        continue
                    if any(abs(px - ox) < hw_c and abs(py - oy) < hh_c for ox, oy in all_anchors):
                        continue
                    end = pt if is_single else _leader_box_entry(anchor, pt, ehw, ehh)
                    if all(_point_segment_distance(other, anchor, end) >= 24.0 for other in other_anchors):
                        nearby[pt] = end
            sorted_pts = sorted(nearby.keys(), key=lambda pt: math.dist(pt, anchor))
            candidates[gidx] = sorted_pts
            cand_ends[gidx] = [nearby[pt] for pt in sorted_pts]
            nearby_ready.add(gidx)

        check_anchors = True
        while True:
            for gidx in conflicting:
                nearby_candidates(gidx)
            fixed = {idx: value for idx, value in original.items() if idx not in conflicting}
            placed.clear()
            placed.update(fixed)
            order = sorted(conflicting, key=lambda idx: (len(candidates[idx]), -group_specs[idx]["k"], idx))
            attempts = 0
            if place(0):
                break
            placed.clear()
            placed.update(fixed)
            order.reverse()
            attempts = 0
            if place(0):
                break
            # If a pinned label blocks every local solution, release only the
            # smallest directly obstructing set, preferring the nearest slot.
            alternatives = []
            for gidx in sorted(conflicting):
                spec = group_specs[gidx]
                cands = candidates[gidx]
                ends = cand_ends[gidx]
                for ci in range(len(cands)):
                    center, end = cands[ci], ends[ci]
                    blockers = frozenset(idx for idx, (ocenter, oend) in fixed.items()
                                         if placements_conflict(gidx, center, end, idx, ocenter, oend))
                    if blockers:
                        alternatives.append((len(blockers), math.dist(center, spec["anchor"]), gidx, tuple(sorted(blockers))))
            if not alternatives:
                return []
            conflicting.update(min(alternatives)[3])

    out = [None] * len(markers)
    for gidx, spec in enumerate(group_specs):
        center, end = placed[gidx]
        k = spec["k"]
        cols, rows = spec["cols"], spec["rows"]
        if k == 1:
            midx = spec["members"][0]
            out[midx] = {**markers[midx], "label": list(center)}
        else:
            for slot_idx, midx in enumerate(spec["members"]):
                col = slot_idx % cols
                row = slot_idx // cols
                row_cols = min(cols, k - row * cols)
                mx = round(center[0] + (col - (row_cols - 1) / 2.0) * step_px, 3)
                my = round(center[1] + (row - (rows - 1) / 2.0) * step_px, 3)
                out[midx] = {
                    **markers[midx],
                    "anchor": list(spec["anchor"]),
                    "label": [mx, my],
                    "leader": slot_idx == 0,
                    "leader_end": list(end),
                    "group_id": gidx,
                    "group_center": list(center),
                    "group_slot": [col, row, row_cols, rows],
                }
    return out


def _draw(prepared, view, patches, path, number=None, *, whole_model=False, frame_triangles=None,
          force_full_issues=None, dim_other_issues=False, include_markers=True, surface_cache=None,
          allow_xray=True, force_xray=None, cache_lock=None, markers_override=None):
    """Render sealed triangles, retaining depth and surface shape under highlights.

    Labels are a public SVG overlay in the document, never raster text.  This
    keeps their minimum font size and contrast independent of image scaling.
    ``basis_d`` points towards the camera, so larger depth must paint last.
    """
    from PIL import Image, ImageDraw

    def _cache_get(k):
        if surface_cache is None:
            return None
        if cache_lock is not None:
            with cache_lock:
                return surface_cache.get(k)
        return surface_cache.get(k)

    def _cache_set(k, v):
        if surface_cache is None:
            return
        if cache_lock is not None:
            with cache_lock:
                surface_cache[k] = v
        else:
            surface_cache[k] = v

    width, height = 1600, 1067  # 3:2 rounded to a whole pixel, 1600px long edge.
    view_key = (tuple(view["basis_u"]), tuple(view["basis_v"]), tuple(view["basis_d"]))
    cache_key = (id(prepared), *view_key) if whole_model and surface_cache is not None else None
    cached = _cache_get(cache_key) if cache_key is not None else None
    if cached is not None:
        projected, rows, scale, center_x, center_y, screen, surface_rgba, depth, owner_idx, edge_vis, edge_occ = cached
    else:
        proj_key = ("proj", id(prepared), view_key)
        projected = _cache_get(proj_key)
        if projected is None:
            projected = project_scene(prepared, view)
            _cache_set(proj_key, projected)
    colors = {}
    tri_issues = defaultdict(set)
    # Equal-distance anchors must pick the first sealed triangle in both render paths.
    issue_triangles = defaultdict(dict)
    issue_modes = defaultdict(set)
    for patch in patches:
        inum = patch.get("public_issue_number", number)
        issue_modes[inum].add(patch["coverage_mode"])
        color = "exact" if patch["coverage_mode"] == "failed_samples" else "range"
        for ref in patch["triangle_refs"]:
            key = _key(ref)
            if key not in colors or color == "exact":
                colors[key] = color
            issue_triangles[inum][key] = None
            tri_issues[key].add(inum)
    frame_keys = set(frame_triangles or ()) if not whole_model else set()
    # Boundary edges & precomputed view arrays are constant per (prepared, view_key); compute once!
    bkey = ("boundary", id(prepared))
    boundary_edges = _cache_get(bkey)
    if boundary_edges is None:
        edges = defaultdict(list)
        for triangle in prepared.triangles:
            for a, b in ((0, 1), (1, 2), (2, 0)):
                edge = tuple(sorted((triangle.points[a], triangle.points[b])))
                edges[(triangle.key[:2], edge)].append(triangle.key)
        boundary_edges = defaultdict(list)
        for (_primitive, edge), owners in edges.items():
            if len(owners) == 1:
                boundary_edges[owners[0]].append(edge)
        _cache_set(bkey, boundary_edges)
    vak = ("view_arrays", id(prepared), view_key)
    view_arrays = _cache_get(vak)
    if view_arrays is None:
        view_arrays = _precompute_view_arrays(prepared, projected.rows, view, boundary_edges)
        _cache_set(vak, view_arrays)
    row_by_key = view_arrays["row_by_key"]
    row_idx_by_key = view_arrays["row_idx_by_key"]

    if cached is None:
        selected = [point for k in colors if (row := row_by_key.get(k)) is not None for point in row.projected]
        feature_frame = [point for k in frame_keys if (row := row_by_key.get(k)) is not None for point in row.projected]
        frame = list(projected.all_xy) if whole_model else feature_frame or selected or list(projected.all_xy)
        min_x, max_x = min(x for x, _ in frame), max(x for x, _ in frame)
        min_y, max_y = min(y for _, y in frame), max(y for _, y in frame)
        scene_span = view_arrays["scene_span"]
        # A detail keeps surrounding context and never zooms an isolated cell to
        # the entire page. The whole-model image remains available separately.
        span_x, span_y = max(max_x-min_x, scene_span * .14), max(max_y-min_y, scene_span * .14)
        scale = min((width-240)/span_x, (height-200)/span_y) / (1.22 if selected and not whole_model else 1.0)
        center_x, center_y = (min_x+max_x)/2, (min_y+max_y)/2
        screen = lambda xy: (width/2+(xy[0]-center_x)*scale, height/2-(xy[1]-center_y)*scale)
        visible_check = {k: _clip_polygon([screen(point) for point in row.projected], (64, 64, width-64, height-64))
                         for k in colors if (row := row_by_key.get(k)) is not None}
        if feature_frame and not any(visible_check.values()):
            # A comparison can refer only to distant geometry. Never imply that an
            # unmarked feature crop locates it: retain the trusted measurement range.
            return _draw(prepared,view,patches,path,number,whole_model=whole_model,
                         force_full_issues=force_full_issues,dim_other_issues=dim_other_issues,
                         include_markers=include_markers,surface_cache=surface_cache,
                         allow_xray=allow_xray,force_xray=force_xray,cache_lock=cache_lock)
        rows = list(projected.rows)
        local_hit = None
        local_key = None
        inflight_ev = None
        is_owner = False
        if not whole_model and surface_cache is not None:
            local_key = (id(prepared), view_key, round(scale, 4), round(center_x, 4), round(center_y, 4))
            while True:
                if cache_lock is not None:
                    with cache_lock:
                        lru = surface_cache.setdefault("_local_lru", OrderedDict())
                        local_hit = lru.get(local_key)
                        if local_hit is not None:
                            lru.move_to_end(local_key)
                            break
                        inflight = surface_cache.setdefault("_local_inflight", {})
                        waiter = inflight.get(local_key)
                        if waiter is None:
                            inflight_ev = threading.Event()
                            inflight[local_key] = inflight_ev
                            is_owner = True
                            break
                    waiter.wait()
                else:
                    lru = surface_cache.setdefault("_local_lru", OrderedDict())
                    local_hit = lru.get(local_key)
                    if local_hit is not None:
                        lru.move_to_end(local_key)
                    break
        if local_hit is not None:
            surface_rgba, depth, owner_idx, edge_vis, edge_occ = local_hit
        else:
            try:
                surface_rgba, depth, owner_idx, edge_vis, edge_occ = _surface_image(
                    prepared, rows, view, screen, width, height, boundary_edges,
                    view_arrays=view_arrays,
                    screen_params=(width / 2.0, height / 2.0, center_x, center_y, scale),
                )
                if local_key is not None:
                    if cache_lock is not None:
                        with cache_lock:
                            lru = surface_cache.setdefault("_local_lru", OrderedDict())
                            lru[local_key] = (surface_rgba, depth, owner_idx, edge_vis, edge_occ)
                            while len(lru) > 32:
                                lru.popitem(last=False)
                    else:
                        lru = surface_cache.setdefault("_local_lru", OrderedDict())
                        lru[local_key] = (surface_rgba, depth, owner_idx, edge_vis, edge_occ)
                        while len(lru) > 32:
                            lru.popitem(last=False)
            finally:
                if is_owner and inflight_ev is not None and cache_lock is not None:
                    with cache_lock:
                        surface_cache.get("_local_inflight", {}).pop(local_key, None)
                    inflight_ev.set()
        if cache_key is not None:
            _cache_set(cache_key, (
                projected, rows, scale, center_x, center_y, screen,
                surface_rgba, depth, owner_idx, edge_vis, edge_occ,
            ))
    else:
        feature_frame = []
    visible = {k: _clip_polygon([screen(point) for point in row.projected], (64, 64, width-64, height-64))
               for k in colors if (row := row_by_key.get(k)) is not None}
    # Spec Rev-10 §1.8: on whole-model views (overview, category, issue-map),
    # 1) any single range highlight covering >50% of the part's visible projected area defaults to faint (~15%) + contour;
    # 2) if the projected union of all remaining default-full yellow highlights STILL exceeds 50% of visible part area,
    #    ALL range highlights on this view switch to faint (~15%) + unified outer contour.
    single_large_issues: set = set()
    large_range_issues: set = set()
    aggregate_faint = False
    remaining_full_union_ratio = 0.0
    all_yellow_union_ratio = 0.0
    if whole_model and patches:
        area_key = ("area_full", cache_key) if cache_key is not None else None
        area_info = _cache_get(area_key) if area_key is not None else None
        if area_info is None:
            polys_full = {row.key: [screen(pt) for pt in row.projected] for row in rows}
            whole_im = Image.new("1", (width, height), 0)
            whole_dr = ImageDraw.Draw(whole_im)
            for poly in polys_full.values():
                whole_dr.polygon(poly, fill=1)
            whole_px = int(np.count_nonzero(np.asarray(whole_im, dtype=np.uint8)))
            area_info = (whole_px, polys_full, {})
            if area_key is not None:
                _cache_set(area_key, area_info)
        whole_px, polys_full, keyset_cache = area_info

        def _union_px(keys_iter):
            fs = frozenset(keys_iter)
            if not fs:
                return 0
            cached_cnt = keyset_cache.get(fs)
            if cached_cnt is not None:
                return cached_cnt
            im = Image.new("1", (width, height), 0)
            dr = ImageDraw.Draw(im)
            for k in fs:
                poly = polys_full.get(k)
                if poly is not None:
                    dr.polygon(poly, fill=1)
            cnt = int(np.count_nonzero(np.asarray(im, dtype=np.uint8)))
            keyset_cache[fs] = cnt
            return cnt

        if whole_px > 0:
            threshold_px = 0.5 * whole_px
            range_only = {
                inum: keys
                for inum, keys in issue_triangles.items()
                if issue_modes[inum] and "failed_samples" not in issue_modes[inum] and keys
            }
            for inum, keys in range_only.items():
                if _union_px(keys) > threshold_px:
                    single_large_issues.add(inum)
            remaining_nums = set(range_only) - single_large_issues
            rem_keys = set().union(*(range_only[n] for n in remaining_nums)) if remaining_nums else set()
            all_keys_yellow = set().union(*range_only.values()) if range_only else set()
            rem_px = _union_px(rem_keys)
            all_px = _union_px(all_keys_yellow) if single_large_issues else rem_px
            remaining_full_union_ratio = round(rem_px / whole_px, 6)
            all_yellow_union_ratio = round(all_px / whole_px, 6)
            aggregate_faint = rem_px > threshold_px
            large_range_issues = set(range_only) if aggregate_faint else set(single_large_issues)

    # Spec Rev-5 §1.8 & §4: detect occluded internal features (hole bottoms, inner holes, internal fillets)
    # so static views with occluded problems use genuine penetrating x-ray drawing and print "穿透显示",
    # whereas non-occluded views draw cleanly without x-ray and omit "穿透显示".
    occluded_by_issue: dict = {}
    all_occluded_keys: set = set()
    if whole_model and patches and (allow_xray or force_xray):
        occ_cache_key = ("occ", cache_key, tuple(sorted((k, len(v)) for k, v in issue_triangles.items())))
        occ_cached = _cache_get(occ_cache_key) if cache_key is not None else None
        if occ_cached is not None:
            occluded_by_issue, all_occluded_keys = occ_cached
        else:
            occluded_by_issue, all_occluded_keys = _detect_occluded_features(
                prepared, rows, depth, owner_idx, issue_triangles, view, screen, width, height,
                row_idx_by_key=row_idx_by_key,
            )
            if cache_key is not None:
                _cache_set(occ_cache_key, (occluded_by_issue, all_occluded_keys))
    if whole_model and cache_key is not None:
        _cache_set(("whole_meta", cache_key, tuple(sorted(issue_triangles.keys(), key=str))), (large_range_issues, occluded_by_issue))
    view_uses_xray = (
        bool(force_xray) if force_xray is not None
        else (bool(patches) if not whole_model else (allow_xray and bool(all_occluded_keys)))
    )

    force_full = set(force_full_issues or ())
    bd = view["basis_d"]
    tri_styles = {}
    for key, kind in colors.items():
        owners = tri_issues[key]
        if dim_other_issues and not (owners & force_full):
            tri_styles[key] = (2, 0) if kind == "exact" else (1, 0)
            continue
        active_owners = (owners & force_full) if dim_other_issues else owners
        active_has_exact = any(
            p["coverage_mode"] == "failed_samples"
            for p in patches
            if p.get("public_issue_number", number) in active_owners
            and any(_key(ref) == key for ref in p["triangle_refs"])
        ) if dim_other_issues else (kind == "exact")

        if not whole_model:
            # Spec Rev-5 §1.8: Local issue card images ALWAYS paint full concentration,
            # including occluded parts under penetrating drawing (never half concentration).
            tri_styles[key] = (7, 7) if active_has_exact else (6, 6)
        elif active_has_exact:
            # Spec Rev-6 §4: Visible exact highlight at full legend red (7); occluded exact in
            # penetrating whole-part view uses exact same legend red, slightly softer (5).
            tri_styles[key] = (7, 5 if view_uses_xray else 0)
        elif active_owners and active_owners.issubset(large_range_issues):
            if active_owners & force_full:
                # Hovered/selected large-range full-fill: visible full (6), occluded same legend yellow (4).
                tri_styles[key] = (6, 4 if view_uses_xray else 0)
            else:
                # Spec Rev-10 §1.8 & §4: default faint ~15% wash; occluded portions under x-ray
                # MUST also stay faint (3), never darker than visible faint.
                tri_styles[key] = (3, 3 if view_uses_xray else 0)
        else:
            # Spec Rev-6 §4: Visible range highlight ALWAYS full legend yellow (6); occluded range
            # highlight uses the EXACT same legend yellow, slightly softer (4), never amber/orange.
            tri_styles[key] = (6, 4 if view_uses_xray else 0)

    # Spec Rev-10 §1.8: faint-range contour draws ONLY the unified outer boundary (faint vs non-faint)
    # plus current-view silhouette edges — NEVER per-issue seams or internal face edges.
    contour_edges = []
    xray_contour_edges = []
    faint_union_keys = {k for k, st in tri_styles.items() if st[0] == 3}
    if whole_model and faint_union_keys:
        contour_edges = _extract_contour_edges(prepared, faint_union_keys, bd)
    if whole_model and view_uses_xray:
        # Draw crisp penetrating outer-boundary + silhouette outlines for non-faint occluded internal features
        # (e.g. hole bottom 01, inner hole 03, inner hole bottom 05) right through the front boss.
        active_set = force_full if dim_other_issues else set(issue_triangles.keys())
        for inum in sorted(active_set, key=str):
            if inum in large_range_issues and inum not in force_full:
                continue
            occ_keys = occluded_by_issue.get(inum)
            if occ_keys:
                xray_contour_edges.extend(_extract_contour_edges(prepared, occ_keys, bd))

    cached_local_png = None
    png_cache_key = None
    if not whole_model and surface_cache is not None and local_key is not None:
        png_cache_key = (local_key, frozenset(tri_styles.items()))
        if cache_lock is not None:
            with cache_lock:
                plru = surface_cache.setdefault("_local_png_lru", OrderedDict())
                cached_local_png = plru.get(png_cache_key)
                if cached_local_png is not None:
                    plru.move_to_end(png_cache_key)
        else:
            plru = surface_cache.setdefault("_local_png_lru", OrderedDict())
            cached_local_png = plru.get(png_cache_key)
            if cached_local_png is not None:
                plru.move_to_end(png_cache_key)

    contour_pixel_count = 0
    if cached_local_png is not None:
        png_bytes, occ_drawn = cached_local_png
        canvas = None
    else:
        canvas, occ_drawn, contour_pixel_count = _composite_highlights(
            surface_rgba, depth, edge_vis, edge_occ, prepared, rows, view, screen, width, height,
            tri_styles, contour_edges,
            xray_contour_edges=xray_contour_edges,
            show_internal_edges=bool(whole_model and view_uses_xray and (all_occluded_keys or xray_contour_edges)),
            row_by_key=row_by_key,
        )
        png_bytes = None
    used_xray = bool(occ_drawn) if (not whole_model or view_uses_xray) else False
    markers = []
    marker_count = 0
    if markers_override is not None:
        markers = list(markers_override)
        marker_count = len(markers)
    elif include_markers:
        for issue_number, keys in sorted(issue_triangles.items(), key=lambda item: str(item[0])):
            if issue_number is None:
                continue
            scoped = [row_by_key[k] for k in keys if k in row_by_key and visible.get(k)]
            if not scoped:
                continue
            focused = [row for row in scoped if row.key in frame_keys]
            # On penetrating whole-model views, anchor occluded internal issues (01 hole bottom,
            # 03 inner hole, 05 inner hole bottom) directly on their visible x-ray internal feature,
            # rather than letting a large plate or shared boss centroid pull the anchor onto the outer wall.
            occ_scoped = []
            if whole_model and view_uses_xray and issue_number in occluded_by_issue:
                occ_keys = occluded_by_issue[issue_number]
                occ_scoped = [row for row in scoped if row.key in occ_keys]
            elif whole_model and view_uses_xray and issue_number not in large_range_issues and all_occluded_keys:
                # For a front outer wall issue (e.g. 02) paired with an occluded inner hole (03),
                # prefer front-facing visible triangles off the inner hole center so anchors separate cleanly.
                front_outer = [
                    row for row in scoped
                    if sum(a * b for a, b in zip(row.normal, bd)) > 0.35
                ]
                if front_outer:
                    occ_scoped = front_outer
            target_rows = focused or occ_scoped or scoped
            centers = [(sum(x for x,_ in visible[row.key])/len(visible[row.key]),
                        sum(y for _,y in visible[row.key])/len(visible[row.key])) for row in target_rows]
            if whole_model and view_uses_xray and issue_number not in occluded_by_issue and issue_number not in large_range_issues and all_occluded_keys and centers:
                # Pick a clean point on the outer wall away from the center axis (e.g., upper-right front rim)
                avg_x = sum(x for x, _ in centers) / len(centers)
                avg_y = sum(y for _, y in centers) / len(centers)
                span_c = max(max(x for x, _ in centers) - min(x for x, _ in centers), 1.0)
                anchor = min(centers, key=lambda xy: math.dist(xy, (avg_x + span_c * 0.28, avg_y - span_c * 0.15)))
            else:
                average = (width/2,height/2) if feature_frame else (sum(x for x,_ in centers)/len(centers),sum(y for _,y in centers)/len(centers))
                anchor = min(centers, key=lambda xy: math.dist(xy, average))
            exact = all(p["coverage_mode"] == "failed_samples" for p in patches
                        if p.get("public_issue_number",number) == issue_number)
            markers.append({"number":issue_number,"kind":"exact" if exact else "range",
                            "anchor":list(anchor)})
        marker_count = len(markers)
        markers = _layout_markers(markers,width,height)
    if png_bytes is not None:
        path.write_bytes(png_bytes)
    else:
        buf = BytesIO()
        canvas.save(buf, format="PNG", compress_level=3)
        raw_png = buf.getvalue()
        path.write_bytes(raw_png)
        if png_cache_key is not None and surface_cache is not None:
            if cache_lock is not None:
                with cache_lock:
                    plru = surface_cache.setdefault("_local_png_lru", OrderedDict())
                    plru[png_cache_key] = (raw_png, occ_drawn)
                    while len(plru) > 256:
                        plru.popitem(last=False)
            else:
                plru = surface_cache.setdefault("_local_png_lru", OrderedDict())
                plru[png_cache_key] = (raw_png, occ_drawn)
                while len(plru) > 256:
                    plru.popitem(last=False)
    return {"projection": "orthographic", "basis": view, "target": list(prepared.center),
            "scale": scale, "projected_center": [center_x,center_y],
            "viewport": [width,height], "clip": [0,0,width,height],
            "visibility": "xray_overlay" if used_xray else "surface",
            "used_xray": used_xray,
            "framing":"whole_model" if whole_model else "local",
            "frame_basis":"whole_model" if whole_model else "fixed_feature" if feature_frame else "measurement_range",
            "frame_triangle_count":len(frame_keys) if feature_frame else 0,
            "single_large_issues": sorted(single_large_issues, key=str),
            "aggregate_faint": bool(aggregate_faint),
            "remaining_full_union_ratio": remaining_full_union_ratio,
            "all_yellow_union_ratio": all_yellow_union_ratio,
            "large_range_issues": sorted(large_range_issues, key=str),
            "contour_pixel_count": contour_pixel_count,
            "marker_layout":{"status":"complete" if len(markers)==marker_count else
                             "positions_only_over_limit" if marker_count>30 else "unresolved",
                             "requested":marker_count,"displayed":len(markers)}}, markers


def _compute_local_anchor_uv(prepared, view, patches, number, frame_triangles, surface_cache):
    """Compute the exact local-crop projected (u, v) anchor without rasterizing a PNG.

    Matches `_draw(..., whole_model=False)` to floating-point precision so issue-map
    anchors converted to whole-model view coordinates equal the exact local-card anchor.
    """
    width, height = 1600, 1067
    view_key = (tuple(view["basis_u"]), tuple(view["basis_v"]), tuple(view["basis_d"]))
    proj_key = ("proj", id(prepared), view_key)
    projected = surface_cache.get(proj_key)
    if projected is None:
        projected = project_scene(prepared, view)
        surface_cache[proj_key] = projected
    bkey = ("boundary", id(prepared))
    boundary_edges = surface_cache.get(bkey)
    if boundary_edges is None:
        edges = defaultdict(list)
        for triangle in prepared.triangles:
            for a, b in ((0, 1), (1, 2), (2, 0)):
                edge = tuple(sorted((triangle.points[a], triangle.points[b])))
                edges[(triangle.key[:2], edge)].append(triangle.key)
        boundary_edges = defaultdict(list)
        for (_primitive, edge), owners in edges.items():
            if len(owners) == 1:
                boundary_edges[owners[0]].append(edge)
        surface_cache[bkey] = boundary_edges
    vak = ("view_arrays", id(prepared), view_key)
    view_arrays = surface_cache.get(vak)
    if view_arrays is None:
        view_arrays = _precompute_view_arrays(prepared, projected.rows, view, boundary_edges)
        surface_cache[vak] = view_arrays
    row_by_key = view_arrays["row_by_key"]
    scene_span = view_arrays["scene_span"]

    keys = dict.fromkeys(_key(ref) for patch in patches for ref in patch.get("triangle_refs", []))
    if not keys:
        return None
    frame_keys = set(frame_triangles or ())

    def _solve(use_frame_keys: set):
        selected = [point for k in keys if (row := row_by_key.get(k)) is not None for point in row.projected]
        feature_frame = [point for k in use_frame_keys if (row := row_by_key.get(k)) is not None for point in row.projected]
        frame = feature_frame or selected or list(projected.all_xy)
        min_x, max_x = min(x for x, _ in frame), max(x for x, _ in frame)
        min_y, max_y = min(y for _, y in frame), max(y for _, y in frame)
        span_x, span_y = max(max_x - min_x, scene_span * 0.14), max(max_y - min_y, scene_span * 0.14)
        scale = min((width - 240) / span_x, (height - 200) / span_y) / (1.22 if selected else 1.0)
        center_x, center_y = (min_x + max_x) / 2.0, (min_y + max_y) / 2.0
        screen = lambda xy: (width / 2.0 + (xy[0] - center_x) * scale, height / 2.0 - (xy[1] - center_y) * scale)
        visible = {
            k: _clip_polygon([screen(point) for point in row.projected], (64, 64, width - 64, height - 64))
            for k in keys if (row := row_by_key.get(k)) is not None
        }
        if feature_frame and not any(visible.values()):
            return _solve(set())
        scoped = [row_by_key[k] for k in keys if k in row_by_key and visible.get(k)]
        if not scoped:
            return None
        focused = [row for row in scoped if row.key in use_frame_keys]
        target_rows = focused or scoped
        centers = [
            (
                sum(x for x, _ in visible[row.key]) / len(visible[row.key]),
                sum(y for _, y in visible[row.key]) / len(visible[row.key]),
            )
            for row in target_rows
        ]
        average = (
            (width / 2.0, height / 2.0)
            if feature_frame
            else (sum(x for x, _ in centers) / len(centers), sum(y for _, y in centers) / len(centers))
        )
        ax, ay = min(centers, key=lambda xy: math.dist(xy, average))
        return (center_x + (ax - width / 2.0) / scale, center_y - (ay - height / 2.0) / scale)

    return _solve(frame_keys)


def populate_fact_evidence(project_dir: Path, payload: dict, projection, output_dir: Path, *,
                           include_viewer: bool = False,
                           progress_callback: Callable[[str, int], None] | None = None,
                           on_detail: Callable[[int, str], None] | None = None):
    """Return public document plus separately registered private derivatives."""
    def _emit_progress(stage: str, percent: int) -> None:
        if progress_callback is not None:
            progress_callback(stage, percent)

    _emit_progress("report_evidence", 92)
    document = deepcopy(projection.document)
    document["evidence"] = []
    pages_done = layers_done = 0
    image_total = page_total = None
    last_detail_at = float("-inf")

    def detail(percent: int, action: str = "", *, local_done: int = 0, force: bool = False) -> None:
        nonlocal last_detail_at
        if on_detail is None:
            return
        now = time.monotonic()
        if not force and now - last_detail_at < 0.5:
            return
        last_detail_at = now
        count = len(document["evidence"]) + local_done
        parts = [f"证据图 {count}/{image_total} 张" if image_total else f"证据图 {count} 张"]
        if page_total:
            parts.append(f"定位页 {pages_done}/{page_total} 页")
        if layers_done:
            parts.append(f"已生成高亮标记 {layers_done} 个")
        on_detail(percent, " · ".join([*parts, action] if action else parts))

    sources = {row["artifact_id"]: ArtifactRecord.from_dict(row) for row in payload["sources"]}
    documents = {}

    def read(ref, kind=None):
        record = sources.get(ref)
        if record is None or kind is not None and record.kind != kind:
            raise _invalid("A fixed evidence source is missing or has the wrong kind.")
        if ref not in documents:
            try:
                documents[ref] = json.loads(_verified_bytes(project_dir, record))
            except (ValueError, UnicodeError) as exc:
                raise _invalid("A fixed evidence source is not valid JSON.") from exc
        return documents[ref]

    mesh_refs = payload["result_manifest"].get("mesh_refs", [])
    scenes = {}
    aliases = {}
    for ref in mesh_refs:
        record = sources.get(ref)
        if record is None or record.kind not in {"render_scene", "topology_map"}:
            continue
        data = read(ref)
        alias = data.get("scene_id" if record.kind == "render_scene" else "map_id")
        if alias:
            if alias in sources and sources[alias] != record:
                raise _invalid("A fixed geometry identity is ambiguous.")
            aliases[alias] = ref
            sources[alias] = record
            documents[alias] = data
        if record.kind == "render_scene":
            scenes[ref] = prepare_scene(data)
    evaluations = {row["evaluation_id"]: row for row in payload["evaluations"]["evaluations"]}
    measurements = {row["result_id"]: row for row in payload["geometric_results"]["results"]}
    by_evaluation = defaultdict(list)
    witness_evaluations = set()
    witness_faces = {}

    def validate_witness(patch, scene_ref, prepared):
        """Verify geometric supports without claiming a failed scalar-field area."""
        if "field_ref" not in patch or patch["field_ref"] is not None:
            raise _invalid("A geometric witness cannot claim a scalar field.")
        segment = patch.get("witness_segment")
        if not isinstance(segment, list) or len(segment) != 2:
            raise _invalid("A fixed witness segment is invalid.")
        for point in segment:
            _point(point)
        _point(patch.get("focus_point"))
        if patch.get("surface_normal") is not None:
            _point(patch["surface_normal"])
        bounds = patch.get("bounds")
        if not isinstance(bounds, dict):
            raise _invalid("A fixed witness bound is invalid.")
        minimum, maximum = _point(bounds.get("minimum")), _point(bounds.get("maximum"))
        if any(a > b for a, b in zip(minimum, maximum)):
            raise _invalid("A fixed witness bound is reversed.")

        topology_ref = aliases.get(patch.get("topology_map_ref"), patch.get("topology_map_ref"))
        if topology_ref not in mesh_refs:
            raise _invalid("A geometric witness references an unpinned topology map.")
        topology = read(topology_ref, "topology_map")
        scene = read(scene_ref, "render_scene")
        topology_id, mesh_id = patch.get("topology_snapshot_ref"), patch.get("render_mesh_snapshot_ref")
        if (not isinstance(topology_id, str) or not topology_id
                or not isinstance(mesh_id, str) or not mesh_id
                or topology_id != (topology.get("topology_snapshot") or {}).get("topology_snapshot_id")
                or topology_id != scene.get("topology_snapshot_ref")
                or mesh_id != topology.get("render_mesh_snapshot_ref")
                or mesh_id != (scene.get("render_mesh_snapshot") or {}).get("render_mesh_snapshot_id")):
            raise _invalid("A geometric witness belongs to another topology or render mesh.")
        if (topology.get("scene_ref") is not None
                and aliases.get(topology["scene_ref"], topology["scene_ref"]) != scene_ref):
            raise _invalid("A geometric witness topology belongs to another scene.")
        linked_geometry = set()
        for mid in patch["measurement_ids"]:
            result = measurements[mid]
            if (not result.get("input_sha256") or result["input_sha256"] != scene.get("input_sha256")
                    or result["input_sha256"] != topology.get("input_sha256")):
                raise _invalid("A geometric witness belongs to another measurement input.")
            linked_geometry.update(json.dumps(ref, sort_keys=True)
                                   for ref in (result.get("evidence") or {}).get("geometry_refs", []))
        if topology_ref not in witness_faces:
            faces = defaultdict(list)
            for face in topology.get("faces", []):
                faces[json.dumps(face.get("geometry_ref"), sort_keys=True)].append(face)
            witness_faces[topology_ref] = faces
        refs, triangles = patch.get("geometry_refs"), patch.get("triangle_refs")
        if not isinstance(refs, list) or not isinstance(triangles, list):
            raise _invalid("A geometric witness has invalid support references.")
        supports = set()
        for ref in refs:
            key = json.dumps(ref, sort_keys=True)
            faces = witness_faces[topology_ref].get(key, [])
            if (not isinstance(ref, dict) or ref.get("kind") != "face"
                    or ref.get("input_sha256") != scene["input_sha256"]
                    or ref.get("topology_snapshot_id") != topology_id
                    or key not in linked_geometry or len(faces) != 1):
                raise _invalid("A geometric witness support is not linked to its measurement and topology.")
            for triangle in faces[0].get("triangle_refs", []):
                triangle_key = _key(triangle)
                if triangle_key[0] != mesh_id or triangle_key not in prepared.triangle_by_key:
                    raise _invalid("A geometric witness support references a foreign triangle.")
                supports.add(triangle_key)
        if not {_key(ref) for ref in triangles}.issubset(supports):
            raise _invalid("A geometric witness triangle is outside its verified supports.")

    for record in list(sources.values()):
        if record.kind != "evidence_geometry":
            continue
        for patch in read(record.artifact_id).get("failed_patches", []):
            is_witness = patch.get("coverage_mode") == "geometric_witness"
            if is_witness:
                ids = patch.get("measurement_ids")
                if (not isinstance(ids, list) or not ids
                        or any(not isinstance(mid, str) or mid not in measurements for mid in ids)
                        or len(set(ids)) != len(ids)):
                    raise _invalid("A geometric witness has invalid measurement identities.")
            evaluation = evaluations.get(patch.get("evaluation_id"))
            if evaluation is None or evaluation["outcome"] != "fail":
                raise _invalid("A fixed evidence patch does not belong to a failed evaluation.")
            if (not patch.get("measurement_ids")
                    or not set(patch["measurement_ids"]).issubset(evaluation["measurement_ids"])):
                raise _invalid("A fixed evidence patch references unrelated measurements.")
            scene_ref = aliases.get(patch.get("scene_ref"), patch.get("scene_ref"))
            if scene_ref not in scenes:
                raise _invalid("A fixed evidence patch references a foreign mesh.")
            if patch.get("coverage_mode") not in {"failed_samples", "contributing_regions", "geometric_witness"}:
                raise _invalid("A fixed evidence patch has no trustworthy coverage mode.")
            prepared = scenes[scene_ref]
            if is_witness:
                validate_witness(patch, scene_ref, prepared)
                witness_evaluations.add(patch["evaluation_id"])
                if patch["triangle_refs"]:
                    # Only the verified support triangles are drawable. The
                    # measured segment is neither a red area nor public data.
                    derived = {key: deepcopy(patch[key]) for key in (
                        "patch_id", "triangle_refs", "focus_point", "bounds")}
                    derived.update(scene_ref=scene_ref, coverage_mode="contributing_regions", field_ref=None)
                    by_evaluation[patch["evaluation_id"]].append(derived)
                continue
            if any(_key(ref) not in prepared.triangle_by_key for ref in patch.get("triangle_refs", [])):
                raise _invalid("A fixed evidence patch references a missing triangle.")
            # A finite point can guide a view but cannot turn into an accurate
            # highlighted face. Point-only patches remain explicitly unmarked.
            _point(patch["focus_point"])
            linked_fields = {ref for mid in patch["measurement_ids"]
                             for ref in (measurements[mid].get("evidence") or {}).get("field_refs", [])}
            if patch.get("field_ref") not in linked_fields:
                raise _invalid("A patch field is not linked to its measurements.")
            field_triangles, scoped_fields = set(), {}
            for ref in linked_fields:
                field = read(ref, "scalar_field")
                linked_results = [measurements[mid] for mid in patch["measurement_ids"]
                                  if ref in (measurements[mid].get("evidence") or {}).get("field_refs", [])]
                if field.get("contract_version") != "dfm.geometry/v2" or not any(field.get("input_sha256") == result["input_sha256"]
                           and field.get("snapshot_id") == result["snapshot_id"]
                           and field.get("feature_id") == result["feature_id"]
                           and result["geometric_id"] in field.get("geometric_ids", [])
                           and field.get("context") == result["context"] for result in linked_results):
                    raise _invalid("An evidence field belongs to another measurement context.")
                if aliases.get(field.get("scene_ref"), field.get("scene_ref")) != scene_ref:
                    if ref == patch.get("field_ref"):
                        raise _invalid("An evidence field belongs to another mesh.")
                    # Composite patches are grouped by scene. Other linked
                    # fields still pass identity checks, but do not color this mesh.
                    continue
                # The viewer and any further patches share this verified, in-memory view.
                field = expand_wall_field(field)
                documents[ref] = field
                scoped_fields[ref] = field
                field_triangles.update(_key(cell["triangle_ref"]) for cell in field.get("cells", []))
            if not {_key(ref) for ref in patch.get("triangle_refs", [])}.issubset(field_triangles):
                raise _invalid("A patch triangle is not a sampled cell of its linked fields.")
            if patch["coverage_mode"] == "failed_samples" and not set(patch.get("sample_ids", [])).issubset(
                    {row["sample_id"] for row in scoped_fields[patch["field_ref"]].get("samples", [])}):
                raise _invalid("A failed patch contains unrelated samples.")
            if patch.get("triangle_refs"):
                derived = {**deepcopy(patch), "scene_ref": scene_ref}
                if patch["coverage_mode"] == "failed_samples" and not _precise_patch(patch, evaluation, scoped_fields[patch["field_ref"]], measurements):
                    derived["coverage_mode"] = "contributing_regions"
                    derived["precision_note"] = "原定位不能唯一对应到单条失败判据，仅显示参与计算的范围。"
                by_evaluation[patch["evaluation_id"]].append(derived)

    resources, provenance = [], []
    viewer_views = defaultdict(list)

    # Pre-index sealed topology faces and discovery geometry features once per call
    # to avoid O(issues * faces) JSON canonicalization on 200-700 issue parts.
    topology_faces_by_scene: dict[str, dict[str, list[dict]]] = {}
    for ref in mesh_refs:
        if ref not in sources or sources[ref].kind != "topology_map":
            continue
        topology = read(ref)
        target_scene = aliases.get(topology.get("scene_ref"), topology.get("scene_ref"))
        if target_scene not in scenes:
            continue
        scene_faces = topology_faces_by_scene.setdefault(target_scene, {})
        for face in topology.get("faces", []):
            scene_faces.setdefault(json.dumps(face.get("geometry_ref"), sort_keys=True), []).append(face)

    discovery_refs_by_key: dict[tuple[Any, Any], list[Any]] = {}
    for entry in (payload.get("discovery") or {}).get("snapshots", []):
        snapshot = entry.get("snapshot") or {}
        frefs = set(snapshot.get("feature_refs", []))
        ihashes = set((snapshot.get("input_hashes") or {}).values())
        for feature in entry.get("geometry_features", []):
            fid = feature.get("feature_id")
            isha = feature.get("input_sha256")
            if fid in frefs and isha in ihashes:
                discovery_refs_by_key.setdefault((fid, isha), []).append(feature.get("geometry_refs") or [])

    def fixed_feature_frame(evaluation, scene_ref):
        """Camera-only geometry from this input's sealed Discovery features.

        Worker session IDs may differ after remeasurement. Match the immutable
        model identity and full topology references; never read live Features.
        Missing, ambiguous or incomplete topology falls back to the existing
        measurement-range camera without inventing a structural boundary.
        """
        feature_keys = {(measurements[mid].get("feature_id"),measurements[mid].get("input_sha256"))
                        for mid in evaluation["measurement_ids"]}
        references = []
        for feature_id, input_sha in feature_keys:
            raw_candidates = discovery_refs_by_key.get((feature_id, input_sha), ())
            candidates = []
            for refs in raw_candidates:
                if not refs or any(ref.get("input_sha256") != input_sha for ref in refs):
                    return None
                candidates.append(refs)
            identities = {json.dumps(refs,sort_keys=True) for refs in candidates}
            if len(identities) != 1:
                return None
            references.extend(candidates[0])
        if not references:
            return None
        faces = topology_faces_by_scene.get(scene_ref, {})
        keys = set()
        for ref in references:
            matches = faces.get(json.dumps(ref,sort_keys=True), [])
            if len(matches) != 1 or not matches[0].get("triangle_refs"):
                return None
            for triangle in matches[0]["triangle_refs"]:
                key = _key(triangle)
                if key not in scenes[scene_ref].triangle_by_key:
                    return None
                keys.add(key)
        return keys

    surface_cache = {}
    cache_lock = threading.Lock()

    def _build_evidence_record(index, path, prepared, camera, markers, patches, *, scene_ref, numbers,
                               caption, location_kind, whole_model=False, include_markers=True,
                               display_note_override=None, view_name_override=None, is_part_overview=False,
                               positions_only_note_override=None):
        raw = path.read_bytes()
        marker_status = camera["marker_layout"]["status"]
        used_xray = bool(camera.get("used_xray"))
        # Spec Rev-5 §4: ONLY write "穿透显示" when penetrating drawing is actually used.
        display_note = ("穿透显示" if used_xray else "") if display_note_override is None else display_note_override
        final_caption = caption if used_xray else caption.replace("穿透显示；", "").replace("；穿透显示。", "。")
        view_name = ("整件视图" if whole_model else "问题位置") if view_name_override is None else view_name_override
        positions_only_note = (
            positions_only_note_override
            if positions_only_note_override is not None
            else ("问题较多，图上只标位置，编号见各类别页" if is_part_overview else "问题较多，图上只标位置，编号见问题详情")
        )
        ev_entry = {
            "data_uri": "data:image/png;base64," + base64.b64encode(raw).decode("ascii"),
            "mime": "image/png", "caption": final_caption,
            # _draw paints polygons only; all labels
            # are the separate, scalable SVG overlay.
            "raster_text_free": True,
            # A tessellated highlight may contain tiny
            # separate regions. Retain original pixel
            # density unless readability at a lower
            # tier has actually been established.
            "raster_min_long_edge": max(camera["viewport"]) if (patches and location_kind != "hover") else 960,
            "display_note": display_note,
            "view_name": view_name,
            "issue_numbers": numbers, "location_kind": location_kind,
            "viewport": camera["viewport"], "markers": markers,
            "annotation_note": "" if not include_markers else (
                positions_only_note if marker_status in ("positions_only_over_limit", "unresolved") else ""),
        }
        if include_viewer and location_kind != "hover":
            ev_entry["regions"] = public_regions(
                prepared, camera, patches, large_range_issues=camera.get("large_range_issues")
            )
        viewer_view = (
            {"evidence_index": index, **{key: deepcopy(camera[key]) for key in ("basis", "target", "scale", "viewport", "projected_center")}}
            if include_viewer and location_kind != "hover" else None
        )
        resource = {"path": str(path), "kind": "report_evidence_image", "media": "image/png"}
        prov = {
            "image": path.name, "sha256": hashlib.sha256(raw).hexdigest(),
            "source": sources[scene_ref].to_dict(), "camera": camera,
            "patch_ids": [p["patch_id"] for p in patches], "public_issue_numbers": numbers,
            "raster_texts": [], "public_overlay_markers": markers,
        }
        return ev_entry, viewer_view, resource, prov

    def add(prepared, view, patches, *, scene_ref, numbers, caption, location_kind, whole_model=False,
            frame_triangles=None, force_full_issues=None, dim_other_issues=False, include_markers=True,
            display_note_override=None, view_name_override=None, allow_xray=True, force_xray=None,
            is_part_overview=False, markers_override=None, positions_only_note_override=None):
        index = len(document["evidence"])
        path = output_dir / f"view-{index+1}.png"
        camera, markers = _draw(prepared, view, patches, path, numbers[0] if numbers else None,
                                whole_model=whole_model, frame_triangles=frame_triangles,
                                force_full_issues=force_full_issues, dim_other_issues=dim_other_issues,
                                include_markers=include_markers, surface_cache=surface_cache,
                                allow_xray=allow_xray, force_xray=force_xray, cache_lock=cache_lock,
                                markers_override=markers_override)
        ev_entry, viewer_view, resource, prov = _build_evidence_record(
            index, path, prepared, camera, markers, patches, scene_ref=scene_ref, numbers=numbers,
            caption=caption, location_kind=location_kind, whole_model=whole_model,
            include_markers=include_markers, display_note_override=display_note_override,
            view_name_override=view_name_override, is_part_overview=is_part_overview,
            positions_only_note_override=positions_only_note_override,
        )
        document["evidence"].append(ev_entry)
        if viewer_view is not None:
            viewer_views[scene_ref].append(viewer_view)
        resources.append(resource)
        provenance.append(prov)
        return index

    for scene_ref, prepared in scenes.items():
        index = add(prepared, _ISO, [], scene_ref=scene_ref, numbers=[], caption="整件模型；固定等轴视图。", location_kind="overview", whole_model=True)
        document["report"].setdefault("cover_image_index", index)
        document["report"].setdefault("overview_image_index", index)
        for category in document["categories"]:
            category.setdefault("overview_image_index", index)

    # Spec Rev-10 §3.4: check blocks with >12 failed single-numeric issues use whole-model
    # issue-map pages instead of individual local crops.
    candidate_map_blocks = eligible_issue_map_blocks(document)
    candidate_map_issues = {n for blk in candidate_map_blocks for n in blk["issue_numbers"]}

    public_patches = defaultdict(list)
    issue_resolved: dict[int, dict[str, Any]] = {}
    for issue in document["issues"]:
        evaluation_id = projection.issue_sources[issue["number"]]
        patches = by_evaluation.get(evaluation_id, [])
        # When precise sampled cells are absent, a participating measurement
        # face can only be shown as its yellow calculation range.
        if not patches and evaluation_id not in witness_evaluations:
            refs = [ref for mid in evaluations[evaluation_id]["measurement_ids"]
                    for ref in (measurements[mid].get("evidence") or {}).get("geometry_refs", [])]
            # The SVG path and its focus point must follow the sealed input order,
            # independently of the process hash seed. Keep the first reference.
            ref_keys = dict.fromkeys(json.dumps(r, sort_keys=True) for r in refs)
            for scene_ref, faces_map in topology_faces_by_scene.items():
                prepared = scenes[scene_ref]
                triangles = [
                    tref
                    for rkey in ref_keys
                    for face in faces_map.get(rkey, ())
                    for tref in face.get("triangle_refs", [])
                ]
                if any(_key(ref) not in prepared.triangle_by_key for ref in triangles):
                    raise _invalid("A fixed topology face references missing geometry.")
                if triangles:
                    points = [point for ref in triangles for point in prepared.triangle_by_key[_key(ref)].points]
                    patches.append({"patch_id": f"range-{issue['number']}", "scene_ref": scene_ref,
                                    "coverage_mode": "contributing_regions", "triangle_refs": triangles,
                                    "focus_point": [sum(p[i] for p in points)/len(points) for i in range(3)],
                                    "bounds": {"minimum": [min(p[i] for p in points) for i in range(3)],
                                               "maximum": [max(p[i] for p in points) for i in range(3)]}})
        if not patches:
            issue["location"] = {"kind": "unmarked", "text": "未标出：没有可验证的局部定位。"}
            continue
        grouped = defaultdict(list)
        for patch in patches:
            patch = {**patch, "public_issue_number":issue["number"]}
            grouped[patch["scene_ref"]].append(patch)
            public_patches[patch["scene_ref"]].append(patch)
        all_exact = all(p["coverage_mode"] == "failed_samples" for p in patches)
        any_exact = any(p["coverage_mode"] == "failed_samples" for p in patches)
        issue_resolved[issue["number"]] = {
            "issue": issue,
            "evaluation_id": evaluation_id,
            "grouped": grouped,
            "all_exact": all_exact,
            "any_exact": any_exact,
        }

    # Validate issue-map blocks: all located issues in the block must belong to a single scene
    # (standard single-part DFM); multi-scene blocks gracefully stay on problem cards.
    active_map_blocks: list[dict[str, Any]] = []
    for blk in candidate_map_blocks:
        blk_scenes = {
            sr
            for n in blk["issue_numbers"]
            if n in issue_resolved
            for sr in issue_resolved[n]["grouped"].keys()
        }
        if len(blk_scenes) == 1:
            active_map_blocks.append({**blk, "scene_ref": next(iter(blk_scenes))})
    active_map_issue_numbers = {n for blk in active_map_blocks for n in blk["issue_numbers"]}

    local_issue_specs = []
    map_issue_meta: dict[int, dict[str, Any]] = {}
    for issue in document["issues"]:
        inum = issue["number"]
        resolved = issue_resolved.get(inum)
        if resolved is None:
            continue
        evaluation_id = resolved["evaluation_id"]
        grouped = resolved["grouped"]
        all_exact = resolved["all_exact"]
        any_exact = resolved["any_exact"]
        if inum in active_map_issue_numbers:
            scene_ref, group = next(iter(grouped.items()))
            prepared = scenes[scene_ref]
            frame_tris = fixed_feature_frame(evaluations[evaluation_id], scene_ref)
            anchor_uv = _compute_local_anchor_uv(prepared, _ISO, group, inum, frame_tris, surface_cache)
            map_issue_meta[inum] = {
                "issue": issue,
                "scene_ref": scene_ref,
                "patches": group,
                "all_exact": all_exact,
                "any_exact": any_exact,
                "anchor_uv": anchor_uv,
            }
            continue
        view_tasks = []
        for scene_ref, group in grouped.items():
            prepared = scenes[scene_ref]
            frame_tris = fixed_feature_frame(evaluations[evaluation_id], scene_ref)
            # Keep an oblique model screenshot as the primary local view.
            # A face-normal camera made planar ranges look like a filled square
            # and hid the structure needed to locate the problem.
            for view in [_ISO]:
                selected = group
                exact = all(p["coverage_mode"] == "failed_samples" for p in selected)
                has_exact = any(p["coverage_mode"] == "failed_samples" for p in selected)
                caption = "穿透显示；" + ("红色为对应未通过判据的准确位置。" if has_exact else "")
                if not exact:
                    caption += "黄色为参与计算的所在范围，不表示准确缺陷区域。"
                if any(p.get("precision_note") for p in selected):
                    caption += "原定位不能唯一对应到单条失败判据，相关区域按计算范围呈现。"
                view_tasks.append((prepared, view, selected, scene_ref, [inum], caption,
                                   "exact" if exact else "range", frame_tris))
        local_issue_specs.append((issue, all_exact, any_exact, view_tasks))

    flat_tasks = [
        (spec_idx, task_idx, task)
        for spec_idx, (_issue, _ae, _anye, vtasks) in enumerate(local_issue_specs)
        for task_idx, task in enumerate(vtasks)
    ]
    # Cover images already populated each scene's whole-model projection.
    # Plan each map block once, then consume it in the original drawing order.
    # The page count is not a quotient: label collisions change the partition.
    iso_view_key = (tuple(_ISO["basis_u"]), tuple(_ISO["basis_v"]), tuple(_ISO["basis_d"]))
    planned_maps = defaultdict(list)
    planned_overviews = {}
    overview_count = map_count = 0
    for scene_ref, patches in public_patches.items():
        numbers = {p["public_issue_number"] for p in patches}
        selections = [(category, numbers.intersection(set(category.get("issue_numbers", []))))
                      for category in document["categories"]]
        planned_overviews[scene_ref] = numbers, selections
        # The part always gets its own image. Identical category selections
        # share the same note (derived from those numbers) and overview image.
        overview_count += 1 + len({frozenset(selected) for _, selected in selections if selected})
        whole_cache_key = (id(scenes[scene_ref]), *iso_view_key)
        whole_cached = surface_cache.get(whole_cache_key)
        whole_screen = whole_cached[5] if whole_cached is not None else None
        for blk in active_map_blocks:
            if blk["scene_ref"] != scene_ref or whole_screen is None:
                continue
            located_entries = []
            unmarked_nums = []
            for n in blk["issue_numbers"]:
                m = map_issue_meta.get(n)
                if m is None or m["anchor_uv"] is None:
                    unmarked_nums.append(n)
                    continue
                wx, wy = whole_screen(m["anchor_uv"])
                located_entries.append({
                    "number": n,
                    "kind": "exact" if m["all_exact"] else "range",
                    "anchor": [round(wx, 3), round(wy, 3)],
                })
            if not located_entries:
                continue
            # Announce a lengthy layout before the page count is known.
            detail(92, f"排列本组 {len(located_entries)} 个标记", force=True)
            partitioned = partition_issue_map_block(located_entries)
            planned_maps[scene_ref].append((blk, unmarked_nums, partitioned))
            map_count += len(partitioned)
    page_total = map_count
    image_total = len(document["evidence"]) + len(flat_tasks) + overview_count + page_total
    if flat_tasks:
        detail(92, "生成局部图", force=True)

    if len(flat_tasks) >= 6:
        base_index = len(document["evidence"])
        max_workers = max(1, min(os.cpu_count() or 4, 6))
        rendered_results: list[tuple[str, dict, dict | None, dict, dict] | None] = [None] * len(flat_tasks)

        def _render_local(slot: int, task_tuple):
            prepared, view, selected, scene_ref, numbers, caption, location_kind, frame_tris = task_tuple
            ev_index = base_index + slot
            path = output_dir / f"view-{ev_index + 1}.png"
            camera, markers = _draw(
                prepared, view, selected, path, numbers[0] if numbers else None,
                whole_model=False, frame_triangles=frame_tris,
                surface_cache=surface_cache, cache_lock=cache_lock,
            )
            ev_entry, viewer_view, resource, prov = _build_evidence_record(
                ev_index, path, prepared, camera, markers, selected,
                scene_ref=scene_ref, numbers=numbers, caption=caption,
                location_kind=location_kind, whole_model=False,
            )
            return scene_ref, ev_entry, viewer_view, resource, prov

        done_count = 0
        total_tasks = len(flat_tasks)
        last_pct = 92
        # Pre-warm scene projection & view arrays once on main thread so workers never race.
        for _sr, _prep in scenes.items():
            _vk = (tuple(_ISO["basis_u"]), tuple(_ISO["basis_v"]), tuple(_ISO["basis_d"]))
            _pk = ("proj", id(_prep), _vk)
            _proj = surface_cache.get(_pk)
            if _proj is None:
                _proj = project_scene(_prep, _ISO)
                surface_cache[_pk] = _proj
            _bk = ("boundary", id(_prep))
            _be = surface_cache.get(_bk)
            if _be is None:
                _ed = defaultdict(list)
                for _tri in _prep.triangles:
                    for _a, _b in ((0, 1), (1, 2), (2, 0)):
                        _e = tuple(sorted((_tri.points[_a], _tri.points[_b])))
                        _ed[(_tri.key[:2], _e)].append(_tri.key)
                _be = defaultdict(list)
                for (_pr, _e), _ow in _ed.items():
                    if len(_ow) == 1:
                        _be[_ow[0]].append(_e)
                surface_cache[_bk] = _be
            _vak = ("view_arrays", id(_prep), _vk)
            if _vak not in surface_cache:
                surface_cache[_vak] = _precompute_view_arrays(_prep, _proj.rows, _ISO, _be)

        # Group execution order by feature frame signature so issues sharing the same
        # rib/wall/boss crop execute consecutively and hit the bounded _local_lru cache,
        # while still storing outputs into their exact original slot index.
        def _frame_group_key(item):
            slot, (_si, _ti, task) = item
            _prep, _v, _sel, _sr, _nums, _cap, _lk, _ftris = task
            if _ftris:
                ft_sig = (len(_ftris), min(_ftris), max(_ftris))
            else:
                ft_sig = (0, None, None)
            return (_sr, ft_sig, slot)

        ordered_slots = sorted(enumerate(flat_tasks), key=_frame_group_key)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_render_local, slot, task): slot for slot, (_, _, task) in ordered_slots}
            # Count real completions, retaining stable slots for the final report.
            for fut in as_completed(futures):
                rendered_results[futures[fut]] = fut.result()
                done_count += 1
                pct = 92 + min(2, int(2 * done_count / max(1, total_tasks)))
                if pct > last_pct:
                    last_pct = pct
                    _emit_progress("report_evidence", pct)
                detail(pct, "生成局部图", local_done=done_count)
        for slot, res in enumerate(rendered_results):
            assert res is not None
            scene_ref, ev_entry, viewer_view, resource, prov = res
            document["evidence"].append(ev_entry)
            if viewer_view is not None:
                viewer_views[scene_ref].append(viewer_view)
            resources.append(resource)
            provenance.append(prov)
        cursor = base_index
        for issue, all_exact, any_exact, vtasks in local_issue_specs:
            indices = list(range(cursor, cursor + len(vtasks)))
            cursor += len(vtasks)
            issue["image_index"] = indices[0]
            issue["supplementary_image_indices"] = indices[1:]
            local_xray = document["evidence"][indices[0]].get("display_note") == "穿透显示"
            suffix = "（穿透显示）" if local_xray else ""
            issue["location"] = {"kind": "exact" if all_exact else "range",
                                 "text": ("准确位置" if all_exact else "准确位置与所在范围" if any_exact else "所在范围") + suffix}
    else:
        for issue, all_exact, any_exact, vtasks in local_issue_specs:
            indices = []
            for prepared, view, selected, scene_ref, numbers, caption, location_kind, frame_tris in vtasks:
                indices.append(add(prepared, view, selected, scene_ref=scene_ref, numbers=numbers,
                                   caption=caption, location_kind=location_kind, frame_triangles=frame_tris))
                detail(92, "生成局部图")
            issue["image_index"] = indices[0]
            issue["supplementary_image_indices"] = indices[1:]
            local_xray = document["evidence"][indices[0]].get("display_note") == "穿透显示"
            suffix = "（穿透显示）" if local_xray else ""
            issue["location"] = {"kind": "exact" if all_exact else "range",
                                 "text": ("准确位置" if all_exact else "准确位置与所在范围" if any_exact else "所在范围") + suffix}

    _emit_progress("report_evidence", 94)
    detail(94, "生成整件视图", force=True)

    # Whole-model views share geometry and camera, but each highlight set is
    # scoped to its page. Never reuse the all-issues image on a category page.
    # Spec Rev-10 §3.1: Cover reuses the neutral whole-model image (index 0, zero highlights).
    overview_cache = {}
    hover_layer_cache = {}
    for scene_ref, patches in public_patches.items():
        prepared = scenes[scene_ref]
        def overview(numbers, *, is_part_overview=False, positions_only_note_override=None):
            key = (scene_ref, tuple(sorted(numbers)), is_part_overview, positions_only_note_override)
            if key not in overview_cache:
                selected = [p for p in patches if p["public_issue_number"] in numbers]
                kinds = {p["coverage_mode"] for p in selected}
                caption = "整件模型；穿透显示。"
                if "failed_samples" in kinds: caption += "红色为准确位置。"
                if "contributing_regions" in kinds: caption += "黄色为所在范围。"
                overview_cache[key] = add(prepared,_ISO,selected,scene_ref=scene_ref,
                    numbers=sorted(numbers),caption=caption,location_kind="overview",whole_model=True,
                    is_part_overview=is_part_overview,
                    positions_only_note_override=positions_only_note_override)
            return overview_cache[key]
        numbers, selections = planned_overviews.pop(scene_ref)
        index = overview(numbers, is_part_overview=True)
        document["report"].setdefault("overview_image_indices", []).append(index)
        if len(document["report"]["overview_image_indices"]) == 1:
            document["report"]["overview_image_index"] = index
        for category, selected_numbers in selections:
            if selected_numbers:
                cat_in_map = selected_numbers & active_map_issue_numbers
                cat_in_cards = selected_numbers - cat_in_map
                if cat_in_map and cat_in_cards:
                    cat_pos_note = "问题较多，图上只标位置，编号见问题定位页和问题详情页"
                elif cat_in_map:
                    cat_pos_note = "问题较多，图上只标位置，编号见问题定位页"
                else:
                    cat_pos_note = None
                index = overview(selected_numbers, positions_only_note_override=cat_pos_note)
                category.setdefault("overview_image_indices",[]).append(index)
                if len(category["overview_image_indices"]) == 1:
                    category["overview_image_index"] = index
                # Spec Rev-5 §1.8: build client-side z-buffered Canvas hover layers from
                # the same depth buffer (shared base + edge + cropped per-issue masks).
                base_uses_xray = document["evidence"][index].get("display_note") == "穿透显示"
                cat_patches = [p for p in patches if p["public_issue_number"] in selected_numbers]
                cat_cache_key = (id(prepared), *iso_view_key)
                meta = surface_cache.get(("whole_meta", cat_cache_key, tuple(sorted(selected_numbers, key=str))))
                cat_large, cat_occ = meta if meta is not None else (set(), {})
                hover_layers = _build_hover_layers(
                    prepared, _ISO, cat_patches, selected_numbers, surface_cache,
                    use_xray=base_uses_xray,
                    large_range_issues=cat_large,
                    occluded_by_issue=cat_occ,
                    edge_cache=hover_layer_cache,
                )
                if hover_layers and hover_layers.get("items"):
                    document["evidence"][index]["hover_layers"] = hover_layers
                    layers_done += len(hover_layers["items"])
                detail(94, "生成分类视图")

        # Spec Rev-10 §3.4: render whole-model issue-map pages for eligible check blocks (>12 single-numeric fails).
        whole_cache_key = (id(prepared), *iso_view_key)
        for blk, unmarked_nums, partitioned in planned_maps.pop(scene_ref, []):
            for page_idx_in_blk, (page_entries, laid_out_markers, layout_audit) in enumerate(partitioned):
                page_nums = sorted(int(e["number"]) for e in page_entries)
                if page_idx_in_blk == len(partitioned) - 1 and unmarked_nums:
                    page_nums = sorted(set(page_nums) | set(unmarked_nums))
                page_patches = [p for n in page_nums if n in map_issue_meta for p in map_issue_meta[n]["patches"]]
                page_kinds = {p["coverage_mode"] for p in page_patches}
                if "failed_samples" in page_kinds and "contributing_regions" in page_kinds:
                    map_caption = "红色为准确位置；黄色是问题所在范围，不是准确的问题区域。"
                elif "failed_samples" in page_kinds:
                    map_caption = "红色为对应未通过判据的准确位置。"
                else:
                    map_caption = "黄色是问题所在范围，不是准确的问题区域。"
                map_idx = add(
                    prepared, _ISO, page_patches, scene_ref=scene_ref,
                    numbers=page_nums, caption=map_caption,
                    location_kind="issue_map", whole_model=True,
                    include_markers=True, view_name_override="问题定位视图",
                    markers_override=laid_out_markers,
                )
                provenance[-1]["camera"]["issue_map_layout"] = {
                    **layout_audit,
                    "category_index": blk["category_index"],
                    "check_index": blk["check_index"],
                    "check_name": blk["check_name"],
                    "page_in_block": page_idx_in_blk + 1,
                    "pages_in_block": len(partitioned),
                }
                map_uses_xray = document["evidence"][map_idx].get("display_note") == "穿透显示"
                meta = surface_cache.get(("whole_meta", whole_cache_key, tuple(sorted({p["public_issue_number"] for p in page_patches}, key=str))))
                map_large, map_occ = meta if meta is not None else (set(), {})
                hover_layers = _build_hover_layers(
                    prepared, _ISO, page_patches, set(page_nums), surface_cache,
                    use_xray=map_uses_xray,
                    large_range_issues=map_large,
                    occluded_by_issue=map_occ,
                    edge_cache=hover_layer_cache,
                )
                if hover_layers and hover_layers.get("items"):
                    document["evidence"][map_idx]["hover_layers"] = hover_layers
                    layers_done += len(hover_layers["items"])
                pages_done += 1
                detail(94)
                suffix = "（穿透显示）" if map_uses_xray else ""
                for n in page_nums:
                    m = map_issue_meta.get(n)
                    if m is None:
                        continue
                    iss = m["issue"]
                    iss["image_index"] = map_idx
                    iss["supplementary_image_indices"] = []
                    iss["location"] = {
                        "kind": "exact" if m["all_exact"] else "range",
                        "text": ("准确位置" if m["all_exact"] else "准确位置与所在范围" if m["any_exact"] else "所在范围") + suffix,
                    }

    if include_viewer and scenes:
        # Spec Rev-4 §5.5: map each scalar field to its exact public measured quantity name.
        catalog = ((payload.get("plan_snapshot") or {}).get("report_metadata") or {}).get("report_catalog") or {}
        concepts = {
            item["concept_id"]: item["name"]
            for item in (catalog.get("display_terms") or {}).get("concepts", [])
            if isinstance(item, dict) and item.get("concept_id") and item.get("name")
        }
        field_labels = {}
        for ref, doc_obj in documents.items():
            rec = sources.get(ref)
            if not rec or rec.kind != "scalar_field" or not isinstance(doc_obj, dict):
                continue
            names = []
            for gid in doc_obj.get("geometric_ids") or []:
                raw_name = concepts.get(gid)
                if raw_name:
                    cleaned = re.sub(r"\s*[-－—:/：]\s*" + re.escape(str(gid)) + r"\s*$", "", str(raw_name)).strip()
                    if cleaned and cleaned not in names:
                        names.append(cleaned)
            if names:
                field_labels[ref] = " · ".join(names)
        from .report_viewer_geometry import public_viewer
        document["viewer"] = public_viewer(scenes, public_patches, viewer_views, document, documents, field_labels=field_labels)
    if not scenes:
        document["report"].setdefault("disclosures", []).append("本次未提供可显示的整件模型，局部位置未标出。")
    path = output_dir / "evidence-provenance.json"
    path.write_text(json.dumps({"schema_version": "dfm.report-evidence/v2", "input_sha256": payload["content_sha256"],
                                "images": provenance}, ensure_ascii=False, indent=2), encoding="utf-8")
    resources.append({"path": str(path), "kind": "report_evidence_metadata", "media": "application/json"})
    _emit_progress("report_evidence", 95)
    detail(95, "定位图已完成", force=True)
    return document, resources
