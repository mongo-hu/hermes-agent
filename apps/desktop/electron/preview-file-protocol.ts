import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const PREVIEW_PARTITION = 'persist:hermes-preview'
// Chromium on Windows fails native file:// loads once the path reaches MAX_PATH (260 chars)
// with net::ERR_FILE_NOT_FOUND (-6). Node's libuv transparently uses extended-length paths,
// so intercept Windows paths at >=240 chars (keeping a safety margin) and stream via Node fs.
export const WINDOWS_LONG_PATH_THRESHOLD = 240

const PREVIEW_CONTENT_TYPES: Record<string, string> = {
  '.css': 'text/css; charset=utf-8',
  '.gif': 'image/gif',
  '.htm': 'text/html; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.jpeg': 'image/jpeg',
  '.jpg': 'image/jpeg',
  '.js': 'application/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.pdf': 'application/pdf',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.ttf': 'font/ttf',
  '.txt': 'text/plain; charset=utf-8',
  '.webp': 'image/webp',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2'
}

export function previewContentTypeForPath(filePath: string): string {
  const ext = path.extname(filePath || '').toLowerCase()

  return PREVIEW_CONTENT_TYPES[ext] || 'application/octet-stream'
}

export interface PreviewFileProtocolDeps {
  fallbackFetch: (url: string, init: { bypassCustomProtocolHandlers: true; headers?: Headers }) => Promise<Response>
  platform?: NodeJS.Platform
  readFile?: (filePath: string) => Promise<Buffer>
  resolveReadableFile: (rawUrl: string) => Promise<{ resolvedPath: string }>
  threshold?: number
}

export function createPreviewFileProtocolHandler(deps: PreviewFileProtocolDeps) {
  const platform = deps.platform ?? process.platform
  const threshold = deps.threshold ?? WINDOWS_LONG_PATH_THRESHOLD
  const readFile = deps.readFile ?? (filePath => fs.promises.readFile(filePath))

  return async function handlePreviewFileRequest(request: Request): Promise<Response> {
    let decodedPath = ''

    try {
      decodedPath = fileURLToPath(request.url)
    } catch {
      return deps.fallbackFetch(request.url, { bypassCustomProtocolHandlers: true, headers: request.headers })
    }

    if (platform !== 'win32' || decodedPath.length < threshold) {
      return deps.fallbackFetch(request.url, { bypassCustomProtocolHandlers: true, headers: request.headers })
    }

    let resolvedPath: string

    try {
      ;({ resolvedPath } = await deps.resolveReadableFile(request.url))
    } catch (error) {
      const code = error && typeof error === 'object' && 'code' in error ? String((error as { code?: unknown }).code) : ''

      if (code === 'sensitive-file') {
        return new Response('Access denied', { status: 403 })
      }

      return deps.fallbackFetch(request.url, { bypassCustomProtocolHandlers: true, headers: request.headers })
    }

    try {
      const data = await readFile(resolvedPath)

      return new Response(new Uint8Array(data), {
        status: 200,
        headers: {
          'content-length': String(data.byteLength),
          'content-type': previewContentTypeForPath(resolvedPath)
        }
      })
    } catch {
      return deps.fallbackFetch(request.url, { bypassCustomProtocolHandlers: true, headers: request.headers })
    }
  }
}
