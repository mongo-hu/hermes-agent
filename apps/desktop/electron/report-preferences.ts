import { pathToFileURL } from 'node:url'

import type { WebContents, WebContentsView } from 'electron'

const theme = 'dfm-report-theme'
const printKeys = ['dfm-report-hide-print-help', 'dfm-report-print-dark']

// File previews share a persisted storage origin. Keep it out of the report
// session, transferring only these values (including the legacy per-file theme).
function allowed(data: unknown, pathname: string) {
  const result: Record<string, string> = {}
  if (!data || typeof data !== 'object') return result
  for (const key of [theme, theme + ':' + pathname, ...printKeys]) {
    const value = data[key]
    const choices = printKeys.includes(key) ? ['true', 'false'] : ['dark', 'light']
    if (choices.includes(value)) result[key] = value
  }
  return result
}

export function previewPreferences(create: () => WebContentsView, page: string, timeoutMs = 1500) {
  const file = pathToFileURL(page).href
  let store: { view: WebContentsView; loaded: Promise<void> } | undefined
  let readers = 0
  let operations = 0

  function open() {
    const view = create()
    const wc = view.webContents
    wc.setWindowOpenHandler(() => ({ action: 'deny' }))
    wc.on('will-frame-navigate', event => event.preventDefault())
    wc.once('destroyed', () => {
      if (store?.view === view) store = undefined
    })
    return { view, loaded: Promise.resolve().then(() => wc.loadFile(page)) }
  }

  function retire(view: WebContentsView) {
    if (store?.view !== view) return
    store = undefined
    if (!view.webContents.isDestroyed()) view.webContents.close()
  }

  function release() {
    if (store && !readers && !operations) retire(store.view)
  }

  // All scripts are synchronous and dispatched to the same renderer in order.
  // Include its initial load in the deadline. Never queue a new read behind
  // an unresponsive write, and never reuse a timed-out renderer.
  async function run(script: string) {
    const { view, loaded } = store ??= open()
    const wc = view.webContents
    operations++
    let timer: ReturnType<typeof setTimeout> | undefined
    try {
      return await Promise.race([
        loaded.then(() => {
          if (store?.view !== view || wc.isDestroyed() || wc.getURL() !== file) {
            throw new Error('Unexpected preferences origin')
          }
          return wc.executeJavaScript(script)
        }),
        new Promise<never>((_, reject) => {
          timer = setTimeout(() => reject(new Error('Report preferences unavailable')), timeoutMs)
        })
      ])
    } catch (error) {
      retire(view)
      throw error
    } finally {
      clearTimeout(timer)
      operations--
      release()
    }
  }

  return (pathname: string) => {
    let snapshot: Record<string, string> = {}
    const keys = JSON.stringify([theme, theme + ':' + pathname, ...printKeys])
    let revision = 0
    return {
      async refresh() {
        // Reload, including a file watcher refresh, must see changes made by
        // a different window. A late read cannot undo a more recent change.
        const token = ++revision
        try {
          const data = await run('Object.fromEntries(' + keys + '.map(k => [k, localStorage.getItem(k)]))')
          if (token === revision) snapshot = allowed(data, pathname)
        } catch {
          // Restore the last known values, or the standalone report defaults.
        }
      },
      attach(guest: WebContents) {
        readers++
        guest.once('destroyed', () => {
          readers--
          release()
        })
        guest.ipc.on('dfm:report-preferences', event => {
          event.returnValue = event.senderFrame === guest.mainFrame ? snapshot : {}
        })
        guest.ipc.on('dfm:report-preferences-changed', (event, changes) => {
          if (event.senderFrame !== guest.mainFrame) return
          const delta = allowed(changes, pathname)
          if (!Object.keys(delta).length) return
          revision++
          Object.assign(snapshot, delta)
          const entries = JSON.stringify(Object.entries(delta))
          void run('for (const [k,v] of ' + entries + ') localStorage.setItem(k,v)').catch(() => {})
        })
      }
    }
  }
}
