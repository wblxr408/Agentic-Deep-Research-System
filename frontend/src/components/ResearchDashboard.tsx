import { useLocale, t, uiMessage, systemMessage } from '../i18n'
import { useState, useCallback, useEffect, useLayoutEffect, useMemo, useRef } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useSSE } from '../hooks/useSSE'
import type { SSEvent } from '../hooks/useSSE'
import ResearchFlow, { mergeResearchEvents } from './ResearchFlow'
import ExecutionFeed from './ExecutionFeed'
import ResearchRunControls from './ResearchRunControls'
import type { RunControlState, SynthesisStage } from './ResearchRunControls'
import ResearchComposer, { RestartScaleContext, type ResolveScale } from './ResearchComposer'
import ResearchPreferences, { useResearchPreferences, withPreferences } from './ResearchPreferences'
import { setupRequest } from './researchSetup'
import { requestResearchPreview } from './researchPreview'
import type { DeliveryField, ResearchSetup } from './researchSetup'
import { Icon, StatusPill } from './Interface'
import { useAppearance } from './Appearance'
import { useToast } from './Toast'
import { playSound } from '../lib/soundscape'
import { ApprovalPanel } from './ApprovalPanel'
import { safeJson } from './http'
import ToolTrace from './ToolTrace'
import type { PersistedToolCall } from './ToolTrace'
import ReportPreview from './ReportPreview'
import type { QuickExportKind } from './ReportPreExportEditor'
import ReportDownloads from './ReportDownloads'
import ReportHistory from './ReportHistory'
import ClassificationPanel from './ClassificationPanel'
import IngestionPanel from './IngestionPanel'
import type { OrganizationReportSnapshot } from './OrganizationReportSummary'
import { defaultOrganizationDraft } from './OrganizationResearchPanel'
import type { WeightSelection } from './OrganizationWeightsPanel'
import ResearchMatchingPanel from './ResearchMatchingPanel'
import { defaultQueryDraft, UnderstandingSummary } from './QueryUnderstandingPanel'
import type { QueryDraft, UnderstandingSnapshot } from './QueryUnderstandingPanel'
import SkillStageUsage from './SkillStageUsage'
import type { MethodUsage } from './SkillStageUsage'
import ResearchPlanSummary from './ResearchPlanSummary'
import ResearchConfigurationEditor from './ResearchConfigurationEditor'
import ResearchQuality from './ResearchQuality'
import BudgetAllocation, { type BudgetAllocationEvent } from './BudgetAllocation'
import { TaskBudgetEditor, validLimits } from './ResearchBudgetPicker'
import type { ResearchLimits } from './ResearchBudgetPicker'
import ResearchCancellation from './ResearchCancellation'
import { type LongReportProgress, ResearchMaterials, ResearchProgress } from './ResearchProgress'
import LiveCrawlRadar, {
  extractLatestCrawlTelemetry,
  normalizeCrawlStats,
  type CrawlTelemetryData,
} from './LiveCrawlRadar'
import type { PlanSummaryProps } from './ResearchPlanSummary'
import type { DeliveryView } from './ReportDeliveryView'

interface ResearchResult {
  long_report_progress?: LongReportProgress | null
  pause_diagnosis?: RunControlState['pause_diagnosis']
  runtime_status?: string | null
  dispatch_status?: string | null
  source_adjustments_available?: boolean
  planned_model?: string | null
  last_dispatched_model?: string | null
  stop_reason?: string | null
  user_control?: { state?: string } | null
  execution_id?: string | null
  checkpoint_seq?: number
  report_sha256?: string | null
  audit_status?: string | null
  report_audit?: {
    audit_status?: string | null
    needs_review?: boolean
    audit_incomplete?: boolean
    total_claims?: number
    supported_claims?: number
    required_claims?: number
    required_supported_claims?: number
    excluded_claims?: number
    revision_requests?: Array<{
      claim_id: string
      text: string
      reason: string
      requested_action: string
    }>
  } | null
  analysis_recovery_available?: boolean
  analysis_billing_recovery_available?: boolean
  interruption_recovery_available?: boolean
  interruption_recovery_reason?: string
  report_recovery_available?: boolean
  audit_recovery_available?: boolean
  publication_finalization_available?: boolean
  analysis_progress?: {
    phase: string | null
    status: string
    completed_steps: number
    stop_reason?: string | null
    reading_selection?: { selected_count: number; accepted_count: number }
    phases?: Array<{ phase: string; status: string; summary: string; attempts: number }>
    last_admission?: {
      prompt_bound?: number | null
      requested_output_tokens?: number | null
      available_tokens?: number | null
      selected_sources?: number | null
    } | null
  } | null
  budget_state?: {
    unlimited?: boolean
    elapsed_wall_clock_seconds?: number | null
    active_elapsed_seconds?: number | null
    used_total_tokens?: number
    max_total_tokens?: number | null
    used_tool_calls?: number
    max_tool_calls?: number | null
    max_wall_clock_seconds?: number | null
    cost_status?: string
    token_usage_estimated?: boolean
    hard_stop_reason?: string | null
    model_stop_reason?: string | null
    inflight_model_requests?: number
    phase_events?: BudgetAllocationEvent[]
    model_requests?: Array<{
      model?: string
      agent?: string
      status?: string
      reported_tokens?: number | null
      total_tokens?: number
      routing?: { stage?: string; provider?: string; model?: string; reason?: string }
      cost_basis?: string
    }>
  } | null
  report_editorial?: { note?: string } | null
  delivery_view?: (DeliveryView & { crawl_summary?: CrawlTelemetryData | null }) | null
  crawl_telemetry?: CrawlTelemetryData | null
  plan_manifest?: PlanSummaryProps['plan']
  plan_history?: PlanSummaryProps['history']
  iteration_control?: PlanSummaryProps['control']
  workflow_failure?: PlanSummaryProps['failure']
  operational_events?: PlanSummaryProps['operationalEvents']
  query_understanding?: UnderstandingSnapshot | null
  session_id: string
  query: string
  status: string
  report: string | null
  citations:
    | Array<{
        citation_id: string
        source_url: string
        source_title: string
        source_type: string
        extracted_evidence?: string
        locator?: {
          evidence_id: string
          start: number
          end: number
          parse_version_id?: string | null
          chunk_reference?: unknown
          returned_span?: unknown
        } | null
      }>
    | Record<string, unknown>
    | null
  agent_trace: unknown[]
  execution_plan?: {
    nodes: Array<{
      node_id: string
      node_type: string
      query: string
      status: string
      result?: { result_count?: number } | null
    }>
  }
  restart_parameters?: Record<string, unknown>
  export_view?: unknown
  method_usage?: MethodUsage
  research_method_status?: PlanSummaryProps['methodStatus']
  skill_context?: {
    auto_matched_skill_ids?: string[]
    manually_enabled_skill_ids?: string[]
    manually_disabled_skill_ids?: string[]
    effective_skill_ids?: string[]
    effective_tool_allowlist?: string[]
    match_results?: Array<{
      skill_id: string
      slug: string
      name: string
      reason: string
      priority: number
      allowed_tools: string[]
    }>
  }
  created_at: string
  completed_at: string | null
  organization_research?: {
    purpose?: string
    modules?: string[]
    corpus?: Record<string, unknown>
    taxonomy?: { request?: unknown }
    action_requirements?: unknown
    scope: {
      organization_types: string[]
      entities: Array<{ entity_id: string; name: string }>
      disciplines: string[]
      start_date: string
      end_date: string
    }
    effective_weights: { effective_weights: Record<string, number> }
  } | null
  organization_result?: {
    evidence_count?: number
    counting_unit?: string
    gaps?: string[]
    report_summary?: OrganizationReportSnapshot
    analyst_context?: unknown
    report_context?: unknown
    research_judgments?: unknown
    chart_rendering?: { status: string; reason?: string | null }
  } | null
}

interface SkillItem {
  id: string
  name: string
  slug: string
  description: string
  enabled: boolean
  allowed_tools: string[]
}

interface ResearchDashboardProps {
  onBack?: () => void
  ownerId?: string
  username?: string
  externalSessionId?: string | null
  pendingPrompt?: { text: string; autoStart: boolean; id: number } | null
  onConsumePendingPrompt?: () => void
  onSessionChange?: (sessionId: string | null) => void
  onOpenHistory?: () => void
  onNavigate?: (view: 'settings' | 'documents') => void
}


