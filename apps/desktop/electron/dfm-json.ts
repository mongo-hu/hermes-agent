import { createHash } from 'node:crypto'
import { open } from 'node:fs/promises'
import path from 'node:path'
import { Worker } from 'node:worker_threads'

import { resolveReadableFileForIpc } from './hardening'

const CHUNK_BYTES = 2 * 1024 * 1024

async function resolveJson(filePath: string, maxBytes?: number) {
  const file = await resolveReadableFileForIpc(filePath, { purpose: 'JSON artifact', maxBytes })
  if ([file.resolvedPath, file.realPath].some(name => path.extname(name).toLowerCase() !== '.json')) {
    throw new Error('JSON artifact path must end in .json')
  }

  return file
}

// Keep the existing single-value IPC contract for older renderers. Popout
// validation returns only a boolean, never a cloned multi-MB manifest.
export async function readJsonArtifact(filePath: string, validateViewer = false, maxBytes?: number) {
  const { realPath } = await resolveJson(filePath, maxBytes)
  return new Promise<unknown>((resolve, reject) => {
    const worker = new Worker(new URL('./dfm-json-reader.cjs', import.meta.url), {
      workerData: { realPath, validateViewer }
    })
    worker.once('message', resolve)
    worker.once('error', reject)
    worker.once('exit', () => reject(new Error('JSON reader exited without a result')))
  })
}

// No per-renderer file handles or read-ahead. A superseded load can stop at
// any chunk. The opaque revision also recognizes aliases via ../ references.
export async function readJsonChunk(filePath: string, offset: number | null) {
  const { realPath, stat } = await resolveJson(filePath)
  if (offset !== null && (!Number.isSafeInteger(offset) || offset < 0 || offset > stat.size)) {
    throw new Error('Invalid JSON artifact offset')
  }

  const file = await open(realPath, 'r')
  try {
    const info = await file.stat({ bigint: true })
    if (!info.isFile() || info.size !== BigInt(stat.size) || Number(info.ino) !== stat.ino || Number(info.dev) !== stat.dev) {
      throw new Error('JSON artifact changed while opening')
    }
    const revision = createHash('sha256')
      .update([realPath, info.dev, info.ino, info.size, info.ctimeNs, info.mtimeNs].join('\0')).digest('hex')
    const bytes = new ArrayBuffer(offset === null ? 0 : Math.min(CHUNK_BYTES, stat.size - offset))
    if (offset !== null && bytes.byteLength) {
      const { bytesRead } = await file.read(new Uint8Array(bytes), 0, bytes.byteLength, offset)
      const end = await file.stat({ bigint: true })
      if (bytesRead !== bytes.byteLength || info.ctimeNs !== end.ctimeNs || info.mtimeNs !== end.mtimeNs || info.size !== end.size) {
        throw new Error('JSON artifact changed while reading')
      }
    }

    return { bytes, size: stat.size, revision }
  } finally {
    await file.close()
  }
}
