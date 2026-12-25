export interface ResearchSessionSummary {
  session_id: string
  query: string
  title?: string | null
  pinned?: boolean
  folder?: string | null
  tags?: string[]
  status: 'pending' | 'running' | 'completed' | 'paused' | 'failed' | 'canceled' | string
  runtime_status?: string | null
  created_at?: string | null
  updated_at?: string | null
  completed_at?: string | null
  used_total_tokens: number
  unlimited?: boolean
  max_total_tokens: number | null
  used_tool_calls: number
  max_tool_calls: number | null
  citation_count: number
  has_report: boolean
  stop_reason?: string | null
  pending_approval_count: number
}

export interface ResearchSessionListResponse {
  items: ResearchSessionSummary[]
  total: number
  limit: number
  offset: number
}

export interface LLMStatusSummary {
  is_configured: boolean
  provider: string | null
  model: string | null
  has_api_key: boolean
  last_updated: string | null
}

/** Parse JSON safely without throwing SyntaxError on HTML 502/503 gateway responses. */
export async function safeJson<T = Record<string, unknown>>(response: Response): Promise<T | null> {
  const text = await response.text().catch(() => '')
  if (!text) return null
  try {
    return JSON.parse(text) as T
  } catch {
    return null
  }
}

export async function responseErrorDetail(response: Response, fallback: string): Promise<string> {
  const data = await safeJson<{ detail?: unknown; message?: unknown }>(response)
  if (data) {
    if (typeof data.detail === 'string' && data.detail.trim()) return data.detail
    if (Array.isArray(data.detail) && data.detail[0] && typeof data.detail[0] === 'object') {
      const first = data.detail[0] as { msg?: string }
      if (first.msg) return first.msg
    }
    if (typeof data.message === 'string' && data.message.trim()) return data.message
  }
  return fallback
}

export async function fetchResearchSessions(params?: {
  status?: string
  q?: string
  pinnedOnly?: boolean
  folder?: string
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<ResearchSessionListResponse> {
  const qs = new URLSearchParams()
  if (params?.status) qs.set('status', params.status)
  if (params?.q?.trim()) qs.set('q', params.q.trim())
  if (params?.pinnedOnly) qs.set('pinned_only', 'true')
  if (params?.folder?.trim()) qs.set('folder', params.folder.trim())
  qs.set('limit', String(params?.limit ?? 20))
  qs.set('offset', String(params?.offset ?? 0))
  const response = await fetch(`/api/v1/research?${qs.toString()}`, { signal: params?.signal })
  if (!response.ok) {
    throw new Error(await responseErrorDetail(response, `HTTP ${response.status}`))
  }
  const data = await safeJson<ResearchSessionListResponse>(response)
  return data ?? { items: [], total: 0, limit: params?.limit ?? 20, offset: params?.offset ?? 0 }
}

export async function fetchLLMStatus(signal?: AbortSignal): Promise<LLMStatusSummary | null> {
  try {
    const response = await fetch('/api/v1/config/llm/status', { signal })
    if (!response.ok) return null
    return await safeJson<LLMStatusSummary>(response)
  } catch {
    return null
  }
}

export function formatRelativeTime(iso?: string | null, locale: 'zh' | 'en' = 'zh'): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  const diffSec = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000))
  if (diffSec < 60) return locale === 'en' ? 'Just now' : '刚刚'
  const diffMin = Math.floor(diffSec / 60)
  if (diffMin < 60) return locale === 'en' ? `${diffMin}m ago` : `${diffMin} 分钟前`
  const diffHour = Math.floor(diffMin / 60)
  if (diffHour < 24) return locale === 'en' ? `${diffHour}h ago` : `${diffHour} 小时前`
  const diffDay = Math.floor(diffHour / 24)
  if (diffDay < 7) return locale === 'en' ? `${diffDay}d ago` : `${diffDay} 天前`
  return date.toLocaleDateString(locale === 'en' ? 'en-US' : 'zh-CN', { month: 'short', day: 'numeric' })
}

export async function copyToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch { /* fallback below */ }
  try {
    const area = document.createElement('textarea')
    area.value = text
    area.style.position = 'fixed'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(area)
    return ok
  } catch {
    return false
  }
}
