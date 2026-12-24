"""Read OCCT packed-v1 wall fields without changing the sealed artifact."""

from __future__ import annotations

import base64
import math
import struct
from typing import Any

from ..errors import DFMError


# The wire format is little endian, without padding between flags and doubles.
_RENDER = struct.Struct("<4f")
_MAPPING = struct.Struct("<Id")
_POINT = struct.Struct("<3d")
_NORMAL = struct.Struct("<3dB")
_UV = struct.Struct("<2d")
_SPHERE = struct.Struct("<5dI")
_CONTACT = struct.Struct("<I3d")


def _positive(value: Any) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("expected a positive index or count")
    return value


def _block(data: str, size: int | None = None) -> bytes:
    if not isinstance(data, str) or not data or len(data) % 4:
        raise ValueError("invalid base64 block")
    content = base64.b64decode(data, validate=True)
    if size is not None and len(content) != size:
        raise ValueError("block length disagrees with the record count")
    return content


def _render_counts(rows: list[dict]) -> dict[str, int]:
    counts = {}
    if not isinstance(rows, list):
        raise ValueError("invalid render samples")
    for row in rows:
        primitive = row["primitive_id"]
        origin = row["origin"]
        count = _positive(row["sample_count"])
        if (
            row.keys() != {"primitive_id", "origin", "stride", "layout", "encoding", "sample_count", "data"}
            or not isinstance(primitive, str) or primitive in counts
            or row["stride"] != 4 or row["encoding"] != "float32-le-base64"
            or row["layout"] != ["dx_mm", "dy_mm", "dz_mm", "value"]
            or not isinstance(origin, list) or len(origin) != 3
            or not all(type(x) in (int, float) and math.isfinite(x) for x in origin)
        ):
            raise ValueError("invalid render sample group")
        data = _block(row["data"], count * _RENDER.size)
        if any(not all(map(math.isfinite, xyzv)) for xyzv in _RENDER.iter_unpack(data)):
            raise ValueError("non-finite render sample")
        counts[primitive] = count
    return counts


def _face(field: dict, index: int) -> dict:
    return {
        "kind": "face", "index": index, "entity_id": f"face-{index}",
        "input_sha256": field["input_sha256"], "topology_snapshot_id": field["topology_snapshot_ref"],
    }


def _representatives(field: dict, group: dict, expand: bool) -> list[dict]:
    """Walk evidence once. Validation retains no per-point or contact objects."""
    points = _block(group["points"], group["representative_count"] * _POINT.size)
    evidence = _block(group["evidence"])
    offset = 0
    reps = []
    for xyz in _POINT.iter_unpack(points):
        nx, ny, nz, flags = _NORMAL.unpack_from(evidence, offset)
        offset += _NORMAL.size
        if flags & ~3 or not all(map(math.isfinite, xyz)) or not all(map(math.isfinite, (nx, ny, nz))):
            raise ValueError("invalid representative point, normal or flags")
        uv = None
        if flags & 1:
            uv = _UV.unpack_from(evidence, offset)
            offset += _UV.size
            if not all(map(math.isfinite, uv)):
                raise ValueError("invalid UV coordinates")
        if expand:
            reps.append({
                "point": list(xyz), "surface_normal": [nx, ny, nz],
                "uv": list(uv) if uv else None, "mesh_vertex_ref": None,
            })
        if not flags & 2:
            continue
        cx, cy, cz, tolerance, thickness, count = _SPHERE.unpack_from(evidence, offset)
        offset += _SPHERE.size
        if (
            not all(map(math.isfinite, (cx, cy, cz, tolerance, thickness)))
            or tolerance <= 0 or thickness <= 0 or count * _CONTACT.size > len(evidence) - offset
        ):
            raise ValueError("invalid sphere evidence")
        if expand:
            contacts = []
        for _ in range(count):
            face, x, y, z = _CONTACT.unpack_from(evidence, offset)
            offset += _CONTACT.size
            if not face or not all(map(math.isfinite, (x, y, z))):
                raise ValueError("invalid sphere contact")
            if expand:
                contacts.append({"geometry_ref": _face(field, face), "point": [x, y, z]})
        if expand:
            # The physical reading belongs to the original sample, not its triangle's mean.
            reps[-1]["physical_evidence"] = {
                "method": "triangulated_shrinking_sphere", "point": list(xyz),
                "sphere_center": [cx, cy, cz], "contact_tolerance_mm": tolerance,
                "thickness_mm": thickness, "contacts": contacts,
                "status": "validated_mesh_contacts" if contacts else "contact_unresolved",
                "semantic_classification": "not_inferred", "representation": "representative_physical_sample",
            }
    if offset != len(evidence):
        raise ValueError("trailing evidence bytes")
    return reps


