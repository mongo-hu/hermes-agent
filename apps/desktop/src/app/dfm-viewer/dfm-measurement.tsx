import { useStore } from '@nanostores/react'
import { type RefObject, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import type { GatewayEventPayload } from '@/lib/chat-messages'
import { dfmReportProgressFromToolEvent } from '@/lib/dfm-viewer-events'
import { $dfmReportProgress, setDfmReportProgress } from '@/store/dfm-viewer'
import { $gateway } from '@/store/gateway'
import { $activeSessionId, $busy, $gatewayState, $messages, $selectedStoredSessionId } from '@/store/session'

interface Measurement {
  project_id: string
  run_id: string | null
  status: 'inactive' | 'measuring' | 'cancelling' | 'cancelled' | 'unconfirmed' | 'blocked'
  waiting_for_report?: boolean
  progress?: Pick<GatewayEventPayload, 'status' | 'stage' | 'percent' | 'progress_detail' | 'run_created_at' | 'run_updated_at'>
  blocker?: { project_id: string; run_id: string; name: string; measuring: boolean; waiting_for_report?: boolean; session_key?: string }
}

function cancellable(run?: Measurement) {
  return run?.status === 'measuring' || (run?.status === 'inactive' && run.waiting_for_report === true)
}

export interface DfmMeasurementActions {
  stopRef: RefObject<(() => boolean) | null>
  stopChat: () => Promise<void>
  openSession: (id: string) => void
}

interface Props extends DfmMeasurementActions {
  projectId: string
}

export function DfmMeasurement(props: Props) {
  const sessionId = useStore($activeSessionId)
  const storedId = useStore($selectedStoredSessionId)
  const gateway = useStore($gateway)
  const connected = useStore($gatewayState) === 'open'
  // Only the read-only follow-up survives reconnect. A confirmation never does.
  const followUntil = useMemo(() => ({ current: 0 }), [storedId, props.projectId])

  if (!gateway || !sessionId || !connected) {return null}

  return <Controls key={JSON.stringify([sessionId, storedId, props.projectId])}
    {...props} gateway={gateway} sessionId={sessionId} storedId={storedId} followUntil={followUntil} />
}

function Controls({ projectId, sessionId, storedId, gateway, openSession, stopRef, stopChat, followUntil }: Props & {
  sessionId: string
  storedId: string | null
  followUntil: RefObject<number>
  gateway: NonNullable<ReturnType<typeof $gateway.get>>
}) {
  const [current, setCurrent] = useState<Measurement>()
  const [dialog, setDialog] = useState<{ run?: Measurement; fromStop: boolean }>()
  const [refresh, setRefresh] = useState(0)
  const pending = useRef(false)
  const generation = useRef(0)
  const [checking, setChecking] = useState(false)
  const inFlight = useRef<Promise<Measurement> | null>(null)
  const report = useStore($dfmReportProgress)
  const progress = report?.projectId === projectId ? report : null
  const launchId = progress?.status === 'queued' || progress?.status === 'running' ? progress.runId : null
  const reporting = progress?.status === 'reporting'
  const cancellableRun = cancellable(current) && current?.run_id ? current : undefined
  const busy = useStore($busy)

  const params = useMemo(() => ({
    session_id: sessionId, project_id: projectId, ...(storedId && { expected_session_key: storedId })
  }), [projectId, sessionId, storedId])

  const stillHere = useCallback(() => $activeSessionId.get() === sessionId &&
    $selectedStoredSessionId.get() === storedId && $gateway.get() === gateway &&
    $gatewayState.get() === 'open', [sessionId, storedId, gateway])

  // Tool progress may be disabled or interrupted. The owning backend is the
  // only authority for both the active run and the release of its slot.
  useEffect(() => {
    const version = ++generation.current
    let timer: number
    let slow: number
    let retry = 1000
    if (launchId) {
      setDialog(prev => prev?.run && prev.run.run_id !== launchId ? undefined : prev)
      setCurrent(prev => prev?.run_id === launchId ? prev : undefined)
    }
    const valid = () => version === generation.current && stillHere()
    const retryLater = () => {
      setChecking(true)
      timer = window.setTimeout(check, retry)
      retry = Math.min(5000, retry * 2)
    }

    async function check() {
      // Changes to the chat or run can trigger another check during a slow read.
      // Wait for the previous poll, then read fresh state for this generation.
      if (inFlight.current) {await inFlight.current.catch(() => undefined)}
      if (pending.current || !valid()) {return}

      slow = window.setTimeout(() => { if (valid()) {setChecking(true)} }, 5000)
      try {
        const before = $dfmReportProgress.get()
        inFlight.current = gateway.request<Measurement>('dfm.measurement.status', params, 30000)
        const next = await inFlight.current
        if (!valid()) {return}

        if (next.project_id !== projectId) {
          setDialog(undefined)
          setCurrent(undefined)
          setChecking(false)
          return
        }
        if (next.status === 'unconfirmed') {
          if (next.run_id) {
            setCurrent(prev => prev?.run_id === next.run_id ? prev : next)
            setDialog(prev => prev?.run && prev.run.run_id !== next.run_id ? undefined : prev)
          }
          retryLater()
          return
        }

        // During submission the previous cancelled run may still be the latest
        // committed record. It must not end monitoring for the next launch.
        const following = Date.now() < followUntil.current
        if ((next.status === 'cancelled' || next.status === 'blocked') &&
            (launchId ? next.run_id !== launchId : following && next.status === 'cancelled')) {
          setCurrent(undefined)
          setChecking(false)
          setDialog(prev => prev?.run ? undefined : prev)
          timer = window.setTimeout(check, 2000)
          return
        }
        if (cancellable(next) || next.status === 'cancelling') {followUntil.current = 0}
        // Restore missed events, but never overwrite a live update that arrived
        // while this read was pending or switch a newer launch to an older run.
        if (next.progress && next.run_id && before === $dfmReportProgress.get() &&
            (!before || (before.projectId === projectId && before.runId === next.run_id))) {
          const summary = dfmReportProgressFromToolEvent({
            ...next.progress, name: 'dfm_analysis', project_id: projectId, run_id: next.run_id
          })
          if (summary && (summary.status !== before?.status || summary.updatedAt !== before?.updatedAt)) {
            setDfmReportProgress(sessionId, summary)
          }
        }
        // A disconnect may have dropped the completion event for this run.
        if (next.status === 'cancelled' && launchId && next.run_id === launchId) {
          setDfmReportProgress(sessionId, { projectId, runId: launchId, status: 'cancelled', stage: 'cancelled' })
        }
        setCurrent(next)
        setChecking(false)
        setDialog(prev => {
          if (!prev) {return}
          if (!prev.run) {return cancellable(next) ? { run: next, fromStop: true } : prev}
          return cancellable(next) && prev.run.run_id === next.run_id ? prev : undefined
        })

        retry = 1000
        if (next.status === 'cancelling' || cancellable(next) ||
            (next.status === 'cancelled' && busy) ||
            (next.status === 'blocked' && (busy || next.blocker || following)) ||
            (next.status === 'inactive' && (busy || launchId || reporting || following))) {
          timer = window.setTimeout(check, next.status === 'cancelling' ? 500 : 2000)
        }
      } catch {
        if (valid()) {retryLater()}
      } finally {
        window.clearTimeout(slow)
        inFlight.current = null
      }
    }

    void check()

    return () => {
      generation.current = version + 1
      window.clearTimeout(timer)
      window.clearTimeout(slow)
    }
  }, [params, stillHere, gateway, sessionId, projectId, busy, launchId, reporting, progress?.runId, refresh, followUntil])

  useImperativeHandle(stopRef, () => () => {
    if (!stillHere() || current?.status === 'cancelling') {return false}
    // tool.start does not carry action arguments. Warn without guessing a run.
    const last = $messages.get().at(-1)
    const submitting = last?.pending && last.parts.some(part =>
      part.type === 'tool-call' && part.toolName === 'dfm_analysis' && part.result === undefined)
    if (!cancellableRun && (progress?.status === 'reporting' || (!launchId && !submitting && !checking))) {return false}
    setDialog({ run: cancellableRun, fromStop: true })
    return true
  })

  async function cancel(run?: Measurement) {
    if (!run?.run_id || !stillHere() || pending.current || cancellableRun?.run_id !== run.run_id) {return}
    generation.current++
    pending.current = true
    setChecking(false)
    setDialog(undefined)
    setCurrent({ ...run, status: 'cancelling' })

    try {
      const result = await gateway.request<Measurement>('dfm.measurement.cancel', { ...params, run_id: run.run_id }, 5000)

      if (stillHere() && result.project_id === projectId && result.run_id === run.run_id) {setCurrent(result)}
    } catch {
      if (stillHere()) {setCurrent({ ...run, status: 'unconfirmed' })}
    } finally {
      pending.current = false
      setRefresh(value => value + 1)
    }
  }

  if (current?.status === 'blocked' && !dialog) {
    const owner = current.blocker
    const key = owner?.session_key

    return (
      <div className="flex basis-full flex-wrap items-center gap-2 rounded bg-amber-500/10 px-3 py-2 text-xs" role="alert">
        {owner
          ? `工程「${owner.name || owner.project_id}」正在${owner.waiting_for_report ? '等待报告完成' : owner.measuring ? '进行几何测量' : '执行分析'}，已达到并发上限。本次分析未启动，请稍后重试。`
          : '启动时已达到并发上限，本次分析未启动。请稍后重试。'}
        {(owner?.measuring || owner?.waiting_for_report) && key && key !== storedId && (
          <button className="text-primary underline" onClick={() => stillHere() && openSession(key)} type="button">
            查看并取消分析
          </button>
        )}
      </div>
    )
  }

  if (!dialog && (reporting || (!checking && (!current || (current.status === 'inactive' && !cancellableRun))))) {return null}

  return (
    <div className="ml-auto flex items-center gap-2 text-xs" role="status">
      {current?.status === 'cancelled' && !checking && '已取消，本次未生成报告。'}
      {current?.status === 'cancelling' && '正在取消，请等待测量结束…'}
      {(checking || current?.status === 'unconfirmed') && !reporting && (
        <><span>{cancellableRun && !cancellableRun.waiting_for_report && '上次确认测量中，'}正在核对测量状态…</span>
          <button className="text-primary" onClick={() => setRefresh(n => n + 1)} type="button">重新查询</button></>
      )}
      {cancellableRun && !reporting && (
        <>
          {!checking && !progress && (cancellableRun.waiting_for_report ? '等待报告完成后开始测量' : '几何测量中')}
          <Button onClick={() => setDialog({ run: cancellableRun, fromStop: false })} type="button" variant="outline">
            取消本次分析
          </Button>
        </>
      )}
      {dialog && (
        <Dialog onOpenChange={open => !open && setDialog(undefined)} open>
          <DialogContent className="max-w-md">
            <DialogHeader>
              <DialogTitle>{!dialog.run ? '仅停止对话？' : dialog.fromStop ? '停止对话还是取消分析？' : '确认取消本次分析？'}</DialogTitle>
              <DialogDescription>
                {dialog.run
                  ? <>工程「{projectId}」{checking ? '正在核对测量状态。' : dialog.run.waiting_for_report ? '正在等待报告完成后开始测量。' : '正在进行几何测量。'}{dialog.fromStop && (dialog.run.waiting_for_report ? '仅停止对话会保留排队任务。' : '仅停止对话会保留后台测量。')}取消分析后，本次不会生成报告。</>
                  : '尚未确认可取消的测量。仅停止对话后，已提交的后台分析可能继续。进入几何测量后，可在工作台取消本次分析。'}
              </DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button onClick={() => setDialog(undefined)} type="button" variant="ghost">返回</Button>
              {dialog.fromStop && (
                <Button onClick={() => {
                  setDialog(undefined)
                  if (!stillHere()) {return}
                  if (!dialog.run) {
                    followUntil.current = Date.now() + 60000
                    setRefresh(n => n + 1)
                  }
                  void stopChat()
                }} type="button" variant="outline">仅停止对话</Button>
              )}
              {dialog.run && (
                <Button onClick={() => void cancel(dialog.run)} type="button" variant="destructive">
                  {dialog.fromStop ? '取消本次分析' : '确认取消'}
                </Button>
              )}
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </div>
  )
}
