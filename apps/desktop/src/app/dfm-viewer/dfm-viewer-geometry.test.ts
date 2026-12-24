import { describe, expect, it } from 'vitest'

import { prepareScene } from './dfm-prepare-scene'
import { mergeRenderScene, resolveGeometryRefFaceIndices, resolveTriangleRefPositions } from './dfm-viewer-geometry'

describe('resolveTriangleRefPositions', () => {
  it('preserves primitive-local issue indices after packing and regrouping by face', () => {
    const primitives = ['first', 'second'].map((primitive_id, z) => ({
      primitive_id,
      vertices: [[0, 0, z], [1, 0, z], [1, 1, z], [0, 1, z]],
      triangles: [[0, 1, 2], [0, 2, 3]]
    }))
    const faces = [0, 1].map(triangle_id => ({
      geometry_ref: { kind: 'face' as const, index: triangle_id + 1 },
      triangle_refs: primitives.map(({ primitive_id }) => ({ primitive_id, triangle_id }))
    }))
    const scene = prepareScene({ schema_version: 2, primitives, render_mesh_snapshot: { triangle_count: 4 } },
      { schema_version: 2, faces })
    const refs = [
      { primitive_id: 'second', triangle_id: 0, render_mesh_snapshot_id: 'mesh' },
      { primitive_id: 'second', triangle_id: 0 },
      { primitive_id: 'first', triangle_id: 1 },
      { primitive_id: 'second', triangle_id: 1, render_mesh_snapshot_id: 'stale' },
      { primitive_id: 'first', triangle_id: 2 }
    ]
    expect(resolveTriangleRefPositions(scene, refs, 'mesh')).toEqual(resolveTriangleRefPositions(primitives, refs, 'mesh'))
    expect(Array.from(scene.mesh.triangleFaceIndices)).toEqual([1, 1, 2, 2])
    expect(scene.outline.length).toBeGreaterThan(0)
  })

  it('highlights exact failed triangles on the matching render snapshot', () => {
    const positions = resolveTriangleRefPositions(
      [{ primitive_id: 'face-9', triangles: [[0, 1, 2], [0, 2, 3]], vertices: [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]] }],
      [
        { primitive_id: 'face-9', triangle_id: 1, render_mesh_snapshot_id: 'mesh-current' },
        { primitive_id: 'face-9', triangle_id: 1, render_mesh_snapshot_id: 'mesh-current' },
        { primitive_id: 'face-9', triangle_id: 0, render_mesh_snapshot_id: 'mesh-old' },
        { primitive_id: 'face-9', triangle_id: 99, render_mesh_snapshot_id: 'mesh-current' }
      ],
      'mesh-current'
    )

    expect(Array.from(positions)).toEqual([0, 0, 0, 1, 1, 0, 0, 1, 0])
  })
})

describe('resolveGeometryRefFaceIndices', () => {
  it('keeps exact face references from the shared topology contract', () => {
    const result = resolveGeometryRefFaceIndices([
      { index: 7, kind: 'face' },
      { index: 12, kind: 'edge' },
      { index: 3, kind: 'vertex' }
    ])

    expect(Array.from(result)).toEqual([7])
  })
})

describe('mergeRenderScene', () => {
  const topologyFaces = [
    {
      geometry_ref: { index: 2, kind: 'face' as const },
      triangle_refs: [{ primitive_id: 'face-2', triangle_id: 0 }]
    },
    {
      geometry_ref: { index: 7, kind: 'face' as const },
      triangle_refs: [
        { primitive_id: 'face-7', triangle_id: 0 },
        { primitive_id: 'face-7', triangle_id: 1 }
      ]
    }
  ]

  it('merges shared scene primitives without changing topology face identities', () => {
    const merged = mergeRenderScene(
      [
        {
          primitive_id: 'face-2',
          triangles: [[0, 1, 2]],
          vertices: [
            [0, 0, 0],
            [1, 0, 0],
            [0, 1, 0]
          ]
        },
        {
          primitive_id: 'face-7',
          triangles: [
            [0, 1, 2],
            [0, 2, 3]
          ],
          vertices: [
            [0, 0, 1],
            [1, 0, 1],
            [1, 1, 1],
            [0, 1, 1]
          ]
        }
      ],
      topologyFaces
    )

    expect(Array.from(merged.indices)).toEqual([0, 1, 2, 3, 4, 5, 3, 5, 6])
    expect(merged.groups).toEqual([
      { count: 3, faceIndex: 2, start: 0 },
      { count: 6, faceIndex: 7, start: 3 }
    ])
    expect(Array.from(merged.triangleFaceIndices)).toEqual([2, 7, 7])
  })

  it('rejects a primitive without an exact topology mapping', () => {
    expect(() =>
      mergeRenderScene(
        [
          {
            primitive_id: 'face-99',
            triangles: [[0, 1, 2]],
            vertices: [
              [0, 0, 0],
              [1, 0, 0],
              [0, 1, 0]
            ]
          }
        ],
        []
      )
    ).toThrow('没有对应的拓扑面')
  })

  it('rejects an index outside the primitive vertex buffer', () => {
    expect(() =>
      mergeRenderScene(
        [
          {
            primitive_id: 'face-2',
            triangles: [[0, 1, 3]],
            vertices: [
              [0, 0, 0],
              [1, 0, 0],
              [0, 1, 0]
            ]
          }
        ],
        topologyFaces
      )
    ).toThrow('越界的三角形索引')
  })

  it('uses triangle references when one scene primitive contains multiple faces', () => {
    const merged = mergeRenderScene(
      [
        {
          primitive_id: 'shared',
          triangles: [
            [0, 1, 2],
            [0, 2, 3]
          ],
          vertices: [
            [0, 0, 0],
            [1, 0, 0],
            [1, 1, 0],
            [0, 1, 0]
          ]
        }
      ],
      [
        {
          geometry_ref: { index: 4, kind: 'face' },
          triangle_refs: [{ primitive_id: 'shared', triangle_id: 1 }]
        },
        {
          geometry_ref: { index: 9, kind: 'face' },
          triangle_refs: [{ primitive_id: 'shared', triangle_id: 0 }]
        }
      ]
    )

    expect(Array.from(merged.indices)).toEqual([0, 1, 2, 0, 2, 3])
    expect(merged.groups).toEqual([
      { count: 3, faceIndex: 9, start: 0 },
      { count: 3, faceIndex: 4, start: 3 }
    ])
    expect(Array.from(merged.triangleFaceIndices)).toEqual([9, 4])
  })
})
