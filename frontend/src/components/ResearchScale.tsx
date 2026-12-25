import { localeCode, t, useLocale } from '../i18n'
import { playSound } from '../lib/soundscape'
import { Icon } from './Interface'
import '../card-deck.css'

export interface ResearchScale {
  status: 'specified' | 'needs_definition' | 'research' | 'open' | 'conflict'
  kind?: 'subject_scale' | 'sample_cap' | 'execution_scope'
  quantities: {
    metric: string
    unit: string
    lower: number | null
    upper: number | null
    lower_inclusive: boolean
    upper_inclusive: boolean
    approximate: boolean
    raw: string
    source: 'query' | 'additional_constraints'
  }[]
  message: string
  omitted_count?: number
  research_metrics?: string[]
  unresolved?: Array<{
    raw: string
    candidate_metrics: string[]
  }>
  scope_tier?: 'pilot' | 'standard' | 'comprehensive' | 'deep_web' | 'small' | 'deep' | null
  target_source_cap?: number | null
  target_discovered_urls?: number | null
  target_fetched_pages?: number | null
  crawl_waves?: number | null
  recommended_rounds?: number | null
  inferred_signals?: string[]
  confidence?: number | null
}

function interval(q: ResearchScale['quantities'][number]) {
  const format = (value: number) => value.toLocaleString(localeCode(), { maximumSignificantDigits: 15 })
  const limits =
    q.lower !== null && q.lower === q.upper && q.lower_inclusive && q.upper_inclusive
      ? format(q.lower)
      : [
          q.lower !== null && (q.lower_inclusive ? '≥ ' : '> ') + format(q.lower),
          q.upper !== null && (q.upper_inclusive ? '≤ ' : '< ') + format(q.upper),
        ]
          .filter(Boolean)
          .join(' · ')
  return [q.approximate ? '≈' : '', limits, q.unit].filter(Boolean).join(' ')
}

const STATE_META: Record<ResearchScale['status'], { label: string; icon: string }> = {
  specified: { label: '已明确口径', icon: 'check' },
  needs_definition: { label: '可一键明确', icon: 'target' },
  research: { label: '规模为待查目标', icon: 'search' },
  open: { label: '不设数值门槛', icon: 'layers' },
  conflict: { label: '口径存在冲突', icon: 'alert' },
}

const TIER_LABELS: Record<string, string> = {
  pilot: '小范围 · 快速摸底',
  small: '小范围 · 快速摸底',
  standard: '标准研究',
  comprehensive: '深度全景',
  deep: '深度全景',
  deep_web: '全网深潜 · 百源级',
}

export interface ScaleSummaryProps {
  scale: ResearchScale
  variant?: 'default' | 'rail'
  tone?: 'obsidian' | 'surface'
  onQuickResolve?(
    constraintPatch: string,
    scopeTier?: 'pilot' | 'standard' | 'comprehensive' | 'deep_web'
  ): void
}

