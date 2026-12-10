import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { pathToFileURL } from 'node:url'

import { resolveReadableFileForIpc } from './hardening'
import {
  createPreviewFileProtocolHandler,
  previewContentTypeForPath,
  WINDOWS_LONG_PATH_THRESHOLD
} from './preview-file-protocol'

test('previewContentTypeForPath returns UTF-8 HTML MIME type for reports', () => {
  assert.equal(previewContentTypeForPath('D:/reports/report.html'), 'text/html; charset=utf-8')
  assert.equal(previewContentTypeForPath('D:/reports/style.CSS'), 'text/css; charset=utf-8')
  assert.equal(previewContentTypeForPath('D:/reports/unknown.bin'), 'application/octet-stream')
})

test('long Windows file:// report paths (>260 chars) are served via Node fs instead of Chromium MAX_PATH loader', async () => {
  const baseTmp = fs.mkdtempSync(path.join(os.tmpdir(), 'hermes-longpath-'))

  try {
    // Build a real file on disk whose path exceeds Windows MAX_PATH (260 chars).
    const deepDir = path.join(
      baseTmp,
      'segment_' + 'a'.repeat(55),
      'segment_' + 'b'.repeat(55),
      'segment_' + 'c'.repeat(55),
      'segment_' + 'd'.repeat(55)
    )
    fs.mkdirSync(deepDir, { recursive: true })
    const reportPath = path.join(deepDir, 'report.html')
    const html = '<!doctype html><html><body><h1>DFM 报告</h1></body></html>'
    fs.writeFileSync(reportPath, html, 'utf-8')
    assert.ok(reportPath.length > 260, `Expected >260 char path, got ${reportPath.length}`)

    let fallbackCalls = 0
    const handler = createPreviewFileProtocolHandler({
      platform: 'win32',
      threshold: WINDOWS_LONG_PATH_THRESHOLD,
      resolveReadableFile: url => resolveReadableFileForIpc(url, { purpose: 'Preview file' }),
      fallbackFetch: async () => {
        fallbackCalls += 1

        return new Response('fallback', { status: 200 })
      }
    })

    const response = await handler(new Request(pathToFileURL(reportPath).toString()))

    assert.equal(fallbackCalls, 0)
    assert.equal(response.status, 200)
    assert.equal(response.headers.get('content-type'), 'text/html; charset=utf-8')
    assert.equal(await response.text(), html)
  } finally {
    fs.rmSync(baseTmp, { recursive: true, force: true })
  }
})

test('short Windows paths delegate to native Chromium file:// loader with zero overhead', async () => {
  let fallbackUrl = ''
  const handler = createPreviewFileProtocolHandler({
    platform: 'win32',
    threshold: WINDOWS_LONG_PATH_THRESHOLD,
    resolveReadableFile: async () => {
      throw new Error('should not be called for short paths')
    },
    fallbackFetch: async url => {
      fallbackUrl = url

      return new Response('native', { status: 200 })
    }
  })

  const shortUrl = 'file:///D:/reports/report.html'
  const response = await handler(new Request(shortUrl))

  assert.equal(fallbackUrl, shortUrl)
  assert.equal(await response.text(), 'native')
})

test('blocked sensitive files on long paths return 403 and never fall back to Chromium', async () => {
  let fallbackCalls = 0
  const handler = createPreviewFileProtocolHandler({
    platform: 'win32',
    threshold: 10,
    resolveReadableFile: async () => {
      const err = new Error('blocked') as Error & { code: string }
      err.code = 'sensitive-file'
      throw err
    },
    fallbackFetch: async () => {
      fallbackCalls += 1

      return new Response('native', { status: 200 })
    }
  })

  const response = await handler(new Request('file:///D:/a/b/c/.env'))

  assert.equal(fallbackCalls, 0)
  assert.equal(response.status, 403)
})

test('missing long-path file delegates to fallback so Chromium emits ERR_FILE_NOT_FOUND', async () => {
  let fallbackCalls = 0
  const handler = createPreviewFileProtocolHandler({
    platform: 'win32',
    threshold: 10,
    resolveReadableFile: url => resolveReadableFileForIpc(url, { purpose: 'Preview file' }),
    fallbackFetch: async () => {
      fallbackCalls += 1

      return new Response('missing', { status: 404 })
    }
  })

  const response = await handler(new Request('file:///D:/definitely-missing-dir-12345/report.html'))

  assert.equal(fallbackCalls, 1)
  assert.equal(response.status, 404)
})
