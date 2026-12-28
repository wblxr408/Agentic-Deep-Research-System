import { useEffect, useRef } from 'react'
import { useLocale } from '../i18n'
import { Icon, safeExternalUrl } from './Interface'
import { playSound } from '../lib/soundscape'
import type { SSEvent } from '../hooks/useSSE'

export interface CrawlPageSample {
  url?: string
  domain?: string
  title?: string
  status?: 'discovered' | 'queued' | 'fetching' | 'fetched' | 'read' | 'cited' | 'failed' | 'skipped' | string
  wave?: number
  facet?: string
}

export interface CrawlDomainCount {
  domain: string
  count: number
  fetched?: number
}

export interface CrawlTelemetryData {
  sweep_number?: number
  task_totals?: {
    sweeps: number
    waves_completed: number
    queries_dispatched: number
    failed_total?: number
    elapsed_ms: number
  }
  wave?: number
  max_waves?: number
  waves_completed?: number
  phase?: string
  queries_dispatched?: number | string[]
  discovered_total?: number
  discovered_pages?: number
  unique_domains?: number
  triaged_total?: number
  triaged_pages?: number
  fetched_total?: number
  fetched_pages?: number
  failed_total?: number
  failed_pages?: number
  reading_total?: number
  cited_total?: number
  cited_sources?: number
  cited_domains?: number
  cited_domain_counts?: Record<string, number>
  top_domains?: CrawlDomainCount[]
  recent_pages?: CrawlPageSample[]
  elapsed_ms?: number
  uncovered_facets?: string[]
}

export interface NormalizedCrawlStats {
  hasWideTelemetry: boolean
  wave: number | null
  maxWaves: number | null
  phase: string
  queriesDispatched: number | null
  discovered: number | null
  triaged: number | null
  fetched: number | null
  uniqueDomains: number | null
  cited: number | null
  citedDomains?: number | null
  citedSites?: CrawlDomainCount[]
  failed: number | null
  elapsedMs: number | null
  topDomains: CrawlDomainCount[]
  recentPages: CrawlPageSample[]
}

const DOMAIN_PALETTES = [
  { bg: 'rgba(244, 61, 63, 0.16)', fg: '#ff7b7d', ring: 'rgba(244, 61, 63, 0.38)' },
  { bg: 'rgba(79, 196, 160, 0.16)', fg: '#5ed4b0', ring: 'rgba(79, 196, 160, 0.38)' },
  { bg: 'rgba(134, 178, 224, 0.16)', fg: '#8fc0f2', ring: 'rgba(134, 178, 224, 0.38)' },
  { bg: 'rgba(232, 178, 92, 0.16)', fg: '#f0c06c', ring: 'rgba(232, 178, 92, 0.38)' },
  { bg: 'rgba(166, 146, 232, 0.16)', fg: '#bdaeff', ring: 'rgba(166, 146, 232, 0.38)' },
  { bg: 'rgba(92, 200, 214, 0.16)', fg: '#78dbe6', ring: 'rgba(92, 200, 214, 0.38)' },
  { bg: 'rgba(232, 138, 178, 0.16)', fg: '#f2a2c4', ring: 'rgba(232, 138, 178, 0.38)' },
  { bg: 'rgba(132, 196, 118, 0.16)', fg: '#9fd991', ring: 'rgba(132, 196, 118, 0.38)' },
] as const