export default function ScaleSummary({
  scale,
  variant = 'default',
  tone,
  onQuickResolve,
}: ScaleSummaryProps) {
  useLocale()
  const meta = STATE_META[scale.status] || STATE_META.open
  const tierLabel = scale.scope_tier ? TIER_LABELS[scale.scope_tier] || scale.scope_tier : null
  const resolvedTone = tone ?? (variant === 'rail' ? 'obsidian' : 'surface')

  return (
    <section
      className={variant === 'rail' ? 'scale-summary scale-card is-rail' : 'scale-summary scale-card'}
      data-state={scale.status}
      data-tier={scale.scope_tier || undefined}
      data-variant={variant}
      data-tone={resolvedTone}
      aria-label={t('规模口径')}
    >
      <div className="scale-card-head">
        <h4>
          <Icon name={meta.icon} size={14} />
          <span>{t('规模口径')}</span>
        </h4>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          {tierLabel && <span className="tag-accent">{t(tierLabel)}</span>}
          {scale.target_discovered_urls != null && (
            <span className="tag tabular-nums">{t('扫源 {0} 网页', scale.target_discovered_urls)}</span>
          )}
          {scale.target_fetched_pages != null && (
            <span className="tag tabular-nums">{t('精读 {0} 篇', scale.target_fetched_pages)}</span>
          )}
          {scale.target_discovered_urls == null && scale.target_source_cap != null && (
            <span className="tag tabular-nums">{t('上限 {0} 份来源', scale.target_source_cap)}</span>
          )}
          {scale.crawl_waves != null ? (
            <span className="tag tabular-nums">{t('{0} 轮扫源', scale.crawl_waves)}</span>
          ) : (
            scale.recommended_rounds != null && (
              <span className="tag tabular-nums">{t('{0} 轮规划', scale.recommended_rounds)}</span>
            )
          )}
          <span className="scale-state-badge">{t(meta.label)}</span>
        </div>
      </div>

      {scale.quantities.map((q, index) => (
        <div key={index} className="scale-quantity">
          <span>{q.metric}</span>
          <strong>{interval(q)}</strong>
          <small>
            {q.source === 'query' ? t('原问题') : t('补充约束')} · {q.raw}
          </small>
        </div>
      ))}

      {!!scale.research_metrics?.length && (
        <p style={{ margin: 0, fontSize: 12.5 }}>
          <strong>{t('待核查规模指标：')}</strong>
          {scale.research_metrics.join('、')}
        </p>
      )}

      {!!scale.inferred_signals?.length && (
        <p style={{ margin: 0, fontSize: 12, color: 'var(--muted)' }}>
          {t('识别信号：')}
          {scale.inferred_signals.join(' · ')}
          {typeof scale.confidence === 'number' &&
            ` · ${t('置信度 {0}%', Math.round(scale.confidence * 100))}`}
        </p>
      )}

      {scale.message && <p style={{ margin: 0 }}>{scale.message}</p>}

      {typeof scale.omitted_count === 'number' && scale.omitted_count > 0 && (
        <p style={{ margin: 0, fontSize: 12, color: 'var(--muted)' }}>
          {t('另有 {0} 条数量条件未在预览展开，执行时保留完整原文。', scale.omitted_count)}
        </p>
      )}

      {!!scale.unresolved?.length && onQuickResolve && (
        <div className="scale-card-chips" role="group" aria-label={t('快速消歧指标')}>
          {scale.unresolved.flatMap((item) =>
            item.candidate_metrics.map((metric) => (
              <button
                key={`${item.raw}-${metric}`}
                type="button"
                className="scale-action-chip"
                onClick={() => {
                  playSound('scope.select')
                  onQuickResolve(`改为${metric}${item.raw}`)
                }}
              >
                {t('指「{0}」：{1}', metric, item.raw)}
              </button>
            ))
          )}
        </div>
      )}

      {onQuickResolve && (scale.status === 'needs_definition' || scale.status === 'conflict') && (
        <div className="scale-card-chips" role="group" aria-label={t('一键明确规模口径')}>
          <button
            type="button"
            className="scale-action-chip"
            onClick={() => {
              playSound('scope.select', { pitchIndex: 0 })
              onQuickResolve('不设数值门槛，按来源披露口径直接研究')
            }}
          >
            {t('不设数值门槛（按来源口径）')}
          </button>
          <button
            type="button"
            className="scale-action-chip"
            onClick={() => {
              playSound('scope.select', { pitchIndex: 1 })
              onQuickResolve('小范围快速摸底，精选 5–10 篇核心来源', 'pilot')
            }}
          >
            {t('按小范围摸底 (≤10 篇)')}
          </button>
          <button
            type="button"
            className="scale-action-chip"
            onClick={() => {
              playSound('scope.select', { pitchIndex: 2 })
              onQuickResolve('标准范围研究，覆盖 15–45 份主要网页来源', 'standard')
            }}
          >
            {t('按标准研究范围')}
          </button>
          <button
            type="button"
            className="scale-action-chip"
            onClick={() => {
              playSound('scope.select', { pitchIndex: 3 })
              onQuickResolve('全网深潜调研，并发扫源 100–300+ 网页并精读 40–100 篇核心页面', 'deep_web')
            }}
          >
            {t('按全网深潜 (100–300+ 网页)')}
          </button>
        </div>
      )}
    </section>
  )
}
