import { t, useLocale, uiMessage } from '../i18n'
import { Fragment, useEffect, useState } from 'react'
import type { RetainedCitation } from './RetainedCitations'
import type { SourcePage } from './SourcePageGallery'
import ArchiveTaskEvidence from './ArchiveTaskEvidence'
import { Drawer } from './Drawer'
import { Icon, safeDataUrl, safeExternalUrl, TraceLoader } from './Interface'
import { safeJson } from './http'

function sourceName(citation: RetainedCitation): string {
  if (citation.source_title && !/^https?:/.test(citation.source_title)) {
    return citation.source_title
  }
  const value = safeExternalUrl(citation.source_url)
  if (value) {
    try {
      const url = new URL(value)
      const file = decodeURIComponent(url.pathname.split('/').filter(Boolean).pop() || '')
      return /\.pdf$/i.test(file) ? file : url.hostname
    } catch {
      /* Keep source text. */
    }
  }
  return citation.source_title || t('研究来源')
}

function citationNumber(citationId: string): string {
  return citationId.replace(/^citation:/i, '')
}

interface Quote {
  text: string
  start: number
  end: number
  evidence_id?: string
  version_id?: string
  coverage?: string
  upstream_locator?: unknown
}

function HighlightedQuote({
  quote,
  anchorStart,
  anchorEnd,
}: {
  quote: Quote
  anchorStart?: number
  anchorEnd?: number
}) {
  if (
    typeof anchorStart !== 'number' ||
    typeof anchorEnd !== 'number' ||
    anchorEnd <= anchorStart
  ) {
    return <blockquote>{quote.text}</blockquote>
  }
  const relStart = Math.max(0, anchorStart - quote.start)
  const relEnd = Math.min(quote.text.length, anchorEnd - quote.start)
  if (relEnd <= relStart || relStart >= quote.text.length) {
    return <blockquote>{quote.text}</blockquote>
  }
  return (
    <blockquote>
      {quote.text.slice(0, relStart)}
      <mark>{quote.text.slice(relStart, relEnd)}</mark>
      {quote.text.slice(relEnd)}
    </blockquote>
  )
}

