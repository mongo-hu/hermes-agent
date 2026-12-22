import { describe, expect, it } from 'vitest'

import {
  dfmFactReportFromToolProgress,
  dfmHtmlReportPathFromToolComplete,
  dfmHtmlReportFromToolComplete,
  dfmHtmlReportFromSessionMessages,
  dfmReportProgressFromToolEvent,
  dfmViewerTargetFromSessionMessages,
  dfmViewerTargetFromToolComplete,
  formatDfmReportStage
} from './dfm-viewer-events'

describe('owned DFM reports', () => {
  const report = { path: 'D:/project/run_1/report.html', projectId: 'dfm_1', runId: 'run_1' }

  it('binds a successful background report to its project and run', () => {
    expect(
      dfmHtmlReportFromToolComplete({
        name: 'dfm_analysis',
        status: 'succeeded',
        report_html: report.path,
        project_id: report.projectId,
        run_id: report.runId
      })
    ).toEqual(report)
  })

  it('recovers a report from structured run artifacts and persisted call arguments', () => {
    expect(
      dfmHtmlReportFromSessionMessages([
        {
          role: 'assistant',
          content: null,
          tool_calls: [
            {
              id: 'render',
              function: {
                name: 'dfm_analysis',
                arguments: JSON.stringify({ project_id: report.projectId, run_id: report.runId })
              }
            }
          ]
        },
        {
          role: 'tool',
          tool_name: 'dfm_analysis',
          tool_call_id: 'render',
          content: JSON.stringify({
            run: { status: 'succeeded', artifacts: [{ kind: 'report_html', path: report.path }] }
          })
        },
        { role: 'assistant', content: 'MEDIA:D:/another-project/report.html' }
      ])
    ).toEqual(report)
  })

  it.each(['reporting', 'failed', 'running'])('ignores %s reports', status => {
    expect(
      dfmHtmlReportFromToolComplete({
        name: 'dfm_analysis',
        status,
        report_html: report.path,
        project_id: report.projectId,
        run_id: report.runId
      })
    ).toBeNull()
  })

  it('does not claim a path without a complete structured identity', () => {
    expect(
      dfmHtmlReportFromToolComplete({ name: 'dfm_analysis', status: 'succeeded', report_html: report.path })
    ).toBeNull()
    expect(dfmHtmlReportFromSessionMessages([{ role: 'assistant', content: `MEDIA:${report.path}` }])).toBeNull()
  })

  it('rejects conflicting project or run identities instead of choosing one', () => {
    for (const args of [{ project_id: 'other-project' }, { run_id: 'other-run' }]) {
      expect(dfmHtmlReportFromToolComplete({
        name: 'dfm_analysis', status: 'succeeded', report_html: report.path,
        project_id: report.projectId, run_id: report.runId, args
      })).toBeNull()
    }
  })
})

