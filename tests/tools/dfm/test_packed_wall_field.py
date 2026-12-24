"""Wire-level packed-v1 wall views, independent of the native Worker."""

import base64
import json
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import struct

import pytest

from tools.dfm.analyzers.occt import _validate_scalar_field
from tools.dfm.errors import DFMError
from tools.dfm.geometry.wall_field import expand_wall_field, validate_packed_wall_field
from tools.dfm.reporting.html.geometry_payload import scalar_resource
from tools.dfm.runtime.process import GeometrySession


def _encode(raw):
    return base64.b64encode(raw).decode("ascii")


def _render(face, count):
    return {
        "primitive_id": f"face-{face}", "encoding": "float32-le-base64",
        "layout": ["dx_mm", "dy_mm", "dz_mm", "value"], "stride": 4,
        "origin": [1, 2, 3], "sample_count": count,
        "data": _encode(struct.pack("<4f", 0, 0, 0, 1) * count),
    }


def _sphere(*, flags=3, count=1, thickness=1.0, tolerance=0.01, face=7):
    data = struct.pack("<3dB", 0, 0, 1, flags)
    if flags & 1:
        data += struct.pack("<2d", 0.25, 0.5)
    if flags & 2:
        data += struct.pack("<5dI", 1, 2, 2.5, tolerance, thickness, count)
        data += struct.pack("<I3d", face, 1, 2, 2) * count
    return data


@pytest.fixture
def field():
    # Primitive order differs from the display list. Several triangles use
    # the same physical sample with distinct double-precision aggregate values.
    return {
        "field_id": "published-view", "input_sha256": "a" * 64,
        "topology_snapshot_ref": "topology-A", "render_mesh_snapshot_ref": "mesh-A",
        "quality": {
            "aggregation": "mean", "render_triangle_sample_count": 4,
            "semantic_membership": {"unresolved_face_indices": [3]},
        },
        "render_samples": [_render(7, 1), _render(3, 2)],
        "packed_triangles": {
            "encoding": "wall-le-base64-v1", "id_prefix": "source", "groups": [
                {
                    "primitive_id": "face-3", "face_index": 3, "triangle_count": 3,
                    "representative_count": 2,
                    "mapping": _encode(struct.pack("<IdIdId", 0, 1 + 2**-34, 1, 3, 0, 1)),
                    "points": _encode(struct.pack("<6d", 1, 2, 3, 0, -2, 1)),
                    "evidence": _encode(_sphere() + _sphere(flags=2, count=0, thickness=3)),
                },
                {
                    "primitive_id": "face-7", "face_index": 7, "triangle_count": 1,
                    "representative_count": 1, "mapping": _encode(struct.pack("<Id", 0, 2.5)),
                    "points": _encode(struct.pack("<3d", 4, 5, 6)),
                    "evidence": _encode(_sphere(flags=0)),
                },
            ],
        },
    }


def test_preserves_triangle_values_independent_of_physical_evidence(field):
    original = deepcopy(field)
    validate_packed_wall_field(field)
    expanded = expand_wall_field(field)
    assert field == original
    assert "packed_triangles" not in expanded
    assert expanded["render_samples"] == original["render_samples"]
    first, second, filled, last = expanded["samples"]
    assert first["value"] == 1 + 2**-34 and filled["value"] == 1
    assert first["point"] == filled["point"] == [1, 2, 3]
    assert first["uv"] == [0.25, 0.5] and second["uv"] is None
    assert first["surface_normal"] == [0, 0, 1]
    assert first["physical_evidence"] == filled["physical_evidence"] == {
        "point": [1, 2, 3], "sphere_center": [1, 2, 2.5], "thickness_mm": 1,
        "method": "triangulated_shrinking_sphere", "contact_tolerance_mm": 0.01,
        "semantic_classification": "not_inferred", "representation": "representative_physical_sample",
        "status": "validated_mesh_contacts",
        "contacts": [{"point": [1, 2, 2], "geometry_ref": last["geometry_ref"]}],
    }
    assert second["physical_evidence"]["status"] == "contact_unresolved"
    assert second["physical_evidence"]["contacts"] == []
    assert "physical_evidence" not in last
    assert first["membership_state"] == filled["membership_state"] == "unresolved"
    assert last["membership_state"] == "selected"
    assert last["geometry_ref"] == {
        "kind": "face", "entity_id": "face-7", "index": 7,
        "input_sha256": field["input_sha256"], "topology_snapshot_id": "topology-A",
    }
    assert len(expanded["cells"]) == len(expanded["samples"]) == 4
    for i, (cell, sample) in enumerate(zip(expanded["cells"], expanded["samples"])):
        assert cell["cell_id"] == f"source-cell-{i}"
        assert cell["sample_ids"] == [sample["sample_id"]] == [f"source-sample-{i}"]
        assert cell["geometry_ref"] == sample["geometry_ref"]
        assert cell["triangle_ref"] == {
            "primitive_id": sample["geometry_ref"]["entity_id"],
            "triangle_id": i if i < 3 else 0, "render_mesh_snapshot_id": "mesh-A",
        }
    assert expand_wall_field(expanded) is expanded


def test_uv_only_transition_without_semantic_membership(field):
    field["packed_triangles"]["groups"][1]["evidence"] = _encode(_sphere(flags=1))
    del field["quality"]["semantic_membership"]
    sample = expand_wall_field(field)["samples"][-1]
    assert sample["uv"] == [0.25, 0.5]
    assert "physical_evidence" not in sample and "membership_state" not in sample


