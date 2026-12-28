import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { createRef } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { HermesGateway } from '@/hermes'
import { $dfmReportProgress, setDfmReportProgress } from '@/store/dfm-viewer'
import { $gateway } from '@/store/gateway'
import { $activeSessionId, $gatewayState, $messages, $selectedStoredSessionId } from '@/store/session'

import { DfmMeasurement } from './dfm-measurement'

const identity = { project_id: 'dfm_1', run_id: 'run_1' }
const request = vi.fn()
const stopChat = vi.fn()
const openSession = vi.fn()
const stopRef = createRef<() => boolean>()

function show() {
  render(<DfmMeasurement openSession={openSession} projectId="dfm_1" stopChat={stopChat} stopRef={stopRef} />)
}

beforeEach(() => {
  vi.resetAllMocks()
  $selectedStoredSessionId.set('saved')
  $activeSessionId.set('live')
  $gatewayState.set('open')
  $gateway.set({ request } as unknown as HermesGateway)
  request.mockResolvedValue({ ...identity, status: 'measuring' })
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  $messages.set([])
  setDfmReportProgress('live', null)
  $gateway.set(null)
  $gatewayState.set('idle')
  $selectedStoredSessionId.set(null)
  $activeSessionId.set(null)
})

describe('DFM measurement controls', () => {
  it('cancels a waiting analysis without claiming it is already measuring or cancelled', async () => {
    vi.useFakeTimers()
    request.mockResolvedValue({ ...identity, status: 'inactive', waiting_for_report: true, progress: {
      status: 'queued', stage: 'waiting_report_memory', percent: 0
    } })
    await act(async () => { show() })
    expect($dfmReportProgress.get()?.stage).toBe('waiting_report_memory')
    fireEvent.click(screen.getByRole('button', { name: '取消本次分析' }))
    expect(screen.getByText(/正在等待报告完成后开始测量/)).toBeTruthy()
    request.mockResolvedValue({ ...identity, status: 'cancelling' })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '确认取消' })) })
    expect(request).toHaveBeenCalledWith('dfm.measurement.cancel', {
      session_id: 'live', expected_session_key: 'saved', ...identity
    }, 5000)
    expect(screen.queryByText(/已取消/)).toBeNull()
    request.mockResolvedValue({ ...identity, status: 'cancelled' })
    await act(async () => { await vi.advanceTimersByTimeAsync(2500) })
    expect(screen.getByText(/已取消，本次未生成报告/)).toBeTruthy()
  })

  it('links to the queued measurement from the blocked project', async () => {
    request.mockResolvedValue({ ...identity, status: 'blocked',
      blocker: { session_key: 'other', name: '三号件', measuring: false, waiting_for_report: true } })
    await act(async () => { show() })
    expect(screen.getByText(/三号件」正在等待报告完成/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '查看并取消分析' }))
    expect(openSession).toHaveBeenCalledWith('other')
  })

  it('restores measured progress from a status poll, without rolling back newer tool events', async () => {
    vi.useFakeTimers()
    const created = '2026-12-22T10:00:00Z'
    const updated = '2026-12-22T10:01:10Z'
    request.mockResolvedValue({ ...identity, status: 'measuring', progress: {
      status: 'running', stage: 'thin_steel.sections', percent: 51, progress_detail: '候选面对 4/10',
      run_created_at: created, run_updated_at: updated
    } })
    await act(async () => { show() })
    expect($dfmReportProgress.get()).toMatchObject({
      projectId: 'dfm_1', runId: 'run_1', createdAt: Date.parse(created), updatedAt: Date.parse(updated),
      detail: '候选面对 4/10', percent: 51
    })
    act(() => setDfmReportProgress('live', {
      ...$dfmReportProgress.get()!, updatedAt: Date.parse(updated) + 1000, detail: '候选面对 6/10'
    }))
    await act(async () => { await vi.advanceTimersByTimeAsync(2500) })
    expect($dfmReportProgress.get()?.detail).toBe('候选面对 6/10')
    expect(request.mock.calls.length).toBeGreaterThan(1)
  })

  it('keeps the confirmed target on a slow poll, then checks a lost cancel reply without resending', async () => {
    vi.useFakeTimers()
    await act(async () => { show() })
    let resolvePoll!: (response: unknown) => void
    request.mockReturnValueOnce(new Promise(resolve => { resolvePoll = resolve }))
    await act(async () => { await vi.advanceTimersByTimeAsync(8000) })
    expect(request).toHaveBeenCalledTimes(2)
    expect(screen.getByText(/正在核对测量状态/)).toBeTruthy()
    expect(screen.getByText(/上次确认测量中/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '取消本次分析' }))
    request.mockRejectedValueOnce(new Error('cancel timed out'))
      .mockResolvedValueOnce({ ...identity, status: 'unconfirmed' })
      .mockResolvedValue({ ...identity, status: 'cancelled' })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '确认取消' })) })
    await act(async () => { resolvePoll({ ...identity, status: 'measuring' }) })
    expect(screen.queryByText(/已取消/)).toBeNull()
    expect(screen.queryByRole('button', { name: '取消本次分析' })).toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(12000) })
    expect(screen.getByText(/已取消，本次未生成报告/)).toBeTruthy()
    expect(request.mock.calls.filter(([method]) => method === 'dfm.measurement.cancel')).toHaveLength(1)
  })

  it('recovers from repeated status failures after chat stops, with no progress events', async () => {
    vi.useFakeTimers()
    request.mockRejectedValueOnce(new Error('timeout')).mockRejectedValueOnce(new Error('timeout'))
    await act(async () => { show() })
    expect(screen.queryByRole('button', { name: '取消本次分析' })).toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(12000) })
    expect(screen.getByRole('button', { name: '取消本次分析' })).toBeTruthy()
  })

  it.each(['timeout', 'project lock', 'scheduler lock'])('keeps the confirmed target during %s', async reason => {
    vi.useFakeTimers()
    await act(async () => { show() })
    if (reason === 'timeout') {
      request.mockRejectedValueOnce(new Error('timeout'))
    } else {
      request.mockResolvedValueOnce({ ...identity, status: 'unconfirmed', run_id: reason === 'project lock' ? null : 'run_1' })
    }
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    act(() => { expect(stopRef.current?.()).toBe(true) })
    request.mockResolvedValue({ ...identity, status: 'cancelling' })
    await act(async () => {
      fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '取消本次分析' }))
    })
    expect(request).toHaveBeenCalledWith('dfm.measurement.cancel', {
      session_id: 'live', expected_session_key: 'saved', ...identity
    }, 5000)
  })

  it('keeps tracking a queued run if its predecessor is still the last committed cancellation', async () => {
    vi.useFakeTimers()
    setDfmReportProgress('live', { runId: 'run_1', projectId: 'dfm_1', status: 'queued', stage: 'queued' })
    request.mockResolvedValueOnce({ ...identity, run_id: 'old', status: 'cancelled' })
    await act(async () => { show() })
    expect(screen.queryByText(/已取消/)).toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(screen.getByRole('button', { name: '取消本次分析' })).toBeTruthy()
  })

  it('discards the old target on a run change even when the next status is delayed', async () => {
    await act(async () => { show() })
    fireEvent.click(screen.getByRole('button', { name: '取消本次分析' }))
    request.mockResolvedValue({ ...identity, status: 'unconfirmed', run_id: null })
    await act(async () => {
      setDfmReportProgress('live', { runId: 'new', projectId: 'dfm_1', status: 'running', stage: 'starting' })
    })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByRole('button', { name: '取消本次分析' })).toBeNull()
    expect(request.mock.calls.every(([method]) => method === 'dfm.measurement.status')).toBe(true)
  })

  it.each(['submitting', 'queued', 'retrying'])('warns on Stop while %s and follows the launch without cancelling it', async stage => {
    vi.useFakeTimers()
    if (stage === 'queued') {
      setDfmReportProgress('live', { runId: 'run_1', projectId: 'dfm_1', status: 'queued', stage })
    } else {
      $messages.set([{ id: 'm', role: 'assistant', pending: true, parts: [
        { type: 'tool-call', toolName: 'dfm_analysis', toolCallId: 'start', args: {} }
      ] }])
    }
    request.mockResolvedValueOnce({ ...identity, run_id: null, status: stage === 'retrying' ? 'blocked' : 'inactive' })
    await act(async () => { show() })
    act(() => { expect(stopRef.current?.()).toBe(true) })
    expect(screen.getByText(/后台分析可能继续/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: '取消本次分析' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '仅停止对话' }))
    expect(stopChat).toHaveBeenCalledOnce()
    await act(async () => { await vi.advanceTimersByTimeAsync(4000) })
    expect(screen.getByRole('button', { name: '取消本次分析' })).toBeTruthy()
    expect(request.mock.calls.every(([method]) => method === 'dfm.measurement.status')).toBe(true)
  })

  it('shows the blocking project immediately if submission is refused after stopping chat', async () => {
    vi.useFakeTimers()
    $messages.set([{ id: 'm', role: 'assistant', pending: true, parts: [
      { type: 'tool-call', toolName: 'dfm_analysis', toolCallId: 'start', args: {} }
    ] }])
    request.mockResolvedValueOnce({ ...identity, run_id: null, status: 'inactive' })
      .mockResolvedValue({ ...identity, status: 'blocked',
        blocker: { project_id: 'dfm_2', run_id: 'run_2', name: '复杂结构', session_key: 'other', measuring: true } })
    await act(async () => { show() })
    act(() => { stopRef.current?.() })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '仅停止对话' })) })
    expect(screen.getByRole('alert').textContent).toContain('复杂结构')
    fireEvent.click(screen.getByRole('button', { name: '查看并取消分析' }))
    expect(openSession).toHaveBeenCalledWith('other')
    expect(request.mock.calls.every(([method]) => method === 'dfm.measurement.status')).toBe(true)
  })

  it('updates the open Stop dialog when measurement starts without submitting a cancellation', async () => {
    vi.useFakeTimers()
    setDfmReportProgress('live', { runId: 'run_1', projectId: 'dfm_1', status: 'queued', stage: 'queued' })
    request.mockResolvedValueOnce({ ...identity, status: 'unconfirmed' })
    await act(async () => { show() })
    act(() => { stopRef.current?.() })
    expect(screen.getByText(/后台分析可能继续/)).toBeTruthy()
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(within(screen.getByRole('dialog')).getByRole('button', { name: '取消本次分析' })).toBeTruthy()
    expect(request.mock.calls.every(([method]) => method === 'dfm.measurement.status')).toBe(true)
  })

  it('follows a submitted tool across reconnect without carrying a cancellation intent', async () => {
    vi.useFakeTimers()
    $messages.set([{ id: 'm', role: 'assistant', pending: true, parts: [
      { type: 'tool-call', toolName: 'dfm_analysis', toolCallId: 'start', args: {} }
    ] }])
    request.mockResolvedValue({ ...identity, run_id: null, status: 'inactive' })
    await act(async () => { show() })
    act(() => { stopRef.current?.() })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '仅停止对话' })) })
    act(() => { $gatewayState.set('closed') })
    await act(async () => { $gatewayState.set('open') })
    request.mockResolvedValue({ ...identity, status: 'measuring' })
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(screen.getByRole('button', { name: '取消本次分析' })).toBeTruthy()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(request.mock.calls.every(([method]) => method === 'dfm.measurement.status')).toBe(true)
  })

  it('confirms the exact run without tool progress and waits for backend release even after a terminal event', async () => {
    show()
    fireEvent.click(await screen.findByRole('button', { name: '取消本次分析' }))
    expect(request).toHaveBeenCalledTimes(1)
    request.mockResolvedValue({ ...identity, status: 'cancelling' })
    fireEvent.click(screen.getByRole('button', { name: '确认取消' }))
    expect(request).toHaveBeenCalledWith('dfm.measurement.cancel', {
      session_id: 'live', expected_session_key: 'saved', ...identity
    }, 5000)
    expect(await screen.findByText(/正在取消/)).toBeTruthy()
    act(() => setDfmReportProgress('live', { runId: 'run_1', projectId: 'dfm_1', status: 'cancelled', stage: 'cancelled' }))
    expect(screen.queryByText(/已取消/)).toBeNull()
    request.mockResolvedValue({ ...identity, status: 'cancelled' })
    expect(await screen.findByText(/已取消，本次未生成报告/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: '取消本次分析' })).toBeNull()
    expect(request.mock.calls.filter(([method]) => method === 'dfm.measurement.cancel')).toHaveLength(1)
  })

  it('clears the running progress on reconnect when the cancellation event was lost', async () => {
    setDfmReportProgress('live', {
      projectId: 'dfm_1', runId: 'run_1', status: 'running', stage: 'thin_steel.sections', detail: '薄钢截面测量'
    })
    show()
    await screen.findByRole('button', { name: '取消本次分析' })
    act(() => $gatewayState.set('closed'))
    expect($dfmReportProgress.get()?.detail).toBe('薄钢截面测量')
    request.mockResolvedValue({ ...identity, status: 'cancelled' })
    act(() => $gatewayState.set('open'))
    expect(await screen.findByText(/已取消，本次未生成报告/)).toBeTruthy()
    expect($dfmReportProgress.get()).toBeNull()
    expect(request.mock.calls.every(([method]) => method === 'dfm.measurement.status')).toBe(true)
  })

  it('offers a chat-only Stop and a safe return without cancelling the measurement', async () => {
    show()
    await screen.findByRole('button', { name: '取消本次分析' })
    act(() => { expect(stopRef.current?.()).toBe(true) })
    const dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByRole('button', { name: '取消本次分析' })).toBeTruthy()
    fireEvent.click(dialog.getByRole('button', { name: '返回' }))
    expect(stopChat).not.toHaveBeenCalled()
    act(() => { stopRef.current?.() })
    fireEvent.click(screen.getByRole('button', { name: '仅停止对话' }))
    expect(stopChat).toHaveBeenCalledTimes(1)
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('navigates to the owning conversation without cancelling from the blocked one', async () => {
    request.mockResolvedValue({
      ...identity, status: 'blocked',
      blocker: { project_id: 'dfm_2', run_id: 'run_2', name: '复杂结构', session_key: 'other', measuring: true }
    })
    show()
    expect((await screen.findByRole('alert')).textContent).toContain('工程「复杂结构」正在进行几何测量')
    fireEvent.click(screen.getByRole('button', { name: '查看并取消分析' }))
    expect(openSession).toHaveBeenCalledWith('other')
    expect(request).toHaveBeenCalledTimes(1)
    expect(stopRef.current?.()).toBe(false)
  })

  it('refreshes a blocked project as its owner enters and leaves measurement', async () => {
    vi.useFakeTimers()
    try {
      const blocker = { project_id: 'dfm_2', run_id: 'run_2', name: '复杂结构', session_key: 'other' }
      request.mockResolvedValueOnce({ ...identity, status: 'blocked', blocker: { ...blocker, measuring: false } })
        .mockResolvedValueOnce({ ...identity, status: 'blocked', blocker: { ...blocker, measuring: true } })
        .mockResolvedValue({ ...identity, status: 'blocked' })
      await act(async () => { show() })
      expect(screen.queryByText('查看并取消分析')).toBeNull()
      await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
      expect(screen.getByText('查看并取消分析')).toBeTruthy()
      await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
      expect(screen.queryByText('查看并取消分析')).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('does not mistake a failed cancel response for release and lets the user check again', async () => {
    show()
    fireEvent.click(await screen.findByRole('button', { name: '取消本次分析' }))
    request.mockRejectedValueOnce(new Error('timeout')).mockResolvedValue({ ...identity, status: 'unconfirmed' })
    fireEvent.click(screen.getByRole('button', { name: '确认取消' }))
    const retry = await screen.findByRole('button', { name: '重新查询' })
    expect(screen.queryByText(/已取消/)).toBeNull()
    request.mockResolvedValue({ ...identity, status: 'cancelled' })
    fireEvent.click(retry)
    expect(await screen.findByText(/已取消，本次未生成报告/)).toBeTruthy()
    expect(request.mock.calls.filter(([method]) => method === 'dfm.measurement.cancel')).toHaveLength(1)
  })

  it('dismisses the stale confirmation when a different run has taken over', async () => {
    show()
    fireEvent.click(await screen.findByRole('button', { name: '取消本次分析' }))
    request.mockResolvedValue({ ...identity, status: 'measuring', run_id: 'run_2' })
    await act(async () => {
      setDfmReportProgress('live', { runId: 'run_2', projectId: 'dfm_1', status: 'running', stage: 'geometrics.compute' })
    })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(request.mock.calls.every(([method]) => method === 'dfm.measurement.status')).toBe(true)
  })

  it('invalidates the confirmation when changing session or reconnecting', async () => {
    show()
    fireEvent.click(await screen.findByRole('button', { name: '取消本次分析' }))
    act(() => $gatewayState.set('closed'))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(stopRef.current).toBeNull()
    act(() => $gatewayState.set('open'))
    fireEvent.click(await screen.findByRole('button', { name: '取消本次分析' }))
    request.mockResolvedValue({ ...identity, status: 'inactive' })
    await act(async () => { $activeSessionId.set('different') })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByRole('button', { name: '取消本次分析' })).toBeNull()
    expect(request.mock.calls.every(([method]) => method === 'dfm.measurement.status')).toBe(true)
  })
})