describe('dfmViewerTargetFromToolComplete', () => {
  it('clears a historical review failure after an authoritative review read', () => {
    const manifestPath = 'C:/hermes/discovery/dfm_discovery_viewer.json'
    const target = dfmViewerTargetFromToolComplete({
      name: 'dfm_analysis',
      args: { action: 'review_context', project_id: 'dfm_1' },
      result: { ok: true, project_id: 'dfm_1', phase: 'discovery',
        status: 'clarification_required', revision: 26, viewer_manifest: manifestPath }
    }, { projectId: 'dfm_1', manifestPath, status: 'discovery', revision: 24,
      failure: { code: 'review_group_stale', message: 'already closed' } })
    expect(target?.revision).toBe(26)
    expect(target?.failure).toBeUndefined()
  })

  it.each(['clarification_required', 'forming_scope_review_required'])(
    'refreshes the committed discovery view while the workflow is %s',
    status => {
      const state = { project_id: 'dfm_1', phase: 'discovery', status, revision: 24 }
      const manifestPath = 'C:\\hermes\\discovery\\dfm_discovery_viewer.json'
      for (const name of ['clarify', 'dfm_analysis']) {
        const target = dfmViewerTargetFromToolComplete({
          name,
          result: name === 'clarify'
            ? { dfm_discovery_review: state, viewer_manifest: manifestPath }
            : { ...state, viewer_manifest: manifestPath }
        })
        expect(target).toMatchObject({ manifestPath, projectId: 'dfm_1', revision: 24, status: 'discovery' })
      }
    }
  )

  it('opens an embedded preview after STEP registration', () => {
    const target = dfmViewerTargetFromToolComplete({
      name: 'dfm_project',
      result: JSON.stringify({
        project_id: 'dfm_1',
        preview: {
          run_id: 'preview_1',
          status: 'ready',
          viewer_manifest: 'C:\\hermes\\dfm_viewer.json'
        },
        viewer_manifest: 'C:\\hermes\\dfm_viewer.json'
      })
    })

    expect(target).toEqual({
      manifestPath: 'C:\\hermes\\dfm_viewer.json',
      projectId: 'dfm_1',
      runId: 'preview_1',
      status: 'preview'
    })
  })

  it('replaces the preview with completed findings', () => {
    const target = dfmViewerTargetFromToolComplete({
      name: 'dfm_analysis',
      project_id: 'dfm_1',
      run_id: 'run_1',
      status: 'succeeded',
      viewer_manifest: 'C:\\hermes\\completed\\dfm_viewer.json'
    })

    expect(target).toEqual({
      manifestPath: 'C:\\hermes\\completed\\dfm_viewer.json',
      projectId: 'dfm_1',
      runId: 'run_1',
      status: 'completed'
    })
  })

  it('opens editable Discovery regions before planning', () => {
    const target = dfmViewerTargetFromToolComplete({
      name: 'dfm_analysis',
      result: {
        project_id: 'dfm_1',
        revision: 17,
        status: 'discovery_review_required',
        viewer_manifest: 'C:\\hermes\\discovery\\dfm_discovery_viewer.json'
      }
    })

    expect(target).toEqual({
      manifestPath: 'C:\\hermes\\discovery\\dfm_discovery_viewer.json',
      projectId: 'dfm_1',
      revision: 17,
      runId: undefined,
      status: 'discovery'
    })
  })

  it('refreshes Discovery regions after the bound confirmation question', () => {
    const target = dfmViewerTargetFromToolComplete({
      name: 'clarify',
      result: {
        dfm_discovery_review: {
          project_id: 'dfm_1',
          revision: 20,
          status: 'discovery_confirmed',
          viewer_manifest: 'C:\\hermes\\discovery\\dfm_discovery_viewer.json'
        }
      }
    })

    expect(target).toEqual({
      manifestPath: 'C:\\hermes\\discovery\\dfm_discovery_viewer.json',
      projectId: 'dfm_1',
      revision: 20,
      runId: undefined,
      status: 'discovery'
    })
  })

  it('opens the completed manifest from a successful run result', () => {
    const target = dfmViewerTargetFromToolComplete({
      name: 'dfm_analysis',
      result: {
        project_id: 'dfm_1',
        run: {
          run_id: 'run_1',
          status: 'succeeded',
          artifacts: [{ kind: 'dfm_viewer', path: 'C:\\hermes\\runs\\run_1\\dfm_viewer.json' }]
        }
      }
    })

    expect(target).toEqual({
      manifestPath: 'C:\\hermes\\runs\\run_1\\dfm_viewer.json',
      projectId: 'dfm_1',
      runId: 'run_1',
      status: 'completed'
    })
  })

  it('ignores unavailable previews and failed analyses', () => {
    expect(
      dfmViewerTargetFromToolComplete({
        name: 'dfm_project',
        result: { preview: { status: 'unavailable' } }
      })
    ).toBeNull()
    expect(
      dfmViewerTargetFromToolComplete({
        name: 'dfm_analysis',
        status: 'failed',
        viewer_manifest: 'C:\\unexpected.json'
      })
    ).toBeNull()
  })
})

