import { atom, computed } from 'nanostores'

import type { DfmReportProgress } from '@/lib/dfm-viewer-events'
import { PREVIEW_PANE_ID, RIGHT_RAIL_DFM_TAB_ID, selectRightRailTab } from './layout'
import { setPaneOpen } from './panes'
import { $activeSessionId, $selectedStoredSessionId } from './session'

export interface DfmViewerTarget {
  manifestPath: string
  projectId?: string
  revision?: number
  runId?: string
  status: 'completed' | 'discovery' | 'preview'
  failure?: { code: string; message: string }
}

type DfmViewerTargets = Record<string, DfmViewerTarget>
type DfmViewerDismissals = Record<string, true>
export type LiveDfmReportProgress = DfmReportProgress & { aiWaitStartedAt?: number }
type DfmReportProgressMap = Record<string, LiveDfmReportProgress>

export const $dfmViewerTargets = atom<DfmViewerTargets>({})
export const $dismissedDfmViewers = atom<DfmViewerDismissals>({})
export const $dfmReportProgressMap = atom<DfmReportProgressMap>({})

export const $dfmReportProgress = computed(
  [$dfmReportProgressMap, $activeSessionId, $selectedStoredSessionId],
  (map, activeId, storedId) => (storedId && map[storedId]) || (activeId && map[activeId]) || null
)

export function setDfmReportProgress(sessionId: string, progress: DfmReportProgress | null) {
  const id = canonicalSessionId(sessionId)
  if (!id) return
  const current = { ...$dfmReportProgressMap.get() }
  const previous = current[id] ?? current[sessionId]
  const sameRun = !!progress && previous?.projectId === progress.projectId && previous.runId === progress.runId
  if (sameRun && previous.updatedAt !== undefined && progress.updatedAt !== undefined &&
      previous.updatedAt > progress.updatedAt) return
  if (!progress || ['succeeded', 'failed', 'cancelled'].includes(progress.status)) {
    for (const key of [id, sessionId]) {
      const active = current[key]
      if (!progress || (active?.projectId === progress.projectId && active.runId === progress.runId)) {
        delete current[key]
      }
    }
  } else {
    const next: LiveDfmReportProgress = {
      ...progress, createdAt: progress.createdAt ?? (sameRun ? previous.createdAt : undefined) ?? Date.now()
    }
    // A heartbeat updates the timestamp, not the start of this AI wait.
    if (progress.status === 'reporting' && progress.stage === 'report_editing') {
      next.aiWaitStartedAt = (sameRun && previous.stage === progress.stage ? previous.aiWaitStartedAt : undefined)
        ?? progress.updatedAt ?? Date.now()
    }
    current[id] = next
    if (sessionId !== id) delete current[sessionId]
  }
  $dfmReportProgressMap.set(current)
}

function currentSessionAliases(): string[] {
  return [...new Set([$selectedStoredSessionId.get(), $activeSessionId.get()].filter((id): id is string => !!id))]
}

function targetSessionIds(targets: DfmViewerTargets): string[] {
  return currentSessionAliases().filter(id => Boolean(targets[id]))
}

function canonicalSessionId(sessionId: string): string {
  const activeSessionId = $activeSessionId.get()
  const storedSessionId = $selectedStoredSessionId.get()

  if (storedSessionId && (!sessionId || sessionId === activeSessionId || sessionId === storedSessionId)) {
    return storedSessionId
  }

  return sessionId || storedSessionId || activeSessionId || ''
}

export const $dfmViewerTarget = computed(
  [$dfmViewerTargets, $dismissedDfmViewers, $activeSessionId, $selectedStoredSessionId],
  (targets, dismissed) => {
    const id = targetSessionIds(targets).find(candidate => !dismissed[candidate])

    return id ? targets[id] : null
  }
)

// Closing the tab hides it without discarding the session's last model. This
// separate value powers the explicit reopen affordance.
export const $recoverableDfmViewerTarget = computed(
  [$dfmViewerTargets, $activeSessionId, $selectedStoredSessionId],
  targets => {
    const id = targetSessionIds(targets)[0]

    return id ? targets[id] : null
  }
)

function currentSessionId(): string {
  return $selectedStoredSessionId.get() || $activeSessionId.get() || ''
}

export function readDfmViewerTarget(sessionId: string): DfmViewerTarget | null {
  const targets = $dfmViewerTargets.get()

  return targets[canonicalSessionId(sessionId)] ?? targets[sessionId] ?? null
}

export function showDfmViewer(
  sessionId: string,
  target: DfmViewerTarget,
  { activate = true, updateOnly = false }: { activate?: boolean; updateOnly?: boolean } = {}
) {
  const id = canonicalSessionId(sessionId)

  if (!id) {
    return
  }

  if (updateOnly) {
    // Keep the original key and its dismissal when a runtime session just
    // acquired a stored alias. Never select a tab for a cleared error.
    const targets = $dfmViewerTargets.get()
    const key = targets[id] ? id : sessionId
    if (targets[key]) $dfmViewerTargets.set({ ...targets, [key]: target })
    return
  }

  const targets = { ...$dfmViewerTargets.get(), [id]: target }
  const activeSessionId = $activeSessionId.get()

  // A live gateway event arrives with the ephemeral runtime id. Once the
  // persisted id is known, keep one canonical session record so a later resume
  // cannot race two aliases with different dismissal state.
  if (id === $selectedStoredSessionId.get() && activeSessionId && activeSessionId !== id) {
    delete targets[activeSessionId]
  }

  $dfmViewerTargets.set(targets)

  const aliases = new Set([id, ...currentSessionAliases()])

  if ([...aliases].some(alias => $dismissedDfmViewers.get()[alias])) {
    const dismissed = { ...$dismissedDfmViewers.get() }

    for (const alias of aliases) {
      delete dismissed[alias]
    }

    $dismissedDfmViewers.set(dismissed)
  }

  if (activate) {
    setPaneOpen(PREVIEW_PANE_ID, true)
    selectRightRailTab(RIGHT_RAIL_DFM_TAB_ID)
  }
}

export function dismissDfmViewer(sessionId = currentSessionId()) {
  const targets = $dfmViewerTargets.get()
  const aliases = new Set([sessionId, ...currentSessionAliases()].filter(id => Boolean(targets[id])))

  if (aliases.size === 0) {
    return
  }

  const dismissed = { ...$dismissedDfmViewers.get() }

  for (const alias of aliases) {
    dismissed[alias] = true
  }

  $dismissedDfmViewers.set(dismissed)
}

export function restoreDfmViewer(sessionId = currentSessionId()): boolean {
  const targets = $dfmViewerTargets.get()
  const aliases = new Set([sessionId, ...currentSessionAliases()].filter(id => Boolean(targets[id])))

  if (aliases.size === 0) {
    return false
  }

  const dismissed = { ...$dismissedDfmViewers.get() }

  for (const alias of aliases) {
    delete dismissed[alias]
  }

  $dismissedDfmViewers.set(dismissed)
  setPaneOpen(PREVIEW_PANE_ID, true)
  selectRightRailTab(RIGHT_RAIL_DFM_TAB_ID)

  return true
}

export function clearDfmViewers() {
  $dfmViewerTargets.set({})
  $dismissedDfmViewers.set({})
}
