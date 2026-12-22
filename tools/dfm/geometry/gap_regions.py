"""Present each physical gap once while retaining every source Check verdict."""

import hashlib
import json
import math
import re
from collections import defaultdict

from .automatic_results import CORE_KINDS, THIN_STEEL_GEOMETRICS, THIN_STEEL_IDS

# Presentation radius between failed locations on a side, independent of
# the Worker's retention limit on the width across a gap.
_NEARBY_SIDE_MM = 10.0


def _is_thin_steel_measurement(row):
    identity = row.get("geometric_id")
    if identity != "G_HOLE_BOTTOM_THK":
        return identity in THIN_STEEL_IDS
    # The same ID measures either a round-hole core or local material.
    # Irregular holes default to material thickness with an empty context.
    mode = (row.get("context") or {}).get("measurement_mode")
    if mode is not None:
        return mode != "material_bottom"
    quality = row.get("quality") or {}
    return quality.get("definition") not in (
        "minimum_sampled_material_side_bottom_thickness",
        "through_hole_bottom_thickness_is_zero",
    )


def thin_steel_section(row):
    quality = row.get("quality") or {}
    return quality.get("core_section") or quality.get("gap_section") or {}


def gap_witness(row):
    if not _is_thin_steel_measurement(row) or row.get("status") != "ok":
        return None
    section = thin_steel_section(row)
    points = [section.get("witness_a"), section.get("witness_b")]
    if any(not isinstance(p, list) or len(p) != 3 or any(
        isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
        for v in p
    ) for p in points):
        return None
    if math.dist(*points) <= 1e-6:
        return None
    return points


def gap_region_id(row):
    """Use the Worker's topology/channel identity; legacy records keep a narrow fallback."""
    if not _is_thin_steel_measurement(row) or row.get("status") != "ok":
        return None
    core = (row.get("quality") or {}).get("core_region")
    expected_core_kind = next((kind for kind in CORE_KINDS
                               if row["geometric_id"] in THIN_STEEL_GEOMETRICS[kind]), None)
    if core is not None or expected_core_kind is not None:
        from ..errors import DFMError
        if (not isinstance(core, dict) or core.get("identity_version") != "hole-core/1"
            or not isinstance(core.get("region_id"), str)
            or re.fullmatch(r"core_region_[0-9a-f]{24}", core["region_id"]) is None
            or expected_core_kind is None or core.get("feature_kind") != expected_core_kind
            or (row.get("quality") or {}).get("gap_region") is not None
            or not isinstance(core.get("face_indices"), list) or not core["face_indices"]
            or any(isinstance(i, bool) or not isinstance(i, int) or i < 1 for i in core["face_indices"])
            or not isinstance(core.get("axis_direction"), list) or len(core["axis_direction"]) != 3
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in core["axis_direction"])
            or math.sqrt(sum(v*v for v in core["axis_direction"])) <= 1e-12):
            raise DFMError("geometry_protocol_invalid", "Invalid Worker core region identity.")
        return core["region_id"]
    region = (row.get("quality") or {}).get("gap_region")
    if region is not None:
        from ..errors import DFMError
        def string_ids(value, *, allow_empty=True):
            return (isinstance(value, list) and (allow_empty or bool(value))
                    and all(isinstance(i, str) and i for i in value) and len(value) == len(set(value)))
        direction = region.get("draw_direction") if isinstance(region, dict) else None
        if (not isinstance(region, dict) or region.get("identity_version") != "topology-channel/1"
            or not isinstance(region.get("region_id"), str)
            or re.fullmatch(r"gap_region_[0-9a-f]{24}", region["region_id"]) is None
            or not isinstance(region.get("side_face_indices"), list) or len(region["side_face_indices"]) != 2
            or any(not isinstance(side, list) or not side or any(
                isinstance(i, bool) or not isinstance(i, int) or i < 1 for i in side
            ) for side in region["side_face_indices"])
            or not isinstance(region.get("floor_face_indices"), list)
            or any(isinstance(i, bool) or not isinstance(i, int) or i < 1 for i in region["floor_face_indices"])
            or not string_ids(region.get("forming_scope_ids"))
            or not string_ids(region.get("source_component_ids"), allow_empty=False)
            or "draw_direction" not in region
            or (direction is not None and (not isinstance(direction, list) or len(direction) != 3
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in direction)))
            or (row.get("quality") or {}).get("measurement_instance_id") not in region.get("source_component_ids", [])):
            raise DFMError("geometry_protocol_invalid", "Invalid Worker gap region identity.")
        return region["region_id"]
    points = gap_witness(row)
    refs = (row.get("evidence") or {}).get("geometry_refs") or []
    if not points or not refs:
        return None
    identity = [
        refs[0].get("input_sha256"), refs[0].get("topology_snapshot_id"),
        (row.get("provenance") or {}).get("source_snapshot_id"),
        sorted(tuple(round(v, 6) for v in p) for p in points),
    ]
    if not all(identity[:3]):
        return None
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    return f"thin_steel_region_{digest}"