describe('dfmHtmlReportPathFromToolComplete', () => {
  it('returns a completed HTML report path from the render_html result', () => {
    expect(
      dfmHtmlReportPathFromToolComplete({
        name: 'dfm_analysis',
        result: JSON.stringify({
          report: {
            kind: 'report_html',
            path: 'C:\\hermes\\runs\\run_1\\artifacts\\report.html'
          },
          run: { status: 'succeeded' }
        })
      })
    ).toBe('C:\\hermes\\runs\\run_1\\artifacts\\report.html')
  })

  it('returns a completed HTML report path from a background render event', () => {
    expect(
      dfmHtmlReportPathFromToolComplete({
        name: 'dfm_analysis',
        status: 'succeeded',
        report_html: 'C:\\hermes\\runs\\run_1\\artifacts\\report.html'
      })
    ).toBe('C:\\hermes\\runs\\run_1\\artifacts\\report.html')
  })

  it('ignores report-pending runs and non-HTML artifacts', () => {
    expect(
      dfmHtmlReportPathFromToolComplete({
        name: 'dfm_analysis',
        result: {
          report: { kind: 'report_html', path: 'C:\\pending\\report.html' },
          run: { status: 'reporting' }
        }
      })
    ).toBeNull()
    expect(
      dfmHtmlReportPathFromToolComplete({
        name: 'dfm_analysis',
        result: {
          report: { kind: 'report_markdown', path: 'C:\\done\\dfm_report.md' },
          run: { status: 'succeeded' }
        }
      })
    ).toBeNull()
  })
})

describe('dfmViewerTargetFromSessionMessages', () => {
  it('restores the latest successful DFM viewer from persisted tool messages', () => {
    const target = dfmViewerTargetFromSessionMessages([
      { content: 'analyze this part', role: 'user' },
      {
        content: JSON.stringify({
          project_id: 'dfm_old',
          preview: {
            run_id: 'preview_old',
            status: 'ready',
            viewer_manifest: 'C:\\hermes\\old\\dfm_viewer.json'
          }
        }),
        role: 'tool',
        tool_name: 'dfm_project'
      },
      {
        content: JSON.stringify({
          project_id: 'dfm_1',
          run: {
            artifacts: [{ kind: 'dfm_viewer', path: 'C:\\hermes\\runs\\run_1\\dfm_viewer.json' }],
            run_id: 'run_1',
            status: 'succeeded'
          }
        }),
        role: 'tool',
        tool_name: 'dfm_analysis'
      }
    ])

    expect(target).toEqual({
      manifestPath: 'C:\\hermes\\runs\\run_1\\dfm_viewer.json',
      projectId: 'dfm_1',
      runId: 'run_1',
      status: 'completed'
    })
  })

  it('returns null for a history without a usable DFM manifest', () => {
    expect(
      dfmViewerTargetFromSessionMessages([
        { content: 'hello', role: 'user' },
        { content: '{"status":"failed"}', role: 'tool', tool_name: 'dfm_analysis' }
      ])
    ).toBeNull()
  })
})