def _decode(field: dict, *, expand: bool) -> dict:
    packed = field["packed_triangles"]
    prefix = packed["id_prefix"]
    groups = packed["groups"]
    if (
        packed.keys() != {"encoding", "id_prefix", "groups"}
        or packed["encoding"] != "wall-le-base64-v1" or not isinstance(prefix, str) or not prefix
        or not isinstance(groups, list) or not groups or "samples" in field or "cells" in field
        or not all(isinstance(field[key], str) and field[key] for key in (
            "input_sha256", "topology_snapshot_ref", "render_mesh_snapshot_ref",
        ))
    ):
        raise ValueError("invalid packed field header")
    counts = _render_counts(field["render_samples"])
    quality = field["quality"]
    expected = _positive(quality["render_triangle_sample_count"])
    membership = quality.get("semantic_membership")
    unresolved = set()
    if membership is not None:
        indices = membership["unresolved_face_indices"]
        if not isinstance(indices, list):
            raise ValueError("invalid unresolved faces")
        unresolved = {_positive(face) for face in indices}
    samples, cells = [], []
    ordinal = 0
    for group in groups:
        face = _positive(group["face_index"])
        primitive = group["primitive_id"]
        count = _positive(group["triangle_count"])
        n = _positive(group["representative_count"])
        if (
            group.keys() != {"primitive_id", "face_index", "triangle_count", "representative_count",
                             "mapping", "points", "evidence"}
            or primitive != f"face-{face}" or n > count or n > counts.pop(primitive, 0)
        ):
            raise ValueError("inconsistent primitive, sample or representative count")
        mapping = _block(group["mapping"], count * _MAPPING.size)
        reps = _representatives(field, group, expand)
        if expand:
            ref = _face(field, face)
            if membership is not None:
                state = "unresolved" if face in unresolved else "selected"
                for rep in reps:
                    rep["membership_state"] = state
        unresolved.discard(face)
        for triangle, (index, value) in enumerate(_MAPPING.iter_unpack(mapping)):
            if index >= n or not math.isfinite(value):
                raise ValueError("invalid representative index or triangle value")
            if expand:
                sample_id = f"{prefix}-sample-{ordinal + triangle}"
                samples.append({**reps[index], "sample_id": sample_id, "value": value, "geometry_ref": ref})
                cells.append({
                    "cell_id": f"{prefix}-cell-{ordinal + triangle}", "sample_ids": [sample_id],
                    "geometry_ref": ref, "triangle_ref": {
                        "primitive_id": primitive, "triangle_id": triangle,
                        "render_mesh_snapshot_id": field["render_mesh_snapshot_ref"],
                    },
                })
        ordinal += count
    if ordinal != expected or counts or unresolved:
        raise ValueError("inconsistent triangle or face coverage")
    if not expand:
        return field
    result = dict(field, samples=samples, cells=cells)
    del result["packed_triangles"]
    return result


def _checked(field: dict, *, expand: bool) -> dict:
    try:
        return _decode(field, expand=expand)
    except (KeyError, ValueError, TypeError, OverflowError, struct.error) as exc:
        raise DFMError(
            "geometry_artifact_invalid", "Invalid packed wall scalar field.", {"reason": str(exc)}
        ) from exc


def validate_packed_wall_field(field: dict) -> None:
    """Check the packed blocks and their coverage without materializing triangles."""
    _checked(field, expand=False)


def expand_wall_field(field: dict) -> dict:
    """Project packed triangles into a read-only expanded view for existing consumers."""
    if isinstance(field, dict) and "packed_triangles" in field:
        return _checked(field, expand=True)
    return field