def attach_gap_regions(issues, measurements):
    """Attach a display identity without changing IDs, values, outcomes or counts."""
    paired = {}
    for row in measurements.values():
        if not _is_thin_steel_measurement(row):
            continue
        key = (row.get("feature_id"), (row.get("quality") or {}).get("measurement_instance_id"),
               (row.get("provenance") or {}).get("source_snapshot_id"))
        identity = row["geometric_id"]
        role = "bottom" if identity.endswith("_BOTTOM_THK") else "width" if identity.endswith(("_WID", "_WID_MIN", "_DIA_MIN")) else "height"
        paired.setdefault(key, {})[role] = row
    for issue in issues:
        ids = issue.get("measurement_ids", issue.get("metric", {}).get("measurement_ids", []))
        regions = {identity for key in ids if (row := measurements.get(key))
                   and (identity := gap_region_id(row))}
        if len(regions) == 1:
            issue["physical_region_id"] = regions.pop()
            row = next(measurements[key] for key in ids if key in measurements and gap_region_id(measurements[key]))
            key = (row.get("feature_id"), row["quality"].get("measurement_instance_id"),
                   row["provenance"].get("source_snapshot_id"))
            pair = paired[key]
            issue["source_snapshot_id"] = row["provenance"].get("source_snapshot_id")
            core = (row.get("quality") or {}).get("core_region")
            if core:
                issue["thin_steel_kind"] = core["feature_kind"]
            else:
                width = pair.get("width", row)
                section = thin_steel_section(width)
                points = gap_witness(width)
                faces = [section.get("side_a_face_index"), section.get("side_b_face_index")]
                region = width["quality"].get("gap_region")
                if (region and points and region.get("draw_direction") and region.get("forming_scope_ids")
                        and all(type(face) is int and face > 0 for face in faces)):
                    issue["gap_location"] = {
                        "faces": faces, "points": points, "scopes": sorted(region["forming_scope_ids"]),
                        "direction": region["draw_direction"],
                    }
            issue["gap_measurements"] = {
                name: {"value": r.get("value") if r.get("status") == "ok" else None,
                       "status": r.get("status"), "reason": r.get("reason"), "unit": r.get("unit")}
                for name, r in pair.items()
            }


def _unique_dicts(values):
    return list({json.dumps(v, sort_keys=True): v for v in values}.values())


