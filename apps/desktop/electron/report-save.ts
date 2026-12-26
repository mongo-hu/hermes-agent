import path from 'node:path'
import { fileURLToPath } from 'node:url'

interface ReportWebContents {
  id: number
  hostWebContents: { id: number } | null
  isDestroyed(): boolean
  getType(): string
  getURL(): string
  isFocused(): boolean
  executeJavaScript(code: string): Promise<unknown>
  printToPDF?(options: {
    printBackground?: boolean
    preferCSSPageSize?: boolean
    pageSize?: { width: number; height: number }
  }): Promise<Buffer>
}

interface PreparedReport {
  html: string
  filename: string
  token: string
}

export interface ExportReportPdfOptions {
  dark?: boolean
  printBackground?: boolean
}

export interface ExportedReportPdf {
  pdf: Buffer
  filename: string
}

async function resolveOpenReportWebview(
  realPath: string,
  ownerId: number,
  contents: ReportWebContents[]
): Promise<ReportWebContents | null> {
  const candidates = contents.filter(view => {
    if (view.isDestroyed() || view.getType() !== 'webview' || view.hostWebContents?.id !== ownerId) return false
    try {
      const url = new URL(view.getURL())
      if (url.protocol !== 'file:') return false
      const openPath = path.resolve(fileURLToPath(url))
      const targetPath = path.resolve(realPath)
      return process.platform === 'win32'
        ? openPath.toLowerCase() === targetPath.toLowerCase()
        : openPath === targetPath
    } catch { return false }
  })
  const reports: ReportWebContents[] = []
  for (const view of candidates) {
    const version = await view.executeJavaScript('window.reportRuntime?.document?.schema_version ?? null')
    if (version === 'dfm.report-document/v2') reports.push(view)
  }
  if (!reports.length) return null
  const focused = reports.find(view => view.isFocused())
  if (reports.length > 1 && !focused) throw new Error('同一报告有多个阅读窗口，请在要操作的报告窗口中执行。')
  return focused || reports[0]
}

/** Save from the active document, never silently fall back after a v2 failure. */
export async function prepareOpenReportSave(
  realPath: string,
  ownerId: number,
  contents: ReportWebContents[]
): Promise<{ content: PreparedReport; finish: (success: boolean) => Promise<void> } | null> {
  const view = await resolveOpenReportWebview(realPath, ownerId, contents)
  if (!view) return null
  const result = await view.executeJavaScript('window.reportRuntime.editor.prepareSave()') as PreparedReport
  if (!result || typeof result.html !== 'string' || !result.html.startsWith('<!doctype html>') ||
      typeof result.filename !== 'string' || path.basename(result.filename) !== result.filename ||
      !result.filename.endsWith('.html') || typeof result.token !== 'string') {
    throw new Error('报告未返回完整的当前内容，未保存原文件副本。')
  }
  return {
    content: result,
    finish: async success => {
      if (!view.isDestroyed()) await view.executeJavaScript(
        `window.reportRuntime.editor.finishSave(${JSON.stringify(result.token)},${success ? 'true' : 'false'})`
      )
    }
  }
}

/** Export PDF directly from the open v2 report webview with explicit white/black print theme. */
export async function exportOpenReportPdf(
  realPath: string,
  ownerId: number,
  contents: ReportWebContents[],
  options: ExportReportPdfOptions = {}
): Promise<ExportedReportPdf | null> {
  const view = await resolveOpenReportWebview(realPath, ownerId, contents)
  if (!view || typeof view.printToPDF !== 'function') return null
  const dark = Boolean(options.dark)
  const printBackground = options.printBackground !== false
  const meta = await view.executeJavaScript(
    `(async()=>{` +
    `if(window.reportRuntime.editor?.locked)throw new Error('当前文件只能阅读');` +
    `await window.reportRuntime.editor?.flush();` +
    `window.reportRuntime.preparePrint(${dark ? 'true' : 'false'});` +
    `try {` +
    `  if (window.reportRuntime.waitForImages) await window.reportRuntime.waitForImages();` +
    `  else {` +
    `    const images = [...document.querySelectorAll('#reportPages img')];` +
    `    for (let i = 0; i < images.length; i += 8) {` +
    `      await Promise.all(images.slice(i, i + 8).map(image => image.decode()));` +
    `    }` +
    `  }` +
    `} catch (error) { window.reportRuntime.restoreReading(); throw error; }` +
    `await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));` +
    `const r=window.reportRuntime.document?.report||{};` +
    `return {name:String(r.display_name||'DFM报告'),id:String(r.public_id||''),rev:Number(r.local_revision||0)};` +
    `})()`
  ) as { name: string; id: string; rev: number }
  try {
    const pdf = await view.printToPDF({
      printBackground,
      preferCSSPageSize: true,
      pageSize: { width: 13.3333333333, height: 7.5 }
    })
    const suffix = dark ? '_黑色' : ''
    const revPart = meta?.rev ? `_修订${meta.rev}` : ''
    const base = `${meta?.name || 'DFM报告'}_DFM报告_${meta?.id || 'export'}${revPart}${suffix}.pdf`
      .replace(/[<>:"/\\|?*\u0000-\u001f]/g, '_')
    return { pdf: Buffer.from(pdf), filename: base }
  } finally {
    if (!view.isDestroyed()) {
      await view.executeJavaScript('window.reportRuntime?.restoreReading?.()').catch(() => {})
    }
  }
}
