import { type SetStateAction, useEffect, useState } from 'react'

import type { ClarifyRequest, DfmClarificationBatchContext, DfmClarificationItem } from '@/store/clarify'

export interface ClarificationDraft {
  version: 1
  origin: string
  sessionId: string
  projectId: string
  requestId: string
  snapshotId?: string
  revision?: number
  items: DfmClarificationItem[]
  answers: Record<string, string>
  requiresReview?: boolean
}

export function clarificationDraftKey(sessionId: string, projectId: string): string {
  return `hermes:dfm-clarification-draft:v1:${encodeURIComponent(JSON.stringify([window.location.origin, sessionId, projectId]))}`
}

function definition(item: DfmClarificationItem): string {
  return JSON.stringify([
    item.clarificationId, item.factName, item.question, item.choices, item.featureId,
    item.featureRefs, item.featureKind, item.checkId, item.runtimeKey, item.impactScope,
    item.hasDefault, item.defaultValue
  ])
}

/** IDs alone do not prove that an answer still addresses the same question. */
export function reconcileClarificationAnswers(
  previous: Pick<ClarificationDraft, 'projectId' | 'items' | 'answers'>,
  context: DfmClarificationBatchContext
): { answers: Record<string, string>; changed: number; retained: number } {
  const answers: Record<string, string> = {}
  let changed = 0
  if (previous.projectId !== context.projectId) {return { answers, changed, retained: 0 }}
  const oldItems = new Map(previous.items.map(item => [item.clarificationId, item]))
  for (const item of context.items) {
    const value = previous.answers[item.clarificationId]
    if (typeof value !== 'string' || !value.trim()) {continue}
    const old = oldItems.get(item.clarificationId)
    if (old && definition(old) === definition(item) && (!item.choices.length || item.choices.includes(value))) {
      answers[item.clarificationId] = value
    } else {
      changed += 1
    }
  }
  return { answers, changed, retained: Object.keys(answers).length }
}

export function readClarificationDraft(sessionId: string, projectId: string): ClarificationDraft | null {
  try {
    const raw = window.localStorage.getItem(clarificationDraftKey(sessionId, projectId))
    if (!raw) {return null}
    const draft = JSON.parse(raw) as ClarificationDraft
    if (draft.version !== 1 || draft.origin !== window.location.origin || draft.sessionId !== sessionId ||
        draft.projectId !== projectId || typeof draft.requestId !== 'string' || !Array.isArray(draft.items) ||
        !draft.answers || typeof draft.answers !== 'object' || Array.isArray(draft.answers) ||
        draft.items.some(item => !item || typeof item.clarificationId !== 'string' ||
          typeof item.factName !== 'string' || typeof item.question !== 'string' || !Array.isArray(item.choices) ||
          !Array.isArray(item.featureRefs))) {return null}
    return draft
  } catch {
    return null
  }
}

export function saveClarificationDraft(
  request: ClarifyRequest, sessionId: string, answers: Record<string, string>, requiresReview: boolean
): boolean {
  const context = request.context as DfmClarificationBatchContext
  try {
    const draft: ClarificationDraft = {
      version: 1, origin: window.location.origin, sessionId, projectId: context.projectId,
      requestId: request.requestId, snapshotId: context.snapshotId, revision: context.revision,
      items: context.items, answers, requiresReview
    }
    window.localStorage.setItem(clarificationDraftKey(sessionId, context.projectId), JSON.stringify(draft))
    return true
  } catch {
    // Keep the in-memory form usable when storage is unavailable or full.
    return false
  }
}

export function clearClarificationDraft(request: ClarifyRequest, sessionId: string): void {
  const context = request.context as DfmClarificationBatchContext
  try {
    const saved = readClarificationDraft(sessionId, context.projectId)
    if (saved?.requestId === request.requestId) {
      window.localStorage.removeItem(clarificationDraftKey(sessionId, context.projectId))
    }
  } catch {
    // A successful submission must not be turned into a retry by storage errors.
  }
}

