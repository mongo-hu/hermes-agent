import { readFileSync } from 'node:fs'
import { parentPort, workerData } from 'node:worker_threads'

const data = JSON.parse(readFileSync(workerData.realPath, 'utf8'))
parentPort!.postMessage(workerData.validateViewer
  ? data?.contract_version === 'hermes.dfm.viewer/v2' &&
    typeof data.scene_path === 'string' && !!data.scene_path.trim() &&
    typeof data.topology_path === 'string' && !!data.topology_path.trim() &&
    Array.isArray(data.issues)
  : data)
