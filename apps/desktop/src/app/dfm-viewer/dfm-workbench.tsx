import { useStore } from '@nanostores/react'
import { type ReactNode, useEffect, useState } from 'react'

import { Codicon } from '@/components/ui/codicon'
import type { DfmContinuationInput } from '@/lib/dfm-continuation'
import { formatDfmReportStage } from '@/lib/dfm-viewer-events'
import { $dfmReportProgress, type DfmViewerTarget, type LiveDfmReportProgress } from '@/store/dfm-viewer'
import { notifyError } from '@/store/notifications'
import { $dfmReportRecord, $previewTarget, setPreviewTarget } from '@/store/preview'

import { PreviewPane } from '../chat/right-rail/preview-pane'
import { titlebarHeaderBaseClass } from '../shell/titlebar'

import { DfmMeasurement, type DfmMeasurementActions } from './dfm-measurement'
import { DfmViewerPane } from './dfm-viewer-pane'
import { useReportEdition } from './use-report-edition'
import { useReportPreview } from './use-report-preview'

const STATUS_COPY: Record<DfmViewerTarget['status'], string> = {
  completed: '分析完成',
  discovery: '特征审核',
  preview: '模型预览'
}

interface DfmWorkbenchProps {
  analysisView: ReactNode
  measurementActions?: DfmMeasurementActions
  onContinueAnalysis?: (options: DfmContinuationInput) => Promise<boolean>
  target: DfmViewerTarget | null
}

function RunElapsed({ started, label = '本次运行' }: { started: number; label?: string }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [])
  const seconds = Math.max(0, Math.floor((now - started) / 1000))
  return <span className="tabular-nums">{label} {Math.floor(seconds / 60)}分{String(seconds % 60).padStart(2, '0')}秒</span>
}

function RunProgress({ progress, exporting }: { progress: LiveDfmReportProgress; exporting?: boolean }) {
  const { stage, status, createdAt, updatedAt, detail, percent: value } = progress
  const reporting = status === 'reporting'
  const interpretation = reporting && stage === 'report_editing'
  const arranging = reporting && stage === 'report_finalizing'
  const percent = interpretation || arranging || exporting ? undefined : value
  const step = interpretation ? '等待 AI 解读'
    : exporting ? '正在生成 PDF'
      : arranging ? '正在编排 AI 版报告'
        : formatDfmReportStage(stage || (reporting ? 'report_queued' : 'starting'))
  // Keep raw feature identities available on hover without pushing the
  // changing counts offscreen, especially in a narrow workbench.
  const counts = detail?.split(' · ').filter(part => !part.startsWith('本组第 ') || !detail.includes('定位页 '))
  const visibleDetail = counts?.filter(part => !/^(feature-|G_)/.test(part)).join(' · ') || counts?.join(' · ')
  return (
    <div className="basis-full space-y-1 text-xs text-muted-foreground">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="font-medium text-foreground" role="status">
          {reporting ? '报告生成中 · ' : ''}{step}
        </span>
        {percent !== undefined && <span className="tabular-nums">总进度 {percent}%</span>}
        {interpretation && progress.aiWaitStartedAt !== undefined && <RunElapsed started={progress.aiWaitStartedAt} label="已等待" />}
        {createdAt !== undefined && <RunElapsed started={createdAt} />}
        {updatedAt !== undefined && <span className="ml-auto tabular-nums">更新于 {new Date(updatedAt).toLocaleTimeString('zh-CN', { hour12: false })}</span>}
      </div>
      {visibleDetail && <div className="break-all tabular-nums" title={detail}>{visibleDetail}</div>}
      <progress aria-label="DFM 分析总进度" className="block h-1 w-full accent-primary" max={100} value={percent} />
    </div>
  )
}

