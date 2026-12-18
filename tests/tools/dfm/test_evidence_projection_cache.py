"""Evicting camera projections changes memory retention, never view geometry."""
from collections import OrderedDict
import gc
import math
import weakref

from tools.dfm.evidence.field_engine import _project_scene_cached
from tools.dfm.evidence.planner import prepare_scene, project_scene


def prepared(offset=0):
    return prepare_scene({'primitives': [{'primitive_id': 'p', 'render_mesh_snapshot_id': 'm',
        'vertices': [[offset, 0, 0], [offset + 1, 0, 0], [offset, 1, 0]], 'triangles': [[0, 1, 2]]}]})


def view(angle):
    c, s = math.cos(angle), math.sin(angle)
    return {'basis_u': [c, s, 0], 'basis_v': [-s, c, 0], 'basis_d': [0, 0, 1]}


def test_many_camera_views_remain_exact_and_cache_stays_bounded():
    scene, cache = prepared(), OrderedDict()
    first = _project_scene_cached(scene, 'scene', view(0), cache)
    released = weakref.ref(first)
    del first
    for index in range(1, 100):
        camera = view(index * .01)
        assert _project_scene_cached(scene, 'scene', camera, cache) == project_scene(scene, camera)
        assert len(cache) <= 8
    gc.collect()
    assert released() is None
    assert _project_scene_cached(scene, 'scene', view(0), cache) == project_scene(scene, view(0))


def test_same_camera_reuses_projection_and_different_scenes_do_not_alias():
    first, second, cache = prepared(), prepared(10), OrderedDict()
    projection = _project_scene_cached(first, 'first', view(0), cache)
    assert _project_scene_cached(first, 'first', {**view(0), 'label': 'other'}, cache) is projection
    other = _project_scene_cached(second, 'second', view(0), cache)
    assert other == project_scene(second, view(0)) and other != projection


def test_recent_camera_survives_eviction():
    scene, cache = prepared(), OrderedDict()
    first = _project_scene_cached(scene, 'scene', view(0), cache)
    for index in range(1, 8):
        _project_scene_cached(scene, 'scene', view(index * .1), cache)
    assert _project_scene_cached(scene, 'scene', view(0), cache) is first
    _project_scene_cached(scene, 'scene', view(1), cache)
    assert _project_scene_cached(scene, 'scene', view(0), cache) is first
