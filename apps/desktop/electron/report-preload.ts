import { ipcRenderer } from 'electron'

// No context bridge. Initialize the private storage from an in-memory snapshot
// before the inline script chooses its theme. Never run the desktop preload.
if (process.isMainFrame && location.protocol === 'file:') {
  const keys = [
    'dfm-report-theme',
    'dfm-report-theme:' + location.pathname,
    'dfm-report-print-dark',
    'dfm-report-hide-print-help'
  ]
  try {
    const previous: Record<string, string> = ipcRenderer.sendSync('dfm:report-preferences')
    for (const key of keys) {
      if (previous[key] === undefined) localStorage.removeItem(key)
      else localStorage.setItem(key, previous[key])
    }
    const save = (event?: Event) => {
      // Another report can change the shared theme without changing this
      // guest's snapshot. Clicking its active button is still an explicit choice.
      const selected = event?.type === 'click'
        ? (event.target as Element)?.closest?.('#themeSeg [data-t]')?.getAttribute('data-t')
        : null
      const delta: Record<string, string> = {}
      for (const key of keys) {
        const value = localStorage.getItem(key)
        const reselected = key === 'dfm-report-theme' && value === selected
        if (value !== null && (value !== previous[key] || reselected)) {
          delta[key] = previous[key] = value
        }
      }
      if (Object.keys(delta).length) ipcRenderer.send('dfm:report-preferences-changed', delta)
    }
    // The theme button writes synchronously. Print options are committed
    // asynchronously after the editor finishes flushing the current text.
    window.addEventListener('click', save)
    window.addEventListener('beforeprint', save)
    window.addEventListener('click', event => {
      if ((event.target as Element)?.closest?.('.report-print-help')) setTimeout(save, 0)
    }, true)
    window.addEventListener('pagehide', save)
  } catch {
    // A blocked storage origin must not prevent the report from opening.
  }
}
