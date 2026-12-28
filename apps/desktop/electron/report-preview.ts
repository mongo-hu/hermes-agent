import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

import type { App, Session } from 'electron'

import { resolveReadableFileForIpc } from './hardening'
import { WINDOWS_LONG_PATH_THRESHOLD } from './preview-file-protocol'
import type { previewPreferences } from './report-preferences'

// A guest gets one private, in-memory partition. Only the host can designate the
// report. A later navigation or a request from the page cannot change that grant.
function reportAccess(src: string) {
  const url = new URL(src)
  const name = fileURLToPath(url)
  if (url.host || url.search || url.hash || /^[\\/]{2}/.test(name) || !/\.html?$/i.test(name)) {
    throw new Error('Expected a local HTML report')
  }
  let original: string | undefined
  return {
    long: process.platform === 'win32' && name.length >= WINDOWS_LONG_PATH_THRESHOLD,
    async check(request: { url: string; method: string }) {
      if (request.method !== 'GET' || request.url !== url.href) throw new Error('Report access denied')
      const { realPath } = await resolveReadableFileForIpc(url.href, { purpose: 'Report preview' })
      original ??= realPath
      if (original !== realPath || !/\.html?$/i.test(realPath)) {
        throw new Error('Report path changed')
      }
      return realPath
    }
  }
}

export function guardReportPreviews(
  app: App,
  session: Pick<typeof import('electron').session, 'fromPartition'>,
  openPreferences: ReturnType<typeof previewPreferences>,
  preload: string
) {
  const reports = new WeakMap<Session, ReturnType<typeof openPreferences>>()
  app.on('web-contents-created', (_event, contents) => {
    const active = reports.get(contents.session)
    if (active) {
      active.attach(contents)
      contents.setWindowOpenHandler(() => ({ action: 'deny' }))
      contents.on('will-frame-navigate', event => event.preventDefault())
      return
    }
    contents.on('will-attach-webview', (event, preferences, params) => {
      const partition = preferences.partition || params.partition
      if (!partition?.startsWith('dfm-report-')) return
      try {
        const access = reportAccess(params.src)
        const isolated = session.fromPartition(partition, { cache: false })
        if (reports.has(isolated)) return event.preventDefault()
        const settings = openPreferences(new URL(params.src).pathname)
        reports.set(isolated, settings)
        preferences.preload = preload
        preferences.contextIsolation = true
        preferences.sandbox = true
        preferences.webSecurity = true
        preferences.nodeIntegration = false
        preferences.nodeIntegrationInWorker = false
        preferences.nodeIntegrationInSubFrames = false
        preferences.webviewTag = false
        isolated.setPermissionCheckHandler(() => false)
        isolated.setPermissionRequestHandler((_wc, _permission, callback) => callback(false))
        isolated.on('will-download', event => event.preventDefault())
        isolated.webRequest.onBeforeRequest((details, callback) => {
          if (details.resourceType !== 'mainFrame') return callback({ cancel: true })
          void Promise.all([access.check(details), settings.refresh()]).then(
            () => callback({}),
            () => callback({ cancel: true })
          )
        })
        // Leave the native file loader intact except for Windows MAX_PATH.
        if (access.long) {
          isolated.protocol.handle('file', async request => {
            try {
              const [data] = await Promise.all([access.check(request).then(file => readFile(file)), settings.refresh()])
              return new Response(data, {
                headers: { 'content-type': 'text/html; charset=utf-8', 'content-length': String(data.byteLength) }
              })
            } catch {
              return Response.error()
            }
          })
        }
      } catch {
        event.preventDefault()
      }
    })
  })
}
