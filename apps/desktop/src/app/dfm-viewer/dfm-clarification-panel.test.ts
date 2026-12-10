import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useStore } from '@nanostores/react'
import { createElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { $clarifyRequest, $clarifyRequests, type ClarifyRequest, type DfmClarificationItem, setClarifyRequest } from '@/store/clarify'
import { $gateway } from '@/store/gateway'
import { $activeSessionId, $selectedStoredSessionId } from '@/store/session'

import { clarificationDraftKey, readClarificationDraft, reconcileClarificationAnswers } from './dfm-clarification-draft'
import { DfmClarificationPanel } from './dfm-viewer-pane'

const questionItem = (id: string, fields: Partial<DfmClarificationItem> = {}): DfmClarificationItem => ({
  checkId: 'check', choices: ['是', '否'], clarificationId: id, defaultValue: null,
  factName: id, featureId: null, featureKind: '', featureRefs: [], hasDefault: false,
  impactScope: '整件级', question: `问题 ${id}`, runtimeKey: id, ...fields
})

const waitingRequest = (items: DfmClarificationItem[], fields: Partial<ClarifyRequest> = {}): ClarifyRequest => ({
  question: '补充分析条件', choices: null, requestId: 'pending-1', sessionId: 'runtime-1',
  context: { mode: 'dfm_analysis_batch', projectId: 'dfm-test', snapshotId: 'snapshot-old', revision: 23, items },
  ...fields
})

function WaitingPanel() {
  const request = useStore($clarifyRequest)
  return request ? createElement(DfmClarificationPanel, {
    features: [], onFeaturesHighlight: vi.fn(), priorityFeatureId: null, request
  }) : createElement('p', null, '已提交')
}

function openWaiting(request: ClarifyRequest) {
  $activeSessionId.set(request.sessionId)
  $selectedStoredSessionId.set('stored-1')
  setClarifyRequest(request)
  return render(createElement(WaitingPanel))
}

function rawPending(request: ClarifyRequest, items: DfmClarificationItem[], snapshot = 'snapshot-new') {
  return { pending_clarify: {
    request_id: request.requestId, session_id: request.sessionId, question: request.question, choices: null,
    context: { mode: 'dfm_analysis_batch', project_id: 'dfm-test', snapshot_id: snapshot, revision: 28,
      items: items.map(item => ({
        check_id: item.checkId, choices: item.choices, clarification_id: item.clarificationId,
        default_value: item.defaultValue, fact_name: item.factName, feature_id: item.featureId,
        feature_kind: item.featureKind, feature_refs: item.featureRefs, has_default: item.hasDefault,
        impact_scope: item.impactScope, question: item.question, runtime_key: item.runtimeKey
      })) }
  } }
}

describe('DFM clarification panel', () => {
  beforeEach(() => {
    window.localStorage.clear()
    $clarifyRequests.set({})
    $selectedStoredSessionId.set(null)
  })
  afterEach(() => {
    cleanup()
    $gateway.set(null)
    $clarifyRequests.set({})
    $activeSessionId.set(null)
    $selectedStoredSessionId.set(null)
    vi.restoreAllMocks()
  })

  it('shows every pending question and never bulk-fills the material default', async () => {
    const respond = vi.fn().mockResolvedValue({ ok: true })
    $gateway.set({ request: respond } as never)
    const item = (factName: string, fields: Partial<DfmClarificationItem>): DfmClarificationItem => ({
      checkId: null, choices: [], clarificationId: `clarification_${factName}`, defaultValue: null,
      factName, featureId: null, featureKind: '', featureRefs: [], hasDefault: false,
      impactScope: '', question: factName, runtimeKey: factName, ...fields
    })

    render(createElement(DfmClarificationPanel, {
      features: [], onFeaturesHighlight: vi.fn(), priorityFeatureId: null,
      request: {
        choices: null, question: '补充分析条件', requestId: 'test-material', sessionId: 'session-1',
        context: { mode: 'dfm_analysis_batch', projectId: 'dfm-test', items: [
          item('material', { choices: ['ABS', 'PC'], defaultValue: 'ABS', hasDefault: true, question: '材料？' }),
          item('finish', { choices: ['普通', '抛光'], defaultValue: '普通', hasDefault: true, question: '表面要求？',
            impactScope: '特征实例级' })
        ] }
      }
    }))

    const material = screen.getByRole<HTMLSelectElement>('combobox', { name: /材料？/ })
    const finish = screen.getByRole<HTMLSelectElement>('combobox', { name: /表面要求？/ })
    fireEvent.click(screen.getByRole('button', { name: /一键填充默认值/ }))
    expect(finish.value).toBe('普通')
    expect(material.value).toBe('')
    expect(screen.getByRole<HTMLButtonElement>('button', { name: '提交全部并继续分析（1/2）' }).disabled).toBe(true)
    expect(respond).not.toHaveBeenCalled()

    fireEvent.change(material, { target: { value: 'PC' } })
    fireEvent.click(screen.getByRole('button', { name: '提交全部并继续分析（2/2）' }))
    await waitFor(() => expect(respond).toHaveBeenCalledWith('clarify.respond', {
      request_id: 'test-material',
      session_id: 'session-1',
      answer: JSON.stringify({ answers: [
        { fact_name: 'material', feature_id: null, value: 'PC' },
        { fact_name: 'finish', feature_id: null, value: '普通' }
      ] })
    }))
  })

  it('keeps answers independent when two feature instances share a fact name', () => {
    $gateway.set({ request: vi.fn() } as never)

    render(
      createElement(DfmClarificationPanel, {
        features: [],
        onFeaturesHighlight: vi.fn(),
        priorityFeatureId: null,
        request: {
          choices: null,
          context: {
            items: [
              {
                checkId: 'C_BOSS',
                choices: ['外观', '非外观'],
                clarificationId: 'clarification_appr_region_req#feature.boss.1',
                defaultValue: null,
                factName: 'appr_region_req',
                featureId: 'feature.boss.1',
                featureKind: 'hollow_boss',
                featureRefs: ['feature.boss.1'],
                hasDefault: false,
                impactScope: '特征实例级',
                question: '外观要求？',
                runtimeKey: 'appr_region_req'
              },
              {
                checkId: 'C_BOSS',
                choices: ['外观', '非外观'],
                clarificationId: 'clarification_appr_region_req#feature.boss.2',
                defaultValue: null,
                factName: 'appr_region_req',
                featureId: 'feature.boss.2',
                featureKind: 'hollow_boss',
                featureRefs: ['feature.boss.2'],
                hasDefault: false,
                impactScope: '特征实例级',
                question: '外观要求？',
                runtimeKey: 'appr_region_req'
              }
            ],
            mode: 'dfm_analysis_batch',
            projectId: 'dfm-test'
          },
          question: '补充分析条件',
          requestId: 'request-1',
          sessionId: 'session-1'
        }
      })
    )

    const selects = screen.getAllByRole('combobox') as HTMLSelectElement[]

    fireEvent.change(selects[0], { target: { value: '外观' } })
    fireEvent.change(selects[1], { target: { value: '非外观' } })

    expect(selects[0].value).toBe('外观')
    expect(selects[1].value).toBe('非外观')
  })

  it('refreshes a rejected batch, preserves only unchanged answers and requires explicit snapshot review', async () => {
    const items = [questionItem('a'), questionItem('b'), questionItem('c')]
    const request = waitingRequest(items)
    const updated = [items[0]!, { ...items[1]!, question: '更新后的问题 b' }, items[2]!]
    const rpc = vi.fn().mockRejectedValueOnce(new Error('DFM review changed; refresh before continuing.'))
      .mockResolvedValueOnce(rawPending(request, updated)).mockResolvedValueOnce({ status: 'ok' })
    $gateway.set({ request: rpc } as never)
    openWaiting(request)
    for (const select of screen.getAllByRole('combobox')) {fireEvent.change(select, { target: { value: '是' } })}
    fireEvent.click(screen.getByRole('button', { name: /提交全部/ }))
    await screen.findByText('DFM review changed; refresh before continuing.')
    expect(screen.getByRole<HTMLButtonElement>('button', { name: /提交全部/ }).disabled).toBe(true)
    expect(screen.getAllByRole<HTMLSelectElement>('combobox').map(select => select.value)).toEqual(['是', '是', '是'])
    fireEvent.click(screen.getByRole('button', { name: /重新读取当前待答问题/ }))
    await screen.findByText('更新后的问题 b')
    expect(rpc).toHaveBeenNthCalledWith(2, 'clarify.refresh', { request_id: 'pending-1', session_id: 'runtime-1' }, 120_000)
    expect(screen.getAllByRole<HTMLSelectElement>('combobox').map(select => select.value)).toEqual(['是', '', '是'])
    const confirmation = screen.getByRole<HTMLInputElement>('checkbox', { name: /重新核对保留的 2 项/ })
    expect(confirmation.checked).toBe(false)
    fireEvent.change(screen.getByRole('combobox', { name: '更新后的问题 b' }), { target: { value: '否' } })
    expect(screen.getByRole<HTMLButtonElement>('button', { name: /提交全部/ }).disabled).toBe(true)
    expect(rpc).toHaveBeenCalledTimes(2)
    fireEvent.click(confirmation)
    fireEvent.click(screen.getByRole('button', { name: /提交全部/ }))
    await screen.findByText('已提交')
    expect(rpc.mock.calls[2]?.[1]).toMatchObject({ dfm_context: {
      project_id: 'dfm-test', snapshot_id: 'snapshot-new', expected_revision: 28
    } })
    expect(readClarificationDraft('stored-1', 'dfm-test')).toBeNull()
  })

  it('restores 219 answers after remount but requires explicit restoration for a new runtime request', async () => {
    const items = Array.from({ length: 219 }, (_, index) => questionItem(`q${index}`, { defaultValue: '否', hasDefault: true }))
    const request = waitingRequest(items)
    const rpc = vi.fn()
    $gateway.set({ request: rpc } as never)
    let view = openWaiting(request)
    fireEvent.click(screen.getByRole('button', { name: /一键填充默认值/ }))
    expect(Object.keys(readClarificationDraft('stored-1', 'dfm-test')!.answers)).toHaveLength(219)
    view.unmount()
    view = openWaiting(request)
    expect(screen.getAllByRole<HTMLSelectElement>('combobox').every(select => select.value === '否')).toBe(true)
    view.unmount()
    openWaiting(waitingRequest(items, { requestId: 'pending-2', sessionId: 'runtime-2' }))
    expect(screen.getAllByRole<HTMLSelectElement>('combobox').every(select => select.value === '')).toBe(true)
    expect(readClarificationDraft('stored-1', 'dfm-test')?.requestId).toBe('pending-1')
    expect(Object.keys(readClarificationDraft('stored-1', 'dfm-test')!.answers)).toHaveLength(219)
    expect(screen.getAllByRole<HTMLSelectElement>('combobox').every(select => select.disabled)).toBe(true)
    expect(screen.getByRole<HTMLButtonElement>('button', { name: /一键填充默认值/ }).disabled).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: '恢复该工程上次草稿' }))
    expect(screen.getAllByRole<HTMLSelectElement>('combobox').every(select => select.value === '否')).toBe(true)
    expect(screen.getByRole<HTMLInputElement>('checkbox').checked).toBe(false)
    expect(screen.getByRole<HTMLButtonElement>('button', { name: /提交全部/ }).disabled).toBe(true)
    expect(rpc).not.toHaveBeenCalled()
  })

  it('requires an explicit choice before new input can replace a previous request draft', () => {
    const items = [questionItem('a'), questionItem('b')]
    $gateway.set({ request: vi.fn() } as never)
    const first = openWaiting(waitingRequest(items))
    for (const select of screen.getAllByRole('combobox')) {fireEvent.change(select, { target: { value: '是' } })}
    first.unmount()
    openWaiting(waitingRequest(items, { requestId: 'pending-new', sessionId: 'runtime-new' }))
    expect(screen.getAllByRole<HTMLSelectElement>('combobox').every(select => select.disabled)).toBe(true)
    expect(readClarificationDraft('stored-1', 'dfm-test')?.answers).toEqual({ a: '是', b: '是' })
    fireEvent.click(screen.getByRole('button', { name: '使用新表单（不恢复旧草稿）' }))
    expect(screen.getAllByRole<HTMLSelectElement>('combobox').every(select => !select.disabled)).toBe(true)
    expect(readClarificationDraft('stored-1', 'dfm-test')?.requestId).toBe('pending-1')
    fireEvent.change(screen.getAllByRole('combobox')[0]!, { target: { value: '否' } })
    expect(readClarificationDraft('stored-1', 'dfm-test')?.requestId).toBe('pending-new')
    expect(readClarificationDraft('stored-1', 'dfm-test')?.answers).toEqual({ a: '否' })
  })

  it('keeps answers when refresh fails and refuses another project in a refresh response', async () => {
    const item = questionItem('a')
    const request = waitingRequest([item])
    const invalid = rawPending(request, [item])
    invalid.pending_clarify.context.project_id = 'another-project'
    const rpc = vi.fn().mockRejectedValueOnce(new Error('DFM review changed; refresh before continuing.'))
      .mockResolvedValueOnce(invalid).mockRejectedValueOnce(new Error('Disconnected'))
    $gateway.set({ request: rpc } as never)
    openWaiting(request)
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '是' } })
    fireEvent.click(screen.getByRole('button', { name: /提交全部/ }))
    await screen.findByText('DFM review changed; refresh before continuing.')
    fireEvent.click(screen.getByRole('button', { name: /重新读取/ }))
    await screen.findByText(/未能取得当前工程的有效待答表单/)
    expect($clarifyRequest.get()?.context).toMatchObject({ revision: 23, snapshotId: 'snapshot-old' })
    expect(screen.getByRole<HTMLSelectElement>('combobox').value).toBe('是')
    fireEvent.click(screen.getByRole('button', { name: /重新读取/ }))
    await screen.findByText(/Disconnected/)
    expect(readClarificationDraft('stored-1', 'dfm-test')?.answers).toEqual({ a: '是' })
  })

  it.each<Partial<DfmClarificationItem>>([
    { clarificationId: 'other' }, { factName: 'other' }, { question: 'other' }, { choices: ['是', '否', '未知'] },
    { featureId: 'other' }, { featureRefs: ['other'] }, { featureKind: 'other' }, { checkId: 'other' },
    { runtimeKey: 'other' }, { impactScope: 'other' }, { hasDefault: true }, { defaultValue: '否' }
  ])('does not reuse an answer after a question definition change: %j', change => {
    const old = questionItem('a')
    const context = waitingRequest([{ ...old, ...change }]).context!
    expect(reconcileClarificationAnswers({ projectId: 'dfm-test', items: [old], answers: { a: '是' } }, context as never).answers).toEqual({})
  })

  it('ignores malformed or foreign drafts and warns when storage cannot persist typing', () => {
    window.localStorage.setItem(clarificationDraftKey('stored-1', 'dfm-test'), '{broken')
    expect(readClarificationDraft('stored-1', 'dfm-test')).toBeNull()
    const request = waitingRequest([questionItem('a')])
    $gateway.set({ request: vi.fn() } as never)
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {throw new Error('QuotaExceededError')})
    openWaiting(request)
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '是' } })
    expect(screen.getByText(/本地草稿保存失败/)).toBeTruthy()
    expect(screen.getByRole<HTMLSelectElement>('combobox').value).toBe('是')
  })
})
