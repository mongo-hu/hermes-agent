import type { DfmViewerTarget } from '@/store/dfm-viewer'
import type { SessionMessage } from '@/types/hermes'

import type { GatewayEventPayload } from './chat-messages'

function record(value: unknown): Record<string, unknown> {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return value as Record<string, unknown>
  }

  if (typeof value !== 'string') {
    return {}
  }

  try {
    const parsed = JSON.parse(value) as unknown

    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : {}
  } catch {
    return {}
  }
}

function stringField(...values: unknown[]): string {
  for (const value of values) {
    if (typeof value === 'string' && value.trim()) {
      return value.trim()
    }
  }

  return ''
}

function numberField(...values: unknown[]): number | undefined {
  return values.find((value): value is number => typeof value === 'number' && Number.isFinite(value))
}

export function dfmViewerTargetFromToolComplete(
  payload?: GatewayEventPayload,
  previous?: DfmViewerTarget | null
): DfmViewerTarget | null {
  return dfmViewerUpdateFromToolComplete(payload, previous)?.target ?? null
}

export function dfmViewerUpdateFromToolComplete(
  payload?: GatewayEventPayload,
  previous?: DfmViewerTarget | null
): { target: DfmViewerTarget; updateOnly?: boolean } | null {
  if (payload?.name !== 'dfm_project' && payload?.name !== 'dfm_analysis' && payload?.name !== 'clarify') {
    return null
  }

  const result = record(payload.result)
  const preview = record(result.preview)
  const run = record(result.run)
  const discoveryReview = record(result.dfm_discovery_review)
  const error = record(result.error)
  const args = record(payload.args ?? payload.arguments ?? payload.input)
  const projectId = stringField(payload.project_id, result.project_id, args.project_id)
  const failed = result.ok === false || stringField(run.status, result.status, payload.status) === 'failed'

  // A failed request has no new manifest. Keep the model visible, with the
  // failure attached only to the project that issued the request.
  if (payload.name === 'dfm_analysis' && failed && previous && projectId && projectId === previous.projectId) {
    const target = {
      ...previous,
      failure: {
        code: stringField(error.code, record(run.error).code) || 'analysis_failed',
        message:
          stringField(error.message, record(run.error).message, run.error, payload.error, payload.message) ||
          '分析未完成，请查看对话中的错误详情。'
      }
    }
    return { target }
  }

  const viewerArtifact = Array.isArray(run.artifacts)
    ? run.artifacts.map(record).find(artifact => artifact.kind === 'dfm_viewer')
    : undefined

  const manifestPath = stringField(
    payload.viewer_manifest,
    result.viewer_manifest,
    discoveryReview.viewer_manifest,
    viewerArtifact?.path,
    preview.viewer_manifest
  )

  if (!manifestPath) {
    // A ready plan or a started run supersedes the preview error before
    // there is a new viewer. Never reopen a dismissed model for this.
    if (
      payload.name === 'dfm_analysis' && previous?.failure && previous.status !== 'completed' &&
      result.ok === true && !result.error && !run.error && !payload.error &&
      projectId && projectId === previous.projectId &&
      [args.project_id, result.project_id, run.project_id].every(id => !id || id === projectId)
    ) {
      const plan = record(result.plan)
      const ready = args.action === 'plan' && plan.status === 'ready' && stringField(plan.plan_id)
      const started = args.action === 'start' && stringField(run.run_id) &&
        ['queued', 'running', 'reporting', 'succeeded'].includes(stringField(run.status))
      if (ready || started) {
        const target = { ...previous }
        delete target.failure
        return { target, updateOnly: true }
      }
    }
    return null
  }

  const discovery =
    (payload.name === 'dfm_analysis' &&
      (result.phase === 'discovery' || result.status === 'discovery_review_required' || result.status === 'discovery_confirmed')) ||
    (payload.name === 'clarify' && (discoveryReview.phase === 'discovery' || discoveryReview.status === 'discovery_confirmed'))

  const completed = payload.name === 'dfm_analysis' && !discovery

  if (completed && stringField(run.status, result.status, payload.status) !== 'succeeded') {
    return null
  }

  if (!completed && !discovery && preview.status !== 'ready') {
    return null
  }

  const revision = numberField(discoveryReview.revision, result.revision)

  const target: DfmViewerTarget = {
    manifestPath,
    projectId: stringField(payload.project_id, result.project_id, discoveryReview.project_id) || undefined,
    ...(revision !== undefined ? { revision } : {}),
    runId: stringField(payload.run_id, result.run_id, run.run_id, preview.run_id) || undefined,
    status: discovery ? 'discovery' : completed ? 'completed' : 'preview'
  }
  return { target }
}

