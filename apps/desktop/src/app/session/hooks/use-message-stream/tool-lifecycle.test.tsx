import { QueryClient } from '@tanstack/react-query'
import { act, cleanup, render, waitFor } from '@testing-library/react'
import { useEffect, useRef } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { ClientSessionState } from '@/app/types'
import { createClientSessionState } from '@/lib/chat-runtime'
import {
  $dfmReportProgressMap,
  $dfmViewerTargets,
  $dismissedDfmViewers,
  clearDfmViewers,
  dismissDfmViewer,
  showDfmViewer
} from '@/store/dfm-viewer'
import type { RpcEvent } from '@/types/hermes'

import { useMessageStream } from './index'

const sessionId = 'tool-lifecycle-session'
const run = { name: 'dfm_analysis', project_id: 'dfm_1', run_id: 'run_1' }
const states = new Map<string, ClientSessionState>()
let handleEvent: ((event: RpcEvent) => void) | null = null

function Harness() {
  const activeSessionIdRef = useRef<string | null>(sessionId)
  const sessionStateByRuntimeIdRef = useRef(states)
  const queryClientRef = useRef(new QueryClient())

  const stream = useMessageStream({
    activeSessionIdRef,
    hydrateFromStoredSession: vi.fn(async () => undefined),
    queryClient: queryClientRef.current,
    refreshHermesConfig: vi.fn(async () => undefined),
    refreshSessions: vi.fn(async () => undefined),
    sessionStateByRuntimeIdRef,
    updateSessionState: (id, updater) => {
      const next = updater(states.get(id) ?? createClientSessionState())

      states.set(id, next)

      return next
    }
  })

  useEffect(() => {
    handleEvent = stream.handleGatewayEvent
  }, [stream.handleGatewayEvent])

  return null
}

afterEach(() => {
  cleanup()
  states.clear()
  handleEvent = null
  clearDfmViewers()
  $dfmReportProgressMap.set({})
  vi.restoreAllMocks()
})

