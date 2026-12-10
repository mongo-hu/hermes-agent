"""Minimal public mesh projection from already verified report evidence.

Array offsets are local to this derived resource. No topology, artifact, rule or
execution identity is copied, and a point is never expanded into a face.
"""
from __future__ import annotations

from collections import defaultdict
import math

from ..errors import DFMError


def _invalid():
    return DFMError("report_evidence_invalid", "The fixed report viewer geometry is invalid.")


def public_regions(prepared, camera, patches, *, large_range_issues=None):
    """Static SVG selection masks, retained even if optional 3D is removed."""
    groups = defaultdict(list)
    kinds = {}
    large_set = set(large_range_issues or ())
    bu0, bu1, bu2 = camera["basis"]["basis_u"]
    bv0, bv1, bv2 = camera["basis"]["basis_v"]
    vw2 = camera["viewport"][0] / 2
    vh2 = camera["viewport"][1] / 2
    cx, cy = camera["projected_center"]
    sc = camera["scale"]
    tri_map = prepared.triangle_by_key
    for patch in patches:
        num = patch["public_issue_number"]
        kind = "exact" if patch["coverage_mode"] == "failed_samples" else "range"
        if num not in kinds or kind == "exact":
            kinds[num] = kind
        out_paths = groups[num]
        for ref in patch["triangle_refs"]:
            key = (str(ref["render_mesh_snapshot_id"]), str(ref["primitive_id"]), ref["triangle_id"])
            p0, p1, p2 = tri_map[key].points
            x0 = vw2 + (p0[0] * bu0 + p0[1] * bu1 + p0[2] * bu2 - cx) * sc
            y0 = vh2 - (p0[0] * bv0 + p0[1] * bv1 + p0[2] * bv2 - cy) * sc
            x1 = vw2 + (p1[0] * bu0 + p1[1] * bu1 + p1[2] * bu2 - cx) * sc
            y1 = vh2 - (p1[0] * bv0 + p1[1] * bv1 + p1[2] * bv2 - cy) * sc
            x2 = vw2 + (p2[0] * bu0 + p2[1] * bu1 + p2[2] * bu2 - cx) * sc
            y2 = vh2 - (p2[0] * bv0 + p2[1] * bv1 + p2[2] * bv2 - cy) * sc
            out_paths.append(f"M{x0:.3f},{y0:.3f} L{x1:.3f},{y1:.3f} L{x2:.3f},{y2:.3f} Z")
    return [
        {
            "issue_number": n,
            "kind": kinds[n],
            **({"large_range": True} if n in large_set else {}),
            "paths": paths,
        }
        for n, paths in sorted(groups.items())
    ]


def public_viewer(scenes, patches, views, document, fields, *, field_labels=None):
    result = {"schema_version": "dfm.report-viewer/v1", "models": []}
    issues = {row["number"]: row for row in document["issues"]}
    labels_by_ref = field_labels or {}
    for scene_ref, scene in scenes.items():
        offsets = {triangle.key: index for index, triangle in enumerate(scene.triangles)}
        positions = [value for triangle in scene.triangles for point in triangle.points for value in point]
        if len(offsets) != len(scene.triangles):
            raise _invalid()
        model = {"positions": positions,
                 "bounds": {"minimum": [min(positions[axis::3]) for axis in range(3)],
                            "maximum": [max(positions[axis::3]) for axis in range(3)]},
                 "highlights": [], "views": views.get(scene_ref, []), "fields": []}
        groups, field_groups = defaultdict(set), {}
        for patch in patches.get(scene_ref, []):
            number = patch["public_issue_number"]
            if number not in issues:
                raise _invalid()
            kind = "exact" if patch["coverage_mode"] == "failed_samples" else "range"
            for ref in patch["triangle_refs"]:
                key = (str(ref["render_mesh_snapshot_id"]), str(ref["primitive_id"]), ref["triangle_id"])
                if key not in offsets:
                    raise _invalid()
                groups[(number, kind)].add(offsets[key])
            source = fields.get(patch.get("field_ref"))
            if source:
                field_key = patch["field_ref"]
                if field_key in field_groups:
                    entry = field_groups[field_key]
                    if number not in entry["issue_numbers"]:
                        entry["issue_numbers"].append(number)
                    continue
                # Use recorded cell values, or a unique recorded sample value.
                # Never invent/interpolate a value for an unsampled triangle.
                samples = {s["sample_id"]: s.get("value") for s in source.get("samples", [])}
                values = []
                for cell in source.get("cells", []):
                    ref = cell["triangle_ref"]
                    key = (str(ref["render_mesh_snapshot_id"]), str(ref["primitive_id"]), ref["triangle_id"])
                    if key not in offsets:
                        raise _invalid()
                    value = cell.get("value")
                    if value is None:
                        found = {samples.get(s) for s in cell.get("sample_ids", [])}
                        value = next(iter(found)) if len(found) == 1 else None
                    if type(value) in {int, float} and math.isfinite(value):
                        values.append({"triangle": offsets[key], "value": value})
                if values:
                    raw_unit = source.get("unit", "")
                    unit = {"degree": "°", "degrees": "°", "ratio": "", "dimensionless": ""}.get(raw_unit, raw_unit)
                    # Spec Rev-4 §5.5: scalar field name must be the measured quantity name, never the check name.
                    name = labels_by_ref.get(field_key)
                    if not name:
                        issue_measured = issues[number].get("measured", [])
                        by_unit = [m for m in issue_measured if m.get("unit") in {raw_unit, unit}]
                        if len(by_unit) == 1 and by_unit[0].get("label"):
                            name = by_unit[0]["label"]
                        elif len(issue_measured) == 1 and issue_measured[0].get("label"):
                            name = issue_measured[0]["label"]
                        elif by_unit and by_unit[0].get("label"):
                            name = by_unit[0]["label"]
                        else:
                            name = issues[number].get("check_name")
                    entry = field_groups.setdefault(field_key, {"name": name or "实测分布", "unit": unit,
                        "issue_numbers": [], "values": values,
                        "min": min(v["value"] for v in values), "max": max(v["value"] for v in values)})
                    if number not in entry["issue_numbers"]:
                        entry["issue_numbers"].append(number)
        model["highlights"] = [{"issue_number": number, "kind": kind, "triangles": sorted(indices)}
                               for (number, kind), indices in sorted(groups.items())]
        model["fields"] = list(field_groups.values())
        result["models"].append(model)
    validate_public_viewer(result)
    return result


