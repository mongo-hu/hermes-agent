"""Evidence connectivity keeps seam identity while reading only selected triangles."""
from tools.dfm.evidence.field_engine import _connected_cells


def cell(mesh, primitive, triangle, sample):
    return {'triangle_ref': {'render_mesh_snapshot_id': mesh, 'primitive_id': primitive,
                             'triangle_id': triangle}, 'sample_ids': [sample]}


def test_coordinate_seams_join_but_unconnected_regions_stay_separate():
    scene = {'primitives': [
        {'render_mesh_snapshot_id': 'm', 'primitive_id': 'a',
         'vertices': [[0, 0, 0], [1, 0, 0], [0, 1, 0]], 'triangles': [[0, 1, 2]]},
        {'render_mesh_snapshot_id': 'm', 'primitive_id': 'b',
         'vertices': [[1 + 1e-11, 0, 0], [0, 1, 0], [1, 1, 0],
                      [10, 0, 0], [11, 0, 0], [10, 1, 0]],
         'triangles': [[0, 1, 2], [3, 4, 5]]},
    ]}
    cells = [cell('m', 'a', 0, 'a'), cell('m', 'b', 0, 'b'), cell('m', 'b', 1, 'c')]
    assert _connected_cells(cells, scene) == [cells[:2], cells[2:]]


def test_shared_samples_join_without_a_valid_mesh_triangle():
    cells = [cell('unknown', 'p', -1, 'shared'), cell('other', 'p', 5, 'shared'),
             cell('unknown', 'p', 0, 'independent')]
    assert _connected_cells(cells, {'primitives': []}) == [cells[:2], cells[2:]]
    assert _connected_cells([], {'primitives': []}) == []


def test_large_mesh_only_reads_triangles_referenced_by_failed_cells():
    class Triangles:
        def __init__(self): self.reads = []
        def __len__(self): return 10_000_000
        def __iter__(self): raise AssertionError('Unrelated triangles must not be traversed')
        def __getitem__(self, index):
            assert index == 9_000_000
            self.reads.append(index)
            return [0, 1, 2]
    triangles = Triangles()
    scene = {'primitives': [{'render_mesh_snapshot_id': 'm', 'primitive_id': 'p',
                            'vertices': [[0, 0, 0], [1, 0, 0], [0, 1, 0]], 'triangles': triangles}]}
    cells = [cell('m', 'p', 9_000_000, 'a'), cell('m', 'p', 9_000_000, 'b')]
    assert _connected_cells(cells, scene) == [cells]
    assert triangles.reads == [9_000_000]
