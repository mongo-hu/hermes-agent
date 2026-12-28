import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { $dfmReportProgressMap, type DfmViewerTarget } from '@/store/dfm-viewer'
import { notifyError } from '@/store/notifications'
import { $previewTarget, clearSessionPreviewRegistry, registerDfmReport } from '@/store/preview'
import { $activeSessionId, $selectedStoredSessionId } from '@/store/session'

import { DfmWorkbench } from './dfm-workbench'

vi.mock('@/store/notifications', () => ({ notifyError: vi.fn() }))

vi.mock('./dfm-viewer-pane', () => ({
  DfmViewerPane: ({ target }: { target: DfmViewerTarget }) => (
    <div data-manifest={target.manifestPath} data-revision={target.revision} data-testid="model-surface">
      DFM model surface
    </div>
  )
}))

vi.mock('../chat/right-rail/preview-pane', () => ({
  PreviewPane: ({ target, reloadRequest }: { target: { url: string }; reloadRequest: number }) => (
    <div data-testid="html-report" data-url={target.url} data-reload={reloadRequest}>
      HTML report
    </div>
  )
}))

beforeEach(() => {
  vi.clearAllMocks()
  clearSessionPreviewRegistry()
  $selectedStoredSessionId.set('stored-1')
  $activeSessionId.set('runtime-1')
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  cleanup()
  $dfmReportProgressMap.set({})
  clearSessionPreviewRegistry()
  $selectedStoredSessionId.set(null)
  $activeSessionId.set(null)
})

function registerReport(sessionId = 'stored-1', runId = 'run-1') {
  const path = `D:/project/${runId}/report.html`
  return registerDfmReport(
    sessionId,
    { path, projectId: 'dfm-1', runId },
    {
      kind: 'file',
      label: 'report.html',
      path,
      previewKind: 'html',
      source: path,
      url: `file:///${path}`
    }
  )
}

