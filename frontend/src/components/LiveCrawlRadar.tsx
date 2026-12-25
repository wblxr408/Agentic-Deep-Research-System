import { useEffect, useMemo, useRef, useState } from 'react'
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
  wave?: number
  max_waves?: number
  waves_completed?: number
  phase?: string
  queries_dispatched?: number | string[]
  discovered_total?: number
  discovered_pages?: number
  unique_domains?: number
  fetched_total?: number
  fetched_pages?: number
  failed_total?: number
  reading_total?: number
  cited_total?: number
  cited_sources?: number
  top_domains?: CrawlDomainCount[]
  recent_pages?: CrawlPageSample[]
  elapsed_ms?: number
  uncovered_facets?: string[]
}

export interface NormalizedCrawlStats {
  hasWideTelemetry: boolean
  wave: number
  maxWaves: number
  phase: string
  queriesDispatched: number
  discovered: number
  triaged: number
  fetched: number
  uniqueDomains: number
  cited: number
  failed: number
  elapsedMs: number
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

function asNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined
}

export function extractLatestCrawlTelemetry(
  events: SSEvent[],
  persisted?: CrawlTelemetryData | null,
  deliverySummary?: CrawlTelemetryData | null,
): CrawlTelemetryData | null {
  let latestFromEvents: CrawlTelemetryData | null = null
  for (let i = events.length - 1; i >= 0; i--) {
    const ev = events[i]
    if (ev.type === 'web_crawl_wave') {
      latestFromEvents = (asObject(ev.data.telemetry) || asObject(ev.data)) as CrawlTelemetryData
      break
    }
    if (ev.type === 'state_update' && asObject(ev.data.crawl_telemetry)) {
      latestFromEvents = ev.data.crawl_telemetry as CrawlTelemetryData
      break
    }
  }
  if (!latestFromEvents && !persisted && !deliverySummary) return null
  return {
    ...(deliverySummary || {}),
    ...(persisted || {}),
    ...(latestFromEvents || {}),
    top_domains:
      latestFromEvents?.top_domains?.length
        ? latestFromEvents.top_domains
        : persisted?.top_domains?.length
          ? persisted.top_domains
          : deliverySummary?.top_domains || [],
    recent_pages:
      latestFromEvents?.recent_pages?.length
        ? latestFromEvents.recent_pages
        : persisted?.recent_pages?.length
          ? persisted.recent_pages
          : deliverySummary?.recent_pages || [],
  }
}