def test_packed_negotiation_keeps_snapshot_identity_and_html_values(field):
    field.update(
        schema_version=2, contract_version="dfm.geometry/v2", snapshot_id="snapshot-test",
        feature_id="wall", feature_refs=["wall"], geometric_ids=["G_WALL_THK_MIN"],
        context={}, interpolation={}, calculation_context={}, unit="mm",
        scene_ref="scene", topology_map_ref="map",
    )
    args = dict(artifact_id=field["field_id"], snapshot_id=field["snapshot_id"],
                input_sha256=field["input_sha256"], submitted_keys={("wall", "G_WALL_THK_MIN", "{}")})
    with pytest.raises(DFMError):
        _validate_scalar_field(field, **args)
    _validate_scalar_field(field, **args, packed_allowed=True)
    # The batch reader validates the original bytes after checking the file hash.
    _validate_scalar_field(json.dumps(field).encode(), **args, packed_allowed=True)
    damaged = deepcopy(field)
    damaged["packed_triangles"]["groups"][0]["mapping"] = _encode(b"truncated")
    with pytest.raises(DFMError) as error:
        _validate_scalar_field(json.dumps(damaged).encode(), **args, packed_allowed=True)
    assert error.value.code == "geometry_artifact_invalid"
    with pytest.raises(DFMError):
        _validate_scalar_field(dict(field, snapshot_id="other"), **args, packed_allowed=True)
    expanded = expand_wall_field(field)
    _validate_scalar_field(expanded, **args, packed_allowed=True)
    assert scalar_resource(field) == scalar_resource(expanded)
    assert "packed_triangles" in field and "samples" not in field


@pytest.mark.parametrize("path, value", [
    (("quality",), None),
    (("packed_triangles",), []),
    (("packed_triangles", "groups", 1), None),
    (("render_samples", 0), []),
    (("samples",), []),
    (("cells",), []),
    (("quality", "render_triangle_sample_count"), 3),
    (("quality", "semantic_membership", "unresolved_face_indices"), [42]),
    (("render_samples", 0, "primitive_id"), "face-3"),
    (("render_samples", 0, "sample_count"), True),
    (("render_samples", 0, "layout"), []),
    (("render_samples", 0, "origin"), [1, 2, math.inf]),
    (("render_samples", 0, "data"), _encode(struct.pack("<4f", 0, 1, 2, math.nan))),
    (("packed_triangles", "encoding"), "wall-v99"),
    (("packed_triangles", "id_prefix"), ""),
    (("packed_triangles", "groups"), []),
    (("packed_triangles", "groups", 1, "primitive_id"), "face-3"),
    (("packed_triangles", "groups", 1, "face_index"), 0),
    (("packed_triangles", "groups", 1, "triangle_count"), 2),
    (("packed_triangles", "groups", 1, "representative_count"), 2),
    (("packed_triangles", "groups", 1, "mapping"), _encode(struct.pack("<Id", 1, 1))),
    (("packed_triangles", "groups", 1, "mapping"), _encode(struct.pack("<Id", 0, math.nan))),
    (("packed_triangles", "groups", 1, "points"), _encode(struct.pack("<3d", 1, math.inf, 2))),
    (("packed_triangles", "groups", 1, "points"), "????"),
    (("packed_triangles", "groups", 1, "evidence"), _encode(_sphere(flags=4))),
    (("packed_triangles", "groups", 1, "evidence"), _encode(_sphere()[:-1])),
    (("packed_triangles", "groups", 1, "evidence"), _encode(_sphere() + b"x")),
    (("packed_triangles", "groups", 1, "evidence"), _encode(_sphere(face=0))),
    (("packed_triangles", "groups", 1, "evidence"), _encode(_sphere(tolerance=0))),
    (("packed_triangles", "groups", 1, "evidence"), _encode(_sphere(thickness=math.nan))),
])
def test_corrupt_packed_data_fails_closed_on_both_paths(field, path, value):
    target = field
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    for reader in (validate_packed_wall_field, expand_wall_field):
        with pytest.raises(DFMError) as exc:
            reader(field)
        assert exc.value.code == "geometry_artifact_invalid"


@pytest.mark.skipif(not os.environ.get("DFM_GEOMETRY_E2E_EXECUTABLE"), reason="native Worker not configured")
def test_native_wall_views_preserve_all_triangles_and_evidence(tmp_path):
    source = Path(__file__).resolve().parents[2] / "fixtures/dfm/step/injection_plate_with_hole.step"
    session = GeometrySession(os.environ["DFM_GEOMETRY_E2E_EXECUTABLE"], request_timeout_seconds=30)
    try:
        if session.capability.get("wall_field_format") != "packed-v1":
            pytest.skip("Worker has no packed wall format")
        opened = session.call("snapshots.open", {
            "input_path": str(source), "input_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "artifact_dir": str(tmp_path),
        })

        def prepare(**options):
            job = session.call("fields.prepare", {
                "snapshot_id": opened["snapshot_id"], "fields": ["wall_thickness"], **options,
            })
            reply = session.wait_job(job["job_id"], timeout_seconds=120, poll_interval_seconds=0.02)
            row, = reply["fields"]
            assert row["status"] == "ready"
            fields = {}
            for artifact in row["artifacts"]:
                path = Path(artifact["path"])
                payload = json.loads(path.read_bytes())
                assert ("packed_triangles" in payload) == bool(options)
                fields[payload["quantity_id"]] = expand_wall_field(payload)
                assert hashlib.sha256(path.read_bytes()).hexdigest() == artifact["sha256"]
            return row["measurements"], fields

        old_values, old = prepare()
        values, packed = prepare(wall_field_format="packed-v1")
        assert old_values == values
        assert old.keys() == packed.keys() == {"thickness_mm", "average_thickness_mm"}
        for quantity, field in packed.items():
            for key in ("samples", "cells", "render_samples"):
                assert field[key] == old[quantity][key]
            assert scalar_resource(field) == scalar_resource(old[quantity])
    finally:
        session.close()
