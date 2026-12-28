import { useMemo } from 'react'
import { t, useLocale } from '../i18n'
import { playSound } from '../lib/soundscape'
import { Icon } from './Interface'
import type { ResearchSetup } from './researchSetup'
import type { ResearchLimits } from './ResearchBudgetPicker'
import type { UnderstandingSnapshot } from './QueryUnderstandingPanel'
import '../card-deck.css'

export type ScopeTierKey = 'pilot' | 'standard' | 'comprehensive' | 'deep_web'

export interface ScopeTierSpec {
  id: ScopeTierKey
  icon: string
  label: string
  kicker?: string
  subtitle: string
  depth: 'brief' | 'standard' | 'deep'
  outputLength: 'short' | 'medium' | 'long'
  autonomy: 'single_pass' | 'bounded'
  maxReplans: number
  maxParallel: number
  perRouteTopK: number
  globalTopK: number
  discoveredLabel: string
  roundsLabel: string
  timeLabel: string
  targetDiscoveredUrls: number
  targetFetchedPages: number
  crawlWaves: number
  budget: ResearchLimits
}

export const SCOPE_TIERS: readonly ScopeTierSpec[] = [
  {
    id: 'pilot',
    icon: 'zap',
    label: '小范围 · 快速摸底',
    subtitle: '精选核心文献与关键结论，单轮直出',
    depth: 'brief',
    outputLength: 'short',
    autonomy: 'single_pass',
    maxReplans: 0,
    maxParallel: 3,
    perRouteTopK: 12,
    globalTopK: 10,
    discoveredLabel: '3–10 网页',
    roundsLabel: '单轮直出',
    timeLabel: '~2 分钟',
    targetDiscoveredUrls: 12,
    targetFetchedPages: 5,
    crawlWaves: 1,
    budget: { max_total_tokens: 36_000, max_tool_calls: 12, max_wall_clock_seconds: 300 },
  },
  {
    id: 'standard',
    icon: 'layers',
    label: '标准研究',
    subtitle: '平衡广度与原文核验，按缺口有限补证',
    depth: 'standard',
    outputLength: 'medium',
    autonomy: 'bounded',
    maxReplans: 1,
    maxParallel: 3,
    perRouteTopK: 40,
    globalTopK: 30,
    discoveredLabel: '15–45 网页',
    roundsLabel: '1–2 轮补证',
    timeLabel: '~8 分钟',
    targetDiscoveredUrls: 45,
    targetFetchedPages: 18,
    crawlWaves: 2,
    budget: { max_total_tokens: 80_000, max_tool_calls: 32, max_wall_clock_seconds: 900 },
  },
  {
    id: 'comprehensive',
    icon: 'book',
    label: '深度全景',
    subtitle: '多轮深读与交叉核验，输出详尽长文',
    depth: 'deep',
    outputLength: 'long',
    autonomy: 'bounded',
    maxReplans: 2,
    maxParallel: 4,
    perRouteTopK: 80,
    globalTopK: 60,
    discoveredLabel: '45–120 网页',
    roundsLabel: '3 轮深挖',
    timeLabel: '~20 分钟',
    targetDiscoveredUrls: 120,
    targetFetchedPages: 45,
    crawlWaves: 3,
    budget: { max_total_tokens: 240_000, max_tool_calls: 96, max_wall_clock_seconds: 2700 },
  },
  {
    id: 'deep_web',
    icon: 'network',
    label: '全网深潜 · 百源级',
    kicker: 'DEEP WEB',
    subtitle: '百源并发扫源、分层精读与多轮钻探',
    depth: 'deep',
    outputLength: 'long',
    autonomy: 'bounded',
    maxReplans: 3,
    maxParallel: 6,
    perRouteTopK: 100,
    globalTopK: 100,
    discoveredLabel: '最多发现 3000 页',
    roundsLabel: '4–6 轮',
    timeLabel: '最多阅读 300 页',
    targetDiscoveredUrls: 260,
    targetFetchedPages: 85,
    crawlWaves: 4,
    budget: { max_total_tokens: 600_000, max_tool_calls: 192, max_wall_clock_seconds: 5400 },
  },
] as const