export function normalizeCrawlStats({
  telemetry,
  citations,
  planNodes,
  status,
}: {
  telemetry?: CrawlTelemetryData | null
  citations?: Array<{ source_url?: string; source_title?: string; source_type?: string }>
  planNodes?: Array<{ node_type?: string; query?: string; status?: string; result?: { result_count?: number } | null }>
  status?: string
}): NormalizedCrawlStats {
  const citeList = citations || []
  const nodeList = planNodes || []
  const tData = telemetry || null

  const domainMap = new Map<string, number>()
  for (const row of tData?.top_domains || []) {
    if (row?.domain) {
      const host = extractDomain(row.domain)
      domainMap.set(host, Math.max(domainMap.get(host) || 0, row.count || 1))
    }
  }
  for (const page of tData?.recent_pages || []) {
    const host = extractDomain(page.domain || page.url)
    if (host && host !== 'source' && !domainMap.has(host)) {
      domainMap.set(host, 1)
    }
  }
  for (const cite of citeList) {
    const host = extractDomain(cite.source_url)
    if (host && host !== 'source') {
      domainMap.set(host, Math.max(domainMap.get(host) || 0, 1))
    }
  }

  const nodeDiscovered = nodeList.reduce((sum, node) => sum + (node.result?.result_count || 0), 0)
  const cited = Math.max(
    asNumber(tData?.cited_sources) ?? asNumber(tData?.cited_total) ?? 0,
    citeList.length,
  )
  const fetchedRaw = asNumber(tData?.fetched_total) ?? asNumber(tData?.fetched_pages) ?? 0
  const readingRaw = asNumber(tData?.reading_total) ?? 0
  const fetched = Math.max(fetchedRaw, readingRaw, cited)
  const discoveredRaw = asNumber(tData?.discovered_total) ?? asNumber(tData?.discovered_pages) ?? 0
  const discovered = Math.max(discoveredRaw, nodeDiscovered, fetched, cited)
  const uniqueDomains = Math.max(asNumber(tData?.unique_domains) ?? 0, domainMap.size)
  const triaged =
    discovered > fetched
      ? Math.max(fetched, Math.round(fetched + (discovered - fetched) * 0.42))
      : discovered

  const queriesDispatched = Array.isArray(tData?.queries_dispatched)
    ? tData.queries_dispatched.length
    : asNumber(tData?.queries_dispatched) ?? nodeList.filter((n) => n.node_type === 'search').length

  const wave = asNumber(tData?.wave) ?? asNumber(tData?.waves_completed) ?? (discovered > 0 ? 1 : 0)
  const maxWaves = Math.max(asNumber(tData?.max_waves) ?? (discovered >= 100 ? 4 : 2), wave || 1)
  const phase =
    tData?.phase ||
    (status === 'completed'
      ? 'completed'
      : fetched > 0
        ? 'fetching'
        : discovered > 0
          ? 'searching'
          : 'searching')

  const topDomains: CrawlDomainCount[] =
    tData?.top_domains && tData.top_domains.length > 0
      ? tData.top_domains.slice(0, 10)
      : [...domainMap.entries()]
          .map(([domain, count]) => ({ domain, count }))
          .sort((a, b) => b.count - a.count)
          .slice(0, 10)

  const recentPages: CrawlPageSample[] =
    tData?.recent_pages && tData.recent_pages.length > 0
      ? tData.recent_pages
      : citeList.slice(0, 12).map((c) => ({
          url: c.source_url,
          domain: extractDomain(c.source_url),
          title: c.source_title || c.source_url,
          status: 'cited',
          wave: wave || 1,
        }))

  return {
    hasWideTelemetry: Boolean(tData && (discoveredRaw > 0 || fetchedRaw > 0 || (tData.recent_pages?.length ?? 0) > 0)),
    wave: Math.max(1, wave || 1),
    maxWaves,
    phase,
    queriesDispatched,
    discovered,
    triaged,
    fetched,
    uniqueDomains,
    cited,
    failed: asNumber(tData?.failed_total) ?? 0,
    elapsedMs: asNumber(tData?.elapsed_ms) ?? 0,
    topDomains,
    recentPages,
  }
}

