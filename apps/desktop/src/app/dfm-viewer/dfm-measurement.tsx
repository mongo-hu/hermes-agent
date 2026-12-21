import { useStore } from '@nanostores/react'
import { type RefObject, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { $dfmReportProgress } from '@/store/dfm-viewer'
import { $gateway } from '@/store/gateway'
import { $activeSessionId, $busy, $gatewayState, $selectedStoredSessionId } from '@/store/session'

interface Measurement {
  project_id: string
  run_id: string
  status: 'inactive' | 'measuring' | 'cancelling' | 'cancelled' | 'unconfirmed' | 'blocked'
  blocker?: { project_id: string; run_id: string; name: string; measuring: boolean; session_key?: string }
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

  if (!gateway || !sessionId || !connected) {return null}

  return <Controls key={JSON.stringify([sessionId, storedId, props.projectId])}
    {...props} gateway={gateway} sessionId={sessionId} storedId={storedId} />
}

function Controls({ projectId, sessionId, storedId, gateway, openSession, stopRef, stopChat }: Props & {
  sessionId: string
  storedId: string | null
  gateway: NonNullable<ReturnType<typeof $gateway.get>>
}) {
  const [current, setCurrent] = useState<Measurement>()
  const [dialog, setDialog] = useState<{ run: Measurement; fromStop: boolean }>()
  const [refresh, setRefresh] = useState(0)
  const pending = useRef(false)
  const generation = useRef(0)
  const progress = useStore($dfmReportProgress)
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

    async function check() {
      if (pending.current || version !== generation.current) {return}

      try {
        const next = await gateway.request<Measurement>('dfm.measurement.status', params, 5000)

        if (version !== generation.current || !stillHere()) {return}

        if (next.project_id !== projectId) {
          setCurrent(undefined)

          return
        }

        setCurrent(next)
        setDialog(prev => next.status === 'measuring' && prev?.run.run_id === next.run_id ? prev : undefined)

        if (next.status === 'cancelling' || next.status === 'measuring' ||
            (next.status === 'blocked' && next.blocker) ||
            (next.status === 'inactive' && (busy || progress?.status === 'running'))) {
          timer = window.setTimeout(check, next.status === 'cancelling' ? 500 : 2000)
        }
      } catch {
        if (version !== generation.current || !stillHere()) {return}
        setDialog(undefined)
        setCurrent(prev => prev && ['measuring', 'cancelling', 'blocked'].includes(prev.status)
          ? { ...prev, status: 'unconfirmed' } : prev ?? (progress?.status === 'running'
            ? { project_id: projectId, run_id: progress.runId, status: 'unconfirmed' } : undefined))

        if (busy || progress?.status === 'running') {
          timer = window.setTimeout(check, 5000)
        }
      }
    }

    void check()

    return () => {
      generation.current = version + 1
      window.clearTimeout(timer)
    }
  }, [params, stillHere, gateway, projectId, busy, progress?.runId, progress?.status, refresh])

  useImperativeHandle(stopRef, () => () => {
    if (!current?.run_id || current.status !== 'measuring' || !stillHere()) {return false}
    setDialog({ run: current, fromStop: true })

    return true
  })

  async function cancel(run: Measurement) {
    if (!stillHere() || pending.current || current?.status !== 'measuring' || current.run_id !== run.run_id) {return}
    generation.current++
    pending.current = true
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

  if (!current || current.status === 'inactive') {return null}

  if (current.status === 'blocked') {
    const owner = current.blocker
    const key = owner?.session_key

    return (
      <div className="flex basis-full flex-wrap items-center gap-2 rounded bg-amber-500/10 px-3 py-2 text-xs" role="alert">
        {owner
          ? `工程「${owner.name || owner.project_id}」正在${owner.measuring ? '进行几何测量' : '执行分析'}，已达到并发上限。本次分析未启动，请稍后重试。`
          : '启动时已达到并发上限，本次分析未启动。请稍后重试。'}
        {owner?.measuring && key && key !== storedId && (
          <button className="text-primary underline" onClick={() => stillHere() && openSession(key)} type="button">
            查看并取消分析
          </button>
        )}
      </div>
    )
  }

  return (
    <div className="ml-auto flex items-center gap-2 text-xs" role="status">
      {current.status === 'cancelled' && '已取消，本次未生成报告。'}
      {current.status === 'cancelling' && '正在取消，请等待测量结束…'}
      {current.status === 'unconfirmed' && (
        <>尚未确认测量状态。<button className="text-primary" onClick={() => setRefresh(n => n + 1)} type="button">重新查询</button></>
      )}
      {current.status === 'measuring' && current.run_id && (
        <>
          几何测量中{progress?.runId === current.run_id && progress.percent !== undefined ? ` ${progress.percent}%` : ''}
          <Button onClick={() => setDialog({ run: current, fromStop: false })} type="button" variant="outline">
            取消本次分析
          </Button>
          {dialog && (
            <Dialog onOpenChange={open => !open && setDialog(undefined)} open>
              <DialogContent className="max-w-md">
                <DialogHeader>
                  <DialogTitle>{dialog.fromStop ? '停止对话还是取消分析？' : '确认取消本次分析？'}</DialogTitle>
                  <DialogDescription>
                    工程「{projectId}」正在进行几何测量。{dialog.fromStop && '仅停止对话会保留后台测量。'}取消分析后，本次不会生成报告。
                  </DialogDescription>
                </DialogHeader>
                <DialogFooter>
                  <Button onClick={() => setDialog(undefined)} type="button" variant="ghost">返回</Button>
                  {dialog.fromStop && (
                    <Button onClick={() => {
                      setDialog(undefined)

                      if (stillHere()) {void stopChat()}
                    }} type="button" variant="outline">仅停止对话</Button>
                  )}
                  <Button onClick={() => void cancel(dialog.run)} type="button" variant="destructive">
                    {dialog.fromStop ? '取消本次分析' : '确认取消'}
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
          )}
        </>
      )}
    </div>
  )
}
