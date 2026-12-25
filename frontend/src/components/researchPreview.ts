import { t } from '../i18n'
import type { UnderstandingSnapshot } from './QueryUnderstandingPanel'
import { safeJson } from './http'

// Allow a little more than the server's 15s interpretation deadline for transport.
const previewTimeoutMs = 20_000

function isPlan(data: Partial<UnderstandingSnapshot> | null): data is UnderstandingSnapshot {
  const preview = data?.research_preview
  const resolution = data?.delivery_resolution
  return !!data && typeof data.interpretation_id === 'string' && !!data.interpretation_id.trim()
    && typeof data.ready === 'boolean' && !!data.temporal
    && Array.isArray(data.slots?.entities) && Array.isArray(data.slots?.modules)
    && (data.slots.topic == null || typeof data.slots.topic==='string')
    && Array.isArray(data.delivery?.formats) && Array.isArray(data.clarifications)
    && (!resolution || (!!resolution.sources && Array.isArray(resolution.conflicts)))
    && (!preview || (Array.isArray(preview.source_urls) && Array.isArray(preview.source_kinds)
      && Array.isArray(preview.question_modules) && !!preview.searches))
}

export async function requestResearchPreview(body: unknown): Promise<UnderstandingSnapshot> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), previewTimeoutMs)
  try {
    const response = await fetch('/api/v1/research/understanding', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: controller.signal,
    })
    const data = await safeJson<Partial<UnderstandingSnapshot> & {detail?: unknown}>(response)
    if (!response.ok) {
      if (response.status === 401) throw new Error(t('请重新登录后再预览计划。'))
      if (response.status >= 500) throw new Error(t('暂时无法生成计划，请稍后重新预览。'))
      throw new Error(typeof data?.detail === 'string' && data.detail.trim()
        ? data.detail : t('请检查对象、日期和报告选择后重新预览。'))
    }
    if (!isPlan(data)) throw new Error(t('计划数据不完整，请重新预览。'))
    return data
  } catch (error) {
    if (controller.signal.aborted) throw new Error(t('预览超时，请检查网络后重新预览。'))
    throw error
  } finally {
    window.clearTimeout(timer)
  }
}