describe('DFM analysis failures', () => {
  const preview = { manifestPath: 'C:/model/dfm_viewer.json', projectId: 'dfm_1', status: 'preview' as const }
  const error = { code: 'geometry_protocol_invalid', message: 'Duplicate coverage identities.' }

  it('keeps the current model and surfaces a matching analysis failure', () => {
    expect(
      dfmViewerTargetFromToolComplete(
        {
          name: 'dfm_analysis',
          args: { project_id: 'dfm_1' },
          result: { ok: false, error }
        },
        preview
      )
    ).toEqual({ ...preview, failure: error })
  })

  it('does not attach another project or an unidentified failure to the visible model', () => {
    for (const project_id of ['dfm_other', undefined]) {
      expect(
        dfmViewerTargetFromToolComplete(
          {
            name: 'dfm_analysis',
            args: { project_id },
            result: { ok: false, error }
          },
          preview
        )
      ).toBeNull()
    }
  })

  it('clears a stale failure on the same preview after a successful start without a manifest', () => {
    const previous = { ...preview, runId: 'preview_1', failure: error }
    const args = { action: 'start', project_id: 'dfm_1' }
    const result = { ok: true, project_id: 'dfm_1', run: { run_id: 'run_1', status: 'queued', error: null } }
    const event = { name: 'dfm_analysis', args, result }

    expect(dfmViewerTargetFromToolComplete(event, previous)).toEqual({ ...preview, runId: 'preview_1' })
    expect(previous.failure).toEqual(error)
    expect(dfmViewerTargetFromToolComplete(event, preview)).toBeNull()
    expect(dfmViewerTargetFromToolComplete({ ...event, args: { ...args, action: 'status' } }, previous)).toBeNull()
    expect(dfmViewerTargetFromToolComplete({ ...event, args: { ...args, project_id: 'other' } }, previous)).toBeNull()
    for (const status of ['blocked', 'cancelled']) {
      const run = { ...result.run, status }
      expect(dfmViewerTargetFromToolComplete({ ...event, result: { ...result, run } }, previous)).toBeNull()
    }
    const run = { ...result.run, status: 'failed', error }
    expect(dfmViewerTargetFromToolComplete({ ...event, result: { ...result, run } }, previous)?.failure).toEqual(error)
  })

  it('replays status failure followed by a ready plan without replacing the discovery model', () => {
    const plan = { plan_id: 'p', status: 'ready' }
    const result = { ok: true, project_id: 'dfm_1', plan }
    const discovery = { ...preview, status: 'discovery' as const, revision: 7 }
    const failed = { ...discovery, failure: error }
    expect(dfmViewerTargetFromToolComplete({
      name: 'dfm_analysis', args: { action: 'plan' }, result: { ...result, plan: { ...plan, status: 'waiting_input' } }
    }, failed)).toBeNull()
    expect(dfmViewerTargetFromSessionMessages([
      { role: 'tool', tool_name: 'dfm_analysis', content: {
        phase: 'discovery', project_id: 'dfm_1', revision: 7, viewer_manifest: preview.manifestPath
      } },
      { role: 'assistant', content: null, tool_calls: [
        { id: 'before', function: { name: 'dfm_analysis', arguments: '{"project_id":"dfm_1","action":"status"}' } },
        { id: 'after', function: { name: 'dfm_analysis', arguments: '{"project_id":"dfm_1","action":"plan"}' } }
      ] },
      { role: 'tool', tool_call_id: 'before', tool_name: 'dfm_analysis',
        content: { ok: false, error: { code: 'run_not_found', message: 'No run.' } } },
      { role: 'tool', tool_call_id: 'after', tool_name: 'dfm_analysis', content: JSON.stringify(result) }
    ])).toEqual(discovery)
  })

  it('clears the failure when a later discovery succeeds', () => {
    const target = dfmViewerTargetFromToolComplete(
      {
        name: 'dfm_analysis',
        result: {
          project_id: 'dfm_1',
          status: 'discovery_review_required',
          viewer_manifest: 'C:/model/discovery.json'
        }
      },
      { ...preview, failure: error }
    )
    expect(target?.status).toBe('discovery')
    expect(target?.failure).toBeUndefined()
  })

  it('restores the failure after reopening a session using its persisted tool-call arguments', () => {
    expect(
      dfmViewerTargetFromSessionMessages([
        {
          role: 'tool',
          tool_name: 'dfm_project',
          content: { project_id: 'dfm_1', preview: { status: 'ready', viewer_manifest: preview.manifestPath } }
        },
        {
          role: 'assistant',
          content: null,
          tool_calls: [
            {
              id: 'discover_1',
              function: { name: 'dfm_analysis', arguments: '{"project_id":"dfm_1","action":"discover"}' }
            }
          ]
        },
        {
          role: 'tool',
          tool_call_id: 'discover_1',
          tool_name: 'dfm_analysis',
          content: JSON.stringify({ ok: false, error })
        }
      ])
    ).toEqual({ ...preview, runId: undefined, failure: error })
  })

  it('surfaces a background failed run without replacing the manifest', () => {
    expect(
      dfmViewerTargetFromToolComplete(
        {
          name: 'dfm_analysis',
          project_id: 'dfm_1',
          status: 'failed',
          message: 'Worker stopped.'
        },
        preview
      )?.failure?.message
    ).toBe('Worker stopped.')
  })
})

