import { BufferAttribute, BufferGeometry, EdgesGeometry } from 'three'

import { mergeRenderScene, type PreparedScene, type SceneDocument, type TopologyDocument } from './dfm-viewer-geometry'

/** Parse, validate and extract edges off the UI thread. Transfer contiguous
 * buffers instead of cloning every vertex, triangle and topology reference. */
export function prepareScene(scene: SceneDocument, topology: TopologyDocument): PreparedScene {
  if (scene.schema_version !== 2 || topology.schema_version !== 2) {
    throw new Error('不支持的共享几何工件协议')
  }
  const mesh = mergeRenderScene(scene.primitives, topology.faces)
  const geometry = new BufferGeometry()
  geometry.setAttribute('position', new BufferAttribute(mesh.positions, 3))
  geometry.setIndex(new BufferAttribute(mesh.indices, 1))
  const edges = new EdgesGeometry(geometry, 24)
  const outline = edges.getAttribute('position').array as Float32Array
  edges.dispose()
  geometry.dispose()

  const ranges: PreparedScene['ranges'] = new Map()
  const triangles = new Uint32Array(mesh.indices.length)
  let cursor = 0
  let base = 0
  for (const primitive of scene.primitives) {
    ranges.set(primitive.primitive_id, { start: cursor, count: primitive.triangles.length })
    for (const [a, b, c] of primitive.triangles) {
      triangles[cursor++] = a + base
      triangles[cursor++] = b + base
      triangles[cursor++] = c + base
    }
    base += primitive.vertices.length
  }

  return {
    render_mesh_snapshot: scene.render_mesh_snapshot,
    topologySnapshotId: topology.topology_snapshot?.topology_snapshot_id,
    // The merged mesh now owns triangle-to-face lookup.
    faces: topology.faces.map(({ geometry_ref }) => ({ geometry_ref, triangle_refs: [] })),
    edges: (topology.edges ?? []).map(({ geometry_ref, adjacent_face_indices }) => ({ geometry_ref, adjacent_face_indices })),
    mesh, outline, ranges, triangles
  }
}
