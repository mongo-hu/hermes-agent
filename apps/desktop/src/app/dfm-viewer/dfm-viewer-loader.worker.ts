import { prepareScene } from './dfm-prepare-scene'
import type { SceneDocument } from './dfm-viewer-geometry'

let scene: SceneDocument
let decoder = new TextDecoder()
let text = ''
self.onmessage = ({ data }: MessageEvent<{ kind: 'manifest' | 'scene' | 'topology'; bytes: ArrayBuffer; last: boolean }>) => {
  try {
    text += decoder.decode(data.bytes, { stream: !data.last })
    if (!data.last) {
      self.postMessage({ value: null })

      return
    }
    const value = JSON.parse(text)
    text = ''
    decoder = new TextDecoder()
    if (data.kind === 'manifest') {
      self.postMessage({ value })
    } else if (data.kind === 'scene') {
      scene = value
      self.postMessage({ value: null })
    } else {
      const prepared = prepareScene(scene, value)
      const { positions, indices, triangleFaceIndices } = prepared.mesh
      self.postMessage({ value: prepared }, {
        transfer: [positions, indices, triangleFaceIndices, prepared.triangles, prepared.outline].map(buffer => buffer.buffer)
      })
    }
  } catch (error) {
    self.postMessage({ error: error instanceof Error ? error.message : String(error) })
  }
}
