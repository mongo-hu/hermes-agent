"""Validate Worker phase-finalization measurements without inventing rule bindings."""

from collections.abc import Mapping
import math
import re
import json

from ..errors import DFMError
from .capability_scope import geometric_feature_kinds
from .result_identity import measurement_instance_id


THIN_STEEL_GEOMETRICS = {
    "main_wall": ("G_WALL_SPACING_WID", "G_WALL_SPACING_HEIGHT"),
    "rib": ("G_RIB_SPACING_WID", "G_RIB_SPACING_HEIGHT"),
    "hollow_boss": ("G_HOLLOW_BOSS_SPACING_WID", "G_HOLLOW_BOSS_SPACING_HEIGHT"),
    "round_hole": ("G_HOLE_DIA_MIN", "G_HOLE_HEIGHT", "G_HOLE_BOTTOM_THK"),
    "irregular_hole": ("G_SLOT_WID_MIN", "G_SLOT_HEIGHT", "G_SLOT_BOTTOM_THK"),
}
CORE_KINDS = frozenset({"round_hole", "irregular_hole"})
_KINDS_BY_ID = {identity: kind for kind, pair in THIN_STEEL_GEOMETRICS.items() for identity in pair}
THIN_STEEL_IDS = frozenset(_KINDS_BY_ID)
_FIELDS = {"feature_id", "geometric_id", "context", "status", "value", "unit",
           "reason", "quality", "evidence", "provenance"}


def validate_automatic_results(
    rows, *, snapshot_id: str, input_sha256: str,
    geometric_bindings: Mapping | None = None,
) -> list[dict]:
    def invalid():
        raise DFMError("geometry_protocol_invalid", "Invalid automatic thin-steel measurements.")

    if not isinstance(rows, list):
        invalid()
    instances: dict[tuple[str, str], set[str]] = {}
    core_supports: dict[tuple[str, str], tuple] = {}
    feature_kinds: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, Mapping) or set(row) != _FIELDS:
            invalid()
        if (not isinstance(row["feature_id"], str) or not row["feature_id"]
            or not isinstance(row["geometric_id"], str) or row["geometric_id"] not in THIN_STEEL_IDS or row["context"] != {}
            or not isinstance(row["status"], str) or row["status"] not in {"ok", "missing_context", "failed", "ambiguous_scope", "unsupported"}):
            invalid()
        kind = _KINDS_BY_ID[row["geometric_id"]]
        if row["status"] == "unsupported" and kind not in CORE_KINDS:
            invalid()
        if feature_kinds.setdefault(row["feature_id"], kind) != kind:
            invalid()
        if geometric_bindings is not None:
            declaration = geometric_bindings.get(row["geometric_id"])
            if (not isinstance(declaration, Mapping) or declaration.get("support_status") != "supported"
                or kind not in (geometric_feature_kinds(declaration) or ())
                or declaration.get("dimension") != "length"
                or declaration.get("canonical_unit") != "mm"):
                invalid()
        provenance, evidence, quality = row["provenance"], row["evidence"], row["quality"]
        if (not isinstance(provenance, Mapping)
            or set(provenance) != {"source_snapshot_id", "source_result_ref", "dependency_fingerprint"}
            or provenance["source_snapshot_id"] != snapshot_id
            or not isinstance(provenance["source_result_ref"], str)
            or not provenance["source_result_ref"]
            or not isinstance(provenance["dependency_fingerprint"], str)
            or re.fullmatch(r"[0-9a-f]{64}", provenance["dependency_fingerprint"]) is None
            or not isinstance(evidence, Mapping) or set(evidence) != {"geometry_refs", "field_refs"}
            or evidence["field_refs"] != [] or not isinstance(evidence["geometry_refs"], list)
            or not isinstance(quality, Mapping)):
            invalid()
        for ref in evidence["geometry_refs"]:
            if (not isinstance(ref, Mapping) or ref.get("kind") != "face"
                or not isinstance(ref.get("index"), int) or isinstance(ref["index"], bool) or ref["index"] < 1
                or ref.get("input_sha256") != input_sha256
                or not ref.get("topology_snapshot_id") or not ref.get("entity_id")):
                invalid()
        instance = measurement_instance_id(quality)
        if instance is None:
            invalid()
        ids = instances.setdefault((row["feature_id"], instance), set())
        if row["geometric_id"] in ids:
            invalid()
        ids.add(row["geometric_id"])
        if row["status"] == "ok":
            value = row["value"]
            if value == 0 and (quality.get("hole_type") != "through"
                              or quality.get("bottom_definition") != "verified_through_opening_zero_sentinel"):
                invalid()
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < 0
                or (value == 0 and not row["geometric_id"].endswith("_BOTTOM_THK"))
                or row["unit"] != "mm" or row["reason"] is not None
                or (kind not in CORE_KINDS and row["geometric_id"] == THIN_STEEL_GEOMETRICS[kind][0] and value >= 10)):
                invalid()
            if kind in CORE_KINDS:
                from .gap_regions import gap_region_id, gap_witness
                region = gap_region_id(row)
                points = gap_witness(row)
                section = quality.get("core_section") or {}
                direction = section.get("draw_direction")
                if (points is None or not isinstance(direction, list) or len(direction) != 3
                    or any(isinstance(v, bool) or not isinstance(v, (int, float))
                           or not math.isfinite(v) for v in direction)
                    or sum(v*v for v in direction) <= 1e-24):
                    invalid()
                support = (region, json.dumps([points, direction], sort_keys=True))
                key = (row["feature_id"], instance)
                if core_supports.setdefault(key, support) != support:
                    invalid()
                if (row["geometric_id"] == THIN_STEEL_GEOMETRICS[kind][0]
                    and not math.isclose(math.dist(*points), value, rel_tol=1e-6, abs_tol=1e-5)):
                    invalid()
        elif (row["value"] is not None or row["unit"] is not None
              or not isinstance(row["reason"], str) or not row["reason"]):
            invalid()
    if any(ids != set(THIN_STEEL_GEOMETRICS[feature_kinds[feature_id]])
           for (feature_id, _), ids in instances.items()):
        invalid()
    return [dict(row) for row in rows]
