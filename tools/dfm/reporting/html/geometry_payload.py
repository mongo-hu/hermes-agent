"""Lossless viewer indices and bounded trace projections for offline reports.

Full sampling documents remain immutable project artifacts. The report keeps
every triangle and scalar display value without repeating long sample IDs.
"""
from collections import defaultdict
import math

from ...geometry.wall_field import expand_wall_field


def merge_triangle_ranges(groups):
    buckets = defaultdict(list)
    for group in groups:
        buckets[(group.get('render_mesh_snapshot_id'), group['primitive_id'])].extend(group['ranges'])
    result = []
    for (mesh, primitive), intervals in sorted(buckets.items(), key=lambda item: (str(item[0][0]), str(item[0][1]))):
        merged = []
        for low, high in sorted(intervals):
            if not isinstance(low, int) or not isinstance(high, int) or isinstance(low, bool) or isinstance(high, bool) or low < 0 or high < low:
                raise ValueError('Invalid evidence triangle range')
            if merged and low <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], high)
            else:
                merged.append([low, high])
        result.append({'render_mesh_snapshot_id': mesh, 'primitive_id': primitive, 'ranges': merged})
    return result


def triangle_ranges(refs):
    buckets = defaultdict(set)
    for ref in refs:
        index = ref.get('triangle_id')
        if not isinstance(index, int) or isinstance(index, bool) or index < 0 or not ref.get('primitive_id'):
            raise ValueError('Invalid evidence triangle reference')
        buckets[(ref.get('render_mesh_snapshot_id'), ref['primitive_id'])].add(index)
    groups = [{'render_mesh_snapshot_id': mesh, 'primitive_id': primitive,
               'ranges': [[index, index] for index in sorted(indices)]}
              for (mesh, primitive), indices in buckets.items()]
    return merge_triangle_ranges(groups)


def compact_patch(patch):
    result = {key: value for key, value in patch.items()
              if key not in {'sample_ids', 'sample_refs', 'cell_ids', 'triangle_refs'}}
    result.update(sample_count=len(patch.get('sample_refs') or patch.get('sample_ids') or []),
                  cell_count=len(patch.get('cell_ids') or []),
                  triangle_ranges=triangle_ranges(patch.get('triangle_refs') or []))
    return result


def compact_issue(issue):
    result = dict(issue)
    if 'triangle_refs' in result:
        result['triangle_ranges'] = triangle_ranges(result.pop('triangle_refs') or [])
    if isinstance(result.get('localization'), dict):
        location = dict(result['localization'])
        if 'triangle_refs' in location:
            location['triangle_ranges'] = triangle_ranges(location.pop('triangle_refs') or [])
        result['localization'] = location
    if isinstance(result.get('related_issues'), list):
        result['related_issues'] = [compact_issue(row) for row in result['related_issues']]
    return result


def scalar_resource(field):
    """Match the viewer's minimum finite sample value per mesh triangle."""
    field = expand_wall_field(field)
    samples = {row.get('sample_id'): row.get('value') for row in field.get('samples', [])}
    groups = defaultdict(dict)
    for cell in field.get('cells', []):
        ref = cell.get('triangle_ref') or {}
        index = ref.get('triangle_id')
        if not isinstance(index, int) or isinstance(index, bool) or not ref.get('primitive_id'):
            continue
        observed = [samples.get(key) for key in cell.get('sample_ids', [])]
        observed = [float(value) for value in observed if isinstance(value, (int, float))
                    and not isinstance(value, bool) and math.isfinite(value)]
        if not observed:
            continue
        key = (ref.get('render_mesh_snapshot_id'), ref['primitive_id'])
        values = groups[key]
        value = min(observed)
        if value == 0 and any(math.copysign(1, number) < 0 for number in observed if number == 0):
            value = -0.0
        previous = values.get(index)
        if previous is None or value < previous or (value == previous == 0 and math.copysign(1, value) < 0):
            values[index] = value
    return {'triangle_values': [
        {'render_mesh_snapshot_id': mesh, 'primitive_id': primitive,
         'values': [[index, value] for index, value in sorted(values.items())]}
        for (mesh, primitive), values in sorted(groups.items(), key=lambda item: (str(item[0][0]), str(item[0][1])))
    ]}