describe('DFM workbench', () => {
  it('keeps the model visible and explains how to continue when the rules need an update', () => {
    const failure = { code: 'report_catalog_missing', message: '当前固定的规则包缺少风险分类，请更新规则包。' }
    render(<DfmWorkbench analysisView={null} target={{ manifestPath: 'viewer.json', projectId: 'dfm-1', status: 'preview', failure }} />)
    expect(screen.getByTestId('model-surface')).toBeTruthy()
    expect(screen.getByRole('alert').textContent).toContain('模型和已确认参数已保留')
    expect(screen.getByTitle(failure.message)).toBeTruthy()
    fireEvent.click(screen.getByText('查看升级步骤'))
    expect(screen.getByText('hermes dfm upgrade-rules --check')).toBeTruthy()
    fireEvent.click(screen.getByText('暂不更新'))
    expect(screen.getByText('查看升级步骤').closest('details')?.open).toBe(false)
    expect(screen.getByTestId('model-surface')).toBeTruthy()
  })

  it.each(['saved', 'cancelled', 'failed'] as const)('saves the open report through its current-document bridge: %s', async outcome => {
    const error = new Error('current document could not be saved')
    const savePreviewFile = outcome === 'failed' ? vi.fn().mockRejectedValue(error) : vi.fn().mockResolvedValue(outcome === 'saved')
    vi.stubGlobal('hermesDesktop', { savePreviewFile })
    registerReport()
    render(<DfmWorkbench analysisView={<div>Conversation</div>} target={{ manifestPath: 'viewer.json', projectId: 'dfm-1', runId: 'run-1', status: 'completed' }} />)
    const model = screen.getByTestId('model-surface')
    fireEvent.click(screen.getByRole('button', { name: '查看报告' }))
    const report = screen.getByTestId('html-report')
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '另存报告' })) })
    expect(savePreviewFile).toHaveBeenCalledExactlyOnceWith('D:/project/run-1/report.html')
    expect(screen.getByTestId('html-report')).toBe(report)
    expect(screen.getByTestId('model-surface')).toBe(model)
    expect(model.closest('[hidden]')).not.toBeNull()
    expect(screen.getByRole('button', { name: '另存报告' }).getAttribute('disabled')).toBeNull()
    if (outcome === 'failed') expect(notifyError).toHaveBeenCalledWith(error, '无法另存报告')
    else expect(notifyError).not.toHaveBeenCalled()
  })

  it('registers reports without stealing focus and preserves the mounted model across report switches', () => {
    const target: DfmViewerTarget = {
      manifestPath: 'viewer.json',
      projectId: 'dfm-1',
      runId: 'run-1',
      status: 'completed'
    }
    render(<DfmWorkbench analysisView={<div>Conversation</div>} target={target} />)
    const model = screen.getByTestId('model-surface')
    act(() => {
      registerReport()
    })
    expect($previewTarget.get()).toBeNull()
    expect(screen.queryByTestId('html-report')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '查看报告' }))
    const report = screen.getByTestId('html-report')
    const conversation = screen.getByText('Conversation')
    expect(report.getAttribute('data-url')).toBe('file:///D:/project/run-1/report.html')
    expect(conversation.closest('[hidden]')).not.toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '并排查看' }))
    expect(conversation.closest('[hidden]')).toBeNull()
    expect(screen.getByTestId('html-report')).toBe(report)
    fireEvent.click(screen.getByRole('button', { name: '展开阅读' }))
    expect(conversation.closest('[hidden]')).not.toBeNull()
    expect(screen.getByTestId('html-report')).toBe(report)
    expect(screen.getByTestId('model-surface')).toBe(model)
    expect(model.closest('[hidden]')).not.toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '重新加载报告' }))
    expect(report.getAttribute('data-reload')).toBe('1')
    fireEvent.click(screen.getByRole('tab', { name: '模型' }))
    expect(conversation.closest('[hidden]')).toBeNull()
    expect(model.closest('[hidden]')).toBeNull()
    expect(screen.getByTestId('html-report')).toBe(report)
    expect(report.closest('[hidden]')).not.toBeNull()
    fireEvent.click(screen.getByRole('tab', { name: '报告' }))
    expect(screen.getByTestId('html-report')).toBe(report)
  })

  it('does not expose another session or run report beside the current model', () => {
    registerReport('stored-other')
    registerReport('stored-1', 'old-run')
    render(
      <DfmWorkbench
        analysisView={<div />}
        target={{ manifestPath: 'viewer.json', projectId: 'dfm-1', runId: 'new-run', status: 'completed' }}
      />
    )
    expect(screen.queryByRole('button', { name: '查看报告' })).toBeNull()
    expect(screen.getByRole('tab', { name: '报告' }).getAttribute('disabled')).not.toBeNull()
  })

  it('offers a report even when its model preview is unavailable', () => {
    registerReport()
    render(<DfmWorkbench analysisView={<div>Conversation</div>} target={null} />)
    fireEvent.click(screen.getByRole('button', { name: '查看报告' }))
    expect(screen.getByTestId('html-report')).toBeTruthy()
    expect(screen.getByText('Conversation')).toBeTruthy()
  })
  it('shows measurement progress only for the matching model and run', () => {
    $dfmReportProgressMap.set({ 'stored-1': {
      status: 'running', projectId: 'dfm-1', runId: 'run-1', stage: 'thin_steel.sections',
      percent: 51, detail: 'feature-test · G_TEST · 候选面对 5/10'
    } })
    const target: DfmViewerTarget = { projectId: 'dfm-1', runId: 'run-1', manifestPath: 'viewer.json', status: 'discovery' }
    const { rerender } = render(<DfmWorkbench analysisView={null} target={target} />)
    expect(screen.getByText('候选面对 5/10').title).toContain('G_TEST')
    expect(screen.getByRole('progressbar').getAttribute('value')).toBe('51')
    expect(screen.queryByText(/报告生成中/)).toBeNull()
    rerender(<DfmWorkbench analysisView={null} target={{ ...target, runId: 'run-2' }} />)
    expect(screen.queryByRole('progressbar')).toBeNull()
  })

  it('keeps an independent run clock and shows each stage while a report is being rendered', () => {
    vi.useFakeTimers()
    const now = Date.now()
    const progress = {
      status: 'running', projectId: 'dfm-1', runId: 'run-1', stage: 'measure_hole_edge_spacing',
      createdAt: now - 45000, updatedAt: now, percent: 53
    }
    $dfmReportProgressMap.set({ 'stored-1': progress })
    render(<DfmWorkbench analysisView={null} target={{ projectId: 'dfm-1', manifestPath: 'viewer.json', status: 'discovery' }} />)
    expect(screen.getByText('孔边距与间距测量')).toBeTruthy()
    expect(screen.getByText('本次运行 0分45秒')).toBeTruthy()
    act(() => { vi.advanceTimersByTime(20000) })
    expect(screen.getByText('本次运行 1分05秒')).toBeTruthy()
    act(() => $dfmReportProgressMap.set({ 'stored-1': { ...progress, status: 'reporting', stage: 'report_evidence', percent: 93,
      detail: '证据图 68/72 张 · 定位页 3/7 页 · 已生成高亮标记 418 个 · 本组第 3/7 页' } }))
    expect(screen.getByText(/渲染定位证据图/)).toBeTruthy()
    expect(screen.getByText(/定位页 3\/7 页 · 已生成高亮标记 418 个/)).toBeTruthy()
    expect(screen.queryByText(/本组第/)).toBeNull()
    expect(screen.getByRole('progressbar').getAttribute('value')).toBe('93')
    expect(screen.getByText('本次运行 1分05秒')).toBeTruthy()
    act(() => $dfmReportProgressMap.set({}))
    expect(screen.queryByText(/本次运行/)).toBeNull()
  })

  it('renders the analysis process and model review simultaneously', () => {
    render(
      <DfmWorkbench
        analysisView={<div>Analysis conversation</div>}
        target={{ manifestPath: 'viewer.json', status: 'completed' }}
      />
    )

    expect(screen.getByRole('region', { name: '分析过程' })).toBeTruthy()
    expect(screen.getByRole('region', { name: '三维模型与问题' })).toBeTruthy()
    expect(screen.getByText('Analysis conversation')).toBeTruthy()
    expect(screen.getByText('DFM model surface')).toBeTruthy()
    expect(screen.queryByRole('tab', { name: '分析过程' })).toBeNull()
  })

  it('keeps the model and conversation while reflecting a remote failure and later review recovery', () => {
    const target: DfmViewerTarget = {
      manifestPath: 'viewer.json', projectId: 'dfm_1', revision: 7, status: 'completed'
    }
    const analysisView = <div>Analysis conversation</div>
    const { rerender } = render(<DfmWorkbench analysisView={analysisView} target={target} />)
    const model = screen.getByTestId('model-surface')
    const conversation = screen.getByText('Analysis conversation')

    rerender(<DfmWorkbench analysisView={analysisView} target={{
      ...target, failure: { code: 'geometry_protocol_invalid', message: '几何会话恢复失败。' }
    }} />)

    const status = screen.getByRole('status', { name: 'DFM 分析状态' })
    expect(status.textContent).toBe('分析未完成')
    expect(status.title).toBe('几何会话恢复失败。')
    expect(screen.queryByText('分析完成')).toBeNull()
    expect(screen.getByTestId('model-surface')).toBe(model)
    expect(model.getAttribute('data-manifest')).toBe('viewer.json')
    expect(screen.getByText('Analysis conversation')).toBe(conversation)

    rerender(<DfmWorkbench analysisView={analysisView} target={{ ...target, revision: 8, status: 'discovery' }} />)

    expect(status.textContent).toBe('特征审核')
    expect(status.title).toBe('')
    expect(model.getAttribute('data-revision')).toBe('8')
    expect(screen.getByText('Analysis conversation')).toBe(conversation)
  })
})
