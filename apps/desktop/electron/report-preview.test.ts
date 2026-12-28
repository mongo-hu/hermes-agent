import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { mkdir, mkdtemp, rmdir, unlink, writeFile } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { pathToFileURL } from 'node:url'

import type { App, Session } from 'electron'

import { guardReportPreviews } from './report-preview'

function host() {
  const app = new EventEmitter()
  const owner = new EventEmitter()
  let gate, handler, permission, popup
  let refreshes = 0
  const isolated = Object.assign(new EventEmitter(), {
    webRequest: { onBeforeRequest(fn) { gate = fn } },
    protocol: { handle(scheme, fn) { assert.equal(scheme, 'file'); handler = fn } },
    setPermissionCheckHandler(fn) { permission = fn },
    setPermissionRequestHandler() {}
  })
  guardReportPreviews(
    app as unknown as App, { fromPartition: () => isolated as unknown as Session },
    () => ({ async refresh() { refreshes++ }, attach() {} }), 'report-preload.js'
  )
  app.emit('web-contents-created', {}, owner)
  const attach = (src: string, partition = 'dfm-report-1') => {
    let blocked = false
    const preferences = { partition, preload: 'unused', nodeIntegration: true, sandbox: false, contextIsolation: false }
    owner.emit('will-attach-webview', { preventDefault() { blocked = true } }, preferences, { src, partition })
    return { blocked, preferences }
  }
  const request = (url: string, method = 'GET', resourceType = 'mainFrame') =>
    new Promise<boolean>(resolve => gate({ url, method, resourceType }, result => resolve(!result.cancel)))
  const guest = Object.assign(new EventEmitter(), { session: isolated, setWindowOpenHandler(fn) { popup = fn } })
  return {
    attach, request, isolated, guest,
    createGuest() { app.emit('web-contents-created', {}, guest) },
    get controls() { return { gate, permission, popup, handler, refreshes } }
  }
}

test('only the host-selected report can load in a private, read-only native view', async t => {
  const temp = await mkdtemp(path.join(os.tmpdir(), 'dfm-report-'))
  const report = path.join(temp, '旧版 # 1.htm')
  await writeFile(report, '<h1>报告</h1>')
  t.after(async () => {
    await unlink(report)
    await rmdir(temp)
  })
  const url = pathToFileURL(report).href
  const h = host()
  assert.equal(h.attach(url, 'persist:hermes-preview').blocked, false)
  assert.equal(h.controls.gate, undefined)
  const { blocked, preferences } = h.attach(url)
  assert.equal(blocked, false)
  assert.equal(h.controls.handler, undefined)
  assert.equal(preferences.preload, 'report-preload.js')
  assert.equal(preferences.sandbox, true)
  assert.equal(preferences.contextIsolation, true)
  assert.equal(preferences.nodeIntegration, false)
  assert.equal(h.controls.permission(), false)
  h.createGuest()
  assert.equal(h.controls.popup().action, 'deny')
  for (const [emitter, event] of [[h.guest, 'will-frame-navigate'], [h.isolated, 'will-download']] as const) {
    let blocked = false
    emitter.emit(event, { preventDefault() { blocked = true } })
    assert.ok(blocked)
  }
  assert.equal(await h.request(url), true)
  assert.equal(await h.request(url), true)
  assert.equal(h.controls.refreshes, 2)
  assert.equal(await h.request(url, 'POST'), false)
  assert.equal(await h.request(url, 'GET', 'subFrame'), false)
  assert.equal(await h.request(new URL('other.htm', url).href), false)
  assert.equal(await h.request('https://example.invalid/'), false)
  assert.equal(h.attach(url).blocked, true)
})

test('invalid report targets never attach a guest or install an unrestricted fallback', () => {
  for (const src of ['https://example.invalid/', 'file:///tmp/data.json', 'file://remote/report.html', 'not a URL']) {
    const h = host()
    assert.equal(h.attach(src).blocked, true)
    assert.equal(h.controls.gate, undefined)
    assert.equal(h.controls.handler, undefined)
  }
})

test('the Windows long-path fallback enforces the same grant itself', { skip: process.platform !== 'win32' }, async t => {
  const tmp = await mkdtemp(path.join(os.tmpdir(), 'dfm-long-'))
  const deep = path.join(tmp, '长'.repeat(230))
  const file = path.join(deep, '报告.html')
  const bytes = '<!doctype html><meta charset="utf-8"><p>报告</p>'
  await mkdir(deep)
  await writeFile(file, bytes)
  t.after(async () => { await unlink(file); await rmdir(deep); await rmdir(tmp) })
  const url = pathToFileURL(file).href
  const h = host()
  assert.equal(h.attach(url).blocked, false)
  const { handler } = h.controls
  const response = await handler(new Request(url))
  assert.equal(response.headers.get('content-type'), 'text/html; charset=utf-8')
  assert.equal(await response.text(), bytes)
  assert.equal(await (await handler(new Request(url))).text(), bytes)
  assert.equal(h.controls.refreshes, 2)
  assert.equal((await handler(new Request(new URL('../other.html', url)))).type, 'error')
  assert.equal((await handler(new Request(url, { method: 'POST' }))).type, 'error')
})
