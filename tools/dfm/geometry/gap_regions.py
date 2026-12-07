"""Present coincident gap witnesses once while retaining each Check verdict."""

import hashlib
import json
import math

from .automatic_results import THIN_STEEL_IDS


def gap_witness(row):
    if row.get("geometric_id") not in THIN_STEEL_IDS or row.get("status") != "ok":
        return None
    section = (row.get("quality") or {}).get("gap_section") or {}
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
    """Only coalesce the same snapshot and coincident 3D witness, never equal widths."""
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
        if row.get("geometric_id") not in THIN_STEEL_IDS:
            continue
        key = (row.get("feature_id"), (row.get("quality") or {}).get("measurement_instance_id"),
               (row.get("provenance") or {}).get("source_snapshot_id"))
        paired.setdefault(key, {})["width" if row["geometric_id"].endswith("_WID") else "height"] = row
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
            issue["gap_measurements"] = {
                name: {"value": r.get("value") if r.get("status") == "ok" else None,
                       "status": r.get("status"), "reason": r.get("reason"), "unit": r.get("unit")}
                for name, r in pair.items()
            }


def group_gap_issues(issues):
    """Collapse only report navigation/pages; all source verdicts remain in related_issues."""
    displayed, grouped = [], {}
    for issue in issues:
        region = issue.get("physical_region_id")
        if not region:
            displayed.append(issue)
            continue
        if region not in grouped:
            representative = {**issue, "related_issues": []}
            grouped[region] = representative
            displayed.append(representative)
        grouped[region]["related_issues"].append(issue)
    for issue in grouped.values():
        labels = list(dict.fromkeys(row.get("issue_type_label") or row.get("check_id")
                                    for row in issue["related_issues"]))
        issue["title"] = "薄钢区域 · " + "、".join(labels)
    return displayed