interface FormDraft {
  request: ClarifyRequest
  sessionId: string
  answers: Record<string, string>
  previous: ClarificationDraft | null
  reviewCount: number
  reviewConfirmed: boolean
  notice: string
  dirty: boolean
  closed: boolean
}

function restoredForm(request: ClarifyRequest, sessionId: string): FormDraft {
  const context = request.context as DfmClarificationBatchContext
  const saved = readClarificationDraft(sessionId, context.projectId)
  const sameRequest = saved?.requestId === request.requestId
  const result = sameRequest ? reconcileClarificationAnswers(saved, context) : null
  const reviewCount = result && (saved?.requiresReview || saved?.snapshotId !== context.snapshotId) ? result.retained : 0
  return {
    request, sessionId, answers: result?.answers ?? {}, previous: sameRequest ? null : saved,
    reviewCount, reviewConfirmed: false, dirty: Boolean(result), closed: false,
    notice: result?.retained ? `已恢复本次填写的 ${result.retained} 项。${result.changed ? `另有 ${result.changed} 项已变化，请重新填写。` : ''}` : ''
  }
}

/** One local draft per project/conversation; rejected submissions never discard it. */
export function useClarificationDraft(request: ClarifyRequest, sessionId: string) {
  const [draft, setDraft] = useState(() => restoredForm(request, sessionId))
  const [storageError, setStorageError] = useState(false)
  const context = request.context as DfmClarificationBatchContext

  useEffect(() => {
    setDraft(current => {
      if (current.request === request && current.sessionId === sessionId) {return current}
      const old = current.request.context as DfmClarificationBatchContext
      if (current.sessionId !== sessionId || old.projectId !== context.projectId || current.request.requestId !== request.requestId) {
        return restoredForm(request, sessionId)
      }
      const result = reconcileClarificationAnswers({ projectId: old.projectId, items: old.items, answers: current.answers }, context)
      const snapshotChanged = old.snapshotId !== context.snapshotId
      return {
        ...current, request, answers: result.answers, dirty: true,
        reviewCount: snapshotChanged ? result.retained : current.reviewCount,
        reviewConfirmed: snapshotChanged ? false : current.reviewConfirmed,
        notice: snapshotChanged || result.changed
          ? `已保留 ${result.retained} 项未变化的填写；${result.changed} 项问题已更新，请重新填写并核对。`
          : current.notice
      }
    })
  }, [request, sessionId, context])

  useEffect(() => {
    if (draft.request !== request || draft.sessionId !== sessionId || !draft.dirty || draft.closed) {return}
    setStorageError(!saveClarificationDraft(request, sessionId, draft.answers, draft.reviewCount > 0 && !draft.reviewConfirmed))
  }, [draft, request, sessionId])

  const setAnswers = (update: SetStateAction<Record<string, string>>) => setDraft(current => ({
    ...current, answers: typeof update === 'function' ? update(current.answers) : update, dirty: true
  }))

  const restorePrevious = () => setDraft(current => {
    if (!current.previous) {return current}
    const result = reconcileClarificationAnswers(current.previous, context)
    return {
      ...current, answers: { ...result.answers, ...current.answers }, previous: null, dirty: true,
      reviewCount: result.retained, reviewConfirmed: false,
      notice: `已恢复上次草稿中 ${result.retained} 项未变化的填写；${result.changed} 项已变化，请重新填写并核对。`
    }
  })

  const clear = () => {
    setDraft(current => current.request.requestId === request.requestId && current.sessionId === sessionId
      ? { ...current, closed: true } : current)
    clearClarificationDraft(request, sessionId)
  }

  return {
    answers: draft.request === request && draft.sessionId === sessionId ? draft.answers : {}, setAnswers,
    canRestorePrevious: Boolean(draft.previous), restorePrevious,
    discardPrevious: () => setDraft(current => ({ ...current, previous: null,
      notice: '已选择填写新表单；上次草稿会在新的填写保存后替换。' })),
    reviewCount: draft.reviewCount, reviewConfirmed: draft.reviewConfirmed,
    setReviewConfirmed: (checked: boolean) => setDraft(current => ({ ...current, reviewConfirmed: checked, dirty: true })),
    notice: draft.notice, storageError, clear
  }
}