export function extractDomain(urlOrHost?: string | null): string {
  if (!urlOrHost) return 'source'
  const raw = urlOrHost.trim()
  try {
    const parsed = new URL(raw.includes('://') ? raw : `https://${raw}`)
    return parsed.hostname.replace(/^www\./i, '').toLowerCase() || 'source'
  } catch {
    return raw.replace(/^https?:\/\//i, '').replace(/^www\./i, '').split('/')[0].toLowerCase() || 'source'
  }
}

export function domainBadge(domain: string): {
  bg: string
  fg: string
  ring: string
  letter: string
  short: string
} {
  const host = extractDomain(domain)
  let hash = 0
  for (let i = 0; i < host.length; i++) {
    hash = (hash * 31 + host.charCodeAt(i)) >>> 0
  }
  const pal = DOMAIN_PALETTES[hash % DOMAIN_PALETTES.length]
  const clean = host.split('.')[0] || host
  const letter = (clean[0] || 'S').toUpperCase()
  const short = clean.length <= 2 ? clean.toUpperCase() : clean.slice(0, 2).toUpperCase()
  return { ...pal, letter, short }
}

function asObject(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function counter(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null
}

export function extractLatestCrawlTelemetry(
  events: SSEvent[],
  persisted?: CrawlTelemetryData | null,
  deliverySummary?: CrawlTelemetryData | null,
): CrawlTelemetryData | null {
  let latest = persisted || deliverySummary ? { ...deliverySummary, ...persisted } : null
  for (const ev of events) {
    const sample = ev.type === 'web_crawl_wave'
      ? asObject(ev.data.telemetry) ?? asObject(ev.data)
      : ev.type === 'state_update' ? asObject(ev.data.crawl_telemetry) : null
    if (!sample) continue
    // Replaying the final wave must not replace the saved cross-plan counts.
    if (ev.type === 'state_update' && latest?.task_totals) {
      const sweeps = counter(asObject(sample.task_totals)?.sweeps)
      if (sweeps !== null && sweeps < latest.task_totals.sweeps) continue
    }
    if (ev.type === 'web_crawl_wave' && latest?.task_totals) {
      const sequence = counter(sample.sweep_number)
      if (sequence !== null && sequence <= latest.task_totals.sweeps) continue
      if (sequence !== null) latest = { ...latest, task_totals: undefined }
    }
    latest = { ...latest, ...sample }
  }
  return latest
}

export function normalizeCrawlStats({ telemetry }: {
  telemetry?: CrawlTelemetryData | null
}): NormalizedCrawlStats {
  // An absent counter and an observed zero have different meanings.
  const data = telemetry ?? {}
  return {
    hasWideTelemetry: Boolean(telemetry),
    wave: counter(data.wave) ?? counter(data.waves_completed),
    maxWaves: counter(data.max_waves),
    phase: data.phase || '',
    queriesDispatched: counter(data.task_totals?.queries_dispatched) ?? (Array.isArray(data.queries_dispatched)
      ? data.queries_dispatched.length : counter(data.queries_dispatched)),
    discovered: counter(data.discovered_total) ?? counter(data.discovered_pages),
    triaged: counter(data.triaged_total) ?? counter(data.triaged_pages),
    fetched: counter(data.fetched_total) ?? counter(data.fetched_pages),
    uniqueDomains: counter(data.unique_domains),
    cited: counter(data.cited_sources) ?? counter(data.cited_total),
    citedDomains: counter(data.cited_domains),
    citedSites: Object.entries(data.cited_domain_counts ?? {})
      .filter(([domain, count]) => domain && (counter(count) ?? 0) > 0)
      .map(([domain, count]) => ({ domain, count }))
      .sort((a, b) => b.count - a.count),
    failed: counter(data.task_totals?.failed_total ?? data.failed_total ?? data.failed_pages),
    elapsedMs: counter(data.task_totals?.elapsed_ms) ?? counter(data.elapsed_ms),
    topDomains: (data.top_domains ?? []).filter(row => row?.domain && counter(row.count) !== null),
    recentPages: data.recent_pages ?? [],
  }
}

function phaseLabel(phase: string, en: boolean): string {
  switch (phase) {
    case 'discovering':
    case 'searching':
      return en ? 'Parallel Fan-Out Search' : '多路并发扫源'
    case 'triaging':
      return en ? 'BM25 + Diversity Triage' : '相关性与域名多样性初筛'
    case 'fetching':
      return en ? 'Fetching pages' : '抓取网页'
    case 'distilling':
      return en ? 'Hierarchical Distillation' : '分主题并发精炼合成'
    case 'wave_complete':
      return en ? 'Wave complete' : '本轮完成'
    case 'complete':
    case 'completed':
      return en ? 'Sweep Complete' : '广域扫源完成'
    default:
      return en ? 'Awaiting update' : '待上报'
  }
}

function pageStatusMeta(status: string | undefined, en: boolean): { label: string; tone: string } {
  switch (status) {
    case 'fetching':
      return { label: en ? 'Fetching' : '抓取中', tone: 'fetching' }
    case 'fetched':
      return { label: en ? 'Fetched' : '已抓取', tone: 'read' }
    case 'read':
      return { label: en ? 'Deep Read' : '已精读', tone: 'read' }
    case 'cited':
      return { label: en ? 'Cited' : '已引用', tone: 'cited' }
    case 'failed':
      return { label: en ? 'Failed' : '失败', tone: 'failed' }
    case 'skipped':
      return { label: en ? 'Skipped' : '跳过', tone: 'failed' }
    case 'queued':
      return { label: en ? 'Queued' : '待精读', tone: 'queued' }
    case 'discovered':
      return { label: en ? 'Found' : '已发现', tone: 'discovered' }
    default:
      return { label: '—', tone: 'discovered' }
  }
}

export default function LiveCrawlRadar({
  stats,
  active,
}: {
  stats: NormalizedCrawlStats
  active: boolean
}) {
  const locale = useLocale()
  const en = locale === 'en'
  const prevWaveRef = useRef(stats.wave)

  useEffect(() => {
    if (active && stats.wave !== null && prevWaveRef.current !== null && stats.wave > prevWaveRef.current) {
      playSound('research.stage')
    }
    prevWaveRef.current = stats.wave
  }, [active, stats.wave])

  const formatCount = (value: number | null) => value?.toLocaleString() ?? '—'
  const funnel = [
    { id: 'discovered', label: en ? 'Discovered' : '已发现', count: stats.discovered, tone: 'sky' },
    { id: 'triaged', label: en ? 'Triaged' : '已初筛', count: stats.triaged, tone: 'amber' },
    { id: 'fetched', label: en ? 'Fetched' : '已抓取', count: stats.fetched, tone: 'teal' },
    { id: 'cited', label: en ? 'Cited' : '已引用', count: stats.cited, tone: 'coral' },
  ]
  const visiblePages = stats.recentPages.slice(0, 12)
  const fetchedSites = stats.topDomains
    .filter(item => (counter(item.fetched) ?? 0) > 0)
    .sort((a, b) => (b.fetched ?? 0) - (a.fetched ?? 0))
  const sites = fetchedSites.length ? fetchedSites : stats.topDomains
  const elapsedSec = stats.elapsedMs !== null ? (stats.elapsedMs / 1000).toFixed(1) : null

  return (
    <section
      className={`crawl-radar ${active ? 'is-live' : 'is-settled'}`}
      data-cindy-spot=""
      aria-label={en ? 'Wide-Web Live Crawl Radar' : '全网广域扫源雷达'}
    >
      <div className="crawl-radar-head">
        <div className="crawl-radar-title-group">
          <div className={`crawl-radar-dish ${active ? 'is-scanning' : ''}`} aria-hidden="true">
            <svg viewBox="0 0 44 44" width="42" height="42">
              <circle cx="22" cy="22" r="19" fill="none" stroke="rgba(243,237,226,0.14)" strokeWidth="1" />
              <circle cx="22" cy="22" r="12.5" fill="none" stroke="rgba(243,237,226,0.12)" strokeWidth="1" strokeDasharray="2 3" />
              <circle cx="22" cy="22" r="6" fill="none" stroke="rgba(243,237,226,0.16)" strokeWidth="1" />
              <path
                className="crawl-radar-beam"
                d="M22 22 L22 3 A19 19 0 0 1 38.5 12.5 Z"
                fill="url(#crawlRadarBeamGrad)"
              />
              <circle cx="22" cy="22" r="2.6" fill={active ? '#ef5257' : '#5ed4b0'} />
              <defs>
                <linearGradient id="crawlRadarBeamGrad" x1="22" y1="3" x2="38" y2="22" gradientUnits="userSpaceOnUse">
                  <stop offset="0%" stopColor={active ? '#ef5257' : '#5ed4b0'} stopOpacity="0.62" />
                  <stop offset="100%" stopColor={active ? '#ef5257' : '#5ed4b0'} stopOpacity="0" />
                </linearGradient>
              </defs>
            </svg>
          </div>
          <div>
            <div className="crawl-radar-kicker-row">
              <span className="crawl-radar-kicker">
                {en ? 'WIDE-WEB SWEEP TELEMETRY' : '全网广域扫源引擎'}
              </span>
              <span className={`crawl-wave-pill ${active ? 'is-live' : ''}`}>
                <i className="crawl-wave-dot" aria-hidden="true" />
                <span>
                  Wave {stats.wave ?? '—'}/{stats.maxWaves ?? '—'} · {phaseLabel(stats.phase, en)}
                </span>
              </span>
            </div>
            <h3>
              {en
                ? 'Web discovery and page fetching'
                : '网页发现与抓取进度'}
            </h3>
          </div>
        </div>

        <div className="crawl-radar-meta-pills">
          {stats.queriesDispatched !== null && (
            <span className="crawl-meta-chip tabular-nums">
              <Icon name="search" size={12} />
              <span>
                {en ? `${stats.queriesDispatched} queries` : `${stats.queriesDispatched} 路查询`}
              </span>
            </span>
          )}
          {elapsedSec && (
            <span className="crawl-meta-chip tabular-nums">
              <Icon name="clock" size={12} />
              <span>{elapsedSec}s</span>
            </span>
          )}
        </div>
      </div>

      {/* 4-Column Kinetic Counter Strip */}
      <div className="crawl-kpi-grid">
        <div className="crawl-kpi-cell is-sky">
          <strong className="tabular-nums">{formatCount(stats.discovered)}</strong>
          <span>{en ? 'Pages Discovered' : '已发现网页'}</span>
        </div>
        <div className="crawl-kpi-cell is-teal">
          <strong className="tabular-nums">{formatCount(stats.fetched)}</strong>
          <span>{en ? 'Pages fetched' : '已抓取网页'}</span>
        </div>
        <div className="crawl-kpi-cell is-amber">
          <strong className="tabular-nums">{formatCount(stats.uniqueDomains)}</strong>
          <span>{en ? 'Sites fetched' : '正文覆盖注册域'}</span>
        </div>
        <div className="crawl-kpi-cell is-coral">
          <strong className="tabular-nums">{formatCount(stats.cited)}</strong>
          <span>{en ? 'Cited sources' : '已引用来源'}</span>
          {stats.citedDomains != null && (
            <span>{en ? `Across ${stats.citedDomains} cited sites` : `引用覆盖 ${stats.citedDomains} 个注册域`}</span>
          )}
        </div>
      </div>

      {/* 4-Stage Animated Horizontal Funnel */}
      <div className="crawl-funnel-grid" aria-label={en ? 'Crawl funnel' : '扫源转化漏斗'}>
        {funnel.map((stage) => (
          <div key={stage.id} className={`crawl-funnel-step is-${stage.tone}`}>
            <div className="crawl-funnel-label">
              <span>{stage.label}</span>
              <strong className="tabular-nums">{formatCount(stage.count)}</strong>
            </div>
            <div className="crawl-funnel-track">
              {stage.count !== null && stats.discovered !== null && stats.discovered > 0 && (
                <div
                  className="crawl-funnel-fill"
                  style={{ transform: `scaleX(${Math.min(1, stage.count / stats.discovered)})` }}
                />
              )}
            </div>
          </div>
        ))}
      </div>

      {/* Top Domain Constellation */}
      {sites.length > 0 && (
        <div className="crawl-domain-strip">
          <span className="crawl-strip-label">
            {fetchedSites.length ? (en ? 'PAGES FETCHED BY SITE' : '各网站正文页数')
              : (en ? 'PAGES DISCOVERED BY SITE' : '各网站候选页数')}
          </span>
          <div className="crawl-domain-chips">
            {sites.slice(0, 8).map((item) => {
              const badge = domainBadge(item.domain)
              return (
                <span key={item.domain} className="crawl-domain-chip">
                  <i
                    className="crawl-domain-dot"
                    style={{ background: badge.fg, boxShadow: `0 0 8px ${badge.ring}` }}
                    aria-hidden="true"
                  />
                  <span>{extractDomain(item.domain)}</span>
                  <strong className="tabular-nums">{fetchedSites.length ? item.fetched : item.count}</strong>
                </span>
              )
            })}
          </div>
        </div>
      )}

      {/* Live Cascading Glass Site Stream */}
      {visiblePages.length > 0 && (
        <div className="crawl-stream-wrap">
          <div className="crawl-stream-head">
            <span className="crawl-strip-label">
              {en ? 'RECENT PAGES' : '近期网页'}
            </span>
            <span className="crawl-stream-count tabular-nums">
              {en
                ? `Showing ${visiblePages.length} recent pages`
                : `展示最近 ${visiblePages.length} 个网页`}
            </span>
          </div>
          <div className="crawl-site-grid">
            {visiblePages.map((page, index) => {
              const host = extractDomain(page.domain || page.url)
              const badge = domainBadge(host)
              const meta = pageStatusMeta(page.status, en)
              const href = safeExternalUrl(page.url)
              const inner = (
                <>
                  <span
                    className="crawl-site-orb"
                    style={{ background: badge.bg, color: badge.fg, borderColor: badge.ring }}
                    aria-hidden="true"
                  >
                    {badge.short}
                  </span>
                  <span className="crawl-site-copy">
                    <span className="crawl-site-top">
                      <span className="crawl-site-host">{host}</span>
                      <span className={`crawl-site-badge is-${meta.tone}`}>{meta.label}</span>
                    </span>
                    <span className="crawl-site-title">{page.title || host}</span>
                  </span>
                </>
              )
              return href ? (
                <a
                  key={`${page.url || host}-${index}`}
                  href={href}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={`crawl-site-pill is-${meta.tone}`}
                  style={{ animationDelay: `${Math.min(index, 10) * 28}ms` }}
                >
                  {inner}
                </a>
              ) : (
                <div
                  key={`${host}-${index}`}
                  className={`crawl-site-pill is-${meta.tone}`}
                  style={{ animationDelay: `${Math.min(index, 10) * 28}ms` }}
                >
                  {inner}
                </div>
              )
            })}
          </div>
        </div>
      )}
    </section>
  )
}