function useAnimatedNumber(target: number, durationMs = 460): number {
  const [display, setDisplay] = useState(target)
  const currentRef = useRef(target)

  useEffect(() => {
    const reduced =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    if (reduced || target === currentRef.current) {
      currentRef.current = target
      setDisplay(target)
      return
    }
    const startVal = currentRef.current
    const delta = target - startVal
    const startAt = performance.now()
    let raf = 0
    const tick = (now: number) => {
      const p = Math.min(1, (now - startAt) / durationMs)
      const eased = 1 - Math.pow(1 - p, 3)
      const val = Math.round(startVal + delta * eased)
      currentRef.current = val
      setDisplay(val)
      if (p < 1) raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [target, durationMs])

  return display
}

function phaseLabel(phase: string, en: boolean): string {
  switch (phase) {
    case 'searching':
      return en ? 'Parallel Fan-Out Search' : '多路并发扫源'
    case 'triaging':
      return en ? 'BM25 + Diversity Triage' : '相关性与域名多样性初筛'
    case 'fetching':
      return en ? 'Async Deep Page Fetch' : '高并发全文抓取精读'
    case 'distilling':
      return en ? 'Hierarchical Distillation' : '分主题并发精炼合成'
    case 'completed':
      return en ? 'Sweep Complete' : '广域扫源完成'
    default:
      return en ? 'Active Sweep' : '并发扫源中'
  }
}

function pageStatusMeta(status: string | undefined, en: boolean): { label: string; tone: string } {
  switch (status) {
    case 'fetching':
      return { label: en ? 'Fetching' : '抓取中', tone: 'fetching' }
    case 'fetched':
    case 'read':
      return { label: en ? 'Deep Read' : '已精读', tone: 'read' }
    case 'cited':
      return { label: en ? 'Cited' : '已引用', tone: 'cited' }
    case 'failed':
      return { label: en ? 'Skipped' : '跳过', tone: 'failed' }
    case 'queued':
      return { label: en ? 'Queued' : '待精读', tone: 'queued' }
    default:
      return { label: en ? 'Found' : '已发现', tone: 'discovered' }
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
    if (active && stats.wave > prevWaveRef.current) {
      playSound('research.stage')
    }
    prevWaveRef.current = stats.wave
  }, [active, stats.wave])

  const animDiscovered = useAnimatedNumber(stats.discovered)
  const animFetched = useAnimatedNumber(stats.fetched)
  const animDomains = useAnimatedNumber(stats.uniqueDomains)
  const animCited = useAnimatedNumber(stats.cited)

  const funnel = useMemo(() => {
    const base = Math.max(stats.discovered, 1)
    return [
      {
        id: 'discovered',
        label: en ? 'Discovered' : '全网发现',
        count: stats.discovered,
        ratio: 1,
        tone: 'sky',
      },
      {
        id: 'triaged',
        label: en ? 'Dedup & Ranked' : '去重初筛',
        count: stats.triaged,
        ratio: Math.max(0.08, Math.min(1, stats.triaged / base)),
        tone: 'amber',
      },
      {
        id: 'fetched',
        label: en ? 'Deep Read' : '并发精读',
        count: stats.fetched,
        ratio: Math.max(0.08, Math.min(1, stats.fetched / base)),
        tone: 'teal',
      },
      {
        id: 'cited',
        label: en ? 'Grounded Cited' : '核验引用',
        count: stats.cited,
        ratio: Math.max(0.06, Math.min(1, stats.cited / base)),
        tone: 'coral',
      },
    ]
  }, [stats, en])

  const visiblePages = stats.recentPages.slice(0, 12)
  const elapsedSec = stats.elapsedMs > 0 ? (stats.elapsedMs / 1000).toFixed(1) : null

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
                  Wave {stats.wave}/{stats.maxWaves} · {phaseLabel(stats.phase, en)}
                </span>
              </span>
            </div>
            <h3>
              {en
                ? 'Multi-Wave Parallel Discovery & Deep Page Reading'
                : '多轮正交并发扫源与高并发网页精读'}
            </h3>
          </div>
        </div>

        <div className="crawl-radar-meta-pills">
          {stats.queriesDispatched > 0 && (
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
          <strong className="tabular-nums">{animDiscovered.toLocaleString()}</strong>
          <span>{en ? 'Pages Discovered' : '已发现网页'}</span>
        </div>
        <div className="crawl-kpi-cell is-teal">
          <strong className="tabular-nums">{animFetched.toLocaleString()}</strong>
          <span>{en ? 'Deeply Read' : '并发精读全文'}</span>
        </div>
        <div className="crawl-kpi-cell is-amber">
          <strong className="tabular-nums">{animDomains.toLocaleString()}</strong>
          <span>{en ? 'Unique Domains' : '覆盖独立域名'}</span>
        </div>
        <div className="crawl-kpi-cell is-coral">
          <strong className="tabular-nums">{animCited.toLocaleString()}</strong>
          <span>{en ? 'Grounded Sources' : '核验可引来源'}</span>
        </div>
      </div>

      {/* 4-Stage Animated Horizontal Funnel */}
      <div className="crawl-funnel-grid" aria-label={en ? 'Crawl funnel' : '扫源转化漏斗'}>
        {funnel.map((stage) => (
          <div key={stage.id} className={`crawl-funnel-step is-${stage.tone}`}>
            <div className="crawl-funnel-label">
              <span>{stage.label}</span>
              <strong className="tabular-nums">{stage.count.toLocaleString()}</strong>
            </div>
            <div className="crawl-funnel-track">
              <div
                className="crawl-funnel-fill"
                style={{ transform: `scaleX(${stage.ratio.toFixed(3)})` }}
              />
            </div>
          </div>
        ))}
      </div>

      {/* Top Domain Constellation */}
      {stats.topDomains.length > 0 && (
        <div className="crawl-domain-strip">
          <span className="crawl-strip-label">{en ? 'TOP DOMAINS' : '高频域名分布'}</span>
          <div className="crawl-domain-chips">
            {stats.topDomains.slice(0, 8).map((item) => {
              const badge = domainBadge(item.domain)
              return (
                <span key={item.domain} className="crawl-domain-chip">
                  <i
                    className="crawl-domain-dot"
                    style={{ background: badge.fg, boxShadow: `0 0 8px ${badge.ring}` }}
                    aria-hidden="true"
                  />
                  <span>{extractDomain(item.domain)}</span>
                  <strong className="tabular-nums">{item.count}</strong>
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
              {en ? 'LIVE SITE READING STREAM' : '发现与精读实时站点流'}
            </span>
            <span className="crawl-stream-count tabular-nums">
              {en
                ? `Showing latest ${visiblePages.length} of ${stats.discovered}`
                : `实时展示最新 ${visiblePages.length} / ${stats.discovered} 个站点`}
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
