"""Render measured gap segments without fabricating a scalar field or failed surface."""

import hashlib
import math

from ..errors import DFMError
from ..geometry.gap_regions import gap_region_id, gap_witness, thin_steel_section
from ..geometry.snapshot_hash import render_mesh_content_sha256, topology_content_sha256


def _gap_mesh(topology_id, input_sha256, artifacts, read, cache):
    key = (input_sha256, topology_id)
    if key in cache:
        return cache[key]
    topology_artifact = next((a for a in reversed(artifacts) if a.kind == "topology_map"
                              and read(a).get("topology_snapshot", {}).get("topology_snapshot_id") == topology_id), None)
    if topology_artifact is None:
        raise DFMError("evidence_snapshot_mismatch", "Gap witnesses require their original topology map.")
    topology = read(topology_artifact)
    mesh_id = topology.get("render_mesh_snapshot_ref")
    scene_artifact = next((a for a in reversed(artifacts) if a.kind == "render_scene"
                          and read(a).get("render_mesh_snapshot", {}).get("render_mesh_snapshot_id") == mesh_id), None)
    if scene_artifact is None:
        raise DFMError("evidence_snapshot_mismatch", "Gap witnesses require their original render mesh.")
    scene = read(scene_artifact)
    if (scene.get("input_sha256") != input_sha256 or topology.get("input_sha256") != input_sha256
        or scene.get("topology_snapshot_ref") != topology_id):
        raise DFMError("evidence_snapshot_mismatch", "Gap evidence belongs to a different model or topology.")
    declared_mesh = scene["render_mesh_snapshot"].get("render_mesh_sha256")
    declared_topology = topology["topology_snapshot"].get("topology_content_sha256")
    if ((declared_mesh and declared_mesh != render_mesh_content_sha256(scene["primitives"]))
        or (declared_topology and declared_topology != topology_content_sha256(topology["faces"], topology.get("edges", [])))):
        raise DFMError("evidence_snapshot_mismatch", "Gap evidence geometry content has changed.")
    faces = {f["geometry_ref"]["entity_id"]: f for f in topology.get("faces", [])}
    primitives = {p["primitive_id"]: p for p in scene.get("primitives", [])}
    cache[key] = topology_artifact, scene_artifact, mesh_id, faces, primitives
    return cache[key]


def gap_witness_patches(evaluation, measurements, artifacts, read, input_sha256, cache):
    groups = {}
    for row in measurements:
        if identity := gap_region_id(row):
            groups.setdefault(identity, []).append(row)
    patches = []
    for identity, rows in groups.items():
        row = rows[0]
        points = gap_witness(row)
        refs = row["geometry_refs"]
        topology_id = refs[0]["topology_snapshot_id"]
        topology_artifact, scene_artifact, mesh_id, faces, primitives = _gap_mesh(
            topology_id, input_sha256, artifacts, read, cache)
        triangles = {}
        for ref in refs:
            face = faces.get(ref.get("entity_id"))
            if face is None or face["geometry_ref"] != ref:
                raise DFMError("evidence_snapshot_mismatch", "Gap face reference does not match the topology map.")
            for triangle in face.get("triangle_refs", []):
                primitive = primitives.get(triangle.get("primitive_id"))
                index = triangle.get("triangle_id")
                if (triangle.get("render_mesh_snapshot_id") != mesh_id or primitive is None
                    or primitive.get("render_mesh_snapshot_id") != mesh_id
                    or not isinstance(index, int) or isinstance(index, bool)
                    or not 0 <= index < len(primitive.get("triangles", []))):
                    raise DFMError("evidence_snapshot_mismatch", "Gap supports do not belong to the render mesh.")
                triangles[(triangle["primitive_id"], index)] = triangle
        section = thin_steel_section(row)
        direction = section.get("draw_direction", [0, 0, 0])
        if (not isinstance(direction, list) or len(direction) != 3
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in direction)):
            raise DFMError("evidence_witness_invalid", "Gap evidence direction is not a finite vector.")
        delta = [points[1][i] - points[0][i] for i in range(3)]
        normal = [direction[1]*delta[2]-direction[2]*delta[1],
                  direction[2]*delta[0]-direction[0]*delta[2],
                  direction[0]*delta[1]-direction[1]*delta[0]]
        magnitude = math.sqrt(sum(v*v for v in normal))
        stable = hashlib.sha256(f"{evaluation['evaluation_id']}:{identity}".encode()).hexdigest()[:16]
        patches.append({
            "patch_id": f"patch_{stable}", "evaluation_id": evaluation["evaluation_id"],
            "coverage_mode": "geometric_witness", "field_ref": None,
            "witness_kind": "core_width" if (row.get("quality") or {}).get("core_region") else "gap_width",
            "measurement_ids": sorted(r["measurement_id"] for r in rows),
            "scene_ref": scene_artifact.artifact_id, "topology_map_ref": topology_artifact.artifact_id,
            "topology_snapshot_ref": topology_id, "render_mesh_snapshot_ref": mesh_id,
            "geometry_refs": refs, "triangle_refs": list(triangles.values()),
            "region_refs": [], "feature_refs": sorted({r["feature_id"] for r in rows}),
            "sample_ids": [], "sample_refs": [], "cell_ids": [],
            "witness_segment": points,
            "focus_point": [(points[0][i]+points[1][i])/2 for i in range(3)],
            "surface_normal": [v/magnitude for v in normal] if magnitude > 1e-12 else None,
            "bounds": {"minimum": [min(p[i] for p in points) for i in range(3)],
                       "maximum": [max(p[i] for p in points) for i in range(3)]},
        })
    return patches
