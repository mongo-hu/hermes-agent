import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { $dfmReportProgressMap, setDfmReportProgress } from '@/store/dfm-viewer'
import { clearSessionPreviewRegistry, pendingDfmReportNotice, registerDfmReport } from '@/store/preview'
import { $activeSessionId, $selectedStoredSessionId } from '@/store/session'

import { DfmWorkbench } from './dfm-workbench'

vi.mock('./dfm-viewer-pane', () => ({ DfmViewerPane: () => null }))
vi.mock('../chat/right-rail/preview-pane', () => ({ PreviewPane: () => <div>HTML report</div> }))

const ids = { projectId: 'dfm-1', runId: 'run-1' }
const waiting = { ...ids, status: 'reporting', stage: 'report_editing' }
const fallback = '当前是事实版。'
const registry = 'hermes.desktop.sessionPreviews.v1'

function register(preview = false, runId = ids.runId, folder = runId, suffix = '') {
  const path = 'D:/project/dfm-1/runs/' + folder + '/artifacts/report_candidates/' +
    (preview ? 'a' : 'b').repeat(32) + '/' + suffix + 'report.html'
  return registerDfmReport('stored', { projectId: ids.projectId, runId, path, isFactPreview: preview },
    { kind: 'file', label: 'report.html', path, previewKind: 'html', source: path, url: 'file:///' + path })
}

function plan(summary: string, category = summary) {
  const bytes = new TextEncoder().encode(JSON.stringify({
    format: 'dfm.report-page-plan/v2', pages: [
      { kind: 'summary', content: { ai: { status: summary } } },
      { kind: 'category', narrative: { interpretation: { status: category } } }
    ]
  }))
  return { bytes: bytes.buffer, size: bytes.byteLength, revision: 'r1' }
}

function bridge(readJsonChunk: ReturnType<typeof vi.fn>) {
  vi.stubGlobal('hermesDesktop', { readJsonChunk })
}

beforeEach(() => {
  clearSessionPreviewRegistry()
  $selectedStoredSessionId.set('stored')
  $activeSessionId.set('runtime')
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  $dfmReportProgressMap.set({})
  clearSessionPreviewRegistry()
  $selectedStoredSessionId.set(null)
  $activeSessionId.set(null)
})

describe('报告版本和回退说明', () => {
  it('shows timeout on completion, open and reopen with no live progress or chat state', async () => {
    const read = vi.fn().mockResolvedValue(plan('timeout'))
    bridge(read)
    register(false, ids.runId, ids.runId, 'timeout/')
    const run = render(<DfmWorkbench analysisView={null} target={{ ...ids, status: 'completed', manifestPath: 'viewer.json' }} />)
    expect(await screen.findByText(fallback)).toBeTruthy()
    expect(screen.getByText('AI 解读未在时限内生成。')).toBeTruthy()
    expect(screen.getByLabelText('DFM 分析状态').textContent).toBe('事实版报告')
    expect(read).toHaveBeenCalledWith(expect.stringMatching(/\/timeout\/page_plan\.json$/), 0)
    fireEvent.click(screen.getByRole('tab', { name: '报告' }))
    expect(screen.getByText('HTML report')).toBeTruthy()
    expect(screen.getByText(fallback)).toBeTruthy()
    run.unmount()
    render(<DfmWorkbench analysisView={null} target={null} />)
    expect(await screen.findByText('AI 解读未在时限内生成。')).toBeTruthy()
    expect(read).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['provider', '模型未配置或不可用，未能生成 AI 解读。'],
    ['stopped', '你已停止对话。AI 解读生成失败。'],
    ['cancelled', '本次分析已取消，AI 解读未完成。']
  ] as const)('keeps a confirmed %s event only for that waiting run', async (reason, message) => {
    bridge(vi.fn().mockResolvedValue(plan('failed')))
    register(true)
    setDfmReportProgress('runtime', waiting)
    expect(pendingDfmReportNotice('other')).toBeUndefined()
    expect(pendingDfmReportNotice('runtime', { ...ids, runId: 'other' })).toBeUndefined()
    pendingDfmReportNotice('runtime')?.(reason)
    render(<DfmWorkbench analysisView={null} target={null} />)
    expect(screen.queryByText(fallback)).toBeNull()
    await act(async () => {
      if (reason !== 'cancelled') register()
      setDfmReportProgress('runtime', { ...waiting, status: reason === 'cancelled' ? 'cancelled' : 'succeeded' })
    })
    expect(await screen.findByText(message)).toBeTruthy()
    expect(JSON.parse(localStorage.getItem(registry)!).stored[0].normalized.dfmReport.interruption).toBe(reason)
    await act(async () => { register(false, 'other') })
    expect(screen.queryByText(message)).toBeNull()
    expect(screen.getByText('AI 解读生成失败。')).toBeTruthy()
  })

  it.each(['generated', 'failed'])('does not mislabel an AI category with %s summary', async summary => {
    bridge(vi.fn().mockResolvedValue(plan(summary, 'generated')))
    register(true)
    setDfmReportProgress('runtime', waiting)
    pendingDfmReportNotice('runtime')?.('stopped')
    setDfmReportProgress('runtime', null)
    register()
    render(<DfmWorkbench analysisView={null} target={null} />)
    expect(await screen.findByText('AI 版报告')).toBeTruthy()
    expect(screen.queryByText(fallback)).toBeNull()
  })

  it('does not infer timeout for a disabled interpretation', async () => {
    bridge(vi.fn().mockResolvedValue(plan('not_enabled')))
    register()
    render(<DfmWorkbench analysisView={null} target={null} />)
    expect(await screen.findByText('本报告不含 AI 解读。')).toBeTruthy()
  })

  it('rejects unrelated paths, corrupt or changed plans and late replies for previous runs', async () => {
    let reply!: (value: ReturnType<typeof plan>) => void
    const data = plan('timeout')
    const read = vi.fn()
      .mockRejectedValueOnce(new Error('missing'))
      .mockResolvedValueOnce({ ...data, bytes: data.bytes.slice(0, 1) })
      .mockResolvedValueOnce({ ...data, bytes: data.bytes.slice(1), revision: 'r2' })
      .mockImplementationOnce(() => new Promise(resolve => { reply = resolve }))
      .mockResolvedValueOnce(plan('generated'))
    bridge(read)
    register(false, 'wrong', 'other')
    render(<DfmWorkbench analysisView={null} target={null} />)
    expect(read).not.toHaveBeenCalled()
    for (const key of ['missing', 'changed', 'late']) {
      await act(async () => { register(false, key) })
      expect(screen.queryByText(fallback)).toBeNull()
    }
    await act(async () => { register(false, 'new') })
    await act(async () => { reply(data) })
    expect(screen.getByText('AI 版报告')).toBeTruthy()
    expect(screen.queryByText(fallback)).toBeNull()
  })
})