export function EvidenceRail({
  citation,
  sessionId,
  sourcePages,
  onClose,
}: {
  citation: RetainedCitation | null
  sessionId?: string | null
  sourcePages?: SourcePage[]
  onClose: () => void
}) {
  useLocale()

  const [quote, setQuote] = useState<Quote | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [expanded, setExpanded] = useState(false)

  useEffect(() => setExpanded(false), [citation?.citation_id])

  useEffect(() => {
    setQuote(null)
    setError('')
    setLoading(false)
    if (!citation?.locator || !sessionId) return
    const controller = new AbortController()
    let active = true
    const locator = citation.locator
    const start = expanded ? Math.max(0, locator.start - 400) : locator.start
    const end = expanded ? locator.end + 400 : locator.end
    const parameters = new URLSearchParams({
      start: String(start),
      end: String(end),
    })
    setLoading(true)
    void fetch(
      `/api/v1/research/${encodeURIComponent(sessionId)}/evidence/${encodeURIComponent(locator.evidence_id)}?${parameters}`,
      { signal: controller.signal }
    )
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(
            response.status === 404 ? t('原文当前不可访问。') : t('原文读取失败，请重试。')
          )
        }
        const parsed = await safeJson<Quote>(response)
        if (!parsed) throw new Error(t('原文读取失败，请重试。'))
        return parsed
      })
      .then((value) => {
        if (active) setQuote(value)
      })
      .catch((reason) => {
        if (active && !controller.signal.aborted) {
          setError(reason instanceof Error ? reason.message : t('原文读取失败。'))
        }
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [citation, sessionId, expanded])

  const url = safeExternalUrl(citation?.source_url)
  const linkedPages = (sourcePages || []).filter(
    (page) =>
      citation?.locator?.evidence_id &&
      page.evidence_ids?.includes(citation.locator.evidence_id)
  )

  return (
    <Drawer
      open={Boolean(citation)}
      onClose={onClose}
      side="right"
      title={t('引用核验')}
      subtitle={citation ? `SOURCE [${citationNumber(citation.citation_id)}]` : undefined}
    >
      {citation && (
        <div className="evidence-rail-body">
          <h3>{sourceName(citation)}</h3>
          {url && (
            <a className="evidence-external" href={url} target="_blank" rel="noopener noreferrer">
              <span>{new URL(url).hostname}</span>
              <Icon name="external" size={14} />
            </a>
          )}
          {citation.extracted_evidence && (
            <blockquote className="source-excerpt">{citation.extracted_evidence}</blockquote>
          )}
          {loading && (
            <p role="status" className="source-loading">
              <TraceLoader />
              <span>{t('读取原文')}</span>
            </p>
          )}
          {error && (
            <p role="alert" className="composer-error">
              {uiMessage(error)}
            </p>
          )}
          {quote && (
            <section className="retained-quote">
              <span>
                {t('保留原文 · 字符 ')}
                {quote.start}–{quote.end}
              </span>
              <HighlightedQuote
                quote={quote}
                anchorStart={expanded ? citation.locator?.start : undefined}
                anchorEnd={expanded ? citation.locator?.end : undefined}
              />
            </section>
          )}
          {citation.locator && sessionId && (
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button
                type="button"
                className="btn-secondary"
                disabled={loading}
                onClick={() => setExpanded((prev) => !prev)}
              >
                {expanded ? t('收起上下文') : t('展开前后上下文')}
              </button>
            </div>
          )}

          {linkedPages.length > 0 && (
            <div style={{ display: 'grid', gap: 10 }}>
              <span className="field-hint">{t('原文图示')}</span>
              {linkedPages.map((page) => {
                const imgSrc = safeDataUrl(page.png, ['image/png', 'image/jpeg'])
                return (
                  <Fragment key={`${page.asset_id}-${page.page}`}>
                    {imgSrc && (
                      <figure style={{ margin: 0, border: '1px solid var(--line)', borderRadius: 10, padding: 8 }}>
                        <img
                          src={imgSrc}
                          alt={t('{0}，原文第 {1} 页', sourceName(citation), page.page)}
                          style={{ width: '100%', height: 'auto', borderRadius: 6 }}
                        />
                        <figcaption className="field-hint" style={{ marginTop: 6 }}>
                          {t('原文第 {0} 页', page.page)}
                        </figcaption>
                      </figure>
                    )}
                  </Fragment>
                )
              })}
            </div>
          )}

          {sessionId && citation.locator?.evidence_id && quote?.version_id && (
            <ArchiveTaskEvidence
              sessionId={sessionId}
              evidenceId={citation.locator.evidence_id}
              versionId={quote.version_id}
              title={sourceName(citation)}
            />
          )}
        </div>
      )}
    </Drawer>
  )
}

/** Backward-compatible export alias */
export const EvidenceDialog = EvidenceRail

export function EvidenceCards({
  citations,
  onSelect,
}: {
  citations: RetainedCitation[]
  onSelect: (citation: RetainedCitation) => void
}) {
  useLocale()

  const [all, setAll] = useState(false)
  if (!citations.length) return null
  return (
    <section className="evidence-cards" aria-label={t('引用来源')}>
      <div className="evidence-section-heading">
        <h2>{t('引用与来源')}</h2>
        <span>
          {citations.length}
          {t(' 处引用')}
        </span>
      </div>
      <div className="evidence-card-grid">
        {(all ? citations : citations.slice(0, 6)).map((citation) => {
          const url = safeExternalUrl(citation.source_url)
          const num = citationNumber(citation.citation_id)
          return (
            <button
              type="button"
              key={citation.citation_id}
              className="evidence-card"
              onClick={() => onSelect(citation)}
            >
              <span className="evidence-card-top">
                <span>{num.padStart(2, '0')}</span>
                <Icon name="source" size={16} />
              </span>
              <strong>{sourceName(citation)}</strong>
              {citation.extracted_evidence && <p>{citation.extracted_evidence}</p>}
              <span className="evidence-card-domain">
                {url ? new URL(url).hostname : t('资料')}
                <Icon name="arrow" size={14} />
              </span>
            </button>
          )
        })}
      </div>
      {citations.length > 6 && (
        <button
          type="button"
          className="btn-ghost"
          style={{ marginTop: 12 }}
          onClick={() => setAll((value) => !value)}
        >
          {all ? t('收起来源') : t('查看全部 {0} 项来源', citations.length)}
        </button>
      )}
    </section>
  )
}
