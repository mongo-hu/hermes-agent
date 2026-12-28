import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { HermesGateway } from '@/hermes'
import { $dfmReportProgressMap, setDfmReportProgress } from '@/store/dfm-viewer'
import { $gateway } from '@/store/gateway'
import { $previewTarget, clearSessionPreviewRegistry, getSessionDfmReportRecord, registerDfmReport } from '@/store/preview'
import { $activeSessionId, $gatewayState, $selectedStoredSessionId } from '@/store/session'

import { DfmWorkbench } from './dfm-workbench'

vi.mock('./dfm-viewer-pane', () => ({ DfmViewerPane: () => <div>Model</div> }))
vi.mock('../chat/right-rail/preview-pane', () => ({
  PreviewPane: ({ target }: { target: { url: string } }) => <div data-testid="live" data-url={target.url}>HTML</div>
}))

const request = vi.fn()
const report = { projectId: 'p', runId: 'r', status: 'reporting', stage: 'report_editing', percent: 98 }
const target = { manifestPath: 'viewer.json', projectId: 'p', runId: 'r', status: 'completed' } as const
const pending = { project_id: 'p', run_id: 'r', run_status: 'reporting', preview: null }
const fact = { generation: 'a'.repeat(32), html_sha256: 'e'.repeat(64), kind: 'fact', state: 'generating',
  html_path: 'D:/project/fact/report.html', retryable: false }
const ai = { ...fact, kind: 'ai', generation: 'b'.repeat(32), html_sha256: 'f'.repeat(64), html_path: 'D:/project/ai/report.html' }
const show = () => render(<DfmWorkbench target={target} analysisView={<div>分析过程</div>} />)
const tick = async () => act(async () => { await vi.advanceTimersByTimeAsync(2000) })
const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement

beforeEach(() => {
  vi.useFakeTimers()
  request.mockReset()
  clearSessionPreviewRegistry()
  $previewTarget.set(null)
  $activeSessionId.set('live')
  $selectedStoredSessionId.set('saved')
  $gatewayState.set('open')
  $gateway.set({ request } as unknown as HermesGateway)
  $dfmReportProgressMap.set({ saved: report })
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  $gateway.set(null)
  $gatewayState.set('idle')
  $dfmReportProgressMap.set({})
  clearSessionPreviewRegistry()
  $previewTarget.set(null)
  $activeSessionId.set(null)
  $selectedStoredSessionId.set(null)
})

