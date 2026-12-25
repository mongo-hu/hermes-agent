import assert from 'node:assert/strict'
import path from 'node:path'
import { runInNewContext } from 'node:vm'
import { pathToFileURL } from 'node:url'
import test from 'node:test'
import { exportOpenReportPdf, prepareOpenReportSave } from './report-save'

const reportPath = path.resolve('current-report.html')
function view(overrides = {}) {
  const calls: string[] = []
  return Object.assign({
    id: 1, hostWebContents: { id: 10 }, isDestroyed: () => false,
    getType: () => 'webview', getURL: () => pathToFileURL(reportPath).href,
    isFocused: () => false,
    executeJavaScript: async (code: string) => {
      calls.push(code)
      if (code.includes('schema_version')) return 'dfm.report-document/v2'
      if (code.includes('prepareSave')) return { html: '<!doctype html>edited', filename: 'edited.html', token: '1' }
      return true
    }, calls
  }, overrides)
}
test('save uses the live document and commits only after an actual write', async () => {
  const active = view()
  const prepared = await prepareOpenReportSave(reportPath, 10, [active])
  assert.equal(prepared?.content.html, '<!doctype html>edited')
  assert(!active.calls.some(code => code.includes('finishSave')))
  await prepared!.finish(true)
  assert(active.calls.at(-1)?.includes('finishSave("1",true)'))
})
test('cancel or write failure retains unsaved content and revision', async () => {
  const active = view()
  const prepared = await prepareOpenReportSave(reportPath, 10, [active])
  await prepared!.finish(false)
  assert(active.calls.at(-1)?.includes('finishSave("1",false)'))
})
test('other windows and unrelated paths cannot supply content', async () => {
  for (const candidate of [view({ hostWebContents: { id: 20 } }), view({ getURL: () => 'https://example.org/report.html' }), view({ getURL: () => pathToFileURL(path.resolve('another.html')).href })]) {
    assert.equal(await prepareOpenReportSave(reportPath, 10, [candidate]), null)
    assert.equal(candidate.calls.length, 0)
  }
})
test('v1 still copies its registered file', async () => {
  assert.equal(await prepareOpenReportSave(reportPath, 10, [view({ executeJavaScript: async () => null })]), null)
})

test('file names ignore case only on Windows', async () => {
  const descriptor = Object.getOwnPropertyDescriptor(process, 'platform')!
  try {
    for (const platform of ['win32', 'linux', 'darwin']) {
      Object.defineProperty(process, 'platform', { ...descriptor, value: platform })
      const candidate = view({ getURL: () => pathToFileURL(path.join(path.dirname(reportPath), 'CURRENT-REPORT.html')).href })
      const prepared = await prepareOpenReportSave(reportPath, 10, [candidate])
      assert.equal(Boolean(prepared), platform === 'win32')
      if (platform !== 'win32') assert.equal(candidate.calls.length, 0)
    }
  } finally {
    Object.defineProperty(process, 'platform', descriptor)
  }
})
test('v2 serialization failure never silently copies the stale original', async () => {
  await assert.rejects(prepareOpenReportSave(reportPath, 10, [view({ executeJavaScript: async (code: string) => {
    if (code.includes('schema_version')) return 'dfm.report-document/v2'
    throw Error('pagination failed')
  } })]), /pagination failed/)
})
test('multiple report copies require the focused copy', async () => {
  await assert.rejects(prepareOpenReportSave(reportPath, 10, [view(), view({ id: 2 })]), /多个阅读窗口/)
  const a = view(), b = view({ id: 2, isFocused: () => true })
  assert(await prepareOpenReportSave(reportPath, 10, [a, b]))
  assert(!a.calls.some(code => code.includes('prepareSave')))
  assert(b.calls.some(code => code.includes('prepareSave')))
})

test('exportOpenReportPdf prepares dark/light print theme, prints PDF with backgrounds, and restores reading theme', async () => {
  const printed: Array<Record<string, unknown>> = []
  const active = view({
    printToPDF: async (opts: Record<string, unknown>) => {
      printed.push(opts)
      return Buffer.from('%PDF-1.7\ndark')
    },
  })
  const darkRes = await exportOpenReportPdf(reportPath, 10, [active], { dark: true })
  assert.equal(darkRes?.pdf.toString(), '%PDF-1.7\ndark')
  assert(darkRes?.filename.endsWith('_黑色.pdf'))
  assert.equal(printed.length, 1)
  assert.equal(printed[0].printBackground, true)
  assert.equal(printed[0].preferCSSPageSize, true)
  assert(active.calls.some(code => code.includes('preparePrint(true)')))
  assert(active.calls.at(-1)?.includes('restoreReading'))

  const lightActive = view({
    printToPDF: async () => Buffer.from('%PDF-1.7\nlight'),
  })
  const lightRes = await exportOpenReportPdf(reportPath, 10, [lightActive], { dark: false })
  assert.equal(lightRes?.pdf.toString(), '%PDF-1.7\nlight')
  assert(lightRes?.filename.endsWith('.pdf') && !lightRes?.filename.endsWith('_黑色.pdf'))
  assert(lightActive.calls.some(code => code.includes('preparePrint(false)')))
  assert(lightActive.calls.at(-1)?.includes('restoreReading'))
})

test('exportOpenReportPdf restores reading theme even when printToPDF fails', async () => {
  const active = view({
    printToPDF: async () => { throw new Error('print failed') },
  })
  await assert.rejects(exportOpenReportPdf(reportPath, 10, [active], { dark: true }), /print failed/)
  assert(active.calls.at(-1)?.includes('restoreReading'))
})

test('PDF export waits for evidence and restores reading on a failed image, including older reports', async () => {
  for (const legacy of [false, true]) {
    let restored = 0, printed = 0, pending = 0, peak = 0, requested = 0
    const reportRuntime = {
      document: { schema_version: 'dfm.report-document/v2' },
      preparePrint() {},
      restoreReading() { restored++ },
      waitForImages: legacy ? undefined : async () => { throw new Error('bad image') },
    }
    const images = Array.from({ length: 20 }, (_, index) => ({
      async decode() {
        requested++
        peak = Math.max(peak, ++pending)
        await Promise.resolve()
        pending--
        if (index === 19) throw new Error('bad image')
      },
    }))
    const active = view({
      executeJavaScript: async (code: string) => runInNewContext(code, {
        window: { reportRuntime }, document: { querySelectorAll: () => images },
      }),
      printToPDF: async () => { printed++; return Buffer.from('invalid') },
    })
    await assert.rejects(exportOpenReportPdf(reportPath, 10, [active]), /bad image/)
    assert.equal(printed, 0)
    assert.equal(restored, 1)
    assert.equal(requested, legacy ? 20 : 0)
    assert(peak <= 8)
  }
})