export function DfmWorkbench({ analysisView, measurementActions, onContinueAnalysis, target }: DfmWorkbenchProps) {
  const record = useStore($dfmReportRecord)
  const preview = useStore($previewTarget)
  const reportProgress = useStore($dfmReportProgress)
  const candidate = useReportPreview(target, reportProgress)
  const saved = record?.normalized.dfmReport
  const available = saved && (!target || (target.projectId === saved.projectId && (!target.runId || target.runId === saved.runId)))
    ? record.normalized : null
  const [reading, setReading] = useState<typeof preview>(null)
  useEffect(() => {
    if (preview?.dfmReport && preview.url === available?.url && !saved?.isFactPreview) setReading(preview)
    else if (!preview) setReading(null)
  }, [available?.url, preview, saved?.isFactPreview])
  const next = candidate.current?.target ?? available
  const readingPrevious = preview === reading && preview?.dfmReport && next?.dfmReport &&
    preview.dfmReport.sessionId === next.dfmReport.sessionId &&
    preview.dfmReport.projectId === next.dfmReport.projectId &&
    preview.dfmReport.runId !== next.dfmReport.runId
  const early = readingPrevious || (available && !saved?.isFactPreview && saved?.runId === candidate.current?.target.dfmReport?.runId)
    ? undefined : candidate.current
  const report = readingPrevious ? preview : early?.target ?? available
  const identity = report?.dfmReport
  const waitingPdf = Boolean(early && early.state !== 'ready')
  const disabled = waitingPdf && (!candidate.connected || candidate.pending)
  const openReport = () => {
    candidate.manual()
    if (waitingPdf) void candidate.open()
    else if (report) setPreviewTarget(report)
  }
  const reloadReport = async () => {
    if (!waitingPdf || await candidate.reload()) setReloadRequest(value => value + 1)
  }
  const isFactPreview = Boolean(report?.dfmReport?.isFactPreview)
  const activeProgress =
    reportProgress &&
    ['queued', 'running', 'reporting'].includes(reportProgress.status) &&
    (!target || (target.projectId === reportProgress.projectId && (!target.runId || target.runId === reportProgress.runId)))
      ? reportProgress
      : null
  const reportKey = report ? `${identity?.sessionId}:${identity?.projectId}:${identity?.runId}:${report.url}` : ''
  const showingReport = Boolean(
    report &&
    preview &&
    preview.dfmReport &&
    preview.dfmReport.sessionId === identity?.sessionId &&
    preview.dfmReport.projectId === identity?.projectId &&
    preview.dfmReport.runId === identity?.runId &&
    preview.url === report.url
  )
  const edition = useReportEdition(identity)
  const fallback = !activeProgress && (!target?.failure || identity?.interruption === 'cancelled') && edition.notice
  const [openedReportKey, setOpenedReportKey] = useState('')
  const [reloadRequest, setReloadRequest] = useState(0)
  const [reportSideBySide, setReportSideBySide] = useState(false)
  const [savingReport, setSavingReport] = useState(false)
  const [exportingPdf, setExportingPdf] = useState<'white' | 'black' | null>(null)
  const expandedReading = showingReport && !reportSideBySide

  useEffect(() => setReportSideBySide(false), [reportKey])

  useEffect(() => {
    if (showingReport) setOpenedReportKey(reportKey)
  }, [reportKey, showingReport])

  async function openReportExternally() {
    if (!report || (waitingPdf && !(await candidate.reload()))) return

    try {
      if (!window.hermesDesktop?.openPreviewInBrowser) throw new Error('桌面浏览器入口不可用。')
      await window.hermesDesktop.openPreviewInBrowser(report.url)
    } catch (error) {
      notifyError(error, '无法打开报告')
    }
  }

  async function saveReport() {
    if (!report || savingReport) return
    setSavingReport(true)
    try {
      if (!window.hermesDesktop?.savePreviewFile) throw new Error('桌面报告保存入口不可用。')
      // The main bridge serializes this webview's current document. A cancelled
      // file picker returns false and leaves its pending edits unchanged.
      await window.hermesDesktop.savePreviewFile(report.path || report.url)
    } catch (error) {
      notifyError(error, '无法另存报告')
    } finally {
      setSavingReport(false)
    }
  }

  async function exportReportPdf(dark: boolean) {
    if (!report || waitingPdf || exportingPdf) return
    setExportingPdf(dark ? 'black' : 'white')
    try {
      if (!window.hermesDesktop?.exportReportPdf) throw new Error('桌面 PDF 导出入口不可用。')
      await window.hermesDesktop.exportReportPdf(report.path || report.url, { dark, printBackground: true })
    } catch (error) {
      notifyError(error, dark ? '无法导出黑色 PDF' : '无法导出白色 PDF')
    } finally {
      setExportingPdf(null)
    }
  }

  return (
    <section className="grid h-full min-h-0 grid-rows-[auto_minmax(0,1fr)] overflow-hidden bg-(--ui-chat-surface-background)">
      <header className={titlebarHeaderBaseClass}>
        <div className="flex min-w-0 flex-1 items-center gap-3">
          <div className="flex min-w-0 items-center gap-2">
            <span className="grid size-5 shrink-0 place-items-center rounded bg-primary/12 text-primary">
              <Codicon name="symbol-structure" size="0.75rem" />
            </span>
            <strong className="truncate text-[0.75rem] font-semibold text-foreground">DFM 分析工作台</strong>
            {(target?.projectId || target?.runId || identity?.projectId) && (
              <span className="hidden max-w-52 truncate text-[0.6875rem] text-(--ui-text-tertiary) xl:inline">
                {target?.projectId || target?.runId || identity?.projectId}
              </span>
            )}
          </div>

          <div className="ml-auto hidden items-center gap-3 text-[0.6875rem] text-(--ui-text-tertiary) lg:flex">
            <span className="inline-flex items-center gap-1.5">
              <Codicon name="comment-discussion" size="0.75rem" />
              分析过程
            </span>
            <span className="h-3 w-px bg-(--ui-stroke-tertiary)" />
            <span className="inline-flex items-center gap-1.5">
              <Codicon name="symbol-structure" size="0.75rem" />
              三维模型与问题
            </span>
          </div>

          <span
            aria-label="DFM 分析状态"
            className="inline-flex shrink-0 items-center gap-1.5 text-[0.6875rem] text-(--ui-text-secondary)"
            role="status"
            title={target?.failure?.message}
          >
            <span
              className={`size-1.5 rounded-full ${
                target?.failure
                  ? 'bg-red-500'
                  : activeProgress
                    ? 'bg-sky-500'
                    : fallback
                      ? 'bg-amber-500'
                      : !target || target.status === 'completed'
                        ? 'bg-emerald-500'
                        : target.status === 'discovery'
                          ? 'bg-amber-500'
                          : 'bg-sky-500'
              }`}
            />
            {target?.failure
              ? '分析未完成'
              : activeProgress
                ? (activeProgress.status === 'reporting' ? '生成报告' : '分析中')
                : fallback
                  ? '事实版报告'
                  : edition.hasAi
                    ? 'AI 版报告'
                    : target
                      ? STATUS_COPY[target.status]
                      : '报告已生成'}
          </span>
        </div>
      </header>

      <div className={`grid min-h-0 overflow-hidden ${expandedReading
        ? 'grid-cols-1 grid-rows-1'
        : 'grid-rows-[minmax(14rem,0.8fr)_minmax(20rem,1.2fr)] lg:grid-cols-[minmax(18rem,0.72fr)_minmax(34rem,1.45fr)] lg:grid-rows-1'}`}>
        <section
          aria-label="分析过程"
          className="min-h-0 overflow-hidden border-b border-(--ui-stroke-tertiary) lg:border-b-0 lg:border-r"
          hidden={expandedReading}
        >
          {analysisView}
        </section>
        <section aria-label="三维模型与问题" className="grid min-h-0 grid-rows-[auto_minmax(0,1fr)] overflow-hidden">
          <div className="flex flex-wrap items-center gap-2 border-b border-(--ui-stroke-tertiary) px-3 py-2">
            <div aria-label="分析结果视图" className="flex gap-2" role="tablist">
              <button
                className="rounded px-3 py-1 text-sm aria-selected:bg-primary/12 aria-selected:text-primary disabled:opacity-50"
                aria-selected={!showingReport}
                disabled={!target}
                onClick={() => { candidate.manual(); setPreviewTarget(null) }}
                role="tab"
                type="button"
              >
                模型
              </button>
              <button
                className="rounded px-3 py-1 text-sm aria-selected:bg-primary/12 aria-selected:text-primary disabled:opacity-50"
                aria-selected={showingReport}
                disabled={!report || disabled}
                onClick={openReport}
                role="tab"
                type="button"
              >
                报告
              </button>
            </div>
            {measurementActions && target?.projectId && (
              <DfmMeasurement projectId={target.projectId} {...measurementActions} />
            )}
            {target?.failure?.code === 'report_catalog_missing' && (
              <div className="basis-full rounded bg-amber-500/10 px-3 py-2 text-xs leading-5" role="alert">
                识别已暂停，模型和已确认参数已保留。
                <details key={target.projectId}>
                  <summary className="cursor-pointer text-primary">查看升级步骤</summary>
                  <p>请在当前后台的 Python 环境和档案中运行 <code>hermes dfm upgrade-rules --check</code>，核对档案路径、规则源和开关。</p>
                  <p>如需升级，先等待其他分析结束并关闭后台，再运行 <code>hermes dfm upgrade-rules</code>。从原入口重启，回到本工程发送“继续分析”。</p>
                  <p>安装版或开发环境可用后台的 Python 执行 <code>python -m hermes_cli.main dfm upgrade-rules --check</code>。命名档案在 dfm 前加 <code>--profile 档案名</code>。请先核对实际档案路径。</p>
                  <p>急需旧报告时，可在停服后将 <code>dfm.report.enabled</code> 临时设为 <code>false</code>，重启后台，升级后删除该临时设置。</p>
                  <button className="text-primary underline" onClick={event => event.currentTarget.closest('details')?.removeAttribute('open')} type="button">暂不更新</button>
                </details>
              </div>
            )}
            {report && !showingReport && (
              <button className="ml-auto text-sm text-primary disabled:opacity-50" disabled={disabled} onClick={openReport} type="button">
                {isFactPreview || fallback ? '查看事实版报告' : early?.kind === 'ai' ? '查看 AI 版报告' : '查看报告'}
              </button>
            )}
            {showingReport && (
              <>
                <button
                  aria-pressed={expandedReading}
                  className="ml-auto text-sm text-primary"
                  onClick={() => setReportSideBySide(value => !value)}
                  type="button"
                >
                  {expandedReading ? '并排查看' : '展开阅读'}
                </button>
                <button className="text-sm" disabled={disabled} onClick={() => void reloadReport()} type="button">
                  重新加载报告
                </button>
                <button className="text-sm disabled:opacity-50" disabled={savingReport} onClick={() => void saveReport()} type="button">
                  {savingReport ? '正在另存…' : '另存报告'}
                </button>
                <button className="text-sm disabled:opacity-50" disabled={waitingPdf || exportingPdf !== null} onClick={() => void exportReportPdf(false)} type="button">
                  {exportingPdf === 'white' ? '导出中…' : '导出白色 PDF'}
                </button>
                <button className="text-sm disabled:opacity-50" disabled={waitingPdf || exportingPdf !== null} onClick={() => void exportReportPdf(true)} type="button">
                  {exportingPdf === 'black' ? '导出中…' : '导出黑色 PDF'}
                </button>
                <button className="text-sm" onClick={() => void openReportExternally()} type="button">
                  在浏览器打开
                </button>
                <span className="basis-full text-xs text-muted-foreground">
                  文字较小时，可用报告右下角的 ＋／－ 或 Ctrl＋滚轮缩放。放映请先在浏览器打开。
                </span>
              </>
            )}
            {fallback && (
              <div className="flex basis-full items-center gap-2 rounded bg-amber-500/10 px-3 py-1.5 text-sm text-foreground" role="status">
                <Codicon name="info" size="0.95rem" />
                <span><strong>当前是事实版。</strong>{fallback}</span>
              </div>
            )}
            {isFactPreview && !fallback && (
              <span className="basis-full text-xs text-primary" role="status">
                事实版已就绪，可先查看。
              </span>
            )}
            {readingPrevious && (
              <button type="button" className="text-sm text-primary" disabled={Boolean(candidate.current && (candidate.pending || !candidate.connected))}
                onClick={() => candidate.current ? void candidate.open() : setPreviewTarget(available)}>查看本次报告</button>
            )}
            {early?.kind === 'ai' && <span className="basis-full text-xs text-primary" role="status">AI 版已就绪，可先查看。</span>}
            {waitingPdf && (
              <div className="flex basis-full items-center gap-2 text-xs" role={early?.state === 'failed' ? 'alert' : 'status'}>
                {early?.state === 'failed' ? (
                  <>
                    <span>PDF 生成失败，仍可阅读和另存 HTML 报告。</span>
                    {early.retryable && (
                      <button className="text-primary underline disabled:opacity-50" disabled={disabled}
                        onClick={() => void candidate.retry()} type="button">
                        {candidate.pending ? '正在核对…' : '重试生成 PDF'}
                      </button>
                    )}
                  </>
                ) : 'PDF 生成中，完成后可导出白色或黑色 PDF。'}
                {!candidate.connected && <span>正在等待重新连接。</span>}
              </div>
            )}
            {early && candidate.error && <span className="basis-full text-xs" role="alert">{candidate.error}</span>}
            {activeProgress && !target?.failure && <RunProgress key={activeProgress.runId} progress={activeProgress}
              exporting={early?.state === 'generating'} />}
          </div>
          <div className="relative min-h-0 overflow-hidden">
            <div className="h-full min-h-0" hidden={showingReport}>
              {target && <DfmViewerPane onContinueAnalysis={onContinueAnalysis} showPopout target={target} />}
              {!target && <p className="p-4 text-sm text-muted-foreground">{fallback ? '点击“查看事实版报告”打开。' : '报告已生成，点击“查看报告”打开。'}</p>}
            </div>
            {report && (showingReport || openedReportKey === reportKey) && (
              <div className="absolute inset-0" hidden={!showingReport}>
                <PreviewPane embedded reloadRequest={reloadRequest} target={report}
                  verifyBeforeRead={waitingPdf ? candidate.reload : undefined} />
              </div>
            )}
          </div>
        </section>
      </div>
    </section>
  )
}