describe('desktop tool lifecycle', () => {
  it('keeps a resumed, interrupted chat idle while the background measurement progresses and cancels', () => {
    const restored = createClientSessionState(sessionId, [
      { id: 'ended', role: 'assistant', parts: [{ type: 'text', text: 'Operation interrupted.' }] }
    ])
    states.set(sessionId, restored)
    render(<Harness />)

    act(() => handleEvent!({
      session_id: sessionId, type: 'tool.progress', payload: { ...run, status: 'running', percent: 13 }
    }))
    expect($dfmReportProgressMap.get()[sessionId]).toMatchObject({ runId: 'run_1', percent: 13 })
    expect(states.get(sessionId)).toEqual(restored)

    act(() => handleEvent!({
      session_id: sessionId, type: 'tool.complete', payload: { ...run, status: 'cancelled' }
    }))
    expect($dfmReportProgressMap.get()[sessionId]).toBeUndefined()
    expect(states.get(sessionId)).toEqual(restored)
  })

  it('does not let an old cancellation rewrite a new tool call, clear a question or remove newer progress', () => {
    render(<Harness />)
    act(() => {
      handleEvent!({ session_id: sessionId, type: 'message.start' })
      handleEvent!({ session_id: sessionId, type: 'tool.start', payload: { name: run.name, tool_id: 'call-1' } })
      handleEvent!({
        session_id: sessionId, type: 'tool.complete',
        payload: { name: run.name, tool_id: 'call-1', result: { project_id: 'dfm_1', run_id: 'run_2', status: 'running' } }
      })
    })
    const active = { ...states.get(sessionId)!, needsInput: true }
    states.set(sessionId, active)
    expect(active.messages[0]?.parts[0]).toMatchObject({ result: { run_id: 'run_2' } })
    act(() => handleEvent!({
      session_id: sessionId, type: 'tool.complete', payload: { ...run, tool_id: 'call-1', status: 'cancelled' }
    }))
    expect(states.get(sessionId)).toEqual(active)
    expect($dfmReportProgressMap.get()[sessionId]?.runId).toBe('run_2')
  })

  it('still delivers background results and timeout details to their own viewer without starting a reply', () => {
    render(<Harness />)
    const other = 'other-session'
    const manifest = 'C:/dfm/viewer.json'
    act(() => handleEvent!({
      session_id: other, type: 'tool.complete', payload: { ...run, status: 'succeeded', viewer_manifest: manifest }
    }))
    expect($dfmViewerTargets.get()[other]).toMatchObject({ status: 'completed', manifestPath: manifest })
    act(() => handleEvent!({
      session_id: other, type: 'tool.complete', payload: { ...run, run_id: 'run_2', status: 'failed', message: '测量超时' }
    }))
    expect($dfmViewerTargets.get()[other]?.failure?.message).toBe('测量超时')
    expect(states.has(other)).toBe(false)
    expect(states.has(sessionId)).toBe(false)
  })

  it('renders one completed row when an id-less generating event precedes a DFM call', async () => {
    render(<Harness />)
    await waitFor(() => expect(handleEvent).not.toBeNull())

    act(() => {
      handleEvent!({ payload: { name: 'dfm_analysis' }, session_id: sessionId, type: 'tool.generating' })
      handleEvent!({
        payload: { context: '', name: 'dfm_analysis', tool_id: 'call-1' },
        session_id: sessionId,
        type: 'tool.start'
      })
      handleEvent!({
        payload: { name: 'dfm_analysis', result: { feature_counts: { main_wall: 1 } }, tool_id: 'call-1' },
        session_id: sessionId,
        type: 'tool.complete'
      })
    })

    const toolParts = states
      .get(sessionId)
      ?.messages.flatMap(message => message.parts.filter(part => part.type === 'tool-call'))

    expect(toolParts).toHaveLength(1)
    expect(toolParts?.[0]).toMatchObject({ toolCallId: 'call-1', result: { feature_counts: { main_wall: 1 } } })
  })

  it('clears the preview error after planning without reopening a dismissed viewer', async () => {
    render(<Harness />)
    await waitFor(() => expect(handleEvent).not.toBeNull())
    const preview = { manifestPath: 'C:/preview.json', projectId: 'dfm_1', status: 'preview' as const }
    const failure = { code: 'run_not_found', message: 'Start an analysis first.' }
    showDfmViewer(sessionId, { ...preview, failure }, { activate: false })
    dismissDfmViewer(sessionId)
    act(() => {
      handleEvent!({
        payload: {
          name: 'dfm_analysis', tool_id: 'plan',
          args: { project_id: 'dfm_1', action: 'plan' },
          result: { ok: true, project_id: 'dfm_1', plan: { plan_id: 'p', status: 'ready' } }
        },
        session_id: sessionId,
        type: 'tool.complete'
      })
    })
    expect($dfmViewerTargets.get()[sessionId]).toEqual(preview)
    expect($dismissedDfmViewers.get()[sessionId]).toBe(true)
  })

  it('advances the in-place Discovery manifest revision after its bound confirmation', async () => {
    render(<Harness />)
    await waitFor(() => expect(handleEvent).not.toBeNull())

    showDfmViewer(
      sessionId,
      {
        manifestPath: 'C:\\dfm\\discovery_viewer.json',
        projectId: 'dfm_1',
        revision: 17,
        status: 'discovery'
      },
      { activate: false }
    )
    act(() => {
      handleEvent!({
        payload: {
          name: 'clarify',
          result: {
            dfm_discovery_review: {
              project_id: 'dfm_1',
              revision: 20,
              status: 'discovery_confirmed',
              viewer_manifest: 'C:\\dfm\\discovery_viewer.json'
            }
          },
          tool_id: 'confirm-discovery'
        },
        session_id: sessionId,
        type: 'tool.complete'
      })
    })

    expect($dfmViewerTargets.get()[sessionId]).toEqual({
      manifestPath: 'C:\\dfm\\discovery_viewer.json',
      projectId: 'dfm_1',
      revision: 20,
      runId: undefined,
      status: 'discovery'
    })
  })
})