type WideWebScopeContract = NonNullable<UnderstandingSnapshot['scope_contract']> & {
  tier?: string
  target_discovered_urls?: number | null
  target_fetched_pages?: number | null
  crawl_waves?: number | null
  queries_per_wave?: number | null
  max_per_domain?: number | null
  fetch_concurrency?: number | null
}

export function normalizeScopeTier(raw?: string | null): ScopeTierKey | null {
  if (!raw) return null
  const value = raw.toLowerCase()
  if (value === 'deep_web' || value === 'wide_web' || value === 'massive' || value === 'hundreds') return 'deep_web'
  if (value === 'pilot' || value === 'small' || value === 'brief' || value === 'quick') return 'pilot'
  if (value === 'standard' || value === 'medium') return 'standard'
  if (value === 'comprehensive' || value === 'deep' || value === 'large' || value === 'panoramic') return 'comprehensive'
  return null
}

function parseFusion(text: string): Record<string, unknown> {
  try {
    const parsed = JSON.parse(text || '{}')
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {}
  } catch {
    return {}
  }
}

export function applyScopeTier(
  setup: ResearchSetup,
  tierId: ScopeTierKey,
  customBudget?: ResearchLimits
): ResearchSetup {
  const tier = SCOPE_TIERS.find((item) => item.id === tierId) || SCOPE_TIERS[1]
  const fusion = parseFusion(setup.queryDraft.candidateFusion)
  const nextFusion = JSON.stringify({
    ...fusion,
    per_route_top_k: tier.perRouteTopK,
    global_top_k: tier.globalTopK,
  })
  const explicit = setup.deliveryExplicitFields
    ? Array.from(new Set([...setup.deliveryExplicitFields, 'output_length' as const]))
    : undefined
  return {
    ...setup,
    outputLength: tier.outputLength,
    budgetLimits: customBudget ?? setup.budgetLimits,
    ...(explicit ? { deliveryExplicitFields: explicit } : {}),
    queryDraft: {
      ...setup.queryDraft,
      scopeTier: tier.id,
      targetSourceCap: tier.id === 'deep_web' ? setup.queryDraft.targetSourceCap : undefined,
      depth: tier.depth,
      autonomy: tier.autonomy,
      maxReplans: tier.maxReplans,
      maxParallel: tier.maxParallel,
      candidateFusion: nextFusion,
    },
  }
}

export function inferActiveScopeTier(setup: ResearchSetup): ScopeTierKey | 'auto' {
  if (setup.queryDraft.scopeTier) return setup.queryDraft.scopeTier
  const { depth, autonomy, maxReplans, candidateFusion } = setup.queryDraft
  const fusion = parseFusion(candidateFusion)
  const globalTopK = typeof fusion.global_top_k === 'number' ? fusion.global_top_k : null

  if (depth === 'auto' && !setup.budgetLimits) return 'auto'
  if (
    (depth === 'deep' && maxReplans >= 3) ||
    (setup.budgetLimits && setup.budgetLimits.max_tool_calls >= 120) ||
    (depth === 'deep' && globalTopK !== null && globalTopK >= 95)
  ) {
    return 'deep_web'
  }
  if (depth === 'brief' || (autonomy === 'single_pass' && maxReplans === 0)) return 'pilot'
  if (depth === 'deep' || setup.outputLength === 'long') return 'comprehensive'
  return 'standard'
}

// Until preview completes, estimate only from the user's explicit page choice.
// The server resolves textual constraints and takes precedence in both views.
export function estimateDeepWebScope(pages?: number) {
  if (pages == null) return null
  return {
    fetched: pages,
    discovered: pages > 120 ? pages * 10 : pages >= 100 ? pages * 8 : Math.max(260, pages * 3),
    waves: pages > 120 ? 6 : 4,
  }
}