function researchTimeMs(iso: string): number {
  // The API stores UTC timestamps without a zone. Preserve explicit offsets.
  return Date.parse(/[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : iso + 'Z')
}

function formatElapsed(result: ResearchResult | undefined, nowMs: number): string {
  if (!result) return ''
  const activeSaved = result.budget_state?.active_elapsed_seconds
  const saved = typeof activeSaved === 'number' && activeSaved >= 0
    ? activeSaved
    : result.budget_state?.elapsed_wall_clock_seconds
  const stopped = !['pending', 'running'].includes(result.status)
  let seconds: number
  if (stopped && !result.completed_at && typeof saved === 'number' && saved >= 0) {
    seconds = saved
  } else if (typeof activeSaved === 'number' && activeSaved >= 0 && stopped) {
    seconds = activeSaved
  } else {
    if (!result.created_at) return ''
    const end = result.completed_at ? researchTimeMs(result.completed_at) : nowMs
    seconds = (end - researchTimeMs(result.created_at)) / 1000
  }
  if (!Number.isFinite(seconds)) return ''
  const sec = Math.max(0, Math.floor(seconds))
  const m = Math.floor(sec / 60)
  const s = sec % 60
  return m > 0 ? `${m}m ${String(s).padStart(2, '0')}s` : `${s}s`
}

/** Isolated leaf timer so 1Hz ticks never re-render the entire ResearchDashboard tree (PRF-25). */
function ElapsedTimer({ result, compact = false }: { result: ResearchResult | undefined; compact?: boolean }) {
  const [nowMs, setNowMs] = useState(() => Date.now())
  const running = Boolean(result?.status && ['pending', 'running'].includes(result.status))

  useEffect(() => {
    if (!running) return
    setNowMs(Date.now())
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [running, result?.session_id])

  const label = formatElapsed(result, nowMs)
  if (!label) return null
  if (compact) {
    return <span className="tabular-nums">{label}</span>
  }
  return (
    <span className="tag tabular-nums">
      <Icon name="clock" size={12} />
      <span>{label}</span>
    </span>
  )
}

function ResearchDashboard({
  onBack,
  ownerId,
  username,
  externalSessionId,
  pendingPrompt,
  onConsumePendingPrompt,
  onSessionChange,
  onOpenHistory,
  onNavigate,
}: ResearchDashboardProps) {
  useLocale()
  const { developerMode, setDeveloperMode } = useAppearance()
  const { notify } = useToast()
  const preferences = useResearchPreferences(ownerId)
  const draftKey = ownerId ? 'deepintel.research.draft.v2.' + ownerId : null

  const [query, setQuery] = useState(() => {
    try {
      return draftKey ? localStorage.getItem(draftKey) || '' : ''
    } catch {
      return ''
    }
  })
  const [draftRestored, setDraftRestored] = useState(() => {
    try {
      return Boolean(draftKey && localStorage.getItem(draftKey))
    } catch {
      return false
    }
  })
  const [ragGroup, setRagGroup] = useState('')
  const [useInternalDocs, setUseInternalDocs] = useState(false)
  const [outputLength, setOutputLength] = useState<'short' | 'medium' | 'long'>('medium')
  const [budgetLimits, setBudgetLimits] = useState<ResearchLimits>()
  const [activeSessionId, setActiveSessionId] = useState<string | null>(
    () => externalSessionId ?? new URLSearchParams(window.location.search).get('session')
  )
  const [isStreaming, setIsStreaming] = useState(false)
  const [streamRunKey, setStreamRunKey] = useState('')
  const [sessionStatus, setSessionStatus] = useState<string | null>(null)
  const [followupQuestion, setFollowupQuestion] = useState<{sessionId:string;question:string}|null>(null)
  const [enabledSkillIds, setEnabledSkillIds] = useState<string[]>([])
  const [disabledSkillIds, setDisabledSkillIds] = useState<string[]>([])
  const [selectedChannels, setSelectedChannels] = useState<string[]>([])
  const [organizationDraft, setOrganizationDraft] = useState(defaultOrganizationDraft)
  const [weightSelection, setWeightSelection] = useState<WeightSelection>()
  const [queryDraft, setQueryDraft] = useState<QueryDraft>(defaultQueryDraft)
  const [explicit,setExplicit] = useState<DeliveryField[]>([])
  const [understanding, setUnderstanding] = useState<UnderstandingSnapshot | null>(null)
  const [understandingKey, setUnderstandingKey] = useState('')
  const sseConnectedRef = useRef(false)
  const prevApprovalRef = useRef(false)

  const requestDraftKey = JSON.stringify({
    explicit,
    query,
    queryDraft,
    organizationDraft,
    weightSelection,
    useInternalDocs,
    ragGroup,
    outputLength,
    enabledSkillIds,
    disabledSkillIds,
    selectedChannels,
    budgetLimits,
  })
  const requestKeyRef = useRef(requestDraftKey)
  requestKeyRef.current = requestDraftKey
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const handledTerminal = useRef<SSEvent | null>(null)
  const handledGap = useRef<SSEvent | null>(null)
  const handledControl = useRef<SSEvent | null>(null)
  const handledPlan = useRef('')
  const prevStatusRef = useRef<string | null>(null)
  const consumedPromptIdRef = useRef<number | null>(null)

  // Save draft when composing a new research query
  useEffect(() => {
    if (activeSessionId || !draftKey) return
    try {
      if (query.trim()) localStorage.setItem(draftKey, query)
      else localStorage.removeItem(draftKey)
    } catch {
      /* ignore storage errors */
    }
  }, [query, activeSessionId, draftKey])

  const { data: skillsData } = useQuery<{ items: SkillItem[] }>({
    queryKey: ['skills'],
    queryFn: async () => {
      const res = await fetch('/api/v1/skills')
      if (!res.ok) throw new Error('Failed to fetch skills')
      return (await safeJson<{ items: SkillItem[] }>(res)) ?? { items: [] }
    },
  })

  useEffect(() => {
    if (!activeSessionId) inputRef.current?.focus()
  }, [activeSessionId])

  // Fetch research result with bounded error handling (never poll on 404/401/503)
  const { data: result, error: resultError, refetch: refetchResult } = useQuery<ResearchResult>({
    queryKey: ['research', activeSessionId],
    queryFn: async () => {
      const res = await fetch(`/api/v1/research/${activeSessionId}`)
      if (!res.ok) {
        if (res.status === 503) throw new Error(t('服务暂时不可用或仍在启动，请稍后重试'))
        throw new Error(
          [401, 403, 404].includes(res.status)
            ? t('任务不存在或当前不可访问。')
            : t('任务记录读取失败，请重试。')
        )
      }
      const parsed = await safeJson<ResearchResult>(res)
      if (!parsed) throw new Error(t('任务记录读取失败，请重试。'))
      return parsed
    },
    enabled: !!activeSessionId,
    retry: (failureCount, err) =>
      failureCount < 1 && !/不存在|不可访问/.test(err instanceof Error ? err.message : ''),
    refetchInterval: (q) => {
      if (q.state.status === 'error') return false
      const st = q.state.data?.status
      if (!st || !['pending', 'running'].includes(st)) return false
      return sseConnectedRef.current ? 15000 : 3000
    },
  })

  // Only open EventSource when the session is actively pending or running!
  const sseEnabled = Boolean(
    activeSessionId &&
      !resultError &&
      (result
        ? ['pending', 'running'].includes(result.status)
        : !sessionStatus || ['pending', 'running'].includes(sessionStatus))
  )

  const { events, status: sseStatus, error: sseError, clearEvents, gapVersion } = useSSE(
    activeSessionId,
    streamRunKey,
    sseEnabled
  )
  sseConnectedRef.current = sseStatus === 'connected'

  // Recover cleanly when SSE reports a delivery_gap (perf-throughput #24)
  useEffect(() => {
    if (gapVersion > 0 && activeSessionId) {
      void refetchResult()
    }
  }, [gapVersion, activeSessionId, refetchResult])

  const toolAudit = useQuery<PersistedToolCall[]>({
    queryKey: ['research-tool-calls', activeSessionId],
    queryFn: async () => {
      const response = await fetch(`/api/v1/research/${activeSessionId}/tool-calls`)
      if (!response.ok) throw new Error(t('暂时无法读取本次研究的调用记录。'))
      return (await safeJson<PersistedToolCall[]>(response)) ?? []
    },
    enabled: !!activeSessionId && !resultError,
    staleTime: 0,
    gcTime: 0,
    refetchInterval:
      !resultError && result?.status && ['pending', 'running'].includes(result.status)
        ? (sseStatus === 'connected' ? 15000 : 3000)
        : false,
  })

  const resetTrackingRefs = useCallback(() => {
    handledTerminal.current = null
    handledGap.current = null
    handledControl.current = null
    handledPlan.current = ''
    prevStatusRef.current = null
  }, [])

  const resumeSynthesis = useMutation({
    mutationFn: async ({
      stage,
      billingResolvedFor,
    }: {
      stage: SynthesisStage
      billingResolvedFor?: string
    }) => {
      const path = stage === 'supported' ? 'report/finalize-supported' : `${stage}/resume`
      const response = await fetch(
        `/api/v1/research/${activeSessionId}/${path}`,
        billingResolvedFor
          ? {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ billing_resolved_for_execution_id: billingResolvedFor }),
            }
          : { method: 'POST' }
      )
      const data = (await safeJson<{execution_id?:string;detail?:unknown}>(response)) || {}
      if (!response.ok) {
        const messages: Record<string, string> = {
          analysis_original_allowance_exhausted: t('原任务的额度或期限已用完，无法继续本次分析。'),
          analysis_sources_changed: t('研究资料的访问权限已变化，请调整资料后发起新研究。'),
          analysis_inputs_changed: t('研究输入已变化，已保存的分析步骤不能继续复用。'),
          analysis_phase_attempt_limit: t('当前问题已达到两次尝试上限。'),
          analysis_checkpoint_changed: t('任务状态已变化，请刷新后查看。'),
          analysis_billing_resolution_required: t('请先处理原模型账户的余额，再确认继续分析。'),
          analysis_checkpoint_not_recoverable: t('当前任务没有可继续的分析检查点。'),
          analysis_source_acquisition_required: t('需要先取得相关正文，重复分析不会补充资料。'),
          analysis_receipts_pending: t('上一步的用量仍在结算，请稍后继续。'),
          analysis_original_deadline_unavailable: t('原任务的期限记录不完整，无法恢复。'),
          report_original_allowance_exhausted: t('原任务的额度或期限已用完，无法继续生成报告。'),
          report_resume_attempt_limit: t('本次报告已达到一次续作上限，当前资料和原稿已保留。'),
          report_checkpoint_changed: t('任务状态已变化，请刷新后查看。'),
          report_checkpoint_not_recoverable: t('当前任务没有可继续的报告检查点。'),
          audit_original_allowance_exhausted: t('原任务的额度或期限已用完，无法继续核对。'),
          audit_resume_attempt_limit: t('本次核对已达到续作上限。'),
          audit_checkpoint_changed: t('任务状态已变化，请刷新后查看。'),
          audit_checkpoint_not_recoverable: t('当前任务没有可继续的核对记录。'),
          supported_original_allowance_exhausted: t('原任务的额度或期限已用完，无法继续生成报告。'),
          supported_finalization_attempt_limit: t('本次报告已达到一次续作上限，当前资料和原稿已保留。'),
          supported_checkpoint_changed: t('任务状态已变化，请刷新后查看。'),
          supported_checkpoint_not_recoverable: t('当前任务没有可继续的核对记录。'),
        }
        throw new Error(messages[String(data.detail)] || t('暂时无法继续研究，请稍后重试。'))
      }
      return data as { execution_id: string }
    },
    onSuccess: async (data) => {
      resetTrackingRefs()
      clearEvents()
      setStreamRunKey(data.execution_id || '')
      const refreshed = await refetchResult()
      const status = refreshed.data?.status || 'running'
      setSessionStatus(status)
      setIsStreaming(['pending', 'running'].includes(status))
    },
  })

  function currentSetup(q = query): ResearchSetup {
    return {
      deliveryExplicitFields:explicit,
      query: q,
      queryDraft,
      organizationDraft,
      weights: weightSelection,
      outputLength,
      useInternal: useInternalDocs,
      group: ragGroup,
      channels: selectedChannels,
      enabled: enabledSkillIds,
      disabled: disabledSkillIds,
      ownerId,
      budgetLimits,
    }
  }
  function buildRequest(q: string) {
    return setupRequest(currentSetup(q))
  }

  async function previewRequest(
    body: ReturnType<typeof buildRequest>,
    key: string
  ): Promise<UnderstandingSnapshot> {
    const data = await requestResearchPreview(body)
    if (requestKeyRef.current !== key) {
      throw new Error(t('预览期间配置已变化，请重新预览。'))
    }
    setUnderstanding(data)
    setUnderstandingKey(key)
    return data
  }

  const previewMutation = useMutation({
    mutationFn: async ({ setup, key }: { setup: ResearchSetup; key: string }) =>
      previewRequest(setupRequest(setup), key),
  })

  const startMutation = useMutation({
    mutationFn: async (q: string) => {
      const key = requestKeyRef.current
      const body = buildRequest(q)
      // A visible plan pins the exact interpretation the user saw. The server
      // returns a replacement preview if preferences changed in another tab.
      const preview = understanding?.interpretation_id && key===understandingKey && q===query.trim()
        ? understanding : await previewRequest(body, key)
      if (!preview.ready) throw new Error(t('请按预览补全选择后开始研究。'))
      const res = await fetch('/api/v1/research', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, query_preview_id: preview.interpretation_id }),
      })
      if (!res.ok) {
        const problem = (await safeJson<{detail?:string|{category?:string;method?:string;understanding?:UnderstandingSnapshot}}>(res)) || {}
        if (typeof problem.detail==='string') throw new Error(problem.detail)
        if (problem.detail?.understanding) {
          setUnderstanding(problem.detail.understanding)
          setUnderstandingKey(key)
        }
        if (problem.detail?.category === 'query_preview_changed') {
          throw new Error(t('选择已变化，已更新计划，请再预览一次。'))
        }
        if (problem.detail?.category === 'query_clarification_required') {
          throw new Error(t('请按计划补充需要的选择。'))
        }
        if (problem.detail?.category === 'research_method_configuration_required') {
          throw new Error(problem.detail.method === 'raptor'
            ? t('跨资料整理需要配置固定版本的本机嵌入模型。请完成配置，或取消该选项后开始研究。')
            : t('所选研究方法需要配置固定版本的专用模型。请在模型设置中完成路由配置，或取消该选项后开始研究。'))
        }
        throw new Error(t('研究配置未通过校验，请检查对象、学科和日期。'))
      }
      const data = await safeJson<{ session_id: string; status: string }>(res)
      if (!data?.session_id) throw new Error(t('任务创建响应无效，请重试。'))
      return data
    },
    onSuccess: (data) => {
      try {
        if (draftKey) localStorage.removeItem(draftKey)
      } catch {
        /* ignore */
      }
      setDraftRestored(false)
      resetTrackingRefs()
      setStreamRunKey('')
      const url = new URL(window.location.href)
      url.searchParams.set('view', 'research')
      url.searchParams.set('session', data.session_id)
      window.history.pushState(null, '', url)
      setActiveSessionId(data.session_id)
      onSessionChange?.(data.session_id)
      setIsStreaming(['pending', 'running'].includes(data.status))
      setSessionStatus(data.status)
      setActivePanel('workflow')
      clearEvents()
      playSound('research.start')
    },
  })

  // Only initialize a new draft. Background refetches and suggestions must never
  // overwrite a preview, edited options, a restored draft or a session restart.
  const defaultsLoaded = useRef(false)
  const awaitingDefaults = !!ownerId && !defaultsLoaded.current && preferences.query.isPending
  useLayoutEffect(() => {
    if (activeSessionId || defaultsLoaded.current || awaitingDefaults) return
    defaultsLoaded.current = true
    if (draftRestored || explicit.length || !preferences.query.data || understanding || queryDraft !== defaultQueryDraft ||
        budgetLimits || outputLength !== 'medium') return
    const setup = withPreferences({queryDraft, outputLength}, preferences.query.data.preferences)
    setQueryDraft(setup.queryDraft)
    setOutputLength(setup.outputLength)
  }, [activeSessionId, awaitingDefaults, draftRestored, explicit, preferences.query.data, queryDraft, outputLength, understanding, budgetLimits])

  // Consume Quick-Ask prompt passed from Home Command Center
  useEffect(() => {
    if (!pendingPrompt || activeSessionId || awaitingDefaults || consumedPromptIdRef.current === pendingPrompt.id) return
    consumedPromptIdRef.current = pendingPrompt.id
    setQuery(pendingPrompt.text)
    setDraftRestored(false)
    onConsumePendingPrompt?.()
    if (pendingPrompt.autoStart && pendingPrompt.text.trim().length >= 5) {
      // Allow state update to flush requestKeyRef before starting
      const text = pendingPrompt.text.trim()
      window.setTimeout(() => {
        startMutation.mutate(text)
      }, 40)
    }
  }, [pendingPrompt, activeSessionId, awaitingDefaults, onConsumePendingPrompt, startMutation])

  const previousWeightSelection = useRef('')
  const applyWeightSelection = useCallback(
    (selection: WeightSelection) => {
      const signature = JSON.stringify(selection)
      const changed = signature !== previousWeightSelection.current
      previousWeightSelection.current = signature
      setWeightSelection(selection)
      if (changed && !selection.error && startMutation.error && !startMutation.isPending) {
        startMutation.reset()
      }
    },
    [startMutation]
  )

  function applySetup(value: ResearchSetup) {
    setExplicit(value.deliveryExplicitFields || [])
    if (JSON.stringify(value) !== JSON.stringify(currentSetup())) {
      if (startMutation.error && !startMutation.isPending) startMutation.reset()
      if (previewMutation.error && !previewMutation.isPending) previewMutation.reset()
    }
    setQuery(value.query)
    setQueryDraft(value.queryDraft)
    setOrganizationDraft(value.organizationDraft)
    setBudgetLimits(value.budgetLimits)
    if (value.weights) applyWeightSelection(value.weights)
    else {
      previousWeightSelection.current = ''
      setWeightSelection(undefined)
    }
    setOutputLength(value.outputLength)
    setUseInternalDocs(value.useInternal)
    setRagGroup(value.group)
    setSelectedChannels(value.channels)
    setEnabledSkillIds(value.enabled)
    setDisabledSkillIds(value.disabled)
  }

  useEffect(() => {
    const doneEvent = events.find((e: SSEvent) => e.type === 'done' || e.type === 'workflow_error')
    if (doneEvent && handledTerminal.current !== doneEvent) {
      handledTerminal.current = doneEvent
      setIsStreaming(false)
      setSessionStatus(
        String(doneEvent.data.status || (doneEvent.type === 'done' ? 'completed' : 'failed'))
      )
      void refetchResult()
    }
  }, [events, refetchResult])

  useEffect(() => {
    const gap = [...events].reverse().find((event) => event.data.delivery_gap === true)
    if (gap && handledGap.current !== gap) {
      handledGap.current = gap
      void refetchResult()
    }
  }, [events, refetchResult])

  useEffect(() => {
    const update = [...events]
      .reverse()
      .find(
        (event) =>
          event.type === 'control_update' ||
          event.type === 'approval_request' ||
          event.type === 'iteration_decision' ||
          (event.type === 'state_update' && (event.data.pause_diagnosis || event.data.recovery))
      )
    if (update && handledControl.current !== update) {
      handledControl.current = update
      if (
        (update.data.recovery as { status?: string } | undefined)?.status === 'running' &&
        !['completed', 'failed', 'canceled'].includes(result?.status || '')
      ) {
        setSessionStatus('running')
        setIsStreaming(true)
      }
      void refetchResult()
    }
  }, [events, refetchResult, result?.status])

  useEffect(() => {
    if (result?.status && result.session_id === activeSessionId) {
      if (!query) setQuery(result.query)
      setSessionStatus(result.status)
      setIsStreaming(['pending', 'running'].includes(result.status))
    }
  }, [result, query, activeSessionId])

  const streamedReport = events
    .filter((e: SSEvent) => e.type === 'report_chunk' || e.type === 'report_draft_chunk')
    .map((e: SSEvent) => String(e.data.chunk || ''))
    .join('')

  const latestReplanDiff = [...events]
    .reverse()
    .find((e: SSEvent) => e.type === 'replan_diff')

  const historicalEvents: SSEvent[] = (result?.agent_trace || []).flatMap((event) => {
    if (typeof event !== 'object' || event === null || !('event_type' in event)) return []
    const data = event as Record<string, unknown>
    const metadata =
      typeof data.metadata === 'object' && data.metadata !== null
        ? (data.metadata as Record<string, unknown>)
        : {}
    const retainedTime = typeof data.timestamp === 'string' ? data.timestamp : undefined
    const timestamp =
      retainedTime && !/(?:Z|[+-]\d{2}:\d{2})$/i.test(retainedTime)
        ? `${retainedTime}Z`
        : retainedTime
    return [{ type: String(data.event_type), data: { ...data, ...metadata }, timestamp }]
  })

  const traceEvents = mergeResearchEvents(historicalEvents, events, result?.execution_id)

  const checkpointEvents = events
    .filter(
      (event) =>
        event.type === 'state_update' &&
        event.data.session_id === result?.session_id &&
        event.data.execution_id === result?.execution_id &&
        typeof event.data.checkpoint_seq === 'number' &&
        Number.isSafeInteger(event.data.checkpoint_seq) &&
        event.data.checkpoint_seq > (result?.checkpoint_seq ?? 0)
    )
    .sort((left, right) => (right.data.checkpoint_seq as number) - (left.data.checkpoint_seq as number))

  const progressEvent = checkpointEvents.find(
    (event) =>
      event.data.analysis_progress && event.data.plan_version === result?.plan_manifest?.plan_version
  )
  const liveAnalysisProgress = progressEvent?.data
    .analysis_progress as ResearchResult['analysis_progress']
  const analysisProgress =
    liveAnalysisProgress && (!result || ['pending', 'running'].includes(result.status))
      ? { ...result?.analysis_progress, ...liveAnalysisProgress }
      : result?.analysis_progress

  const liveCounters = checkpointEvents.find((event) => event.data.budget_state)?.data
    .budget_state as ResearchResult['budget_state']
  const budgetState = { ...result?.budget_state }
  const modelUsage = (budgetState.model_requests || []).reduce(
    (total, receipt) => {
      if (receipt.status === 'inflight') return total
      if (typeof receipt.reported_tokens === 'number') total.reported += receipt.reported_tokens
      else if (typeof receipt.total_tokens === 'number') total.estimated += receipt.total_tokens
      return total
    },
    { reported: 0, estimated: 0 }
  )
  if (liveCounters && ['pending', 'running'].includes(result?.status || '')) {
    budgetState.unlimited ??= liveCounters.unlimited
    for (const key of ['used_total_tokens', 'used_tool_calls'] as const) {
      const next = liveCounters[key]
      if (
        typeof next === 'number' &&
        Number.isSafeInteger(next) &&
        next >= 0 &&
        next >= (budgetState[key] ?? 0)
      ) {
        budgetState[key] = next
      }
    }
  }

  const changed = checkpointEvents.find(
      (event) =>
        typeof event.data.plan_version === 'string' &&
        event.data.plan_version !== result?.plan_manifest?.plan_version
    )
  const changedPlanKey = changed
      ? `${result?.session_id}:${result?.execution_id}:${changed.data.plan_version}`
      : ''
  useEffect(() => {
    if (changedPlanKey && handledPlan.current !== changedPlanKey) {
      handledPlan.current = changedPlanKey
      void refetchResult()
    }
  }, [changedPlanKey,refetchResult])

  const analysisLabels: Record<string, string> = {
    extract_publications: t('整理成果与署名'),
    landscape: t('研究布局'),
    evolution: t('研究演进'),
    relationships: t('组织与学者关系'),
    deep_dive: t('成果深读'),
    validation: t('来源核对'),
    actions: t('研究与合作行动'),
  }
  const progressParts = analysisProgress?.phase?.split(':') || []
  const analysisPhase =
    analysisLabels[progressParts[0] === 'question' ? progressParts[1] : progressParts[0]] ||
    t('综合分析')
  const drawingReason = result?.organization_result?.chart_rendering?.reason
  const drawingMessages: Record<string, string> = {
    drawing_original_budget_insufficient: t('原任务剩余额度不足以完成绘图。'),
    drawing_original_deadline_exhausted: t('原任务的绘图期限已到。'),
    drawing_renderer_failed: t('文件绘图未完成，请查看研究记录中的渲染原因和依赖配置。'),
    no_source_bound_chart_data: t('所选页面没有可用于绘图的来源数据，请调整页面或补充资料。'),
    drawing_plan_incomplete: t('绘图计划未完整返回，当前报告与数据已保留。'),
    model_routing_configuration_changed: t('模型配置已变化，本任务保留原模型绑定。'),
    model_context_capability_exceeded: t('所选绘图模型的上下文容量不足。'),
    no_eligible_model_route: t('没有满足绘图阶段及资料许可的配置模型。'),
  }
  const analysisBatch =
    progressParts[0] === 'extract_publications'
      ? progressParts[1]
      : progressParts[2] === 'conditions'
        ? progressParts[3]
        : progressParts[2]
  const planNodes = result?.execution_plan?.nodes
  const toolCallCount = toolAudit.data?.length

  const handleStart = useCallback(() => {
    if (
      query.trim().length < 5 ||
      startMutation.isPending ||
      previewMutation.isPending ||
      (budgetLimits && !validLimits(budgetLimits))
    ) {
      return
    }
    defaultsLoaded.current=true
    if (previewMutation.error) previewMutation.reset()
    startMutation.mutate(query.trim())
  }, [query, startMutation, previewMutation, budgetLimits])

  // Note: Never bind Escape in textarea to onBack (breaks Chinese IME cancel!)
  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
        e.preventDefault()
        handleStart()
      }
    },
    [handleStart]
  )

  const resetComposer = useCallback(() => {
    startMutation.reset()
    previewMutation.reset()
    resumeSynthesis.reset()
    resetTrackingRefs()
    try {
      if (draftKey) localStorage.removeItem(draftKey)
    } catch {
      /* ignore */
    }
    setActiveSessionId(null)
    defaultsLoaded.current = false
    setExplicit([])
    setStreamRunKey('')
    setIsStreaming(false)
    setActivePanel('workflow')
    setQuery('')
    setDraftRestored(false)
    setQueryDraft(defaultQueryDraft)
    setOrganizationDraft(defaultOrganizationDraft)
    setWeightSelection(undefined)
    previousWeightSelection.current = ''
    setUseInternalDocs(false)
    setOutputLength('medium')
    setBudgetLimits(undefined)
    setEnabledSkillIds([])
    setDisabledSkillIds([])
    setSelectedChannels([])
    setUnderstanding(null)
    setUnderstandingKey('')
    setRagGroup('')
    setSessionStatus(null)
    clearEvents()
    inputRef.current?.focus()
  }, [clearEvents, draftKey, resetTrackingRefs, startMutation, previewMutation, resumeSynthesis])

  function handleNewResearch() {
    const url = new URL(window.location.href)
    url.searchParams.delete('session')
    window.history.pushState(null, '', url)
    resetComposer()
    onSessionChange?.(null)
  }

  // History, the command palette and in-workspace actions share the same fresh draft.
  useEffect(() => {
    if (externalSessionId === undefined || externalSessionId === activeSessionId) return
    if (externalSessionId === null) {
      resetComposer()
      return
    }
    resetTrackingRefs()
    setStreamRunKey('')
    setActiveSessionId(externalSessionId)
    setSessionStatus(null)
    setIsStreaming(false)
    clearEvents()
  }, [externalSessionId, activeSessionId, clearEvents, resetTrackingRefs, resetComposer])

  const handleRestartedResearch = useCallback(
    (sessionId: string) => {
      resetTrackingRefs()
      setStreamRunKey('')
      const url = new URL(window.location.href)
      url.searchParams.set('session', sessionId)
      window.history.pushState(null, '', url)
      setActiveSessionId(sessionId)
      onSessionChange?.(sessionId)
      setIsStreaming(true)
      setSessionStatus('running')
      setActivePanel('workflow')
      clearEvents()
      playSound('research.start')
    },
    [clearEvents, onSessionChange, resetTrackingRefs]
  )

  const displayReport =
    result?.status === 'completed' ? result.report : streamedReport || result?.report || ''
  const normalizedCitations = Array.isArray(result?.delivery_view?.citations)
    ? result.delivery_view.citations
    : Array.isArray(result?.citations)
      ? result.citations
      : []
  const effectiveSkillIds = result?.skill_context?.effective_skill_ids || []
  const autoMatchedSkillIds = result?.skill_context?.auto_matched_skill_ids || []
  const effectiveTools = result?.skill_context?.effective_tool_allowlist || []
  const matchedSkills = result?.skill_context?.match_results || []
  const manuallyEnabledSkillIds = result?.skill_context?.manually_enabled_skill_ids || []
  const manuallyDisabledSkillIds = result?.skill_context?.manually_disabled_skill_ids || []

  const approvalActive = Boolean(
    activeSessionId &&
      (sessionStatus === 'pending_confirmation' ||
        result?.status === 'paused' ||
        result?.runtime_status === 'awaiting_approval' ||
        result?.stop_reason === 'awaiting_approval')
  )

  const hasVisibleEvents = events.some((event: SSEvent) => event.type !== 'connected')
  const isConnectingStream =
    isStreaming && (sseStatus === 'connecting' || sseStatus === 'connected') && !hasVisibleEvents
  const canRefetchResult = Boolean(activeSessionId)
  const workflowErrorEvent = [...events].reverse().find((event: SSEvent) => event.type === 'workflow_error')
  const isFailed = sessionStatus === 'failed'
  const isCanceled = sessionStatus === 'canceled'
  const discussion = result?.status === 'paused' && result.pause_diagnosis?.action === 'discuss'
    ? result.pause_diagnosis.discussion : null
  const stoppedLabel = discussion ? t('等待你的答复') : isCanceled
    ? t('已取消')
    : sessionStatus === 'paused'
      ? t('已暂停')
      : sessionStatus === 'pending'
        ? t('待执行')
        : isFailed
          ? t('失败')
          : sessionStatus === 'completed'
            ? t('已完成')
            : t('等待状态')

  const emptyReportTitle = isConnectingStream
    ? t('正在建立研究流连接...')
    : isCanceled
      ? t('研究已取消')
      : isFailed
        ? t('研究执行失败')
        : sseError && sseEnabled
          ? t('实时流已中断')
          : t('报告暂未生成')
  const emptyReportDescription = isConnectingStream
    ? t('正在连接执行记录。')
    : isCanceled
      ? t('资料与进度已保存。')
      : isFailed
        ? String(
            workflowErrorEvent?.data.error ||
              uiMessage(workflowErrorEvent?.data.message) ||
              t('任务执行过程中发生错误。')
          )
        : sseError && sseEnabled
          ? t('可刷新执行记录。')
          : t('完成分析后生成报告。')

  const [reportElement, setReportElement] = useState<HTMLDivElement | null>(null)
  const [activePanel, setActivePanel] = useState('workflow')
  const [telemetryOpen, setTelemetryOpen] = useState(false)
  const [versionOpen, setVersionOpen] = useState(false)
  const [reportEditing, setReportEditing] = useState(false)
  const [manualDraft, setManualDraft] = useState<string | null>(null)
  const [savingManualDraft, setSavingManualDraft] = useState(false)
  const [savedRevision, setSavedRevision] = useState<{
    sessionId: string
    savedRawMarkdown: string
    reportSha256?: string | null
    auditStatus?: string | null
  } | null>(null)
  const editingSession = useRef(activeSessionId)
  const pendingSave = useRef(false)
  const [alertsEnabled, setAlertsEnabled] = useState(() =>
    typeof Notification !== 'undefined' && Notification.permission === 'granted'
  )

  useLayoutEffect(() => {
    editingSession.current = activeSessionId
    pendingSave.current = false
    setReportEditing(false)
    setManualDraft(null)
    setSavedRevision(null)
    setSavingManualDraft(false)
    return () => { editingSession.current = null }
  }, [activeSessionId])

  // Pin the raw text and its version together while editing. A background
  // refresh must never advance the expected version under a local draft.
  const revision = savedRevision?.sessionId === activeSessionId ? savedRevision : null
  const savedRawMarkdown = revision?.savedRawMarkdown ?? result?.report ?? result?.delivery_view?.report_markdown ?? displayReport ?? ''
  const reportSha256 = revision ? revision.reportSha256 : result?.report_sha256
  const auditStatus = revision ? revision.auditStatus : result?.audit_status ?? result?.report_audit?.audit_status
  const hasUnsavedManualEdits = manualDraft !== null && manualDraft !== savedRawMarkdown
  const revisionChanged = Boolean(revision && (reportSha256 && result?.report_sha256
    ? result.report_sha256 !== reportSha256 : result?.report !== savedRawMarkdown))
  const currentAudit = revisionChanged || hasUnsavedManualEdits || auditStatus === 'manually_edited_unaudited'
    || auditStatus === 'unaudited' ? null : result?.report_audit

  function updateManualDraft(next: string) {
    if (!activeSessionId || pendingSave.current) return
    if (!revision) setSavedRevision({ sessionId: activeSessionId, savedRawMarkdown, reportSha256, auditStatus })
    setManualDraft(next)
  }

  async function persistRevision(markdown: string | null): Promise<boolean> {
    if (!activeSessionId || pendingSave.current) return false
    const resetting = markdown === null
    pendingSave.current = true
    setSavingManualDraft(true)
    try {
      const endpoint = resetting ? 'reset-original' : 'manual-edit'
      const res = await fetch(`/api/v1/research/${encodeURIComponent(activeSessionId)}/report/${endpoint}`, {
        method: resetting ? 'POST' : 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...(!resetting && { report_markdown: markdown, edit_note: 'Pre-export manual edit' }),
          ...(reportSha256 && { expected_report_sha256: reportSha256 }),
        }),
      })
      if (editingSession.current !== activeSessionId) return false
      if (res.status === 409) {
        const detail = (await res.json().catch(() => null))?.detail
        if (detail === 'completed_report_required') {
          notify(en ? 'Only completed reports can be saved.' : '研究完成后才能保存正文修改。', 'error')
          return false
        }
        if (detail === 'report_history_version_limit') {
          notify(en ? 'Report version limit reached. Your draft was kept.' : '报告历史版本已达上限，草稿已保留。', 'error')
          return false
        }
        notify(en
          ? 'The report changed elsewhere. Your draft was kept. Copy your changes before reloading.'
          : '报告已在其他位置更新，操作已停止。草稿已保留，请先复制修改内容再刷新。', 'error')
        return false
      }
      if (!res.ok) throw new Error('revision_failed')
      const data = await res.json() as {
        report_markdown?: string
        report_sha256?: string | null
        audit_status?: string | null
        restored?: boolean
      }
      if (editingSession.current !== activeSessionId) return false
      const saved = data.report_markdown ?? markdown
      if (typeof saved !== 'string') throw new Error('missing_report')
      const nextRevision = {
        sessionId: activeSessionId,
        savedRawMarkdown: saved,
        reportSha256: data.report_sha256,
        auditStatus: data.audit_status ?? (resetting ? 'unaudited' : 'manually_edited_unaudited'),
      }
      setSavedRevision(nextRevision)
      setManualDraft(saved)
      const refreshed = await refetchResult()
      if (editingSession.current !== activeSessionId) return false
      const latest = refreshed.data
      if (!refreshed.isError && latest && data.report_sha256 && latest.report_sha256 &&
          latest.report_sha256 !== data.report_sha256) {
        notify(en ? 'The saved report changed again. Reload before exporting.' : '保存后报告版本再次变化，已停止导出，请刷新。', 'error')
        return false
      }
      if (!refreshed.isError && latest?.report === saved) {
        setSavedRevision({
          ...nextRevision,
          reportSha256: data.report_sha256 ?? latest.report_sha256,
          auditStatus: data.audit_status ?? latest.audit_status ?? nextRevision.auditStatus,
        })
      }
      playSound(resetting ? 'ui.click' : 'card.snap')
      notify(resetting
        ? data.restored === false ? (en ? 'Already at original draft' : '当前已是原始初稿') : (en ? 'Original restored' : '已还原至原始初稿')
        : (en ? 'Report edits saved' : '正文修改已保存'), 'success')
      return true
    } catch {
      if (editingSession.current === activeSessionId) {
        notify(resetting ? (en ? 'Could not restore original draft' : '还原初稿失败')
          : (en ? 'Failed to save manual edits' : '保存正文修改失败，请稍后重试'), 'error')
      }
      return false
    } finally {
      if (editingSession.current === activeSessionId) {
        pendingSave.current = false
        setSavingManualDraft(false)
      }
    }
  }

  async function beforeExport(): Promise<boolean> {
    if (pendingSave.current || editingSession.current !== activeSessionId) return false
    if (hasUnsavedManualEdits) return persistRevision(manualDraft)
    if (revisionChanged) {
      notify(en ? 'Report changed. Reload before exporting.' : '报告版本已变化，请刷新后再导出。', 'error')
      return false
    }
    return true
  }

  const preparedExportRef = useRef<((kind: QuickExportKind) => Promise<void>) | null>(null)
  async function triggerQuickExportFromEditor(kind: QuickExportKind) {
    if (editingSession.current !== activeSessionId) return
    if (preparedExportRef.current) await preparedExportRef.current(kind)
    else notify(en ? 'Report export is not available yet.' : '报告暂未就绪，无法导出。', 'error')
  }

  const [tabGlider, setTabGlider] = useState<{ x: number; w: number; ready: boolean }>({ x: 0, w: 0, ready: false })
  const workspaceRef = useRef<HTMLDivElement>(null)
  const tabTrackRef = useRef<HTMLDivElement>(null)
  const telemetryWrapRef = useRef<HTMLDivElement>(null)
  const versionWrapRef = useRef<HTMLDivElement>(null)
  const configuration = useRef<HTMLDivElement>(null)
  const restartScale = useRef<ResolveScale | null>(null)
  const toolbar = useRef<HTMLDivElement>(null)
  const hasResult = !!result
  const scrollPositions = useRef(new Map<string, number>())
  const restoreScroll = useRef<number | null>(null)
  const locale = useLocale()
  const en = locale === 'en'

  useLayoutEffect(() => {
    scrollPositions.current.clear()
    restoreScroll.current = null
    setTelemetryOpen(false)
    setVersionOpen(false)
  }, [activeSessionId])

  useLayoutEffect(() => {
    const bar = toolbar.current
    const root = workspaceRef.current || bar?.parentElement
    if (!root || !bar || typeof ResizeObserver === 'undefined') return
    const header = document.querySelector<HTMLElement>('.site-header')
    const resize = () => {
      root.style.setProperty('--site-height', (header?.offsetHeight || 0) + 'px')
      root.style.setProperty('--toolbar-height', bar.offsetHeight + 'px')
    }
    const observer = new ResizeObserver(resize)
    if (header) observer.observe(header)
    observer.observe(bar)
    resize()
    return () => observer.disconnect()
  }, [activeSessionId, hasResult])

  // Kinetic spring-sliding pill indicator for the 3-tab segmented control
  useLayoutEffect(() => {
    const track = tabTrackRef.current
    if (!track) return
    const sync = () => {
      const activeBtn = track.querySelector<HTMLButtonElement>(`#tab-${activePanel}`)
      if (!activeBtn) return
      setTabGlider({ x: activeBtn.offsetLeft, w: activeBtn.offsetWidth, ready: true })
    }
    sync()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(sync)
    ro.observe(track)
    return () => ro.disconnect()
  }, [activePanel, locale, activeSessionId, hasResult])

  // Close floating command-bar popovers on outside click / Escape
  useEffect(() => {
    if (!telemetryOpen && !versionOpen) return
    const onPointer = (event: MouseEvent) => {
      const target = event.target as Node
      if (telemetryOpen && telemetryWrapRef.current && !telemetryWrapRef.current.contains(target)) {
        setTelemetryOpen(false)
      }
      if (versionOpen && versionWrapRef.current && !versionWrapRef.current.contains(target)) {
        setVersionOpen(false)
      }
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setTelemetryOpen(false)
        setVersionOpen(false)
      }
    }
    document.addEventListener('mousedown', onPointer)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onPointer)
      document.removeEventListener('keydown', onKey)
    }
  }, [telemetryOpen, versionOpen])

  const crawlStats = useMemo(() => {
    const mergedTelemetry = extractLatestCrawlTelemetry(
      traceEvents,
      result?.crawl_telemetry,
      result?.delivery_view?.crawl_summary,
    )
    return normalizeCrawlStats({ telemetry: mergedTelemetry })
  }, [traceEvents, result?.crawl_telemetry, result?.delivery_view?.crawl_summary])

  const handleReadingProgress = useCallback((progress: number) => {
    workspaceRef.current?.style.setProperty('--reader-progress', Math.max(0, Math.min(1, progress)).toFixed(4))
  }, [])

  useLayoutEffect(() => {
    if (restoreScroll.current === null) return
    window.scrollTo({top:restoreScroll.current, behavior:'instant'})
    restoreScroll.current = null
  }, [activePanel])
  function changePanel(next:string) {
    if (next===activePanel) return
    playSound('ui.tab')
    setTelemetryOpen(false)
    setVersionOpen(false)
    scrollPositions.current.set(activePanel,window.scrollY)
    restoreScroll.current = scrollPositions.current.get(next) ?? 0
    setActivePanel(next)
  }

  const openRestartConfiguration = () => {
    setActivePanel('records')
    requestAnimationFrame(() => {
      const details = configuration.current?.querySelector('details')
      if (details) {
        details.open = true
        details.scrollIntoView({ behavior: 'smooth', block: 'center' })
        details.querySelector('textarea')?.focus({ preventScroll: true })
      }
    })
  }

  const selectedSession = useRef<string | null>(null)
  useEffect(() => {
    if (!result) return
    if (selectedSession.current !== result.session_id) {
      selectedSession.current = result.session_id
      prevStatusRef.current = result.status
      setActivePanel(result.status === 'completed' ? 'report' : 'workflow')
      return
    }
    // Live transition from running/pending -> completed / failed: soundscape + toast!
    if (
      prevStatusRef.current &&
      ['pending', 'running'].includes(prevStatusRef.current)
    ) {
      if (result.status === 'completed') {
        playSound('research.complete')
        setActivePanel('report')
        notify(t('研究已完成，已为你切换到报告视图'), 'success')
      } else if (result.status === 'failed') {
        playSound('research.error')
      }
    }
    prevStatusRef.current = result.status
  }, [result, notify])

  // Attention chime when a human-in-the-loop approval gate becomes active
  useEffect(() => {
    if (approvalActive && !prevApprovalRef.current) {
      playSound('research.attention')
    }
    prevApprovalRef.current = approvalActive
  }, [approvalActive])

  const busy = isStreaming || startMutation.isPending || previewMutation.isPending
  const stageLabels: Record<string, string> = {
    planner: t('规划研究'),
    search: t('搜索资料'),
    browser: t('读取来源'),
    rag: t('检索资料'),
    analyst: analysisPhase,
    reflection: t('核对来源'),
    report: t('生成报告'),
    replan: t('调整计划'),
    dag_executor: t('执行研究计划'),
  }
  const stageEvent = [...traceEvents].reverse().find((event) => event.type === 'agent_start')
  const queued = result?.status === 'running' && result.dispatch_status === 'queued'
  const researchActive = result ? result.status === 'running' : isStreaming
  const nextRead = planNodes?.find((node) => node.node_type === 'browser' && node.status === 'running')
  const currentStage = queued
    ? t('等待执行工作进程接单')
    : !result
      ? t('正在确认执行状态')
      : analysisProgress?.status === 'running'
        ? analysisPhase
        : nextRead
          ? t('正在读取来源')
          : stageLabels[String(stageEvent?.data.agent || '')] ||
            (!planNodes?.length ? t('正在准备研究计划') : t('研究进行中'))

  const openQuestion =
    analysisProgress?.stop_reason === 'research_discovery_incomplete'
      ? t('待补与研究主题直接相关的成果原文。')
      : analysisProgress?.status === 'paused' && progressParts[0] === 'extract_publications'
        ? t('待从成果原文核对作者单位与发表信息。')
        : analysisProgress?.status === 'paused' && progressParts.includes('deep_dive')
          ? t('关键技术对照及适用条件仍待完成。')
          : null

  const materials = result && (
    <ResearchMaterials
      sessionId={result.session_id}
      active={result.status === 'running' && !queued}
      summaries={(analysisProgress?.phases || []).filter(
        (phase) => phase.status === 'completed' && phase.summary
      )}
      stopSummary={result.pause_diagnosis?.summary && systemMessage(result.pause_diagnosis.summary)}
      openQuestion={openQuestion}
      nextStep={result.pause_diagnosis?.next_step ? systemMessage(result.pause_diagnosis.next_step) : null}
    />
  )

  if (activeSessionId && resultError && !result) {
    return (
      <div className="research-workspace">
        <p role="alert" className="composer-error">
          {uiMessage(resultError.message)}
        </p>
        <div style={{ display: 'flex', gap: 10, marginTop: 16 }}>
          <button type="button" className="btn-secondary" onClick={() => void refetchResult()}>
            {t('重新读取')}
          </button>
          {onOpenHistory && (
            <button type="button" className="btn-secondary" onClick={onOpenHistory}>
              <Icon name="history" size={15} />
              <span>{t('研究历史')}</span>
            </button>
          )}
          <button type="button" className="btn-primary" onClick={handleNewResearch}>
            {t('新研究')}
          </button>
        </div>
      </div>
    )
  }

  if (!activeSessionId) {
    return (
      <ResearchComposer
        value={currentSetup()}
        onChange={applySetup}
        onStart={handleStart}
        onPreview={() => {
          defaultsLoaded.current = true
          if (startMutation.error) startMutation.reset()
          setUnderstanding(null)
          setUnderstandingKey('')
          previewMutation.mutate({ setup: currentSetup(query.trim()), key: requestDraftKey })
        }}
        onBack={onBack}
        onOpenHistory={onOpenHistory}
        onNavigate={onNavigate}
        onSelectSession={(sessionId) => {
          const url = new URL(window.location.href)
          url.searchParams.set('view', 'research')
          url.searchParams.set('session', sessionId)
          window.history.pushState(null, '', url)
          setActiveSessionId(sessionId)
          onSessionChange?.(sessionId)
        }}
        inputRef={inputRef}
        onKeyDown={handleKeyDown}
        busy={busy}
        starting={startMutation.isPending}
        understanding={understanding}
        previewCurrent={understandingKey === requestDraftKey}
        error={uiMessage(startMutation.error?.message) || uiMessage(previewMutation.error?.message)}
        skills={skillsData?.items || []}
        draftRestored={draftRestored}
        preferences={ownerId && <ResearchPreferences
          model={preferences}
          disabled={busy}
          apply={saved=>{
            const untouched = {...saved}
            if (explicit.includes('template') || explicit.includes('output_kind')) delete untouched.preferred_template
            if (explicit.includes('formats')) delete untouched.preferred_report_format
            if (explicit.includes('output_length')) delete untouched.preferred_depth
            applySetup(withPreferences(currentSetup(),untouched))
            notify(explicit.length ? t('已保留本次手动选择，仅补充其余偏好。') : t('已应用研究偏好。'))
          }}
        />}
      />
    )
  }

  const usedTokens = typeof budgetState.used_total_tokens === 'number' ? budgetState.used_total_tokens : 0
  const maxTokens =
    !budgetState.unlimited && typeof budgetState.max_total_tokens === 'number' && budgetState.max_total_tokens > 0
      ? budgetState.max_total_tokens
      : 0
  const usedTools =
    typeof budgetState.used_tool_calls === 'number' ? budgetState.used_tool_calls : (toolCallCount ?? 0)
  const maxTools =
    !budgetState.unlimited && typeof budgetState.max_tool_calls === 'number' && budgetState.max_tool_calls > 0
      ? budgetState.max_tool_calls
      : 0
  const tokenRatio = maxTokens > 0 ? Math.min(100, Math.round((usedTokens / maxTokens) * 100)) : 0

  const runControls = result && (
    <ResearchRunControls
      key={`run-${result.session_id}-${result.execution_id}`}
      value={result}
      onRefresh={async () => {
        const value = await refetchResult()
        if (value.error) throw value.error
      }}
      onResumed={async (execution) => {
        resetTrackingRefs()
        clearEvents()
        setStreamRunKey(execution)
        setSessionStatus('running')
        setIsStreaming(true)
        playSound('research.start')
        await refetchResult()
      }}
      onRestart={openRestartConfiguration}
      onNavigate={onNavigate}
      onSynthesis={(stage, billingResolvedFor) =>
        resumeSynthesis.mutate({ stage, billingResolvedFor })
      }
      synthesisBusy={resumeSynthesis.isPending}
    />
  )

  const statusTone = queued
    ? 'pending'
    : result?.status === 'completed'
      ? 'done'
      : result?.status === 'failed'
        ? 'failed'
        : result?.status === 'paused' || result?.status === 'canceled'
          ? 'paused'
          : 'running'
  const topicText = result?.query || query || t('研究工作区')
  const showCrawlRadar = Boolean(
    crawlStats.hasWideTelemetry || researchActive
  )

  return (
    <div
      ref={workspaceRef}
      className={`research-workspace ${activePanel === 'report' ? 'is-report-mode' : ''}`}
    >
      {/* ONE Ultra-Sleek Floating Frosted Glass Command Bar (54px) */}
      <header className="studio-cmd-bar" ref={toolbar} data-app-only aria-label={t('研究工作区')}>
        {/* Left: Live Status Pulse + Truncated Topic + Expandable Telemetry Popover */}
        <div className="cmd-left" ref={telemetryWrapRef}>
          <button
            type="button"
            className={`cmd-topic-trigger ${telemetryOpen ? 'is-open' : ''}`}
            aria-expanded={telemetryOpen}
            onClick={() => {
              playSound('ui.click')
              setVersionOpen(false)
              setTelemetryOpen((open) => !open)
            }}
            title={topicText}
          >
            <span className={`cmd-status-dot is-${statusTone}`} aria-hidden="true" />
            <span className="cmd-topic-title">{topicText}</span>
            <span className="cmd-telemetry-pill tabular-nums">
              <ElapsedTimer result={result} compact />
              {crawlStats.discovered !== null && (
                <>
                  <i aria-hidden="true">·</i>
                  <span>
                    {crawlStats.discovered} {en ? 'pages' : '网页'}
                  </span>
                </>
              )}
              {normalizedCitations.length > 0 && (
                <>
                  <i aria-hidden="true">·</i>
                  <span>
                    {normalizedCitations.length} {en ? 'cites' : '引用'}
                  </span>
                </>
              )}
              <Icon name="chevron" size={12} />
            </span>
          </button>

          {telemetryOpen && (
            <div className="cmd-glass-popover cmd-telemetry-popover" role="dialog" aria-label={t('研究状态详情')}>
              <div className="cmd-pop-head">
                <StatusPill
                  status={queued ? 'pending' : result?.status || sessionStatus || 'pending'}
                  label={!result || researchActive ? currentStage : stoppedLabel}
                />
                {result?.last_dispatched_model && (
                  <span className="cmd-model-chip">{result.last_dispatched_model}</span>
                )}
              </div>
              <p className="cmd-pop-query">{topicText}</p>
              <div className="cmd-pop-metrics">
                <div className="cmd-pop-metric">
                  <span>Token</span>
                  <strong className="tabular-nums">
                    {maxTokens > 0
                      ? `${usedTokens.toLocaleString()} / ${maxTokens.toLocaleString()}`
                      : budgetState.unlimited
                        ? t('{0} / 无上限', usedTokens.toLocaleString())
                        : usedTokens.toLocaleString()}
                  </strong>
                  {maxTokens > 0 && (
                    <span
                      className={`session-budget-track ${tokenRatio >= 90 ? 'is-danger' : tokenRatio >= 75 ? 'is-warn' : ''}`}
                    >
                      <i style={{ width: `${tokenRatio}%` }} />
                    </span>
                  )}
                </div>
                <div className="cmd-pop-metric">
                  <span>{t('工具')}</span>
                  <strong className="tabular-nums">
                    {maxTools > 0
                      ? `${usedTools} / ${maxTools}`
                      : budgetState.unlimited
                        ? t('{0} / 无上限', usedTools)
                        : String(usedTools)}
                  </strong>
                </div>
                <div className="cmd-pop-metric">
                  <span>{en ? 'Pages / Domains' : '扫源 / 域名'}</span>
                  <strong className="tabular-nums">
                    {crawlStats.discovered ?? '—'} / {crawlStats.uniqueDomains ?? '—'}
                  </strong>
                </div>
              </div>
              {onOpenHistory && (
                <div className="cmd-pop-foot">
                  <button
                    type="button"
                    className="btn-ghost"
                    onClick={() => {
                      setTelemetryOpen(false)
                      playSound('ui.drawerOpen')
                      onOpenHistory()
                    }}
                  >
                    <Icon name="history" size={14} />
                    <span>{t('历史记录')}</span>
                  </button>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Center: Kinetic Sliding-Pill Segmented Control */}
        <div className="cmd-tabs-track" ref={tabTrackRef} role="tablist" aria-label={t('研究视图')}>
          {tabGlider.ready && (
            <span
              className="cmd-tab-glider"
              aria-hidden="true"
              style={{
                transform: `translate3d(${tabGlider.x}px, 0, 0)`,
                width: `${tabGlider.w}px`,
              }}
            />
          )}
          {[
            ['workflow', t('研究流程'), researchActive && crawlStats.wave !== null ? `W${crawlStats.wave}` : null],
            ['report', t('图文报告'), normalizedCitations.length > 0 ? String(normalizedCitations.length) : null],
            ['records', t('研究记录'), null],
          ].map(([id, label, badge], index) => {
            const tabId = String(id)
            return (
              <button
                type="button"
                role="tab"
                key={tabId}
                id={'tab-' + tabId}
                className={`cmd-tab-btn ${activePanel === tabId ? 'is-active' : ''}`}
                aria-controls={'panel-' + tabId}
                aria-selected={activePanel === tabId}
                tabIndex={activePanel === tabId ? 0 : -1}
                onClick={() => changePanel(tabId)}
                onKeyDown={(event) => {
                  const tabs = event.currentTarget.parentElement!.querySelectorAll<HTMLButtonElement>('[role="tab"]')
                  const offset = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0
                  const next =
                    event.key === 'Home'
                      ? 0
                      : event.key === 'End'
                        ? tabs.length - 1
                        : offset
                          ? (index + offset + tabs.length) % tabs.length
                          : -1
                  if (next < 0) return
                  event.preventDefault()
                  tabs[next].focus({ preventScroll: true })
                  tabs[next].click()
                }}
              >
                <span>{label}</span>
                {badge && <em className={`cmd-tab-badge ${tabId === 'workflow' && researchActive ? 'is-live' : ''}`}>{badge}</em>}
              </button>
            )
          })}
        </div>

        {/* Right: Version Popover + High-Contrast Downloads + New Research */}
        <div className="cmd-right">
          {activeSessionId && activePanel === 'report' && (
            <div className="cmd-version-wrap" ref={versionWrapRef}>
              <button
                type="button"
                className={`cmd-ghost-pill ${versionOpen ? 'is-open' : ''}`}
                aria-expanded={versionOpen}
                onClick={() => {
                  playSound('ui.click')
                  setTelemetryOpen(false)
                  setVersionOpen((open) => !open)
                }}
              >
                <Icon name="history" size={13} />
                <span>{en ? 'Versions' : '版本'}</span>
                <Icon name="chevron" size={11} />
              </button>
              {versionOpen && (
                <div className="cmd-glass-popover cmd-version-popover" role="dialog" aria-label={t('历史报告')}>
                  <ReportHistory key={activeSessionId} sessionId={activeSessionId} />
                </div>
              )}
            </div>
          )}

          {result && ['completed', 'paused'].includes(result.status) && result.report && (
            <div className="cmd-downloads-slot" hidden={activePanel !== 'report'}>
              <ReportDownloads
                key={result.session_id}
                result={result}
                auditStatus={auditStatus}
                reportElement={reportElement}
                overrideMarkdown={manualDraft}
                preparedExportRef={preparedExportRef}
                isEditing={reportEditing}
                hasUnsavedEdits={hasUnsavedManualEdits}
                onToggleEdit={() => {
                  playSound('ui.click')
                  if (!reportEditing && manualDraft === null) updateManualDraft(savedRawMarkdown)
                  setReportEditing((prev) => !prev)
                }}
                beforeExport={beforeExport}
                onDownloaded={(format) => void preferences.record(result.session_id, format)}
              />
            </div>
          )}

          {researchActive && typeof Notification !== 'undefined' && (
            <button
              type="button"
              className="cmd-ghost-pill"
              title={
                alertsEnabled
                  ? (en ? 'Desktop alert enabled for completion' : '已开启完成后桌面提醒')
                  : (en ? 'Notify me on desktop when this research finishes' : '开启完成后桌面提醒（适合长任务离屏等待）')
              }
              onClick={async () => {
                playSound('ui.toggle')
                if (Notification.permission === 'granted') {
                  setAlertsEnabled((prev) => !prev)
                  notify(
                    alertsEnabled
                      ? (en ? 'Desktop alert muted' : '已关闭桌面提醒')
                      : (en ? 'Desktop alert enabled' : '已开启完成桌面提醒'),
                    'info'
                  )
                } else {
                  const perm = await Notification.requestPermission()
                  if (perm === 'granted') {
                    setAlertsEnabled(true)
                    notify(en ? 'Desktop completion alerts enabled' : '已开启长任务完成桌面提醒', 'success')
                  } else {
                    notify(en ? 'Browser blocked desktop notifications' : '浏览器未授予通知权限，可在地址栏开启', 'info')
                  }
                }
              }}
            >
              <Icon name="sparkles" size={13} />
              <span className="cmd-hide-compact">
                {alertsEnabled ? (en ? 'Alerts On' : '已开提醒') : (en ? 'Notify Me' : '完成提醒')}
              </span>
            </button>
          )}

          {onOpenHistory && activePanel !== 'report' && (
            <button
              type="button"
              className="cmd-ghost-pill"
              onClick={() => {
                playSound('ui.drawerOpen')
                onOpenHistory()
              }}
              title={t('历史记录')}
            >
              <Icon name="history" size={14} />
              <span className="cmd-hide-compact">{t('历史记录')}</span>
            </button>
          )}

          <button
            type="button"
            className="cmd-new-pill cindy-press"
            onClick={() => {
              playSound('ui.click')
              handleNewResearch()
            }}
          >
            <Icon name="plus" size={14} />
            <span>{t('新研究')}</span>
          </button>
        </div>
      </header>

      {discussion && runControls}
      {!discussion && result && ['failed', 'paused'].includes(result.status) && !displayReport && (
        <section className="friendly-recovery-card cindy-view-enter" role="status">
          <div className="friendly-recovery-copy">
            <strong>
              {result.status === 'failed'
                ? (en ? 'Research paused due to a runtime issue' : '本次研究因运行异常中断')
                : (en ? 'Research paused before final synthesis' : '研究已暂停，保留了已抓取的来源与断点')}
            </strong>
            <p>
              {en
                ? 'You can synthesize immediately from retained sources, adjust model/budget, or restart cleanly.'
                : '无需从头再来：可直接基于已读来源立刻成稿，或切换模型/调整预算后继续。'}
            </p>
          </div>
          <div className="friendly-recovery-actions">
            {result.publication_finalization_available && (
              <button
                type="button"
                className="btn-primary"
                onClick={() => void resumeSynthesis.mutate({ stage: 'supported' })}
              >
                <span>{en ? 'Generate Report From Read Sources' : '基于已读来源立刻成稿'}</span>
              </button>
            )}
            {onNavigate && (
              <button
                type="button"
                className="btn-secondary"
                onClick={() => onNavigate('settings')}
              >
                <span>{en ? 'Switch Model Card' : '切换模型卡'}</span>
              </button>
            )}
            <button
              type="button"
              className="btn-ghost"
              onClick={() => handleNewResearch()}
            >
              <span>{en ? 'Start Fresh' : '重新发起'}</span>
            </button>
          </div>
        </section>
      )}

      {/* Structured A2AB-06/A2AB-08 Human Approval Cards */}
      {activeSessionId && (
        <ApprovalPanel
          sessionId={activeSessionId}
          approverName={username || 'researcher'}
          active={approvalActive}
          onResolved={(resumed) => {
            if (resumed) {
              setStreamRunKey('')
              setSessionStatus('running')
              setIsStreaming(true)
            }
            void refetchResult()
          }}
        />
      )}

      {result && resultError && (
        <p className="workspace-notice" role="alert">
          <span>{t('暂时无法刷新进度。下方显示上次成功读取的状态。')}</span>
          <button type="button" className="btn-ghost" onClick={() => void refetchResult()}>
            {t('刷新记录')}
          </button>
        </p>
      )}

      {sseError && sseEnabled && (
        <p className="workspace-notice" role="status">
          <span>{t('实时连接中断')}</span>
          <button
            type="button"
            className="btn-ghost"
            disabled={!canRefetchResult}
            onClick={() => void refetchResult()}
          >
            {t('刷新记录')}
          </button>
        </p>
      )}

      {/* Tab 1: Execution Progress */}
      <section id="panel-workflow" role="tabpanel" hidden={activePanel !== 'workflow'} className="cindy-view-enter" aria-label={t('研究流程视图')}>
        {!discussion && runControls}

        {latestReplanDiff && (
          <div className="replan-diff-banner cindy-view-enter" role="status">
            <Icon name="sparkles" size={15} />
            <div>
              <strong>{t('研究计划已动态调整')}</strong>
              <p>
                {String(
                  latestReplanDiff.data.reason ||
                    latestReplanDiff.data.summary ||
                    latestReplanDiff.data.message ||
                    t('系统已根据最新检索结果补充或更新后续步骤。')
                )}
              </p>
            </div>
          </div>
        )}

        {showCrawlRadar && <LiveCrawlRadar stats={crawlStats} active={researchActive} />}

        <ResearchProgress
          longReport={result?.long_report_progress}
          phase={!result || researchActive ? currentStage : stoppedLabel}
          stageKey={String(stageEvent?.data.agent || (analysisProgress?.status === 'running' ? 'analyst' : ''))}
          status={result?.status || sessionStatus || 'pending'}
          queued={queued}
          active={researchActive}
          steps={planNodes}
          tools={toolAudit.data}
          budget={budgetState}
          plannedModel={result?.planned_model}
          actualModel={result?.last_dispatched_model}
          billingBlocked={result?.pause_diagnosis?.reason === 'model_provider_billing_blocked'}
          analysisDetail={
            analysisProgress
              ? `${analysisPhase}${progressParts[2] === 'conditions' ? t(' · 条件补读') : ''}${analysisBatch ? t(' · 第 {0} 组', analysisBatch) : ''} · ${analysisProgress.completed_steps}${t(' 步已保存')}${analysisProgress.reading_selection ? ` · ${t('成果 {0} · 深读 {1}', analysisProgress.reading_selection.accepted_count, analysisProgress.reading_selection.selected_count)}` : ''}`
              : undefined
          }
          analysisWarning={
            analysisProgress?.stop_reason === 'insufficient_context_budget'
              ? (result?.pause_diagnosis?.summary
                  ? systemMessage(result.pause_diagnosis.summary)
                  : t('当前问题没有足够的可用原文或上下文空间。'))
              : undefined
          }
        />

        {activePanel === 'workflow' && !queued && materials}

        {result && !queued ? (
          <details className="card p-5 research-workflow-details">
            <summary style={{ cursor: 'pointer', fontWeight: 550 }}>{t('查看研究工作流')}</summary>
            <ResearchFlow
              key={`${activeSessionId}:${result.execution_id || 'legacy'}`}
              plan={result.plan_manifest}
              dag={result.execution_plan}
              events={traceEvents}
              status={sessionStatus || 'pending'}
              tools={toolAudit.data}
              analysis={analysisProgress}
              history={result.plan_history}
              connection={sseStatus}
              runtimeStatus={result.runtime_status || undefined}
              context={{
                query: result?.query || query,
                scope: result.organization_research?.scope.entities.map(entity=>entity.name).join(' · ')
                  || result.query_understanding?.slots.entities.map(entity=>entity.name).join(' · '),
                topic: result.query_understanding?.slots.topic,
                accountName: username,
                executionId: result?.execution_id,
                internalSources:
                  typeof result?.restart_parameters?.use_internal_docs === 'boolean'
                    ? result.restart_parameters.use_internal_docs
                    : undefined,
                methodUsage: result?.method_usage,
                selectedMethods: result?.skill_context?.effective_skill_ids,
                checkpointSeq: result?.checkpoint_seq,
                budget: budgetState,
                control: result?.iteration_control,
                audit: currentAudit,
                editorial: result?.report_editorial,
                operationalEvents: result?.operational_events,
              }}
            />
          </details>
        ) : (
          !queued && (
            <div className="flow-empty" role={resultError ? 'alert' : 'status'}>
              <Icon name="network" size={32} />
              <p>{resultError ? uiMessage(resultError.message) : t('正在读取研究计划与执行记录')}</p>
            </div>
          )
        )}

        {resumeSynthesis.error && (
          <p role="alert" className="composer-error" style={{ marginTop: 14 }}>
            {uiMessage(resumeSynthesis.error.message)}
          </p>
        )}

        {(result || typeof budgetState.max_total_tokens === 'number') && (
          <details className="workspace-summary workspace-budget-disclosure">
            <summary>
              <span>{t('Token 额度与账单核算')}</span>
              <span className="tabular-nums" style={{ marginLeft: 'auto', fontFamily: 'var(--mono)', fontSize: 12.5, color: 'var(--muted)' }}>
                {budgetState.unlimited
                  ? `${usedTokens.toLocaleString()} / ${t('无上限')}`
                  : typeof budgetState.max_total_tokens === 'number'
                    ? `${usedTokens.toLocaleString()} / ${budgetState.max_total_tokens.toLocaleString()}`
                    : usedTokens.toLocaleString()}
              </span>
            </summary>
            <div style={{ marginTop: 12 }}>
              {!budgetState.unlimited && typeof budgetState.used_total_tokens === 'number' &&
                typeof budgetState.max_total_tokens === 'number' && (
                  <progress
                    aria-label={t('任务已计入 Token')}
                    value={budgetState.used_total_tokens}
                    max={Math.max(1, budgetState.max_total_tokens)}
                  />
                )}
              <div className="research-progress-metrics">
                {modelUsage.reported > 0 && (
                  <p>{t('供应商回执 {0} Token', modelUsage.reported.toLocaleString())}</p>
                )}
                {modelUsage.estimated > 0 && (
                  <p>{t('未知用量的保守计入 {0} Token', modelUsage.estimated.toLocaleString())}</p>
                )}
                {budgetState.token_usage_estimated && !modelUsage.estimated && (
                  <p>{t('部分记录为估算用量')}</p>
                )}
              </div>
              {result && (
                <TaskBudgetEditor
                  sessionId={result.session_id}
                  status={result.status}
                  onSaved={async () => {
                    await refetchResult()
                  }}
                />
              )}
            </div>
          </details>
        )}
      </section>

      {/* Tab 2: Asymmetric 3-Zone Living Editorial Studio (ZERO Stacked Boxes!) */}
      <section
        id="panel-report"
        role="tabpanel"
        hidden={activePanel !== 'report'}
        className="editorial-studio-panel cindy-view-enter"
        aria-label={t('图文报告视图')}
      >
        {activePanel === 'report' && !displayReport && materials}

        <div ref={setReportElement}>
          <ReportPreview
            key={activeSessionId}
            report={displayReport ?? ''}
            queryTitle={result?.query || query}
            scopeTier={result?.query_understanding?.scope_contract?.tier ?? result?.query_understanding?.slots.scale?.scope_tier}
            crawlStats={crawlStats}
            onReadingProgress={handleReadingProgress}
            editingMode={reportEditing}
            onEditingModeChange={(open) => {
              if (open && manualDraft === null) updateManualDraft(savedRawMarkdown)
              setReportEditing(open)
            }}
            savedRawMarkdown={savedRawMarkdown}
            auditStatus={auditStatus}
            hasUnsavedManualEdits={hasUnsavedManualEdits}
            beforeExport={beforeExport}
            draftMarkdown={manualDraft}
            onDraftChange={updateManualDraft}
            onSaveDraft={persistRevision}
            savingDraft={savingManualDraft}
            onResetOriginal={async () => { await persistRevision(null) }}
            onSaveAndExport={triggerQuickExportFromEditor}
            citations={normalizedCitations.map((citation) => ({
              ...citation,
              source_title: citation.source_title || citation.source_url,
            }))}
            sessionId={activeSessionId}
            streaming={isStreaming}
            emptyTitle={isStreaming ? currentStage : emptyReportTitle}
            emptyDescription={emptyReportDescription}
            reportSummary={result?.organization_result?.report_summary}
            deliveryView={result?.delivery_view}
            reportEditorial={result?.report_editorial}
            budgetState={result?.budget_state}
            reportAudit={currentAudit}
            contextEvidence={{
              analyst: result?.organization_result?.analyst_context,
              report: result?.organization_result?.report_context,
              judgments: result?.organization_result?.research_judgments,
              strategy: result?.query_understanding?.research_strategy,
            }}
          />
        </div>
      </section>

      {/* Tab 3: Research Records (Engineering Diagnostics Gated Behind Default-Off Developer Mode) */}
      <section
        id="panel-records" role="tabpanel"
        hidden={activePanel !== 'records'}
        className="workspace-records"
        aria-label={t('研究记录视图')}
      >
        {result && (
          <UnderstandingSummary
            value={result.query_understanding}
            onQuickResolveScale={['completed', 'paused', 'failed', 'canceled'].includes(result.status)
              ? (patch, tier) => {
                  // Resolve into the restart draft, keeping the original research record immutable.
                  openRestartConfiguration()
                  restartScale.current?.(patch, tier)
                }
              : undefined}
          />
        )}
        {result && result.execution_id !== undefined && (
          <ResearchCancellation
            key={`cancel-${result.session_id}-${result.execution_id}`}
            sessionId={result.session_id}
            executionId={result.execution_id}
            status={result.status}
            inflight={result.budget_state?.inflight_model_requests}
            onRefresh={async () => {
              const refreshed = await refetchResult()
              if (refreshed.error) throw refreshed.error
            }}
          />
        )}
        {result && (
          <ResearchPlanSummary
            sessionId={result.session_id}
            status={result.status}
            plan={result.plan_manifest}
            dag={result.execution_plan}
            history={result.plan_history}
            control={result.iteration_control}
            failure={result.workflow_failure}
            operationalEvents={result.operational_events}
            methodStatus={result.research_method_status}
            onFollowUp={question=>{setFollowupQuestion({sessionId:result.session_id,question});configuration.current?.scrollIntoView({behavior:'smooth',block:'start'})}}
          />
        )}
        {result && ['completed', 'paused', 'failed', 'canceled'].includes(result.status) && (
          <div ref={configuration}>
            <RestartScaleContext.Provider value={restartScale}>
              <ResearchConfigurationEditor
                key={`configure-${result.session_id}`}
                query={
                  typeof result.restart_parameters?.query === 'string'
                    ? result.restart_parameters.query
                    : result.query
                }
                parameters={result.restart_parameters}
                previewSessionId={result.status === 'completed' ? result.session_id : undefined}
                ownerId={ownerId}
                operationScopeId={result.session_id}
                followupQuestion={followupQuestion?.sessionId===result.session_id?followupQuestion.question:undefined}
                onStarted={handleRestartedResearch}
              />
            </RestartScaleContext.Provider>
          </div>
        )}
        {result?.organization_research && (
          <section className="card p-5">
            <h3>{t('研究范围')}</h3>
            <p className="mt-3">
              {result.organization_research.scope.entities.map((entity) => entity.name).join('、') ||
                t('候选发现')}{' '}
              · {result.organization_research.scope.disciplines.join('、')}
            </p>
            <p className="text-sm text-xmgray-600 mt-2">
              {result.organization_research.scope.start_date} —{' '}
              {result.organization_research.scope.end_date}
            </p>
            {typeof result.organization_result?.evidence_count === 'number' && (
              <p className="text-sm mt-2">
                {result.organization_result.evidence_count}
                {t(' 条证据')}
              </p>
            )}
          </section>
        )}
        {result?.status === 'completed' && result.organization_research && (
          <ResearchMatchingPanel
            key={result.session_id}
            sessionId={result.session_id}
            query={
              typeof result.restart_parameters?.query === 'string'
                ? result.restart_parameters.query
                : result.query
            }
            scope={result.organization_research.scope}
            disciplines={result.organization_research.scope.disciplines}
            restartParameters={result.restart_parameters}
            purpose={result.organization_research.purpose}
            modules={result.organization_research.modules}
            corpus={result.organization_research.corpus}
            taxonomy={result.organization_research.taxonomy?.request}
            actionRequirements={result.organization_research.action_requirements}
            onStarted={handleRestartedResearch}
          />
        )}
        {result?.method_usage ? (
          <SkillStageUsage value={result.method_usage} />
        ) : (
          (effectiveSkillIds.length > 0 || effectiveTools.length > 0) && (
            <details className="card p-5">
              <summary>{t('阶段 Skill 与工具')}</summary>
              <div className="mt-4 flex flex-wrap gap-2">
                {effectiveSkillIds.map((id) => (
                  <span className="tool-chip" key={id}>
                    {skillsData?.items.find((item) => item.id === id)?.name || id} ·{' '}
                    {autoMatchedSkillIds.includes(id) ? t('自动') : t('手动')}
                  </span>
                ))}
                {effectiveTools.map((tool) => (
                  <span className="tool-chip" key={tool}>
                    {tool}
                  </span>
                ))}
              </div>
              {matchedSkills.map((match) => (
                <p className="mt-3 text-sm" key={match.skill_id}>
                  {match.name} · {match.reason}
                </p>
              ))}
              <p className="mt-3 text-sm">
                {t('手动启用 ')}
                {manuallyEnabledSkillIds.length}
                {t(' · 禁用 ')}
                {manuallyDisabledSkillIds.length}
              </p>
            </details>
          )
        )}
        {drawingReason && (
          <p className="workspace-notice">{drawingMessages[drawingReason] || drawingReason}</p>
        )}

        {/* Default-Off Developer / Engineering Inspector Gate */}
        {!developerMode ? (
          <div className="dev-mode-gate">
            <div>
              <strong>{t('当前已隐藏底层工程细节')}</strong>
              <span>
                {t('如需查看原始事件流、检索分块、索引状态或评测原始 JSON，可一键开启工程检视模式。')}
              </span>
            </div>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setDeveloperMode(true)}
            >
              <Icon name="terminal" size={15} />
              <span>{t('开启检视')}</span>
            </button>
          </div>
        ) : (
          <>
            <details className="card p-5">
              <summary>{t('查看详细执行日志')}</summary>
              <ExecutionFeed
                events={traceEvents}
                connection={sseStatus}
                status={sessionStatus || 'pending'}
              />
            </details>
            {result?.budget_state?.phase_events && (
              <BudgetAllocation events={result.budget_state.phase_events} unlimited={result.budget_state.unlimited} />
            )}
            {result?.status === 'completed' && result.organization_research && (
              <ClassificationPanel
                key={`classification-${result.session_id}`}
                sessionId={result.session_id}
              />
            )}
            <IngestionPanel key={`ingestion-${activeSessionId}`} sessionId={activeSessionId} />
            {result && ['completed', 'paused', 'failed', 'canceled'].includes(result.status) && (
              <ResearchQuality
                key={`quality-${result.session_id}`}
                sessionId={result.session_id}
              />
            )}
            <details className="card p-5">
              <summary>
                {t('工具记录')}
                {toolCallCount !== undefined ? ` · ${toolCallCount}` : ''}
              </summary>
              <div className="mt-4">
                {toolAudit.error ? (
                  <p role="alert">{uiMessage(toolAudit.error.message)}</p>
                ) : (
                  <ToolTrace events={traceEvents} records={toolAudit.data} />
                )}
              </div>
            </details>
          </>
        )}
      </section>
    </div>
  )
}

export default ResearchDashboard
