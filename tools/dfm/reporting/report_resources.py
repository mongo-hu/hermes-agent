"""Fixed delivery tiers measured against the complete serialized offline HTML."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import BytesIO
import os
from typing import Callable

MIB = 1024 * 1024
SOFT_LIMIT = 50 * MIB
LARGE_LIMIT = 100 * MIB
IMAGE_KEYS = (("data_uri", "image_asset"), ("data_uri_dark", "dark_image_asset"))


def pack_images(document: dict) -> dict:
    """Deduplicate and prune only unused images; support already packed inputs."""
    result = deepcopy(document)
    original = result.get("image_assets", [])
    if not isinstance(original, list):
        raise ValueError("Invalid report image assets")
    assets, indices = [], {}

    def _pack_one(uri, reference):
        if reference is not None:
            if type(reference) is not int or not 0 <= reference < len(original):
                raise ValueError("Report image reference is outside its fixed resource table")
            if uri and uri != original[reference]:
                raise ValueError("Conflicting inline and packed report image")
            uri = original[reference]
        if not uri:
            return None
        if not isinstance(uri, str):
            raise ValueError("Invalid report image")
        if uri not in indices:
            indices[uri] = len(assets)
            assets.append(uri)
        return indices[uri]

    for evidence in result.get("evidence", []):
        for source, target in IMAGE_KEYS:
            uri = evidence.pop(source, None)
            reference = evidence.pop(target, None)
            packed_idx = _pack_one(uri, reference)
            if packed_idx is not None:
                evidence[target] = packed_idx
        hover_layers = evidence.get("hover_layers")
        if isinstance(hover_layers, dict):
            for source, target in (("base_uri", "base_asset"), ("edge_uri", "edge_asset")):
                packed_idx = _pack_one(hover_layers.pop(source, None), hover_layers.pop(target, None))
                if packed_idx is not None:
                    hover_layers[target] = packed_idx
            items = hover_layers.get("items")
            if isinstance(items, dict):
                for item in items.values():
                    if isinstance(item, dict):
                        packed_idx = _pack_one(item.pop("data_uri", None), item.pop("asset", None))
                        if packed_idx is not None:
                            item["asset"] = packed_idx
    if assets:
        result["image_assets"] = assets
    else:
        result.pop("image_assets", None)
    return result


def _description(grade: dict) -> str:
    changes = []
    if grade["image_long_edge"]:
        changes.append(f"纯模型图片最长边按 {grade['image_long_edge']} 像素档处理，必要定位保持可读")
    if "remove-optional-3d" in grade["steps"]:
        changes.append("未内嵌可选三维，静态定位保留")
    if "remove-supplementary-views" in grade["steps"]:
        changes.append("省略附录补充视角，必要整件图和局部图保留")
    if not changes and not grade["over_soft_limit"]:
        return ""
    prefix = "大文件，打开和导出可能较慢。" if grade["large_file"] else ""
    size = grade["delivery_bytes"] / MIB
    return prefix + f"初始交付约 {size:.1f} MiB。" + "；".join(changes) + ("。" if changes else "") + "全部工程事实和字体保留。"


def choose_resource_tier(document: dict, *, measure_bytes: Callable[[dict], int], soft_limit: int | None = None,
                         large_limit: int | None = None) -> dict:
    """Reduce safe rasters and supplementary views using exact final HTML bytes.

    The callback renders/measures the real document including its page plan,
    fonts, scripts, escaped JSON and Base64. It must not mutate the input.
    Existing grades are fixed: offline edits and re-opening never re-select.
    Required rasters containing unknown/text content are never resampled.
    Valid embedded viewer geometry is retained at every delivery size.
    """
    if document.get("report", {}).get("resource_grade", {}).get("fixed"):
        return deepcopy(document)
    soft_limit = SOFT_LIMIT if soft_limit is None else soft_limit
    large_limit = LARGE_LIMIT if large_limit is None else large_limit
    result = pack_images(document)
    grade = {"fixed": True, "image_long_edge": None, "optional_3d": bool(result.get("viewer")),
             "supplementary_views": True, "steps": [], "delivery_bytes": 0, "over_soft_limit": False, "large_file": False,
             "soft_limit_bytes": soft_limit, "large_limit_bytes": large_limit}
    result.setdefault("report", {})["resource_grade"] = grade

    def size(*, stabilize: bool = True) -> int:
        # The embedded integer and visible notice count toward their own total.
        limit_iters = 12 if stabilize else 1
        for _ in range(limit_iters):
            note = _description(grade)
            if note:
                result["report"]["resource_note"] = note
            else:
                result["report"].pop("resource_note", None)
            measured = measure_bytes(result)
            if type(measured) is not int or measured < 1:
                raise ValueError("Expected the complete serialized report byte count")
            expected = (measured, measured > soft_limit, measured > large_limit)
            old = (grade["delivery_bytes"], grade["over_soft_limit"], grade["large_file"])
            grade["delivery_bytes"], grade["over_soft_limit"], grade["large_file"] = expected
            if not stabilize or expected == old:
                return measured
        raise ValueError("Report byte-count metadata did not stabilize")

    if size(stabilize=False) <= soft_limit:
        size(stabilize=True)
        return result
    from PIL import Image
    originals = list(result.get("image_assets", []))
    usages = {i: [] for i in range(len(originals))}
    for evidence in result.get("evidence", []):
        for _, key in IMAGE_KEYS:
            if key in evidence:
                usages[evidence[key]].append(evidence)
    max_workers = max(1, min(os.cpu_count() or 4, 6))
    for edge in (1600, 1200, 960):
        eligible = []
        for index, uses in usages.items():
            # One unverified use protects a shared raster for all references.
            if not uses or any(e.get("raster_text_free") is not True or e.get("raster_min_long_edge", 1600) > edge for e in uses):
                continue
            uri = originals[index]
            if not uri.startswith(("data:image/png;base64,", "data:image/jpeg;base64,", "data:image/webp;base64,")):
                raise ValueError("Invalid model-only raster")
            eligible.append((index, uri))

        def _resize_one(item):
            index, uri = item
            with Image.open(BytesIO(base64.b64decode(uri.split(",", 1)[1], validate=True))) as source:
                if max(source.size) <= edge:
                    return index, None
                image = source.copy()
                image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                output = BytesIO()
                image.save(output, format="PNG", compress_level=4)
                return index, "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")

        if len(eligible) >= 8:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                resized = list(pool.map(_resize_one, eligible))
        else:
            resized = [_resize_one(item) for item in eligible]

        changed = False
        for index, reduced in resized:
            if reduced is not None and len(reduced) < len(result["image_assets"][index]):
                result["image_assets"][index] = reduced
                changed = True
        if changed:
            grade["image_long_edge"] = edge
            grade["steps"].append(f"images-{edge}")
            if size(stabilize=False) <= soft_limit:
                size(stabilize=True)
                return result
    necessary = {
        result.get("cover_image_index"),
        result.get("report", {}).get("cover_image_index"),
        result.get("overview_image_index"),
        result.get("report", {}).get("overview_image_index"),
    }
    necessary.update(c.get("overview_image_index") for c in result.get("categories", []))
    necessary.update(result.get("overview_image_indices", []))
    necessary.update(result.get("report", {}).get("overview_image_indices", []))
    necessary.update(index for c in result.get("categories", []) for index in c.get("overview_image_indices", []))
    necessary.update(i.get("image_index") for i in result.get("issues", []))
    supplementary = {n for i in result.get("issues", []) for n in i.get("supplementary_image_indices", [])}
    required_hover_indices = {
        idx
        for index, ev in enumerate(result.get("evidence", []))
        if index in necessary
        for idx in (ev.get("hover_image_indices") or {}).values()
    }
    necessary.update(required_hover_indices)
    hover_indices = {
        idx
        for ev in result.get("evidence", [])
        for idx in (ev.get("hover_image_indices") or {}).values()
    }
    removed = []
    for index, evidence in enumerate(result.get("evidence", [])):
        if index not in necessary and (evidence.get("appendix") or index in supplementary or index in hover_indices):
            result["evidence"][index] = {"caption": "补充视角因文件大小省略"}
            removed.append(index)
    removed_hover_layers = False
    for index, ev in enumerate(result.get("evidence", [])):
        # Required static selection remains available when WebGL cannot run.
        if index not in necessary and "hover_layers" in ev:
            ev.pop("hover_layers", None)
            removed_hover_layers = True
    if removed or removed_hover_layers:
        for issue in result.get("issues", []):
            issue["supplementary_image_indices"] = [i for i in issue.get("supplementary_image_indices", []) if i not in removed]
        for ev in result.get("evidence", []):
            if "hover_image_indices" in ev:
                remaining_hover = {k: v for k, v in ev["hover_image_indices"].items() if v not in removed}
                if remaining_hover:
                    ev["hover_image_indices"] = remaining_hover
                else:
                    ev.pop("hover_image_indices", None)
        grade["supplementary_views"] = False
        grade["steps"].append("remove-supplementary-views")
        result = pack_images(result)
        grade = result["report"]["resource_grade"]
    size()  # Large files remain deliverable when only necessary content remains.
    return result