describe('DFM report progress and early fact preview events', () => {
  it('maps report sub-stages to Chinese status labels', () => {
    expect(formatDfmReportStage('report_projecting')).toBe('整理工程事实')
    expect(formatDfmReportStage('report_evidence')).toBe('渲染定位证据图')
    expect(formatDfmReportStage('report_rendering')).toBe('分页排版与生成事实版')
    expect(formatDfmReportStage('report_fact_ready')).toBe('事实版已就绪')
    expect(formatDfmReportStage('report_editing')).toBe('生成 AI 解读中')
    expect(formatDfmReportStage('report_finalizing')).toBe('封装最终报告与 PDF')
  })

  it('keeps local geometry counts separate from overall progress', () => {
    const progress = dfmReportProgressFromToolEvent({
      name: 'dfm_analysis', status: 'running', project_id: 'p', run_id: 'r', percent: 51,
      stage: 'thin_steel.sections', progress_detail: '候选面对 5/10'
    })
    expect(progress?.detail).toBe('候选面对 5/10')
    expect(progress?.percent).toBe(51)
    expect(formatDfmReportStage(progress?.stage)).toBe('薄钢截面测量')
  })

  it('extracts progress and early fact report target from background progress events', () => {
    const ev = {
      name: 'dfm_analysis',
      project_id: 'dfm_1',
      run_id: 'run_9',
      status: 'reporting',
      stage: 'report_fact_ready',
      percent: 97,
      report_fact_html: 'D:/proj/runs/run_9/artifacts/report_candidates/abc/report.html'
    }
    const prog = dfmReportProgressFromToolEvent(ev)
    expect(prog).toEqual({
      projectId: 'dfm_1',
      runId: 'run_9',
      status: 'reporting',
      stage: 'report_fact_ready',
      percent: 97
    })
    expect(dfmFactReportFromToolProgress(ev)).toEqual({
      path: 'D:/proj/runs/run_9/artifacts/report_candidates/abc/report.html',
      projectId: 'dfm_1',
      runId: 'run_9',
      isFactPreview: true
    })
  })
})

it('keeps a failed DFM run terminal and shows only its forwarded timeout message', () => {
  const previous = { manifestPath: 'C:/part/dfm_viewer.json', projectId: 'p', status: 'preview' as const }
  const message = '几何测量等待超时（时限 900 秒），本次任务已停止。最后进度：薄钢截面测量。'
  const payload = { name: 'dfm_analysis', project_id: 'p', run_id: 'r', status: 'failed', stage: 'failed',
    preview: message, text: message, message }
  expect(dfmViewerTargetFromToolComplete(payload, previous)?.failure?.message).toBe(message)
  expect(dfmReportProgressFromToolEvent(payload)?.status).toBe('failed')
  expect(dfmViewerTargetFromToolComplete({ ...payload, project_id: 'other' }, previous)).toBeNull()
  expect(dfmViewerTargetFromToolComplete({ ...payload, message: undefined }, previous)?.failure?.message)
    .toBe('分析未完成，请查看对话中的错误详情。')
})
