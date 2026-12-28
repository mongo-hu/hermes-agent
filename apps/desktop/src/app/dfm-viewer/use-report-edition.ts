import { useEffect, useState } from 'react'

import type { PreviewTarget } from '@/store/preview'

type Report = NonNullable<PreviewTarget['dfmReport']>
type Edition = 'timeout' | 'failed' | 'not_enabled' | 'generated'

interface Page {
  kind?: string
  content?: { ai?: { status?: string } }
  narrative?: { interpretation?: { status?: string } }
}

function planPath(report: Report) {
  const path = report.path.replaceAll('\\', '/')
  const match = /\/([^/]+)\/runs\/([^/]+)\/artifacts\/report_candidates\/[a-f0-9]{32}\/(?:(?:timeout|failed)\/)?report\.html$/.exec(path)
  if (match?.[1] !== report.projectId || match[2] !== report.runId) return
  return report.path.slice(0, -'report.html'.length) + 'page_plan.json'
}

// Read only the registered report's companion plan via the existing restricted bridge.
// Summary generation can fail while one or more category interpretations succeed.
async function readEdition(report: Report, signal: AbortSignal): Promise<Edition | undefined> {
  const read = window.hermesDesktop?.readJsonChunk
  const path = planPath(report)
  if (!read || !path) return
  let offset = 0
  let revision: string | undefined
  let size: number | undefined
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let text = ''
  do {
    const chunk = await read(path, offset)
    if (signal.aborted) return
    size ??= chunk.size
    revision ??= chunk.revision
    offset += chunk.bytes.byteLength
    if (size !== chunk.size || revision !== chunk.revision || !chunk.bytes.byteLength ||
        size > 16 * 1024 * 1024 || offset > size) return
    text += decoder.decode(chunk.bytes, { stream: offset !== size })
  } while (offset < size)

  const plan: { format: string; pages: Page[] } = JSON.parse(text)
  if (plan.format !== 'dfm.report-page-plan/v2' || !Array.isArray(plan.pages)) return
  let edition: Edition | undefined
  for (const page of plan.pages) {
    const status = page.kind === 'summary' ? page.content?.ai?.status
      : page.kind === 'category' ? page.narrative?.interpretation?.status : undefined
    if (!status) continue
    if (status === 'generated') return 'generated'
    if (status !== 'timeout' && status !== 'failed' && status !== 'not_enabled') return
    if (edition && status !== edition) return
    edition = status
  }
  return edition
}

function noticeFor(report?: Report, edition?: Edition) {
  if (!report || edition === 'generated' || (!report.isFactPreview && !edition)) return
  if (report.interruption === 'cancelled') return '本次分析已取消，AI 解读未完成。'
  if (report.interruption === 'provider') return '模型未配置或不可用，未能生成 AI 解读。'
  const stopped = report.interruption === 'stopped' ? '你已停止对话。' : ''
  if (edition === 'timeout') return stopped + 'AI 解读未在时限内生成。'
  if (edition === 'failed') return stopped + 'AI 解读生成失败。'
  if (edition === 'not_enabled') return stopped + '本报告不含 AI 解读。'
  if (stopped) return stopped + '尚无 AI 解读。'
}

export function useReportEdition(report?: Report) {
  const [result, setResult] = useState<{ report: Report; edition?: Edition }>()
  useEffect(() => {
    if (!report || report.isFactPreview) return
    const abort = new AbortController()
    void readEdition(report, abort.signal).then(edition => {
      if (!abort.signal.aborted) setResult({ report, edition })
    }).catch(() => {
      // A legacy, unavailable or invalid plan cannot tell us why a report was generated.
    })
    return () => abort.abort()
  }, [report])
  const edition = result && result.report === report ? result.edition : undefined
  return { notice: noticeFor(report, edition), hasAi: edition === 'generated' }
}