/**
 * Recover the most recent usable DFM viewer from a persisted transcript.
 *
 * Live tool.complete events and stored tool messages carry the same result
 * payload, so history restoration deliberately goes through the same parser as
 * the live path. This keeps the viewer state derived from the session record
 * instead of introducing a second, potentially stale persistence mechanism.
 */
export function dfmViewerTargetFromSessionMessages(messages: SessionMessage[]): DfmViewerTarget | null {
  let target: DfmViewerTarget | null = null
  const argumentsByCall = new Map<string, unknown>()

  for (const message of messages) {
    if (message.role === 'assistant' && Array.isArray(message.tool_calls)) {
      for (const entry of message.tool_calls) {
        const call = record(entry)
        const id = stringField(call.id)

        if (id) {
          argumentsByCall.set(id, record(call.function).arguments ?? call.arguments)
        }
      }
    }

    if (message.role !== 'tool') {
      continue
    }

    target =
      dfmViewerTargetFromToolComplete(
        {
          name: message.tool_name || message.name,
          args: argumentsByCall.get(message.tool_call_id || ''),
          result: message.content ?? message.text ?? message.context
        },
        target
      ) ?? target
  }

  return target
}

export function dfmHtmlReportPathFromToolComplete(payload?: GatewayEventPayload): string | null {
  if (payload?.name !== 'dfm_analysis') {
    return null
  }

  const backgroundReportPath = stringField(payload.report_html)

  if (payload.status === 'succeeded' && backgroundReportPath) {
    return backgroundReportPath
  }

  const result = record(payload.result)
  const run = record(result.run)
  const report = record(result.report)
  const status = stringField(run.status, result.status, payload.status)
  const path = stringField(report.path, backgroundReportPath)
  const kind = stringField(report.kind, backgroundReportPath ? 'report_html' : '')

  if (status !== 'succeeded' || kind !== 'report_html' || !path) {
    return null
  }

  return path
}

export interface DfmHtmlReport {
  path: string
  projectId: string
  runId: string
  isFactPreview?: boolean
}

export interface DfmReportProgress {
  projectId: string
  runId: string
  status: string
  stage: string
  percent?: number
  detail?: string
}

const REPORT_STAGE_LABELS: Record<string, string> = {
  'geometrics.compute.queued': '等待几何测量',
  'geometrics.compute': '计算技术指标',
  'geometrics.batch.completed': '本批几何计算完成',
  'geometrics.evidence_validation': '校验几何证据',
  'geometrics.batch.publish': '更新判定结果',
  'thin_steel.sections': '薄钢截面测量',
  'hole_core.measure': '孔芯测量',
  main_wall_field: '主体壁厚度场计算',
  measure_rib_wall_faces: '加强筋壁面测量',
  measure_wall_thickness_faces: '壁厚测量',
  report_materialize: '固化报告输入',
  report_queued: '排队生成报告',
  report_projecting: '整理工程事实',
  report_evidence: '渲染定位证据图',
  report_rendering: '分页排版与生成事实版',
  report_fact_ready: '事实版已就绪',
  report_editing: '生成 AI 解读中',
  report_finalizing: '封装最终报告与 PDF',
  complete: '报告已完成'
}

export function formatDfmReportStage(stage?: string): string {
  if (!stage) return '正在生成报告'
  return REPORT_STAGE_LABELS[stage] || stage
}

