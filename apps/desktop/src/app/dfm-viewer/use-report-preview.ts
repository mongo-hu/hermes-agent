import { useStore } from '@nanostores/react'
import { useEffect, useRef, useState } from 'react'

import type { DfmReportProgress } from '@/lib/dfm-viewer-events'
import { normalizeOrLocalPreviewTarget } from '@/lib/local-preview'
import type { DfmViewerTarget } from '@/store/dfm-viewer'
import { $gateway } from '@/store/gateway'
import { $dfmReportRecord, $previewTarget, type PreviewTarget, setPreviewTarget } from '@/store/preview'
import { $activeSessionId, $gatewayState, $selectedStoredSessionId } from '@/store/session'

interface Candidate {
  generation: string
  kind: 'fact' | 'ai'
  state: 'generating' | 'failed' | 'ready'
  html_path?: string
  html_sha256: string
  retryable: boolean
}

interface Response {
  project_id: string
  run_id: string
  run_status?: string
  preview: Candidate | null
  registered?: boolean
}

interface Display extends Candidate {
  target: PreviewTarget
}

// The early HTML is scoped to this workbench, never to persisted history.
// A matching final URL can take over without replacing the live webview.
export function useReportPreview(target: DfmViewerTarget | null, progress: DfmReportProgress | null) {
  const gateway = useStore($gateway)
  const connected = useStore($gatewayState) === 'open'
  const runtime = useStore($activeSessionId)
  const stored = useStore($selectedStoredSessionId)
  const owner = stored || runtime
  const project = target?.projectId ?? progress?.projectId
  const active = progress?.projectId === project && (!target?.runId || target.runId === progress?.runId) ? progress : null
  const reporting = active?.status === 'reporting'
  const enabled = !active || reporting || active.status === 'failed'
  const launching = active?.status === 'queued' || active?.status === 'running'
  const awaitingHtml = active?.stage === 'report_rendering' || active?.stage === 'report_finalizing'
  const run = active?.runId || target?.runId
  const scope = JSON.stringify([owner, project, run])
  const [display, setDisplay] = useState<Display>()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const action = useRef<(type: 'retry' | 'open' | 'reload') => Promise<boolean>>(async () => false)
  const view = useRef<Display | undefined>(undefined)
  const auto = useRef({ scope, watching: false, seen: false })
  const item = display?.target.dfmReport
  const current = enabled && item && item.sessionId === owner && item.projectId === project &&
    (!run || item.runId === run) ? display : undefined

  useEffect(() => {
    const identity = view.current?.target.dfmReport
    if (!enabled || identity?.sessionId !== owner || identity?.projectId !== project || (run && identity?.runId !== run)) {
      view.current = undefined
      setDisplay(undefined)
    }
    if (auto.current.scope !== scope) auto.current = { scope, watching: false, seen: false }
    if (launching) auto.current.watching = true
    setPending(false)
    setError('')
    if (!enabled || !gateway || !runtime || !owner || !project || !connected) return

    const params = {
      session_id: runtime, project_id: project, ...(stored && { expected_session_key: stored }), ...(run && { run_id: run })
    }
    let stopped = false
    let timer: number
    let requestId = 0
    let busy = false

    async function refresh(type: 'poll' | 'retry' | 'open' | 'reload') {
      const manual = type !== 'poll'
      const previous = view.current
      const prior = previous?.target.dfmReport
      if (busy || stopped || (manual && !previous)) return false
      const id = ++requestId
      const valid = () => !stopped && id === requestId && $gateway.get() === gateway &&
        $gatewayState.get() === 'open' && $activeSessionId.get() === runtime && $selectedStoredSessionId.get() === stored
      let follow = reporting || previous?.state === 'generating'
      window.clearTimeout(timer)
      if (manual) {
        busy = true
        setPending(true)
      }
      try {
        const response = await gateway!.request<Response>(type === 'retry' ? 'dfm.report.retry' : 'dfm.report.preview', {
          ...params,
          ...(prior && { run_id: prior.runId }),
          ...(previous && (type === 'poll' || type === 'retry') && {
            known_generation: previous.generation, known_sha256: previous.html_sha256
          }),
          ...(type === 'retry' && { generation: previous?.generation })
        }, 30000)
        if (!valid() || response.project_id !== project || (run && response.run_id !== run) ||
            (prior && response.run_id !== prior.runId)) return false
        const row = response.preview
        if (response.run_status) follow = response.run_status === 'reporting'
        function isFinal() {
          const registered = $dfmReportRecord.get()?.normalized.dfmReport
          return registered && registered.sessionId === owner && registered.projectId === project &&
            registered.runId === response.run_id && !registered.isFactPreview
        }
        const final = isFinal()
        if (final || !row) {
          const official = $dfmReportRecord.get()?.normalized
          if (final && official && previous && $previewTarget.get() === previous.target &&
              official.url !== previous.target.url) setPreviewTarget(official)
          if (reporting && !previous && !final && response.run_status === 'reporting') auto.current.watching = true
          if (final || response.registered || response.run_status === 'cancelled') {
            follow = false
            view.current = !final && response.registered && previous
              ? { ...previous, state: 'ready', retryable: false } : undefined
            setDisplay(view.current)
          } else if (previous && (previous.retryable || response.run_status === 'failed')) {
            view.current = { ...previous, state: 'failed', retryable: false }
            setDisplay(view.current)
          }
          if (manual && !final) setError('报告状态已更新，请重新查看。')
          return false
        }
        follow = row.state === 'generating' || follow
        const same = previous?.generation === row.generation && previous.html_sha256 === row.html_sha256
        if (!same && previous?.kind === 'ai' && row.kind === 'fact') return false
        if (!same && (!row.html_path || !response.run_id)) return false
        const normalized = same ? previous.target :
          await normalizeOrLocalPreviewTarget(row.html_path!, undefined, { enrichRemote: false })
        if (!valid() || isFinal() || !normalized || normalized.kind !== 'file' || normalized.previewKind !== 'html') return false
        const next: Display = { ...row, target: same ? previous.target : {
          ...normalized, renderMode: 'preview',
          dfmReport: { sessionId: owner!, projectId: project!, runId: response.run_id, path: row.html_path!, isFactPreview: row.kind === 'fact' }
        } }
        if (!same || previous.state !== row.state || previous.retryable !== row.retryable) {
          view.current = next
          setDisplay(next)
        }
        setError('')
        const showing = $previewTarget.get()
        const first = reporting && auto.current.watching && !auto.current.seen && !showing
        auto.current.seen = true
        const following = previous && showing?.url === previous.target.url && showing?.dfmReport?.sessionId === owner &&
          showing?.dfmReport?.projectId === project && showing?.dfmReport?.runId === response.run_id
        if (first || type === 'open' || (!same && following)) setPreviewTarget(next.target)
        return same
      } catch {
        if (valid() && manual) setError(type === 'retry'
          ? '尚未确认是否开始重试，请查看最新导出状态。'
          : '未能核验报告文件，请重新打开工程后再试。')
        if (type === 'retry') follow = true
        return false
      } finally {
        if (valid()) {
          if (manual) {
            busy = false
            setPending(false)
          }
          if (follow) {
            const firstPaint = awaitingHtml && (!view.current || view.current.state === 'ready')
            timer = window.setTimeout(() => void refresh('poll'), firstPaint ? 500 : 2000)
          }
        }
      }
    }

    action.current = refresh
    void refresh('poll')
    return () => {
      stopped = true
      window.clearTimeout(timer)
      action.current = async () => false
    }
  }, [awaitingHtml, connected, enabled, gateway, launching, owner, project, reporting, run, runtime, scope, stored])

  return {
    current, error, pending, connected: Boolean(connected && gateway && runtime),
    manual: () => { auto.current.seen = true },
    retry: () => action.current('retry'),
    open: () => action.current('open'),
    reload: () => action.current('reload')
  }
}
