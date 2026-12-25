import { t, useLocale, uiMessage } from '../i18n'
import { useEffect, useRef } from 'react'
import { Icon } from './Interface'
import { RetainedEvidenceDownload, sourceLink, useIngestion } from './IngestionPanel'
import type { PersistedToolCall } from './ToolTrace'

type Step = { node_type: string; status: string; result?: { result_count?: number } | null }

function searchFeedback(records: PersistedToolCall[]) {
  const channels: Record<string, string> = {
    duckduckgo: 'DuckDuckGo',
    'bing-rss': 'Bing RSS',
    exa: 'Exa',
    'exa-mcp': 'Exa',
  }
  const reasons: Record<string, string> = {
    access_denied: '来源拒绝访问',
    irrelevant_results: '结果与问题不相关',
    empty_content: '没有返回可用结果',
    administrator_required: '此部署的该渠道仅管理员可用',
    budget_exceeded: '本轮渠道预算用完',
    rate_limited: '渠道暂时限流',
    timeout: '渠道请求超时',
    configuration_required: '该渠道尚未配置',
  }
  return [
    ...new Set(
      records
        .filter((record) => record.agent_type === 'search')
        .flatMap((record) =>
          (record.safety_json?.channel_attempts || []).flatMap((attempt) => {
            if (attempt.status !== 'error' || typeof attempt.backend !== 'string') return []
            return [
              `${channels[attempt.backend] || attempt.backend} · ${t(reasons[String(attempt.error_category)] || '检索未取得可用结果')}`,
            ]
          }),
        ),
    ),
  ].slice(0, 12)
}

export interface LongReportProgress {
  completed_batches: number
  total_batches: number
  selected_sources: number
  total_sources: number
  reused_batches: number
}

const PIPELINE_STAGES = [
  { id: 'plan', num: '01', zh: '规划', en: 'Plan' },
  { id: 'gather', num: '02', zh: '取证', en: 'Gather' },
  { id: 'analyze', num: '03', zh: '深读', en: 'Analyze' },
  { id: 'verify', num: '04', zh: '核验', en: 'Verify' },
  { id: 'deliver', num: '05', zh: '交付', en: 'Deliver' },
] as const

function resolveStageIndex(
  status?: string,
  stageKey?: string,
  queued?: boolean,
  hasSteps?: boolean,
  hasLongReport?: boolean,
): number {
  if (status === 'completed') return 5
  if (queued) return 0
  if (hasLongReport) return 4
  switch (stageKey) {
    case 'planner':
    case 'replan':
      return 0
    case 'search':
    case 'browser':
    case 'rag':
    case 'dag_executor':
      return 1
    case 'analyst':
      return 2
    case 'reflection':
      return 3
    case 'report':
      return 4
    default:
      return hasSteps ? 1 : 0
  }
}