def _related_checks(members):
    checks = {}
    for row in members:
        check_id = row.get("check_id") or row.get("issue_type_id")
        check = checks.setdefault(check_id, {"check_id": check_id,
            "label": row.get("issue_type_label") or check_id, "rules": [], "evaluation_ids": []})
        metric = row.get("metric") or row
        identity = {k: metric.get(k) for k in ["rule_id", "rule_version", "rule_hash", "actual", "actual_unit", "expected", "operator"]}
        rule = next((r for r in check["rules"] if r["verdict"] == identity), None)
        if rule is None:
            rule = {"verdict": identity, "evaluation_ids": []}
            check["rules"].append(rule)
        evaluation_id = row.get("id") or row.get("evaluation_id")
        check["evaluation_ids"].append(evaluation_id)
        rule["evaluation_ids"].append(evaluation_id)
    return list(checks.values())


def _gap_rank(row):
    pair = row.get("gap_measurements", {})
    width = pair.get("width", {}).get("value")
    return (width if isinstance(width, (int, float)) else math.inf,
            pair.get("height", {}).get("status") != "ok")


def _nearby_groups(groups):
    """Choose narrowest failures first. A merged point never extends the radius."""
    anchors = defaultdict(list)
    merged = set()
    for group in sorted(groups, key=lambda g: _gap_rank(g)):
        location = group.get("gap_location")
        snapshot = group.get("source_snapshot_id")
        if not location or not snapshot or group.get("thin_steel_kind") or not math.isfinite(_gap_rank(group)[0]):
            continue
        scope = (snapshot, tuple(location["scopes"]), tuple(location["direction"]))
        ends = [(scope + (face,), point) for face, point in zip(location["faces"], location["points"])]
        # Compare the two actual side witnesses, never the floor or the gap midpoint.
        nearest = None
        distance = math.inf
        for key, point in ends:
            for position, other in anchors[key]:
                delta = math.dist(point, position)
                if delta <= _NEARBY_SIDE_MM and delta < distance:
                    nearest, distance = other, delta
        if nearest is None:
            for key, point in ends:
                anchors[key].append((point, group))
        else:
            nearest["related_issues"].extend(group["related_issues"])
            merged.add(id(group))
    return merged


def group_gap_issues(issues):
    """One presentation shared by list, counts, report prose and unioned 3D support."""
    displayed, grouped = [], {}
    for issue in issues:
        region = issue.get("physical_region_id")
        if not region:
            displayed.append(issue)
            continue
        key = (issue.get("source_snapshot_id"), region)
        if key not in grouped:
            representative = {**issue, "related_issues": []}
            grouped[key] = representative
            displayed.append(representative)
        grouped[key]["related_issues"].append(issue)
    for issue in grouped.values():
        # Keep the width, height, location and image of ONE source observation.
        members = issue["related_issues"]
        issue.update(min(members, key=_gap_rank))
        issue["related_issues"] = members
    merged = _nearby_groups(grouped.values())
    displayed = [issue for issue in displayed if id(issue) not in merged]
    ordinal = 0
    for issue in grouped.values():
        if id(issue) in merged:
            continue
        ordinal += 1
        members = issue["related_issues"]
        issue["related_checks"] = _related_checks(members)
        issue["title"] = f"薄钢区域 {ordinal}"
        issue["issue_type_id"], issue["issue_type_label"] = "thin_steel", "薄钢问题"
        issue["source_evaluation_ids"] = [r.get("id") or r.get("evaluation_id") for r in members]
        issue["feature_refs"] = sorted({ref for r in members for ref in r.get("feature_refs", [])})
        refs = _unique_dicts([ref for r in members for ref in r.get("geometry_refs", r.get("localization", {}).get("geometry_refs", []))])
        triangles = _unique_dicts([ref for r in members for ref in r.get("triangle_refs", r.get("localization", {}).get("triangle_refs", []))])
        issue["geometry_refs"], issue["triangle_refs"] = refs, triangles
        issue["localization"] = {**issue.get("localization", {}), "geometry_refs": refs, "triangle_refs": triangles}
        # One representative screenshot per region; all originals stay in the
        # related verdicts. This avoids a gallery of the same view per Check.
        issue["images"] = list(issue.get("images") or [])[:1]
    return displayed
