export interface GeometryReference {
  entity_id?: string
  input_sha256?: string
  topology_snapshot_id?: string
  index: number
  kind: 'edge' | 'face' | 'solid' | 'vertex'
}

export interface RenderPrimitive {
  primitive_id: string
  triangles: number[][]
  vertices: number[][]
}

export interface SceneDocument {
  schema_version: 2
  render_mesh_snapshot: { render_mesh_snapshot_id?: string; triangle_count: number }
  primitives: RenderPrimitive[]
}

export interface TopologyDocument {
  schema_version: 2
  topology_snapshot?: { topology_snapshot_id?: string }
  faces: TopologyFace[]
  edges?: TopologyEdge[]
}

export interface PreparedScene {
  render_mesh_snapshot: SceneDocument['render_mesh_snapshot']
  topologySnapshotId?: string
  faces: TopologyFace[]
  edges: TopologyEdge[]
  mesh: MergedFaceMeshData
  outline: Float32Array
  // Original primitive indices are independent of face-group draw order.
  triangles: Uint32Array
  ranges: Map<string, { start: number; count: number }>
}

export interface RenderTriangleReference {
  primitive_id: string
  render_mesh_snapshot_id?: string
  triangle_id: number
}

export interface TopologyFace {
  geometry_ref: GeometryReference
  triangle_refs: { primitive_id: string; triangle_id: number }[]
}

export interface TopologyEdge {
  geometry_ref: GeometryReference
  adjacent_face_indices: number[]
}

/** Boundary location is deliberately coarse: render adjacent faces, never edge IDs as face IDs. */
export function resolveReviewDisplayRefs(
  refs: GeometryReference[],
  faces: TopologyFace[],
  edges: TopologyEdge[]
): GeometryReference[] {
  const edgeByIndex = new Map(edges.map(edge => [edge.geometry_ref.index, edge]))
  const faceByIndex = new Map(faces.map(face => [face.geometry_ref.index, face.geometry_ref]))
  const result = refs.flatMap(ref => {
    if (ref.kind === 'face') {
      const face = faceByIndex.get(ref.index)
      return face && face.input_sha256 === ref.input_sha256 && face.topology_snapshot_id === ref.topology_snapshot_id
        ? [face]
        : []
    }
    if (ref.kind !== 'edge') {
      return []
    }

    const edge = edgeByIndex.get(ref.index)

    if (
      !edge ||
      edge.geometry_ref.input_sha256 !== ref.input_sha256 ||
      edge.geometry_ref.topology_snapshot_id !== ref.topology_snapshot_id
    ) {
      return []
    }

    return edge.adjacent_face_indices.flatMap(index => (faceByIndex.get(index) ? [faceByIndex.get(index)!] : []))
  })

  return Array.from(new Map(result.map(ref => [JSON.stringify(ref), ref])).values())
}

export interface MergedFaceGroup {
  count: number
  faceIndex: number
  start: number
}

export interface MergedFaceMeshData {
  groups: MergedFaceGroup[]
  indices: Uint32Array
  positions: Float32Array
  triangleFaceIndices: Uint32Array
}

const MAX_UINT32 = 0xffffffff
const MAX_FLOAT32 = 3.4028234663852886e38

/** Resolve only topology identities that the shared scene/map contract can render. */
export function resolveGeometryRefFaceIndices(refs: GeometryReference[] | undefined): Set<number> {
  return new Set(refs?.filter(ref => ref.kind === 'face').map(ref => ref.index) ?? [])
}

/** Convert exact failed-patch references to an overlay on the same render snapshot. */
export function resolveTriangleRefPositions(
  source: RenderPrimitive[] | PreparedScene,
  refs: RenderTriangleReference[] | undefined,
  snapshotId?: string
): Float32Array {
  const primitiveById = Array.isArray(source) ? new Map(source.map(primitive => [primitive.primitive_id, primitive])) : null
  const seen = new Set<string>()
  const positions: number[] = []

  for (const ref of refs ?? []) {
    if (snapshotId && ref.render_mesh_snapshot_id && ref.render_mesh_snapshot_id !== snapshotId) {
      continue
    }

    const key = `${ref.primitive_id}:${ref.triangle_id}`

    if (seen.has(key)) {
      continue
    }

    if (!Array.isArray(source)) {
      const range = source.ranges.get(ref.primitive_id)
      if (!range || !Number.isInteger(ref.triangle_id) || ref.triangle_id < 0 || ref.triangle_id >= range.count) {continue}
      seen.add(key)
      const start = range.start + ref.triangle_id * 3
      for (let i = start; i < start + 3; i++) {
        const offset = source.triangles[i] * 3
        positions.push(source.mesh.positions[offset], source.mesh.positions[offset + 1], source.mesh.positions[offset + 2])
      }
      continue
    }

    const primitive = primitiveById!.get(ref.primitive_id)
    const triangle = primitive?.triangles[ref.triangle_id]

    if (!triangle || triangle.length !== 3) {
      continue
    }

    const vertices = triangle.map(index => primitive?.vertices[index])

    if (vertices.some(vertex => !vertex || vertex.length !== 3 || vertex.some(value => !Number.isFinite(value)))) {
      continue
    }

    seen.add(key)

    for (const vertex of vertices) {
      positions.push(...vertex!)
    }
  }

  return new Float32Array(positions)
}