describe('Audited first report screen', () => {
  it('times the current AI wait across heartbeats and remounts independently from the run', async () => {
    const now = Date.now()
    request.mockResolvedValue(pending)
    setDfmReportProgress('live', { ...report, createdAt: now - 90000, updatedAt: now - 8000 })
    let view!: ReturnType<typeof show>
    await act(async () => { view = show() })
    expect(screen.getByText('已等待 0分08秒')).toBeTruthy()
    expect(screen.getByText('本次运行 1分30秒')).toBeTruthy()
    await tick()
    act(() => setDfmReportProgress('live', { ...report, updatedAt: Date.now() }))
    expect(screen.getByText('已等待 0分10秒')).toBeTruthy()
    view.unmount()
    await act(async () => { show() })
    await tick()
    expect(screen.getByText('已等待 0分12秒')).toBeTruthy()
    act(() => setDfmReportProgress('live', { ...report, stage: 'report_finalizing', updatedAt: Date.now() }))
    expect(screen.queryByText(/已等待/)).toBeNull()
    act(() => setDfmReportProgress('live', { ...report, updatedAt: Date.now() }))
    expect(screen.getByText('已等待 0分00秒')).toBeTruthy()
    act(() => setDfmReportProgress('live', { ...report, runId: 'other' }))
    expect(screen.queryByText(/已等待/)).toBeNull()
    expect($dfmReportProgressMap.get().saved.aiWaitStartedAt).toBe(Date.now())
  })

  it('opens a newly available candidate once and preserves the live view when the same HTML is registered', async () => {
    request.mockResolvedValueOnce(pending).mockResolvedValue({ ...pending, preview: fact })
    await act(async () => { show() })
    expect(screen.getByText(/等待 AI 解读/)).toBeTruthy()
    expect(screen.queryByText(/98%/)).toBeNull()
    await tick()
    const live = screen.getByTestId('live')
    expect(getSessionDfmReportRecord('saved')).toBeNull()
    expect(button('导出白色 PDF').disabled).toBe(true)
    expect(button('导出黑色 PDF').disabled).toBe(true)
    expect(button('另存报告').disabled).toBe(false)
    await tick()
    expect(request).toHaveBeenLastCalledWith('dfm.report.preview', expect.objectContaining({
      known_generation: fact.generation, known_sha256: fact.html_sha256
    }), 30000)
    act(() => {
      const path = fact.html_path
      registerDfmReport('saved', { path, projectId: 'p', runId: 'r' },
        { kind: 'file', label: 'report.html', path, previewKind: 'html', source: path, url: 'file:///' + path })
    })
    expect(screen.getByTestId('live')).toBe(live)
    expect(button('导出白色 PDF').disabled).toBe(false)
  })

  it('does not reopen a restored candidate or seize the model when AI advances', async () => {
    request.mockResolvedValue({ ...pending, preview: fact })
    await act(async () => { show() })
    expect(screen.queryByTestId('live')).toBeNull()
    await act(async () => { fireEvent.click(button('查看事实版报告')) })
    expect(screen.getByTestId('live')).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: '模型' }))
    request.mockResolvedValue({ ...pending, preview: { ...fact, state: 'ready' } })
    act(() => { $dfmReportProgressMap.set({ saved: { ...report, stage: 'report_finalizing', percent: 99 } }) })
    await tick()
    expect(screen.getByText(/正在编排 AI 版报告/)).toBeTruthy()
    expect(screen.queryByText(/99%/)).toBeNull()
    request.mockResolvedValue({ ...pending, preview: ai })
    await tick()
    expect(screen.getByText(/正在生成 PDF/)).toBeTruthy()
    expect($previewTarget.get()).toBeNull()
    expect(button('查看 AI 版报告')).toBeTruthy()
  })

  it('keeps the verified HTML on export failure and sends just one retry for this generation', async () => {
    const failure = { ...pending, run_status: 'failed', preview: { ...fact, state: 'failed', retryable: true } }
    request.mockResolvedValueOnce(pending).mockResolvedValue(failure)
    await act(async () => { show() })
    await tick()
    const live = screen.getByTestId('live')
    expect(screen.getByRole('alert').textContent).toContain('仍可阅读')
    await act(async () => { $dfmReportProgressMap.set({}) })
    let finish!: (value: unknown) => void
    request.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const retry = button('重试生成 PDF')
    fireEvent.click(retry)
    fireEvent.click(retry)
    expect(request.mock.calls.filter(([key]) => key === 'dfm.report.retry')).toHaveLength(1)
    expect(request).toHaveBeenCalledWith('dfm.report.retry', {
      session_id: 'live', expected_session_key: 'saved', project_id: 'p', run_id: 'r', generation: fact.generation,
      known_generation: fact.generation, known_sha256: fact.html_sha256
    }, 30000)
    await act(async () => { finish({ ...pending, preview: fact }) })
    expect(screen.getByTestId('live')).toBe(live)
    expect(screen.queryByRole('button', { name: '重试生成 PDF' })).toBeNull()
    expect(button('导出白色 PDF').disabled).toBe(true)
  })

  it('ignores a late result after the active conversation changes', async () => {
    let finish!: (value: unknown) => void
    request.mockResolvedValueOnce(pending).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
      .mockResolvedValue({ ...pending, run_id: 'unrelated', preview: ai })
    await act(async () => { show() })
    await tick()
    await act(async () => {
      $selectedStoredSessionId.set('other')
      $activeSessionId.set('other-live')
      finish({ ...pending, preview: fact })
    })
    expect($previewTarget.get()).toBeNull()
    expect(screen.queryByTestId('live')).toBeNull()
    expect(screen.getByRole('tab', { name: '报告' }).hasAttribute('disabled')).toBe(true)
  })

  it('lets the reader finish an earlier report and choose when to view the new one', async () => {
    const path = 'D:/old/report.html'
    registerDfmReport('saved', { path, projectId: 'p', runId: 'previous' },
      { kind: 'file', label: 'report.html', path, previewKind: 'html', source: path, url: 'file:///' + path })
    request.mockResolvedValueOnce(pending).mockResolvedValue({ ...pending, preview: fact })
    await act(async () => { render(<DfmWorkbench target={{ ...target, runId: undefined }} analysisView={null} />) })
    fireEvent.click(button('查看报告'))
    await tick()
    expect(screen.getByTestId('live').getAttribute('data-url')).toBe('file:///' + path)
    await act(async () => { fireEvent.click(button('查看本次报告')) })
    expect(screen.getByTestId('live').getAttribute('data-url')).toBe('file:///' + fact.html_path)
  })
})
