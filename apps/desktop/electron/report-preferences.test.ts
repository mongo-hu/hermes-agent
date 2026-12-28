import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { pathToFileURL } from 'node:url'
import { runInNewContext } from 'node:vm'

import type { WebContents, WebContentsView } from 'electron'
import { transformSync } from 'esbuild'

import { previewPreferences } from './report-preferences'

const page = path.resolve('dfm-report-preferences.html')
const theme = 'dfm-report-theme'
const help = 'dfm-report-hide-print-help'
const print = 'dfm-report-print-dark'

function preferences(items: Record<string, string>, wrongLocation = false, fault?: {
  load?: () => Promise<void>
  execute?: (script: string) => Promise<void> | undefined
  closed?: () => void
  timeoutMs?: number
}) {
  const storage = {
    getItem(key: string) { return items[key] ?? null },
    setItem(key: string, value: string) { items[key] = value }
  }
  const open = previewPreferences(() => {
    const wc = Object.assign(new EventEmitter(), {
      async loadFile(file: string) { assert.equal(file, page); await fault?.load?.() },
      getURL: () => pathToFileURL(wrongLocation ? 'other.html' : page).href,
      setWindowOpenHandler() {},
      isDestroyed: () => false,
      close() { wc.emit('destroyed'); fault?.closed?.() },
      executeJavaScript: (script: string) => fault?.execute?.(script) ?? runInNewContext(script, { localStorage: storage })
    })
    return { webContents: wc } as unknown as WebContentsView
  }, page, fault?.timeoutMs)
  return async (file: string) => {
    const session = open(file)
    const ipc = new EventEmitter()
    const mainFrame = {}
    const guest = Object.assign(new EventEmitter(), { ipc, mainFrame })
    session.attach(guest as unknown as WebContents)
    await session.refresh()
    return {
      refresh: session.refresh,
      read(frame = mainFrame) {
        const event = { senderFrame: frame, returnValue: {} }
        ipc.emit('dfm:report-preferences', event)
        return { ...event.returnValue }
      },
      write(changes: Record<string, string>, frame = mainFrame) {
        ipc.emit('dfm:report-preferences-changed', { senderFrame: frame }, changes)
      },
      close() { guest.emit('destroyed') }
    }
  }
}

test('a fresh report can restore only its own legacy theme and shared print options', async () => {
  const values = {
    [theme + ':/one.html']: 'dark', [theme + ':/two.html']: 'light',
    [print]: 'true', [help]: 'false', unrelated: 'private'
  }
  const open = preferences(values)
  const first = await open('/one.html')
  assert.deepEqual(first.read(), { [theme + ':/one.html']: 'dark', [print]: 'true', [help]: 'false' })
  assert.deepEqual(first.read({}), {})
  first.write({ [theme]: 'light' }, {})
  first.write({ [theme]: 'dark', [help]: 'true', [print]: 'no', unrelated: 'changed', [theme + ':/two.html']: 'dark' })
  const second = await open('/two.html')
  assert.deepEqual(second.read(), {
    [theme]: 'dark', [theme + ':/two.html']: 'light', [print]: 'true', [help]: 'true'
  })
  assert.equal(values.unrelated, 'private')
  second.write({ [theme]: 'light' })
  first.write({ [print]: 'false' })
  const third = await open('/three.html')
  assert.deepEqual(third.read(), { [theme]: 'light', [print]: 'false', [help]: 'true' })
  first.close()
  second.close()
  third.close()
})

test('unavailable preference storage falls back to standalone report defaults', async () => {
  const values = { [theme]: 'dark' }
  const open = preferences(values, true)
  const guest = await open('/one.html')
  assert.deepEqual(guest.read(), {})
  guest.write({ [theme]: 'light' })
  const other = await open('/two.html')
  assert.deepEqual(other.read(), {})
  assert.equal(values[theme], 'dark')
  guest.close()
  other.close()
})

