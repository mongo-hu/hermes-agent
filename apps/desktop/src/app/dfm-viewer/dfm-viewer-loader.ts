import { prepareScene } from './dfm-prepare-scene'
import type { PreparedScene, SceneDocument, TopologyDocument } from './dfm-viewer-geometry'
import ViewerWorker from './dfm-viewer-loader.worker?worker&inline'

interface Manifest {
  contract_version: string
  project_id?: string
  input_sha256?: string
  render_mesh_snapshot_id?: string
  topology_snapshot_id?: string
  scene_path: string
  topology_path: string
}

export interface LoadedGeometry {
  revision: string | null
  scene: PreparedScene
}

// Older preloads expose only whole-document reads, without a file identity.
async function legacyRead<T>(path: string): Promise<T> {
  const bridge = window.hermesDesktop
  if (bridge.readJsonFile) {return await bridge.readJsonFile(path) as T}

  return JSON.parse((await bridge.readFileText(path)).text) as T
}

export async function loadViewer<T extends Manifest>(
  manifestPath: string, projectId: string | undefined, previous: LoadedGeometry | null, signal: AbortSignal
) {
  const chunk = window.hermesDesktop.readJsonChunk
  let worker: Worker | undefined
  const stop = () => worker?.terminate()
  signal.addEventListener('abort', stop)
  // At most one chunk requested at a time. The worker keeps raw scene data
  // until topology arrives, then transfers only the render buffers and face IDs.
  async function read<R>(path: string, kind: 'manifest' | 'scene' | 'topology', revision?: string): Promise<R> {
    if (!chunk) {return legacyRead<R>(path)}
    let offset = 0
    while (true) {
      signal.throwIfAborted()
      const part = await chunk(path, offset)
      signal.throwIfAborted()
      revision ??= part.revision
      if (revision !== part.revision || !part.bytes.byteLength || offset + part.bytes.byteLength > part.size) {
        throw new Error('三维工件已更改或为空，请刷新后重试。')
      }
      offset += part.bytes.byteLength
      const last = offset === part.size
      const parser = worker ??= new ViewerWorker()
      const value = await new Promise<R>((resolve, reject) => {
        const abort = () => reject(signal.reason)
        signal.addEventListener('abort', abort, { once: true })
        parser.onerror = event => reject(new Error(event.message))
        parser.onmessage = ({ data }) => {
          signal.removeEventListener('abort', abort)
          if (data.error) {reject(new Error(data.error))}
          else {resolve(data.value)}
        }
        parser.postMessage({ kind, bytes: part.bytes, last }, [part.bytes])
      })
      if (last) {return value}
    }
  }

  try {
    const manifest = await read<T>(manifestPath, 'manifest')
    signal.throwIfAborted()
    if (manifest.contract_version !== 'hermes.dfm.viewer/v2') {throw new Error('不支持的 DFM 查看器协议')}
    if (manifest.project_id && (!/^dfm_[a-f0-9]{12,32}$/.test(manifest.project_id) ||
        (projectId && projectId !== manifest.project_id))) {
      throw new Error('DFM 项目身份不一致，请重新打开对应项目。')
    }

    const base = manifestPath.slice(0, Math.max(manifestPath.lastIndexOf('/'), manifestPath.lastIndexOf('\\')) + 1)
    const scenePath = base + manifest.scene_path
    const topologyPath = base + manifest.topology_path
    const sceneInfo = await chunk?.(scenePath, null)
    const topologyInfo = await chunk?.(topologyPath, null)
    signal.throwIfAborted()
    const owner = manifest.project_id ?? projectId
    const revision = owner && sceneInfo && topologyInfo
      ? JSON.stringify([owner, manifest.input_sha256, sceneInfo.revision, topologyInfo.revision]) : null
    if (previous && revision && previous.revision === revision &&
        (!manifest.render_mesh_snapshot_id || manifest.render_mesh_snapshot_id === previous.scene.render_mesh_snapshot.render_mesh_snapshot_id) &&
        (!manifest.topology_snapshot_id || manifest.topology_snapshot_id === previous.scene.topologySnapshotId)) {
      return { manifest, geometry: previous }
    }
    let scene: PreparedScene
    if (chunk) {
      await read(scenePath, 'scene', sceneInfo?.revision)
      scene = await read<PreparedScene>(topologyPath, 'topology', topologyInfo?.revision)
    } else {
      const raw = await legacyRead<SceneDocument>(scenePath)
      signal.throwIfAborted()
      const topology = await legacyRead<TopologyDocument>(topologyPath)
      signal.throwIfAborted()
      scene = prepareScene(raw, topology)
    }

    return { manifest, geometry: { revision, scene } }
  } finally {
    signal.removeEventListener('abort', stop)
    stop()
  }
}
