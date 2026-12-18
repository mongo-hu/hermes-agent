import base64
from io import BytesIO
import math

import pytest
from PIL import Image

from tools.dfm.reporting.html.geometry_payload import compact_issue, compact_patch, merge_triangle_ranges, scalar_resource, triangle_ranges
from tools.dfm.reporting.html.template import get_base64_image


def ref(index, mesh='m', primitive='p'):
    return {'triangle_id': index, 'render_mesh_snapshot_id': mesh, 'primitive_id': primitive}


def expanded(groups):
    return {(group['render_mesh_snapshot_id'], group['primitive_id'], index)
            for group in groups for low, high in group['ranges'] for index in range(low, high + 1)}


def test_ranges_preserve_sparse_triangles_mesh_identity_and_overlap():
    refs = [ref(i) for i in [0, 1, 2, 7, 8, 8, 20]] + [ref(2, mesh='other'), ref(2, primitive='other')]
    groups = triangle_ranges(refs)
    assert expanded(groups) == {(row['render_mesh_snapshot_id'], row['primitive_id'], row['triangle_id']) for row in refs}
    merged = merge_triangle_ranges([*groups, {'render_mesh_snapshot_id': 'm', 'primitive_id': 'p', 'ranges': [[2, 7]]}])
    assert expanded(merged) == expanded(groups) | {('m', 'p', i) for i in range(2, 8)}
    with pytest.raises(ValueError): triangle_ranges([ref(-1)])


def test_trace_projection_keeps_exact_region_and_original_input_unchanged():
    patch = {'patch_id': 'patch', 'evaluation_id': 'evaluation', 'sample_refs': ['a', 'b'], 'cell_ids': ['c'],
             'triangle_refs': [ref(1), ref(2)], 'focus_point': [1, 2, 3], 'geometry_refs': [{'kind': 'face', 'index': 1}]}
    result = compact_patch(patch)
    assert result['sample_count'] == 2 and result['cell_count'] == 1
    assert result['geometry_refs'] == patch['geometry_refs'] and result['focus_point'] == [1, 2, 3]
    assert expanded(result['triangle_ranges']) == {('m', 'p', 1), ('m', 'p', 2)}
    assert patch['sample_refs'] == ['a', 'b'] and patch['triangle_refs'] == [ref(1), ref(2)]
    issue = {'id': 'evaluation', 'localization': {'status': 'precise', 'triangle_refs': [ref(5), ref(6)]}}
    view = compact_issue(issue)
    assert view['localization']['status'] == 'precise'
    assert expanded(view['localization']['triangle_ranges']) == {('m', 'p', 5), ('m', 'p', 6)}
    assert issue['localization']['triangle_refs'] == [ref(5), ref(6)]


def test_scalar_view_preserves_minimum_finite_sample_and_duplicate_cell_semantics():
    samples = [{'sample_id': 'a', 'value': 10}, {'sample_id': 'b', 'value': 3},
               {'sample_id': 'a', 'value': None}, {'sample_id': 'c', 'value': -2},
               {'sample_id': 'nan', 'value': float('nan')}, {'sample_id': 'bool', 'value': True}]
    field = {'samples': samples, 'cells': [
        {'triangle_ref': ref(1), 'sample_ids': ['a', 'b', 'nan', 'bool']},
        {'triangle_ref': ref(1), 'sample_ids': ['c']},
        {'triangle_ref': ref(2), 'sample_ids': ['a', 'nan']},
        {'triangle_ref': ref(1, 'other'), 'sample_ids': ['b']}]}
    groups = scalar_resource(field)['triangle_values']
    assert {g['render_mesh_snapshot_id']: g['values'] for g in groups} == {'m': [[1, -2.0]], 'other': [[1, 3.0]]}
    zeros = scalar_resource({'samples': [{'sample_id': 'z', 'value': -0.0}],
        'cells': [{'triangle_ref': ref(0), 'sample_ids': ['z']}]})
    assert math.copysign(1, zeros['triangle_values'][0]['values'][0][1]) == -1


def test_large_report_preview_is_bounded_and_original_png_is_preserved(tmp_path):
    image = Image.new('RGB', (1440, 810), 'white')
    image.save(tmp_path / 'evidence.png')
    original = (tmp_path / 'evidence.png').read_bytes()
    assert get_base64_image('evidence.png', tmp_path) == 'data:image/png;base64,' + base64.b64encode(original).decode()
    value = get_base64_image('evidence.png', tmp_path, compact=True, cache={})
    decoded = Image.open(BytesIO(base64.b64decode(value.split(',', 1)[1])))
    assert decoded.width <= 960 and decoded.height <= 960
    assert (tmp_path / 'evidence.png').read_bytes() == original