function validatePrimitive(primitive: RenderPrimitive, seen: Set<string>): void {
  if (!primitive.primitive_id || seen.has(primitive.primitive_id)) {
    throw new Error(`无效或重复的渲染图元：${primitive.primitive_id || 'unknown'}`)
  }

  seen.add(primitive.primitive_id)

  if (!Array.isArray(primitive.vertices) || primitive.vertices.length < 3) {
    throw new Error(`渲染图元 ${primitive.primitive_id} 的顶点数据无效`)
  }

  for (const vertex of primitive.vertices) {
    if (
      !Array.isArray(vertex) ||
      vertex.length !== 3 ||
      vertex.some(value => !Number.isFinite(value) || Math.abs(value) > MAX_FLOAT32)
    ) {
      throw new Error(`渲染图元 ${primitive.primitive_id} 包含无法渲染的坐标`)
    }
  }

  if (!Array.isArray(primitive.triangles) || primitive.triangles.length === 0) {
    throw new Error(`渲染图元 ${primitive.primitive_id} 的三角形索引无效`)
  }

  for (const triangle of primitive.triangles) {
    if (
      !Array.isArray(triangle) ||
      triangle.length !== 3 ||
      triangle.some(index => !Number.isInteger(index) || index < 0 || index >= primitive.vertices.length)
    ) {
      throw new Error(`渲染图元 ${primitive.primitive_id} 包含越界的三角形索引`)
    }
  }
}

/** Merge RenderScene Schema 2 primitives using TopologyMap Schema 2 face identity. */
export function mergeRenderScene(primitives: RenderPrimitive[], topologyFaces: TopologyFace[]): MergedFaceMeshData {
  if (primitives.length === 0) {
    throw new Error('共享渲染场景中没有可显示的图元')
  }

  const seen = new Set<string>()
  const primitiveById = new Map<string, RenderPrimitive>()
  const faceIndicesByPrimitive = new Map<string, number[]>()
  let positionCount = 0
  let indexCount = 0

  for (const primitive of primitives) {
    validatePrimitive(primitive, seen)
    primitiveById.set(primitive.primitive_id, primitive)
    faceIndicesByPrimitive.set(primitive.primitive_id, new Array(primitive.triangles.length).fill(0))
    positionCount += primitive.vertices.length * 3
    indexCount += primitive.triangles.length * 3
  }

  if (!Number.isSafeInteger(positionCount) || !Number.isSafeInteger(indexCount)) {
    throw new Error('共享渲染场景过大，无法安全渲染')
  }

  for (const face of topologyFaces) {
    const faceIndex = face.geometry_ref?.index

    if (
      face.geometry_ref?.kind !== 'face' ||
      !Number.isInteger(faceIndex) ||
      faceIndex <= 0 ||
      faceIndex > MAX_UINT32
    ) {
      throw new Error('拓扑映射包含无效的面标识')
    }

    for (const ref of face.triangle_refs ?? []) {
      const primitive = primitiveById.get(ref.primitive_id)
      const mappedFaces = faceIndicesByPrimitive.get(ref.primitive_id)

      if (!primitive || !mappedFaces) {
        throw new Error(`面 #${faceIndex} 引用了不存在的渲染图元 ${ref.primitive_id || 'unknown'}`)
      }

      if (!Number.isInteger(ref.triangle_id) || ref.triangle_id < 0 || ref.triangle_id >= primitive.triangles.length) {
        throw new Error(`面 #${faceIndex} 包含越界的三角形引用`)
      }

      if (mappedFaces[ref.triangle_id] !== 0) {
        throw new Error(`渲染图元 ${ref.primitive_id} 的三角形 #${ref.triangle_id} 被重复映射`)
      }

      mappedFaces[ref.triangle_id] = faceIndex
    }
  }

  const positions = new Float32Array(positionCount)
  const indices = new Uint32Array(indexCount)
  const triangleFaceIndices = new Uint32Array(indexCount / 3)
  const groups: MergedFaceGroup[] = []
  let positionOffset = 0
  let vertexOffset = 0
  const indicesByFace = new Map<number, number[]>()

  for (const primitive of primitives) {
    const flattenedVertices = primitive.vertices.flat()
    const mappedFaces = faceIndicesByPrimitive.get(primitive.primitive_id)!
    positions.set(flattenedVertices, positionOffset)

    primitive.triangles.forEach((triangle, triangleIndex) => {
      const faceIndex = mappedFaces[triangleIndex]

      if (faceIndex === 0) {
        throw new Error(`渲染图元 ${primitive.primitive_id} 的三角形 #${triangleIndex} 没有对应的拓扑面`)
      }

      const faceIndices = indicesByFace.get(faceIndex) ?? []
      faceIndices.push(...triangle.map(index => index + vertexOffset))
      indicesByFace.set(faceIndex, faceIndices)
    })

    positionOffset += flattenedVertices.length
    vertexOffset += primitive.vertices.length
  }

  let indexOffset = 0
  let triangleOffset = 0

  for (const [faceIndex, faceIndices] of indicesByFace) {
    indices.set(faceIndices, indexOffset)
    const triangleCount = faceIndices.length / 3
    triangleFaceIndices.fill(faceIndex, triangleOffset, triangleOffset + triangleCount)
    groups.push({ count: faceIndices.length, faceIndex, start: indexOffset })

    indexOffset += faceIndices.length
    triangleOffset += triangleCount
  }

  return { groups, indices, positions, triangleFaceIndices }
}