const DEEP_WEB_RE =
  /(大规模网站调研|全网深潜|全网大规模|搜索?几百个网页|上百个(?:网页|网站|来源|页面)|百源级|广撒网|google\s+deep\s+research|hundreds\s+of\s+(?:web\s*)?pages?|100\+?\s*(?:websites?|web\s*pages?|pages?)|(?:搜|查|抓|调研|检索)\s*(?:1\d\d|[2-9]\d\d)\+?\s*(?:个|篇|份)?(?:网页|网站|页面|来源)|(?:1\d\d|[2-9]\d\d)\+?\s*(?:web\s*pages?|websites?))/i
const PILOT_RE =
  /(小范围|小规模|先摸底|摸底|初步调研|初步了解|快速概览|精简版|只看几篇|先看几份|轻度调研|small[- ]scale|quick scan|quick survey|pilot study|brief overview|lightweight)/i
const PILOT_NEG_RE = /(不要小范围|不要小规模|非小范围|非初步|not\s+small[- ]scale|not\s+brief)/i
const DEEP_RE =
  /(深度全景|大规模全量|大规模调研|全量梳理|全面梳理|系统综述|系统梳理|全景调研|详尽报告|comprehensive survey|exhaustive|panoramic|deep[- ]dive survey|in[- ]depth survey)/i

export function detectQueryScopeHint(query: string): { tier: ScopeTierKey; matched: string } | null {
  const trimmed = query.trim()
  if (trimmed.length < 4) return null
  const deepWebMatch = /((?:上千|[一两二三]千|\d,?\d{3})\s*个?(?:网页|网站|站点|web\s*pages?|websites?))/i.exec(trimmed)
    || DEEP_WEB_RE.exec(trimmed)
  if (deepWebMatch) {
    return { tier: 'deep_web', matched: deepWebMatch[1] }
  }
  const pilotMatch = PILOT_RE.exec(trimmed)
  if (pilotMatch && !PILOT_NEG_RE.test(trimmed)) {
    return { tier: 'pilot', matched: pilotMatch[1] }
  }
  const deepMatch = DEEP_RE.exec(trimmed)
  if (deepMatch) {
    return { tier: 'comprehensive', matched: deepMatch[1] }
  }
  return null
}

export interface ResearchScopeRibbonProps {
  value: ResearchSetup
  onChange: (next: ResearchSetup) => void
  understanding?: UnderstandingSnapshot | null
  previewCurrent?: boolean
  disabled?: boolean
  variant?: 'default' | 'studio'
  onHoverTier?: (tier: ScopeTierKey | null) => void
  onOpenAdvanced?: (section?: 'focus' | 'scope' | 'sources' | 'report' | 'more') => void
  onApplyAndPreview?: (next: ResearchSetup) => void
}

