from tools.dfm.evidence.field_engine import _atlas_panel
from tools.dfm.evidence.planner import prepare_scene, project_scene, plan_evidence_views, _candidate_views


def projection():
    scene = prepare_scene({'primitives': [{'primitive_id': 'p', 'render_mesh_snapshot_id': 'm',
        'vertices': [[0, 0, 0], [1, 0, 0], [0, 1, 0]], 'triangles': [[0, 1, 2]]}]})
    view = {'basis_u': [1, 0, 0], 'basis_v': [0, 1, 0], 'basis_d': [0, 0, 1]}
    return scene, project_scene(scene, view)


def test_atlas_pan_moves_mesh_and_shadow_together_and_crops_do_not_mutate_cache():
    _, projected = projection()
    model, shadow = _atlas_panel(projected, 10, 20, 30, (64, 64), 2)
    assert model.getchannel('A').getbbox() == (20, 20, 31, 31)
    assert shadow.getbbox() == (36, 44, 47, 55)
    moved, moved_shadow = _atlas_panel(projected, 10, 25, 32, (64, 64), 2)
    assert moved.getchannel('A').getbbox() == (25, 22, 36, 33)
    assert moved_shadow.getbbox() == (41, 46, 52, 57)
    model.putpixel((20, 30), (255, 0, 255, 255))
    again, _ = _atlas_panel(projected, 10, 20, 30, (64, 64), 2)
    assert again.getpixel((20, 30)) != (255, 0, 255, 255)


def test_offscreen_mesh_can_still_cast_an_onscreen_shadow():
    _, projected = projection()
    model, shadow = _atlas_panel(projected, 10, -12, 20, (64, 64), 2)
    assert model.getchannel('A').getbbox() is None
    assert shadow.getbbox() == (4, 34, 15, 45)


def test_shared_views_and_local_fallback_both_cover_every_patch():
    scene, _ = projection()
    patch = {'patch_id': 'patch', 'sample_ids': ['s'], 'focus_point': [.2, .2, 0],
             'bounds': {'minimum': [0, 0, 0], 'maximum': [1, 1, 0]},
             'surface_normal': [0, 0, 1],
             'triangle_refs': [{'primitive_id': 'p', 'render_mesh_snapshot_id': 'm', 'triangle_id': 0}]}
    for shared in (_candidate_views(scene, [patch], [0, 0, 1]), []):
        plans = plan_evidence_views(scene, [patch], [0, 0, 1], max_markers_per_image=1, candidate_views=shared)
        assert {ref for plan in plans for ref in plan.patch_ids} == {'patch'}