def validate_public_viewer(value):
    """Reject malformed optional resources; absence alone is a static fallback."""
    def finite(x):
        return type(x) in {int, float} and math.isfinite(x)

    def vector(x):
        return isinstance(x, (list, tuple)) and len(x) == 3 and all(finite(v) for v in x)

    if not isinstance(value, dict) or set(value) != {"schema_version", "models"} or value["schema_version"] != "dfm.report-viewer/v1":
        raise _invalid()
    for model in value["models"]:
        if set(model) != {"positions", "bounds", "highlights", "views", "fields"}:
            raise _invalid()
        points = model["positions"]
        if not points or len(points) % 9 or not all(finite(v) for v in points):
            raise _invalid()
        count = len(points) // 9
        bounds = model["bounds"]
        if set(bounds) != {"minimum", "maximum"} or not all(vector(v) for v in bounds.values()):
            raise _invalid()
        if any(bounds["minimum"][a] != min(points[a::3]) or bounds["maximum"][a] != max(points[a::3]) for a in range(3)):
            raise _invalid()
        for highlight in model["highlights"]:
            if (set(highlight) != {"issue_number", "kind", "triangles"} or type(highlight["issue_number"]) is not int
                    or highlight["issue_number"] < 1 or highlight["kind"] not in {"exact", "range"}
                    or not highlight["triangles"] or any(type(i) is not int or not 0 <= i < count for i in highlight["triangles"])):
                raise _invalid()
        for view in model["views"]:
            if set(view) != {"evidence_index", "basis", "target", "scale", "viewport", "projected_center"}:
                raise _invalid()
            if type(view["evidence_index"]) is not int or view["evidence_index"] < 0 or not vector(view["target"]):
                raise _invalid()
            basis = view["basis"]
            if set(basis) != {"basis_u", "basis_v", "basis_d"} or not all(vector(v) for v in basis.values()):
                raise _invalid()
            if not finite(view["scale"]) or view["scale"] <= 0 or len(view["viewport"]) != 2 or not all(finite(v) and v > 0 for v in view["viewport"]):
                raise _invalid()
            if len(view["projected_center"]) != 2 or not all(finite(v) for v in view["projected_center"]):
                raise _invalid()
        for field in model["fields"]:
            if set(field) != {"name", "unit", "issue_numbers", "values", "min", "max"} or not isinstance(field["name"], str) or not isinstance(field["unit"], str):
                raise _invalid()
            if not field["values"] or not finite(field["min"]) or not finite(field["max"]):
                raise _invalid()
            if not field["issue_numbers"] or any(type(n) is not int or n < 1 for n in field["issue_numbers"]):
                raise _invalid()
            for cell in field["values"]:
                if set(cell) != {"triangle", "value"} or type(cell["triangle"]) is not int or not 0 <= cell["triangle"] < count or not finite(cell["value"]):
                    raise _invalid()
            if field["min"] != min(v["value"] for v in field["values"]) or field["max"] != max(v["value"] for v in field["values"]):
                raise _invalid()
    return value