export default function ResearchScopeRibbon({
  value,
  onChange,
  understanding,
  previewCurrent,
  disabled = false,
  variant = 'default',
  onHoverTier,
  onOpenAdvanced,
  onApplyAndPreview,
}: ResearchScopeRibbonProps) {
  const en = useLocale() === 'en'

  const activeTier = useMemo(() => inferActiveScopeTier(value), [value])
  const activeTierSpec = useMemo(
    () => (activeTier === 'auto' ? null : SCOPE_TIERS.find((item) => item.id === activeTier) || null),
    [activeTier]
  )
  const fusion = useMemo(() => parseFusion(value.queryDraft.candidateFusion), [value.queryDraft.candidateFusion])
  const fusionCap = typeof fusion.global_top_k === 'number' ? fusion.global_top_k : null

  const backendContract = (previewCurrent ? understanding?.scope_contract : undefined) as
    | WideWebScopeContract
    | undefined
  const backendScale = previewCurrent ? understanding?.slots?.scale : undefined
  const interpretedTier =
    normalizeScopeTier(backendContract?.tier) || normalizeScopeTier(backendScale?.scope_tier)
  const interpretedDiscovered =
    backendContract?.target_discovered_urls ?? backendScale?.target_discovered_urls ?? null
  const interpretedFetched =
    backendContract?.target_fetched_pages ?? backendScale?.target_fetched_pages ?? null
  const interpretedWaves =
    backendContract?.crawl_waves ?? backendScale?.crawl_waves ?? null
  const estimate = activeTier === 'deep_web' ? estimateDeepWebScope(value.queryDraft.targetSourceCap) : null
  const discovered = interpretedDiscovered ?? estimate?.discovered
  const fetched = interpretedFetched ?? estimate?.fetched
  const waves = interpretedWaves ?? estimate?.waves
  const interpretedSourceCap =
    backendContract?.max_sources ?? backendScale?.target_source_cap ?? null
  const interpretedRounds =
    interpretedWaves ??
    (backendContract != null
      ? backendContract.max_replans_cap + 1
      : backendScale?.recommended_rounds ?? null)
  const interpretedSignals = backendContract?.tier_signals?.length
    ? backendContract.tier_signals
    : backendScale?.inferred_signals || []
  const interpretedConfidence =
    backendContract?.tier_confidence ?? backendScale?.confidence ?? null
  const targetWorks = backendContract?.target_works ?? null

  const liveHint = useMemo(() => detectQueryScopeHint(value.query), [value.query])
  const suggestedTier = interpretedTier || liveHint?.tier || null
  const showSyncHint = Boolean(suggestedTier && suggestedTier !== activeTier)
  const suggestedSpec = suggestedTier ? SCOPE_TIERS.find((item) => item.id === suggestedTier) : null

  const handleSelect = (tierId: ScopeTierKey, index: number) => {
    if (disabled) return
    playSound('scope.select', { pitchIndex: index })
    const next = applyScopeTier(value, tierId)
    onChange(next)
  }

  const handleApplySuggestion = () => {
    if (!suggestedTier || disabled) return
    const idx = SCOPE_TIERS.findIndex((item) => item.id === suggestedTier)
    playSound('scope.select', { pitchIndex: Math.max(0, idx) })
    const next = applyScopeTier(value, suggestedTier)
    if (onApplyAndPreview) onApplyAndPreview(next)
    else onChange(next)
  }

  const effectiveDepthLabel =
    activeTierSpec
      ? t(activeTierSpec.label)
      : interpretedTier
        ? t(SCOPE_TIERS.find((item) => item.id === interpretedTier)?.label || '按问题识别')
        : t('按问题识别')

  const effectiveCapText =
    discovered != null && fetched != null
      ? t('目标发现 {0} · 抓取 {1}', discovered, fetched)
      : activeTierSpec
        ? t(activeTierSpec.discoveredLabel)
        : interpretedSourceCap != null
          ? t('上限 {0} 份来源', interpretedSourceCap)
          : fusionCap != null
            ? t('上限 {0} 份来源', fusionCap)
            : t('按范围自适应')

  const effectiveRoundsText =
    waves != null
      ? waves <= 1
        ? t('单轮直出')
        : t('{0} 轮扫源', waves)
      : activeTierSpec
        ? t(activeTierSpec.roundsLabel)
        : value.queryDraft.autonomy === 'single_pass' ||
            value.queryDraft.maxReplans === 0 ||
            (value.queryDraft.depth === 'auto' && interpretedRounds === 1)
          ? t('单轮直出')
          : t(
              '最多补证 {0} 轮',
              value.queryDraft.depth === 'auto' && interpretedRounds != null
                ? Math.max(0, interpretedRounds - 1)
                : value.queryDraft.maxReplans
            )

  const effectiveBudgetText = value.budgetLimits
    ? `${Math.round(value.budgetLimits.max_total_tokens / 1000)}k Token · ${Math.round(value.budgetLimits.max_wall_clock_seconds / 60)}m`
    : en ? 'No token ceiling' : '不设总 token 上限'

  return (
    <section
      className={`scope-ribbon ${activeTier === 'deep_web' ? 'is-deep-web' : ''}`}
      data-variant={variant}
      aria-label={t('研究规模与范围档位')}
    >
      <div className="scope-ribbon-head">
        <div className="scope-ribbon-title">
          <Icon name="target" size={15} />
          <strong>{t('研究规模与范围')}</strong>
        </div>
        {onOpenAdvanced && (
          <button
            type="button"
            className="choice-text-button scope-ribbon-more"
            disabled={disabled}
            onClick={() => {
              playSound('ui.click')
              onOpenAdvanced('scope')
            }}
          >
            <Icon name="settings" size={13} />
            <span>{t('细调范围与方法')}</span>
          </button>
        )}
      </div>

      <div
        className="scope-tier-grid"
        role="group"
        aria-label={t('快速选择研究规模')}
        onMouseLeave={() => onHoverTier?.(null)}
      >
        {SCOPE_TIERS.map((tier, index) => {
          const isSelected = activeTier === tier.id
          const isSuggested = suggestedTier === tier.id && !isSelected
          return (
            <button
              key={tier.id}
              type="button"
              className={`scope-tier-card ${isSelected ? 'is-active' : ''} ${isSuggested ? 'is-suggested' : ''}`}
              data-tier={tier.id}
              data-cindy-spot=""
              aria-pressed={isSelected}
              disabled={disabled}
              onMouseEnter={() => onHoverTier?.(tier.id)}
              onFocus={() => onHoverTier?.(tier.id)}
              onBlur={() => onHoverTier?.(null)}
              onClick={() => handleSelect(tier.id, index)}
            >
              <div className="scope-tier-card-top">
                <span className="scope-tier-icon" aria-hidden="true">
                  <Icon name={tier.icon} size={14} />
                </span>
                {isSelected ? (
                  <span className="scope-tier-check" aria-hidden="true">
                    <Icon name="check" size={12} />
                  </span>
                ) : isSuggested ? (
                  <span className="scope-tier-badge">{t('匹配提问')}</span>
                ) : tier.kicker ? (
                  <span className="scope-tier-kicker">{tier.kicker}</span>
                ) : (
                  <span className="scope-tier-index" aria-hidden="true">
                    {String(index + 1).padStart(2, '0')}
                  </span>
                )}
              </div>
              <span className="scope-tier-name">{t(tier.label)}</span>
              <p className="scope-tier-desc">{t(tier.subtitle)}</p>
              <div className="scope-tier-specs tabular-nums">
                {tier.id === 'deep_web' && isSelected && fetched != null ? (
                  <>
                    <span>{effectiveCapText}</span>
                    <span>{effectiveRoundsText}</span>
                  </>
                ) : (
                  <>
                    <span>{t(tier.discoveredLabel)}</span>
                    <span>{t(tier.roundsLabel)}</span>
                    <span>{t(tier.timeLabel)}</span>
                  </>
                )}
              </div>
            </button>
          )
        })}
      </div>

      {activeTier === 'deep_web' && (
        <div className="scope-interpreted-bar">
          <label>
            {en ? 'Target pages to read' : '目标阅读页数'}{' '}
            <input
              type="number"
              min={1}
              max={300}
              placeholder={en ? 'Auto' : '自动'}
              disabled={disabled}
              value={value.queryDraft.targetSourceCap ?? ''}
              onChange={event => {
                const pages = event.target.valueAsNumber
                onChange({
                  ...value,
                  queryDraft: {
                    ...value.queryDraft,
                    scopeTier: 'deep_web',
                    targetSourceCap: Number.isFinite(pages) ? Math.max(1, Math.min(300, Math.trunc(pages))) : undefined,
                  },
                })
              }}
            />
          </label>
          <span>{en
            ? '1–300 pages. Leave blank to infer from the question. Preview includes any stricter limits.'
            : '可选 1–300 页，留空按问题识别。预览会应用问题中更低的上限。'}</span>
        </div>
      )}

      {showSyncHint && suggestedSpec && (
        <div className={`scope-hint-banner ${suggestedSpec.id === 'deep_web' ? 'is-deep-web' : ''}`} role="status">
          <div className="scope-hint-copy">
            <Icon name="sparkles" size={14} />
            <span>
              {interpretedSignals.length
                ? t(
                    '系统识别到规模信号「{0}」，建议使用「{1}」档位',
                    interpretedSignals.slice(0, 2).join(' · '),
                    t(suggestedSpec.label)
                  )
                : liveHint
                  ? t('检测到提问中的「{0}」，可一键切换为「{1}」', liveHint.matched, t(suggestedSpec.label))
                  : t('当前提问更适合「{0}」档位', t(suggestedSpec.label))}
            </span>
          </div>
          <button
            type="button"
            className="btn-secondary scope-hint-apply"
            disabled={disabled}
            onClick={handleApplySuggestion}
          >
            {t('一键切换')}
          </button>
        </div>
      )}

      {(backendContract || backendScale?.scope_tier) && (
        <div className="scope-interpreted-bar" aria-label={t('系统已解析的执行范围')}>
          <span className="scope-interpreted-pill" data-tier={interpretedTier || 'standard'}>
            {t('系统理解')} · {t(SCOPE_TIERS.find((item) => item.id === interpretedTier)?.label || '标准研究')}
          </span>
          {interpretedDiscovered != null && (
            <span className="tabular-nums">{t('目标发现 {0} 页', interpretedDiscovered)}</span>
          )}
          {interpretedFetched != null && (
            <span className="tabular-nums">{t('目标抓取 {0} 页', interpretedFetched)}</span>
          )}
          {interpretedTier === 'deep_web' && backendContract?.max_per_domain != null && (
            <span className="tabular-nums">
              {en ? t('Up to {0} pages per site', backendContract.max_per_domain)
                : t('每站最多 {0} 页', backendContract.max_per_domain)}
            </span>
          )}
          {interpretedDiscovered == null && interpretedSourceCap != null && (
            <span className="tabular-nums">{t('来源上限 {0} 份', interpretedSourceCap)}</span>
          )}
          {targetWorks && (targetWorks.min_works || targetWorks.max_works) && (
            <span className="tabular-nums">
              {t('目标文献')}{' '}
              {targetWorks.min_works && targetWorks.max_works && targetWorks.min_works !== targetWorks.max_works
                ? `${targetWorks.min_works}–${targetWorks.max_works}`
                : targetWorks.max_works ?? targetWorks.min_works}{' '}
              {t('篇')}
            </span>
          )}
          {interpretedWaves != null ? (
            <span className="tabular-nums">{t('{0} 轮扫源', interpretedWaves)}</span>
          ) : (
            interpretedRounds != null && (
              <span className="tabular-nums">{t('规划 {0} 轮', interpretedRounds)}</span>
            )
          )}
          {interpretedConfidence != null && (
            <span className="scope-confidence tabular-nums">
              {t('置信度 {0}%', Math.round(interpretedConfidence * 100))}
            </span>
          )}
        </div>
      )}

      {variant !== 'studio' && (
        <div className="scope-effective-strip tabular-nums" aria-label={t('当前生效边界')}>
          <span>
            <small>{t('档位')}</small>
            <strong>{effectiveDepthLabel}</strong>
          </span>
          <span>
            <small>{t('扫源规模')}</small>
            <strong>{effectiveCapText}</strong>
          </span>
          <span>
            <small>{t('迭代轮次')}</small>
            <strong>{effectiveRoundsText}</strong>
          </span>
          <span>
            <small>{t('额度')}</small>
            <strong>{effectiveBudgetText}</strong>
          </span>
        </div>
      )}
    </section>
  )
}