/** Extract live reporting sub-stage progress without changing RunStatus or ArtifactRecord. */
export function dfmReportProgressFromToolEvent(payload?: GatewayEventPayload): DfmReportProgress | null {
  if (payload?.name !== 'dfm_analysis') return null
  const result = record(payload.result)
  const run = record(result.run)
  const args = record(payload.args ?? payload.arguments ?? payload.input)
  const status = stringField(run.status, result.status, payload.status)
  const stage = stringField(run.stage, result.stage, payload.stage)
  const projectId = stringField(payload.project_id, result.project_id, run.project_id, args.project_id)
  const runId = stringField(payload.run_id, result.run_id, run.run_id, args.run_id)
  const percent = numberField(payload.percent, run.progress_percent, result.progress_percent)
  const detail = stringField(payload.progress_detail, run.progress_detail, result.progress_detail)
  if (!projectId || !runId || !status) return null
  return { projectId, runId, status, stage, ...(percent !== undefined ? { percent } : {}), ...(detail ? { detail } : {}) }
}

/** Allow opening a registered report_fact_html during reporting while AI interpretation runs. */
export function dfmFactReportFromToolProgress(payload?: GatewayEventPayload): DfmHtmlReport | null {
  if (payload?.name !== 'dfm_analysis') return null
  const result = record(payload.result)
  const run = record(result.run)
  const args = record(payload.args ?? payload.arguments ?? payload.input)
  const artifact = Array.isArray(run.artifacts)
    ? run.artifacts.map(record).find(item => item.kind === 'report_fact_html')
    : undefined
  const status = stringField(run.status, result.status, payload.status)
  const path = stringField(payload.report_fact_html, artifact?.path)
  const projectId = stringField(payload.project_id, result.project_id, run.project_id, args.project_id)
  const runId = stringField(payload.run_id, result.run_id, run.run_id, args.run_id)
  const consistent = (values: unknown[]) =>
    new Set(values.map(value => stringField(value)).filter(Boolean)).size <= 1
  if (
    result.ok === false || status !== 'reporting' || !path || !projectId || !runId || !/\.html?$/i.test(path) ||
    !consistent([payload.project_id, result.project_id, run.project_id, args.project_id]) ||
    !consistent([payload.run_id, result.run_id, run.run_id, args.run_id])
  ) {
    return null
  }
  return { path, projectId, runId, isFactPreview: true }
}

/** A report is owned by a successful run, never inferred from assistant prose. */
export function dfmHtmlReportFromToolComplete(payload?: GatewayEventPayload): DfmHtmlReport | null {
  if (payload?.name !== 'dfm_analysis') {
    return null
  }

  const result = record(payload.result)
  const run = record(result.run)
  const args = record(payload.args ?? payload.arguments ?? payload.input)
  const report = record(result.report)
  const artifact = Array.isArray(run.artifacts)
    ? run.artifacts.map(record).find(item => item.kind === 'report_html')
    : undefined
  const status = stringField(run.status, result.status, payload.status)
  const path = stringField(payload.report_html, report.kind === 'report_html' ? report.path : undefined, artifact?.path)
  const projectId = stringField(payload.project_id, result.project_id, run.project_id, args.project_id)
  const runId = stringField(payload.run_id, result.run_id, run.run_id, args.run_id)
  const consistent = (values: unknown[]) =>
    new Set(values.map(value => stringField(value)).filter(Boolean)).size <= 1

  if (
    result.ok === false || status !== 'succeeded' || !path || !projectId || !runId || !/\.html?$/i.test(path) ||
    !consistent([payload.project_id, result.project_id, run.project_id, args.project_id]) ||
    !consistent([payload.run_id, result.run_id, run.run_id, args.run_id])
  ) {
    return null
  }

  return { path, projectId, runId }
}

export function dfmHtmlReportFromSessionMessages(messages: SessionMessage[]): DfmHtmlReport | null {
  let report: DfmHtmlReport | null = null
  const argumentsByCall = new Map<string, unknown>()

  for (const message of messages) {
    if (message.role === 'assistant' && Array.isArray(message.tool_calls)) {
      for (const entry of message.tool_calls) {
        const call = record(entry)
        const id = stringField(call.id)

        if (id) {
          argumentsByCall.set(id, record(call.function).arguments ?? call.arguments)
        }
      }
    }

    if (message.role === 'tool') {
      report =
        dfmHtmlReportFromToolComplete({
          name: message.tool_name || message.name,
          args: argumentsByCall.get(message.tool_call_id || ''),
          result: message.content ?? message.text ?? message.context
        }) ?? report
    }
  }

  return report
}