export function ResearchProgress({
  phase,
  stageKey,
  status,
  queued,
  active,
  steps,
  tools,
  budget,
  plannedModel,
  actualModel,
  billingBlocked,
  longReport,
  analysisDetail,
  analysisWarning,
}: {
  phase: string
  stageKey?: string
  status?: string
  queued: boolean
  active: boolean
  steps?: Step[]
  tools?: PersistedToolCall[]
  budget?: {
    unlimited?: boolean
    max_wall_clock_seconds?: number | null
    used_tool_calls?: number
    max_tool_calls?: number | null
  }
  plannedModel?: string | null
  actualModel?: string | null
  billingBlocked: boolean
  longReport?: LongReportProgress | null
  analysisDetail?: string
  analysisWarning?: string
}) {
  const locale = useLocale()
  const en = locale === 'en'

  const acquisition = (steps || []).filter((step) =>
    ['search', 'browser', 'rag', 'mcp'].includes(step.node_type),
  )
  const failureCount = acquisition.filter((step) => step.status === 'failed').length
  const openCount = acquisition.filter((step) => ['pending', 'running'].includes(step.status)).length
  const settledCount = acquisition.filter((step) =>
    ['done', 'failed', 'skipped'].includes(step.status),
  ).length
  const searches = acquisition.filter((step) => step.node_type === 'search')
  const publicSearchFailed =
    searches.length > 0 &&
    searches.every(
      (step) =>
        step.status === 'failed' || (step.status === 'done' && step.result?.result_count === 0),
    )
  const reading = acquisition.some(
    (step) => step.node_type === 'browser' && ['pending', 'running'].includes(step.status),
  )
  const feedback = searchFeedback(tools || [])
  const currentStageIdx = resolveStageIndex(
    status,
    stageKey,
    queued,
    acquisition.length > 0,
    Boolean(longReport),
  )

  const batchRatio =
    longReport && longReport.total_batches > 0
      ? Math.min(100, Math.round((longReport.completed_batches / longReport.total_batches) * 100))
      : 0
  const sourceRatio =
    longReport && longReport.total_sources > 0
      ? Math.min(100, Math.round((longReport.selected_sources / longReport.total_sources) * 100))
      : 0

  return (
    <section className="workspace-summary progress-stage-card" aria-label={t('研究进展')}>
      <div className="progress-stage-head">
        <div>
          <span className="progress-kicker">{en ? 'LIVE EXECUTION PROGRESS' : '实时执行进度'}</span>
          <h2>{phase}</h2>
        </div>
        {analysisDetail && <span className="progress-sub-pill">{analysisDetail}</span>}
      </div>

      {/* 5-Stage Visual Stepper (WaitGPT / Cindy transparent stage indicator) */}
      <ol className="progress-stepper" aria-label={en ? 'Research stages' : '研究阶段'}>
        {PIPELINE_STAGES.map((stage, idx) => {
          const state =
            idx < currentStageIdx
              ? 'done'
              : idx === currentStageIdx
                ? active
                  ? 'active'
                  : status === 'failed'
                    ? 'failed'
                    : 'current'
                : 'upcoming'
          return (
            <li key={stage.id} className={`progress-step is-${state}`}>
              <span className="progress-step-badge">
                {state === 'done' ? <Icon name="check" size={11} /> : stage.num}
              </span>
              <span className="progress-step-label">{en ? stage.en : stage.zh}</span>
            </li>
          )
        })}
      </ol>

      {queued && <p className="progress-note">{t('请求已保存，工作进程接单后开始规划。')}</p>}

      <div className="progress-chip-row">
        {actualModel ? (
          <span className="progress-chip">
            <Icon name="sparkles" size={12} />
            <span>{t('最近调用 {0}', actualModel)}</span>
          </span>
        ) : plannedModel ? (
          <span className="progress-chip">
            <Icon name="sparkles" size={12} />
            <span>{t('计划使用 {0}', plannedModel)}</span>
          </span>
        ) : null}

        {budget?.unlimited ? (
          <span className="progress-chip">{t('时长、Token、工具次数和费用均无上限')}</span>
        ) : typeof budget?.max_wall_clock_seconds === 'number' ? (
          <span className="progress-chip">
            <Icon name="clock" size={12} />
            <span>
              {budget.max_wall_clock_seconds % 60 === 0
                ? t('任务时限 {0} 分钟', budget.max_wall_clock_seconds / 60)
                : t('任务时限 {0} 秒', budget.max_wall_clock_seconds)}
            </span>
          </span>
        ) : null}

        {acquisition.length > 0 && (
          <span className="progress-chip tabular-nums">
            <span>{t('已结算 {0} 步 · 排队或执行中 {1} 步 · 失败 {2} 步', settledCount, openCount, failureCount)}</span>
          </span>
        )}

        {typeof budget?.used_tool_calls === 'number' &&
          (budget.unlimited || typeof budget.max_tool_calls === 'number') && (
            <span className="progress-chip tabular-nums">
              <span>
                {budget.unlimited
                  ? t('已用 {0} 次工具请求，含换渠道和重试。', budget.used_tool_calls)
                  : t('工具请求 {0} / {1} 次，含换渠道和重试。', budget.used_tool_calls, budget.max_tool_calls)}
              </span>
            </span>
          )}
      </div>

      {active && openCount > 0 && (
        <p className="progress-note">{t('找到新线索后会追加取证步骤。')}</p>
      )}
      {active && <p className="progress-note">{t('完成时间待估，供应商余额待验证。')}</p>}

      {billingBlocked && (
        <p className="composer-error" role="alert" style={{ marginTop: 10 }}>
          {t('供应商已拒绝请求，请处理账号账单或余额。')}
        </p>
      )}

      {analysisWarning && (
        <p className="composer-error" role="status" style={{ marginTop: 10 }}>
          {analysisWarning}
        </p>
      )}

      {longReport && (
        <section className="report-batch-progress" aria-label={t('长报告整理')}>
          <div className="progress-meter-card">
            <div className="progress-meter-head">
              <span>{t('已处理批次')}</span>
              <strong>
                {longReport.completed_batches} / {longReport.total_batches}
              </strong>
            </div>
            {longReport.total_batches > 0 && (
              <div className="cindy-meter-track" role="progressbar" aria-label={t('报告处理批次')} aria-valuenow={longReport.completed_batches} aria-valuemax={longReport.total_batches}>
                <i style={{ transform: `scaleX(${batchRatio / 100})` }} />
              </div>
            )}
          </div>
          <div className="progress-meter-card">
            <div className="progress-meter-head">
              <span>{t('纳入整理的来源')}</span>
              <strong>
                {longReport.selected_sources} / {longReport.total_sources}
              </strong>
            </div>
            {longReport.total_sources > 0 && (
              <div className="cindy-meter-track" role="progressbar" aria-label={t('纳入整理的来源')} aria-valuenow={longReport.selected_sources} aria-valuemax={longReport.total_sources}>
                <i style={{ transform: `scaleX(${sourceRatio / 100})` }} />
              </div>
            )}
          </div>
          <p>{t('已复用 {0} 个批次。此处记录材料处理进度，结论核验见研究记录。', longReport.reused_batches)}</p>
        </section>
      )}

      {publicSearchFailed && (
        <p className="progress-note">
          {reading
            ? t('本轮公开检索暂未取得可用结果，正在读取已知来源。')
            : t('本轮公开检索暂未取得可用结果，当前覆盖限于已保留的来源。')}
        </p>
      )}

      {feedback.length > 0 && (
        <details className="progress-details">
          <summary>{t('查看检索渠道反馈')}</summary>
          <ul>
            {feedback.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </details>
      )}
    </section>
  )
}

export function ResearchMaterials({
  sessionId,
  active,
  summaries,
  stopSummary,
  openQuestion,
  nextStep,
}: {
  sessionId: string
  active: boolean
  summaries: Array<{ phase: string; summary: string }>
  stopSummary?: string | null
  openQuestion?: string | null
  nextStep?: string | null
}) {
  const locale = useLocale()
  const en = locale === 'en'
  const query = useIngestion(sessionId, active)
  const wasActive = useRef(active)
  const refresh = query.refetch

  useEffect(() => {
    if (wasActive.current && !active) void refresh()
    wasActive.current = active
  }, [active, refresh])

  const sources = Object.values(query.data?.view?.sources || {})
  const groups = {
    full: [] as typeof sources,
    partial: [] as typeof sources,
    leads: [] as typeof sources,
    excluded: [] as typeof sources,
  }
  for (const source of sources) {
    const coverage = Object.values(source.versions).map((version) => version.coverage)
    if (source.excluded_from_analysis) groups.excluded.push(source)
    else if (coverage.includes('full_text')) groups.full.push(source)
    else if (coverage.some((value) => value !== 'discovery_only')) groups.partial.push(source)
    else groups.leads.push(source)
  }

  const linkList = (items: typeof sources) => (
    <ul className="materials-link-list">
      {items.map((source) => {
        const url = sourceLink(source.source_url)
        const label = source.title || source.source_url || t('保留来源')
        return (
          <li key={source.source_id}>
            {url ? (
              <a href={url} target="_blank" rel="noopener noreferrer">
                <span>{label}</span>
                <Icon name="external" size={12} />
              </a>
            ) : (
              <span>{label}</span>
            )}
          </li>
        )
      })}
    </ul>
  )

  return (
    <section className="workspace-summary research-materials" aria-label={t('已保存的资料与分析')}>
      <div className="materials-head">
        <h2>{t('已保存的资料与分析')}</h2>
        {query.data && sources.length > 0 && (
          <RetainedEvidenceDownload sessionId={sessionId} label={t('下载保留资料')} />
        )}
      </div>

      {query.isPending && <p role="status">{t('正在读取已保存资料…')}</p>}
      {query.error && <p role="alert">{uiMessage(query.error.message)}</p>}

      {query.data &&
        (sources.length ? (
          <>
            <div className="materials-coverage-strip">
              <span className="tag-accent tabular-nums">
                {groups.full.length} {en ? 'full text' : '份原文'}
              </span>
              {groups.partial.length > 0 && (
                <span className="tag tabular-nums">
                  {groups.partial.length} {en ? 'excerpts / pages' : '份节选或网页'}
                </span>
              )}
              <span className="tag tabular-nums">
                {groups.leads.length} {en ? 'leads' : '条检索线索'}
              </span>
              {groups.excluded.length > 0 && (
                <span className="tag tabular-nums">
                  {groups.excluded.length} {en ? 'excluded' : '已排除'}
                </span>
              )}
            </div>

            {!!groups.full.length && (
              <div className="materials-group">
                <h3>{t('已取得原文')}</h3>
                {linkList(groups.full)}
              </div>
            )}

            {(groups.partial.length > 0 || groups.leads.length > 0) && (
              <details className="progress-details">
                <summary>{t('查看网页、节选与检索线索')}</summary>
                {linkList([...groups.partial, ...groups.leads])}
              </details>
            )}

            {!!groups.excluded.length && (
              <details className="progress-details">
                <summary>{t('保留记录、已从分析排除的来源 ({0})', groups.excluded.length)}</summary>
                {linkList(groups.excluded)}
              </details>
            )}
          </>
        ) : (
          <p>{t('当前还没有保存来源。')}</p>
        ))}

      {summaries.length ? (
        <div className="materials-summaries">
          <h3>{t('已完成的小结，待最终核对')}</h3>
          {summaries.map((item) => (
            <p key={item.phase}>{item.summary}</p>
          ))}
        </div>
      ) : (
        <p>{t('尚未保存可展示的分析结论。')}</p>
      )}

      {openQuestion && <p className="progress-note">{openQuestion}</p>}
      {stopSummary && (
        <p className="progress-note">
          <strong>{stopSummary}</strong>
        </p>
      )}
      {nextStep && <p className="progress-note">{nextStep}</p>}
    </section>
  )
}