test('reloading an existing guest picks up a different window’s changes and legacy deletions', async () => {
  const values: Record<string, string> = { [theme + ':/first.html']: 'dark' }
  let closed = 0
  const open = preferences(values, false, { closed() { closed++ } })
  const a = await open('/first.html')
  const b = await open('/other.html')
  b.write({ [theme]: 'light', [help]: 'true', [print]: 'true', [theme + ':/other.html']: 'dark' })
  await a.refresh()
  assert.deepEqual(a.read(), { [theme + ':/first.html']: 'dark', [theme]: 'light', [help]: 'true', [print]: 'true' })
  b.close()
  assert.equal(closed, 0)
  delete values[theme]
  await a.refresh()
  assert.deepEqual(a.read(), { [theme + ':/first.html']: 'dark', [help]: 'true', [print]: 'true' })
  a.close()
  assert.equal(closed, 1)
})

for (const stage of ['load', 'read', 'write']) {
  test('a stalled ' + stage + ' cannot block the report or later readers', { timeout: 2000 }, async () => {
    const values: Record<string, string> = { [theme]: 'light' }
    let stuck = true
    let closed = 0
    const blocked = new Promise<void>(() => {})
    const open = preferences(values, false, {
      timeoutMs: 35,
      load: () => stuck && stage === 'load' ? blocked : Promise.resolve(),
      execute: script => {
        if (stuck && stage === 'read' && script.includes('getItem')) return blocked
        if (stuck && stage === 'write' && script.includes('setItem')) return blocked
      },
      closed() { closed++ }
    })
    const a = await open('/one.html')
    if (stage === 'write') {
      a.write({ [theme]: 'dark' })
      assert.equal(a.read()[theme], 'dark')
      await new Promise(resolve => setTimeout(resolve, 65))
    } else {
      assert.deepEqual(a.read(), {})
    }
    assert.equal(closed, 1)
    stuck = false
    const b = await open('/two.html')
    assert.deepEqual(b.read(), { [theme]: 'light' })
    a.close()
    b.close()
    assert.equal(closed, 2)
  })
}

test('closing the last guest does not cancel its final in-flight write', async () => {
  const values: Record<string, string> = {}
  let closed = 0
  const open = preferences(values, false, { closed() { closed++ } })
  const guest = await open('/one.html')
  guest.write({ [print]: 'true', [help]: 'true' })
  guest.close()
  assert.equal(closed, 0)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(closed, 1)
  assert.deepEqual(values, { [print]: 'true', [help]: 'true' })
})

test('explicit theme reselection wins over another window without replaying unrelated preferences', () => {
  const source = readFileSync(new URL('./report-preload.ts', import.meta.url), 'utf8')
  const { code } = transformSync(source, { loader: 'ts', format: 'cjs' })
  const shared = { [theme]: 'light', [print]: 'true', [help]: 'false', [theme + ':/one.html']: 'dark' }
  const writes: Record<string, string>[] = []
  function windowForReport() {
    const events = new EventEmitter()
    const items = new Map<string, string>()
    const ipcRenderer = {
      sendSync: () => ({ ...shared }),
      send(channel: string, values: Record<string, string>) {
        assert.equal(channel, 'dfm:report-preferences-changed')
        writes.push({ ...values })
        Object.assign(shared, values)
      }
    }
    runInNewContext(code, {
      process: { isMainFrame: true },
      location: { pathname: '/one.html', protocol: 'file:' },
      window: { addEventListener: events.on.bind(events) },
      localStorage: {
        getItem: key => items.get(key) ?? null,
        setItem: (key, value) => items.set(key, value),
        removeItem: key => items.delete(key)
      },
      require(name: string) {
        assert.equal(name, 'electron')
        return { ipcRenderer }
      }
    })
    return {
      click(choice?: string) {
        if (choice) items.set(theme, choice)
        const target = { closest: selector => selector === '#themeSeg [data-t]' && choice
          ? { getAttribute: () => choice } : null }
        events.emit('click', { type: 'click', target })
      },
      leave() { events.emit('pagehide', { type: 'pagehide' }) }
    }
  }
  const first = windowForReport()
  const second = windowForReport()
  second.click('dark')
  shared[print] = 'false'
  first.click()
  assert.deepEqual(writes, [{ [theme]: 'dark' }])
  first.click('light')
  second.leave()
  assert.deepEqual(writes, [{ [theme]: 'dark' }, { [theme]: 'light' }])
  assert.equal(shared[theme], 'light')
  assert.equal(shared[theme + ':/one.html'], 'dark')
  assert.equal(shared[print], 'false')
})
