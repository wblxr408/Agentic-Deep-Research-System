import { useLocale, t } from '../i18n'
import { createElement, lazy, Suspense, useEffect, useId, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

import OrganizationReportSummary from './OrganizationReportSummary'
import type { OrganizationReportSnapshot } from './OrganizationReportSummary'
import { EvidenceCards, EvidenceRail } from './EvidenceViewer'
import { Icon, Modal, safeDataUrl, safeExternalUrl, TraceLoader } from './Interface'
import { useAppearance } from './Appearance'
import { copyToClipboard } from './http'
import type { RetainedCitation } from './RetainedCitations'
import ReportDeliveryView, { PageVisuals, deliveryStyles } from './ReportDeliveryView'
import ReportLayoutView from './ReportLayoutView'
import ReportInteractionBar from './ReportInteractionBar'
import { ReportShareModal } from './ReportShareModal'
import { useToast } from './Toast'
import ReportMarkdownTable from './ReportMarkdownTable'
import ContextEvidenceSummary from './ContextEvidenceSummary'
import ResearchJudgmentsView from './ResearchJudgmentsView'
import type { DeliveryView } from './ReportDeliveryView'
import SourcePageGallery from './SourcePageGallery'
import { domainBadge, extractDomain, type NormalizedCrawlStats } from './LiveCrawlRadar'
import {
  ArchitectureDiagramBlock,
  BenchmarkDashboardBlock,
  formatMathInline,
  parseVisualBlock,
  type BenchmarkDashboardSpec,
  type DiagramSpec,
} from './ReportVisualBlocks'
import ReportSlideDeckView from './ReportSlideDeckView'
import ReportPreExportEditor, { type QuickExportKind } from './ReportPreExportEditor'
import { playSound } from '../lib/soundscape'

export type PublicationFormat = 'panorama' | 'ieee' | 'mckinsey' | 'nature' | 'slides'

const FORMAT_OPTIONS: ReadonlyArray<{ id: PublicationFormat; zh: string; en: string; hintZh: string; hintEn: string }> = [
  { id: 'panorama', zh: '深度全景研报', en: 'Panorama Survey', hintZh: '对标出版级长篇全景 PDF', hintEn: 'Editorial A4 monograph' },
  { id: 'ieee', zh: 'IEEE 双栏论文', en: 'IEEE Two-Column', hintZh: '标准 IEEEtran 双栏学术体例', hintEn: 'IEEE Transactions 2-col' },
  { id: 'mckinsey', zh: '咨询洞察简报', en: 'Consulting Brief', hintZh: '金字塔结论先行 + KPI 看板', hintEn: 'Executive pyramid brief' },
  { id: 'nature', zh: 'Nature 综述', en: 'Nature Review', hintZh: '顶刊 Review Key Points 体例', hintEn: 'Scientific review article' },
  { id: 'slides', zh: '16:9 汇报幻灯', en: '16:9 Slide Deck', hintZh: '互动演示分页 + PPTX 导出', hintEn: 'Interactive widescreen deck' },
]

function enrichEditorialText(text: string): ReactNode {
  if (!text.includes('==') && !text.includes('$')) return text
  const pattern = /==([^=\n]{2,260})==|\$([^$\n]{2,90})\$/g
  const out: ReactNode[] = []
  let last = 0
  let match: RegExpExecArray | null
  let keyIdx = 0
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) out.push(text.slice(last, match.index))
    if (match[1] !== undefined) {
      out.push(
        <mark key={`hl-${keyIdx++}`} className="editorial-highlight">
          {match[1]}
        </mark>
      )
    } else if (match[2] !== undefined) {
      const candidate = match[2].trim()
      // Skip plain currency quantities such as $100 or $4.5M
      if (/^\d[\d,.\s]*(?:[kKmMbB]|USD|万|亿)?$/.test(candidate)) {
        out.push(match[0])
      } else {
        out.push(
          <span key={`math-${keyIdx++}`} className="math-inline">
            {formatMathInline(candidate)}
          </span>
        )
      }
    }
    last = match.index + match[0].length
  }
  if (last === 0) return text
  if (last < text.length) out.push(text.slice(last))
  return out
}

function enrichEditorialChildren(children: ReactNode): ReactNode {
  if (typeof children === 'string') return enrichEditorialText(children)
  if (Array.isArray(children)) {
    return children.map((child, idx) =>
      typeof child === 'string' ? <span key={idx}>{enrichEditorialText(child)}</span> : child
    )
  }
  return children
}

function PlainCode({ code }: { code: string }) {
  // Inline colors also apply when this code is exported for offline reading.
  return (
    <pre style={{ margin: 0, padding: '14px 16px', background: '#282c34', color: '#abb2bf', lineHeight: 1.5 }}>
      <code>{code}</code>
    </pre>
  )
}

const HighlightedCode = lazy(() => import('./ReportCodeHighlight').catch(() => ({ default: PlainCode })))

function CodeBlock({ language, code }: { language: string; code: string }) {
  useLocale()
  const [copied, setCopied] = useState(false)
  return (
    <div className="code-block-wrap">
      <div className="code-block-header">
        <span>{language}</span>
        <button
          type="button"
          className="code-block-copy"
          onClick={() => {
            void copyToClipboard(code).then((ok) => {
              if (ok) {
                playSound('ui.copy')
                setCopied(true)
                window.setTimeout(() => setCopied(false), 1800)
              }
            })
          }}
        >
          <Icon name={copied ? 'check' : 'copy'} size={12} />
          <span>{copied ? t('已复制') : t('复制代码')}</span>
        </button>
      </div>
      <Suspense fallback={<PlainCode code={code} />}>
        <HighlightedCode language={language} code={code} />
      </Suspense>
    </div>
  )
}

function CitationBadge({
  citation,
  label,
  active,
  superscript = false,
  onHover,
  onSelect,
}: {
  citation: RetainedCitation
  label: string
  active: boolean
  superscript?: boolean
  onHover: (citation: RetainedCitation | null) => void
  onSelect: (citation: RetainedCitation) => void
}) {
  const [hovered, setHovered] = useState(false)
  const [align, setAlign] = useState<'center' | 'left' | 'right'>('center')
  const wrapRef = useRef<HTMLSpanElement>(null)

  const openHover = () => {
    const rect = wrapRef.current?.getBoundingClientRect()
    if (rect && typeof window !== 'undefined') {
      const halfTooltip = 152
      if (rect.left < halfTooltip) setAlign('left')
      else if (window.innerWidth - rect.right < halfTooltip) setAlign('right')
      else setAlign('center')
    }
    setHovered(true)
    onHover(citation)
    playSound('ui.hover')
  }

  const closeHover = () => {
    setHovered(false)
    onHover(null)
  }

  const displayLabel = superscript ? label.replace(/^\[|\]$/g, '') : label

  return (
    <span
      ref={wrapRef}
      className={`citation-wrap ${superscript ? 'is-sup' : ''}`}
      onMouseEnter={openHover}
      onMouseLeave={closeHover}
    >
      <button
        type="button"
        className={`citation-button ${superscript ? 'is-superscript' : ''} ${active ? 'is-active' : ''}`}
        data-citation-id={citation.citation_id}
        onFocus={openHover}
        onBlur={closeHover}
        onClick={() => {
          playSound('card.snap')
          onSelect(citation)
        }}
        aria-label={t('查看来源：{0}', citation.source_title)}
      >
        {displayLabel}
      </button>
      {hovered && (citation.source_title || citation.extracted_evidence) && (
        <span className="citation-popover" data-align={align} role="tooltip">
          <strong>{citation.source_title || citation.source_url}</strong>
          {citation.extracted_evidence && <span>{citation.extracted_evidence}</span>}
        </span>
      )}
    </span>
  )
}

interface ReportPreviewProps {
  scopeTier?: string | null
  savedRawMarkdown?: string
  auditStatus?: string | null
  hasUnsavedManualEdits?: boolean
  beforeExport?: () => Promise<boolean>
  reportAudit?: {
    audit_status?: string | null
    report_sha256?: string | null
    needs_review?: boolean
    audit_incomplete?: boolean
    total_claims?: number
    supported_claims?: number
    required_claims?: number
    required_supported_claims?: number
    excluded_claims?: number
    source_supported_claims?: number
    method_supported_claims?: number
    reused_supported_claims?: number
    newly_checked_claims?: number
    revision_requests?: Array<{
      claim_id: string
      text: string
      reason: string
      requested_action: string
    }>
  } | null
  report: string
  queryTitle?: string
  crawlStats?: NormalizedCrawlStats | null
  onReadingProgress?: (progress: number) => void
  onReportUpdated?: (nextMarkdown: string) => void
  editingMode?: boolean
  onEditingModeChange?: (open: boolean) => void
  draftMarkdown?: string | null
  onDraftChange?: (nextMarkdown: string) => void
  onSaveDraft?: (markdownToSave: string) => Promise<boolean>
  savingDraft?: boolean
  onResetOriginal?: () => Promise<void>
  onSaveAndExport?: (kind: QuickExportKind, markdownToSave: string) => Promise<void>
  readOnly?: boolean
  citations: RetainedCitation[]
  sessionId?: string | null
  streaming?: boolean
  emptyTitle?: string
  emptyDescription?: string
  reportSummary?: OrganizationReportSnapshot | null
  deliveryView?: DeliveryView | null
  reportEditorial?: { note?: string } | null
  contextEvidence?: {
    analyst?: unknown
    report?: unknown
    judgments?: unknown
    strategy?: unknown
  }
  budgetState?: {
    unlimited?: boolean
    used_total_tokens?: number
    max_total_tokens?: number | null
    cost_status?: string
    token_usage_estimated?: boolean
    hard_stop_reason?: string | null
    model_stop_reason?: string | null
    routing_decisions?: Array<{
      upgrade_id?: string
      stage: string
      trigger: string
      status: string
      reason: string
      from_model?: string
      to_model?: string
    }>
    model_requests?: Array<{
      routing?: { stage?: string; provider?: string; model?: string; reason?: string }
      cost_basis?: string
    }>
  } | null
}

function citationNumber(citationId: string): string {
  return citationId.replace(/^citation:/, '')
}

function citationSourceType(citation: RetainedCitation): string {
  const value = (citation as RetainedCitation & { source_type?: string }).source_type
  return typeof value === 'string' ? value : ''
}

function ReportPreview({
  scopeTier,
  report,
  queryTitle,
  crawlStats,
  onReadingProgress,
  onReportUpdated,
  editingMode: controlledEditingMode,
  onEditingModeChange,
  draftMarkdown: controlledDraft,
  onDraftChange,
  onSaveDraft,
  savingDraft = false,
  onResetOriginal,
  onSaveAndExport,
  readOnly = false,
  citations,
  streaming = false,
  emptyTitle,
  emptyDescription,
  reportSummary,
  sessionId,
  deliveryView,
  reportEditorial,
  budgetState,
  reportAudit: suppliedAudit,
  savedRawMarkdown,
  auditStatus,
  hasUnsavedManualEdits = false,
  beforeExport,
  contextEvidence,
}: ReportPreviewProps) {
  const locale = useLocale()
  const en = locale === 'en'
  const { developerMode } = useAppearance()
  const { notify } = useToast()

  const [editedMarkdown, setEditedMarkdown] = useState<string | null>(null)
  const [localReportSha256, setLocalReportSha256] = useState<string | null>(null)
  const [localEditing, setLocalEditing] = useState(false)
  const [localDraft, setLocalDraft] = useState<string | null>(null)
  const [localSaving, setLocalSaving] = useState(false)
  const [shareOpen, setShareOpen] = useState(false)
  const [pubFormat, setPubFormat] = useState<PublicationFormat>('panorama')
  const paperRef = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    setEditedMarkdown(null)
    setLocalReportSha256(null)
    setLocalDraft(null)
    setLocalEditing(false)
  }, [sessionId, report])

  const isEditing = controlledEditingMode !== undefined ? controlledEditingMode : localEditing
  const setEditing = (next: boolean) => {
    if (onEditingModeChange) onEditingModeChange(next)
    else setLocalEditing(next)
  }

  const baseSavedReport = savedRawMarkdown ?? editedMarkdown ?? (report || deliveryView?.report_markdown || '')
  const activeDraft =
    controlledDraft !== undefined && controlledDraft !== null
      ? controlledDraft
      : localDraft !== null
        ? localDraft
        : baseSavedReport
  const handleDraftUpdate = (next: string) => {
    if (onDraftChange) onDraftChange(next)
    else setLocalDraft(next)
  }
  const isDirty = hasUnsavedManualEdits || activeDraft !== baseSavedReport
  const status = auditStatus ?? suppliedAudit?.audit_status
  const manualPending = isDirty || editedMarkdown !== null || status === 'manually_edited_unaudited'
  const reportAudit = manualPending || status === 'unaudited' ? null : suppliedAudit
  const readerReport = isEditing || manualPending || baseSavedReport !== report
    ? activeDraft : deliveryView?.report_markdown ?? baseSavedReport

  async function saveCurrentDraft(markdownToSave = activeDraft): Promise<boolean> {
    if (onSaveDraft) return onSaveDraft(markdownToSave)
    if (!sessionId) {
      setEditedMarkdown(markdownToSave)
      setLocalDraft(null)
      onReportUpdated?.(markdownToSave)
      playSound('card.snap')
      notify(en ? 'Local preview updated' : '已更新本地预览', 'success')
      return true
    }
    setLocalSaving(true)
    try {
      // A standalone historical preview can point at an older session revision.
      // Never apply its body to a different live revision.
      let expected = localReportSha256 ?? suppliedAudit?.report_sha256
      if (!expected) {
        const snapshot = await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}`, { cache: 'no-store' })
        if (!snapshot.ok) throw new Error('revision_unavailable')
        const current = await snapshot.json()
        if (!current.report_sha256 ||
            (current.report !== baseSavedReport && current.delivery_view?.report_markdown !== baseSavedReport)) {
          notify(en ? 'Reopen the current report to edit it.' : '当前报告版本与此预览不一致，请从最新报告继续编辑。', 'error')
          return false
        }
        expected = current.report_sha256
      }
      const res = await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}/report/manual-edit`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ report_markdown: markdownToSave, expected_report_sha256: expected, edit_note: 'Pre-export manual edit' }),
      })
      if (res.status === 409) {
        notify(en ? 'Report changed. Your draft was kept.' : '报告版本冲突，草稿已保留，请先复制修改内容再刷新。', 'error')
        return false
      }
      if (!res.ok) throw new Error('save_failed')
      const saved = await res.json()
      setLocalReportSha256(saved.report_sha256 ?? null)
      setEditedMarkdown(markdownToSave)
      setLocalDraft(null)
      onReportUpdated?.(markdownToSave)
      playSound('card.snap')
      notify(en ? 'Report saved · Awaiting verification' : '已保存正文修改，待核验', 'success')
      return true
    } catch {
      notify(en ? 'Failed to save edits' : '保存修改失败，请重试', 'error')
      return false
    } finally {
      setLocalSaving(false)
    }
  }

  async function prepareExport() {
    if (savingDraft || localSaving) return false
    if (beforeExport) return beforeExport()
    return !isDirty || saveCurrentDraft()
  }

  async function downloadIeee() {
    if (!sessionId || !(await prepareExport())) return
    if (onSaveAndExport) return onSaveAndExport('ieee_tex', activeDraft)
    const link = document.createElement('a')
    link.href = `/api/v1/research/${encodeURIComponent(sessionId)}/report.tex?style=ieee${manualPending ? '&allow_draft=true' : ''}`
    link.download = 'report.ieee.tex'
    link.click()
  }

  const useSuperscriptCitations = pubFormat === 'panorama' || pubFormat === 'nature'
  const [deepRailCitation, setDeepRailCitation] = useState<RetainedCitation | null>(null)
  const [lockedCitation, setLockedCitation] = useState<RetainedCitation | null>(null)
  const [hoveredCitation, setHoveredCitation] = useState<RetainedCitation | null>(null)
  const [sourceFilter, setSourceFilter] = useState<'all' | 'academic' | 'web'>('all')
  const [records, setRecords] = useState(false)
  const [activeHeading, setActiveHeading] = useState<string>('')
  const readerRootRef = useRef<HTMLDivElement>(null)
  const tocListRef = useRef<HTMLDivElement>(null)
  const prefix = useId().replace(/:/g, '')

  const definitions = useMemo(
    () =>
      citations
        .flatMap((citation) => {
          const url = safeExternalUrl(citation.source_url)
          if (!/^citation:\d+$/.test(citation.citation_id)) return []
          const target =
            '<' +
            (url
              ? url.replace(/</g, '%3C').replace(/>/g, '%3E')
              : `#retained-${prefix}-${citation.citation_id.replace('citation:', '')}`) +
            '>'
          return [
            `[${citation.citation_id}]: ${target}`,
            `[${citation.citation_id.replace('citation:', '')}]: ${target}`,
          ]
        })
        .join('\n'),
    [citations, prefix]
  )

  const headings = useMemo(() => {
    let fence = ''
    return readerReport.split('\n').flatMap((line, index) => {
      const marker = /^\s*(```+|~~~+)/.exec(line)
      if (marker) {
        if (!fence) fence = marker[1][0]
        else if (fence === marker[1][0]) fence = ''
        return []
      }
      if (fence) return []
      const match = /^(#{1,3})\s+(.+?)(?:\s+#+)?$/.exec(line)
      return match
        ? [
            {
              line: index + 1,
              id: `reader-${prefix}-${index + 1}`,
              level: match[1].length,
              title: match[2]
                .replace(/[*_`]/g, '')
                .replace(/\\([\\#~.>+!(){}[\]-])/g, '$1'),
            },
          ]
        : []
    })
  }, [readerReport, prefix])

  const [showTemplate, setShowTemplate] = useState(true)
  const hasTemplate = Boolean(deliveryView && deliveryView.template !== 'markdown-v1')
  const structured = hasTemplate && showTemplate && !manualPending && !isEditing && baseSavedReport === report

  // Extract leading H1 cleanly into the Cinematic Masthead so title is NEVER duplicated!
  // Replacing the H1 line with an empty string keeps every downstream markdown line number identical!
  const leadExtraction = useMemo(() => {
    if (structured || !readerReport) {
      return {
        title: deliveryView?.title || queryTitle || t('研究报告'),
        bodyMarkdown: readerReport,
        mastheadId: headings[0]?.id,
        consumedFirstHeading: false,
      }
    }
    const lines = readerReport.split('\n')
    const firstNonEmpty = lines.findIndex((line) => line.trim().length > 0)
    if (firstNonEmpty >= 0) {
      const h1Match = /^#\s+(.+?)(?:\s+#+)?$/.exec(lines[firstNonEmpty])
      if (h1Match) {
        const cleanTitle = h1Match[1]
          .replace(/[*_`]/g, '')
          .replace(/\\([\\#~.>+!(){}[\]-])/g, '$1')
        const cloned = [...lines]
        cloned[firstNonEmpty] = ''
        return {
          title: cleanTitle,
          bodyMarkdown: cloned.join('\n'),
          mastheadId: `reader-${prefix}-${firstNonEmpty + 1}`,
          consumedFirstHeading: true,
        }
      }
    }
    return {
      title: deliveryView?.title || queryTitle || t('研究报告'),
      bodyMarkdown: readerReport,
      mastheadId: headings[0]?.id,
      consumedFirstHeading: false,
    }
  }, [structured, readerReport, deliveryView?.title, queryTitle, headings, prefix])

  const estimatedMinutes = useMemo(() => {
    if (!readerReport) return 0
    const cjk = (readerReport.match(/[\u4e00-\u9fff]/g) || []).length
    const words = readerReport.replace(/[\u4e00-\u9fff]/g, ' ').trim().split(/\s+/).filter(Boolean).length
    return Math.max(1, Math.round(cjk / 380 + words / 220))
  }, [readerReport])

  const domainConstellation = useMemo(() => {
    // Only the displayed bibliography can affect this list. Discovery
    // frequency and citations measure different stages of the task.
    if (crawlStats?.citedSites?.length) return crawlStats.citedSites
    const map = new Map<string, number>()
    for (const cite of citations) {
      const host = extractDomain(cite.source_url)
      if (host && host !== 'source') map.set(host, (map.get(host) || 0) + 1)
    }
    return [...map.entries()]
      .map(([domain, count]) => ({ domain, count }))
      .sort((a, b) => b.count - a.count)
  }, [crawlStats?.citedSites, citations])

  const sourceTypeCounts = useMemo(() => {
    let academic = 0
    let web = 0
    for (const c of citations) {
      const kind = citationSourceType(c).toLowerCase()
      if (kind.includes('academ') || kind.includes('paper') || kind.includes('pdf') || extractDomain(c.source_url).includes('arxiv')) {
        academic++
      } else {
        web++
      }
    }
    return { academic, web }
  }, [citations])

  const filteredCitations = useMemo(() => {
    if (sourceFilter === 'all') return citations
    return citations.filter((c) => {
      const kind = citationSourceType(c).toLowerCase()
      const isAcad =
        kind.includes('academ') ||
        kind.includes('paper') ||
        kind.includes('pdf') ||
        extractDomain(c.source_url).includes('arxiv')
      return sourceFilter === 'academic' ? isAcad : !isAcad
    })
  }, [citations, sourceFilter])

  const tocItems = useMemo(() => {
    if (leadExtraction.consumedFirstHeading && headings.length > 1) {
      return headings.filter((h, idx) => idx > 0 || h.level > 1)
    }
    return headings
  }, [headings, leadExtraction.consumedFirstHeading])

  // Extract concise executive summary & key highlights for IEEE Abstract, McKinsey Verdict & Nature Key Points
  const editorialExtract = useMemo(() => {
    const cleanLines = leadExtraction.bodyMarkdown
      .replace(/```[\s\S]*?```/g, '')
      .split('\n')
      .map((l) => l.trim())
      .filter((l) => l && !l.startsWith('#') && !l.startsWith('|') && !/^\[(?:citation:)?\d+\]:/.test(l))
    const rawAbstract = (cleanLines[0] || '')
      .replace(/^>\s*/, '')
      .replace(/==/g, '')
      .replace(/\[(?:citation:)?\d+\]/g, '')
      .replace(/\*\*/g, '')
      .trim()
    const keyPoints = cleanLines
      .filter((l) => l.startsWith('>') || l.startsWith('- ') || l.includes('=='))
      .slice(0, 4)
      .map((l) =>
        l
          .replace(/^>\s*/, '')
          .replace(/^-\s*/, '')
          .replace(/==/g, '')
          .replace(/\[(?:citation:)?\d+\]/g, '')
          .replace(/\*\*/g, '')
          .trim()
      )
      .filter((s) => s.length > 12)
    const indexTerms = tocItems
      .filter((h) => h.level === 2)
      .slice(0, 5)
      .map((h) => h.title.replace(/^\d+[.、]\s*|^[IVX]+\.\s*/i, '').trim())
    return {
      abstractText: rawAbstract.slice(0, 360),
      keyPoints: keyPoints.length ? keyPoints : rawAbstract ? [rawAbstract.slice(0, 200)] : [],
      indexTerms,
    }
  }, [leadExtraction.bodyMarkdown, tocItems])

  // Scrollspy for sticky TOC + zero-rerender reading progress callback to Floating Command Bar
  useEffect(() => {
    if (!readerReport && !deliveryView?.pages.length) return
    const updateProgress = () => {
      const el = readerRootRef.current
      if (!el) return
      const rect = el.getBoundingClientRect()
      const total = Math.max(1, el.offsetHeight - window.innerHeight * 0.55)
      const scrolled = Math.max(0, -rect.top + 96)
      const ratio = Math.min(1, Math.max(0, scrolled / total))
      onReadingProgress?.(ratio)
    }
    const observer =
      !structured && headings.length > 0
        ? new IntersectionObserver(
            (entries) => {
              const visible = entries.find((entry) => entry.isIntersecting)
              if (visible?.target.id) setActiveHeading(visible.target.id)
            },
            { rootMargin: '-128px 0px -56% 0px', threshold: 0.08 }
          )
        : null
    if (observer) {
      headings.forEach((h) => {
        const node = document.getElementById(h.id)
        if (node) observer.observe(node)
      })
    }
    window.addEventListener('scroll', updateProgress, { passive: true })
    updateProgress()
    return () => {
      observer?.disconnect()
      window.removeEventListener('scroll', updateProgress)
      onReadingProgress?.(0)
    }
  }, [structured, headings, readerReport, deliveryView?.pages.length, onReadingProgress])

  // Keep the continuous reader's original headings, scroll positions and full prose.
  const figuresBeforeHeading = new Map<number, ReactNode>()
  if (!structured && deliveryView) {
    const citationEvidence = new Map(deliveryView.citations?.map((row) => [row.citation_id, row.locator?.evidence_id]))
    const chartById = new Map(deliveryView.charts.map((chart) => [chart.chart_id, chart]))
    for (const page of deliveryView.pages) {
      const line = page.chart_heading_line ?? page.source_figure_heading_line
      if (!line || !(page.charts.length || page.source_figures?.length || page.source_figure_gap)) continue
      const next = headings.find((h) => h.level === 2 && h.line > line)?.line ?? Infinity
      figuresBeforeHeading.set(
        next,
        <div className="adrs-delivery">
          <PageVisuals
            page={page}
            view={deliveryView}
            chartById={chartById}
            citationEvidence={citationEvidence}
            renderCitation={renderCitation}
          />
        </div>
      )
    }
  }

  const activeInspectorCitation = hoveredCitation || lockedCitation

  function handleSelectCitation(citation: RetainedCitation) {
    setLockedCitation(citation)
    if (typeof window !== 'undefined' && window.innerWidth < 1200) {
      setDeepRailCitation(citation)
    }
  }

  function renderCitation(id: string) {
    const citation = citations.find((item) => item.citation_id === id)
    const label = `[${id.replace('citation:', '')}]`
    return citation ? (
      <CitationBadge
        citation={citation}
        label={label}
        superscript={useSuperscriptCitations}
        active={activeInspectorCitation?.citation_id === citation.citation_id}
        onHover={setHoveredCitation}
        onSelect={handleSelectCitation}
      />
    ) : (
      label
    )
  }

  function renderMarkdown(text: string, withIds = false, interactions: string[] = []) {
    let visualCounter = 0
    const heading = (level: number, children: ReactNode, line?: number) => {
      let content = children
      if (pubFormat === 'ieee' && level === 2 && typeof children === 'string') {
        content = children.replace(/^\d+[.、]\s*|^[IVX]+\.\s*/i, '').trim()
      }
      return createElement(
        'h' + level,
        {
          id: withIds && line ? `reader-${prefix}-${line}` : undefined,
          tabIndex: withIds ? -1 : undefined,
          'data-appendix-start':
            withIds && figuresBeforeHeading.size && level === 2 && children === '技术附录' ? true : undefined,
        },
        content
      )
    }
    return (
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          h1: ({ children, node }) => heading(1, children, node?.position?.start.line),
          h2: ({ children, node }) => (
            <>
              {withIds && figuresBeforeHeading.get(node?.position?.start.line ?? 0)}
              {heading(2, children, node?.position?.start.line)}
            </>
          ),
          h3: ({ children, node }) => heading(3, children, node?.position?.start.line),
          p: ({ children }) => <p>{enrichEditorialChildren(children)}</p>,
          li: ({ children }) => <li>{enrichEditorialChildren(children)}</li>,
          blockquote: ({ children }) => <blockquote>{children}</blockquote>,
          td: ({ children }) => <td>{enrichEditorialChildren(children)}</td>,
          a: ({ href, children }) => {
            const number = /^\[?(?:citation:)?(\d+)\]?$/.exec(String(children).trim())
            const numbered = number
              ? citations.find((item) => item.citation_id === 'citation:' + number[1])
              : undefined
            const numberedMatches =
              numbered &&
              ((safeExternalUrl(numbered.source_url) === safeExternalUrl(href) &&
                Boolean(safeExternalUrl(href))) ||
                href === `#retained-${prefix}-${numbered.citation_id.replace('citation:', '')}`)
            const citation = numberedMatches
              ? numbered
              : citations.find(
                  (item) =>
                    safeExternalUrl(item.source_url) === safeExternalUrl(href) &&
                    Boolean(safeExternalUrl(href))
                )
            const url = href?.startsWith('#') ? href : safeExternalUrl(href)
            return citation ? (
              <CitationBadge
                citation={citation}
                label={number ? `[${number[1]}]` : String(children)}
                superscript={useSuperscriptCitations}
                active={activeInspectorCitation?.citation_id === citation.citation_id}
                onHover={setHoveredCitation}
                onSelect={handleSelectCitation}
              />
            ) : (
              <a
                href={url}
                target={url?.startsWith('#') ? undefined : '_blank'}
                rel="noopener noreferrer"
              >
                {children}
              </a>
            )
          },
          img: ({ src, alt }) => {
            const extUrl = safeExternalUrl(src)
            const dataUrl = safeDataUrl(src, ['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
            const safeSrc = extUrl || dataUrl
            if (!safeSrc) return <span>{alt || ''}</span>
            const imageEl = <img src={safeSrc} alt={alt || ''} loading="lazy" />
            return extUrl ? (
              <a href={extUrl} target="_blank" rel="noopener noreferrer">
                {imageEl}
              </a>
            ) : (
              imageEl
            )
          },
          pre: ({ children }) => <>{children}</>,
          table: ({ children }) =>
            interactions.some((item) => item === 'sort' || item === 'filter') ? (
              <ReportMarkdownTable interactions={interactions}>{children}</ReportMarkdownTable>
            ) : (
              <div className="pub-table-scroll">
                <table>{children}</table>
              </div>
            ),
          code: ({ node: _node, className, children, ...props }) => {
            const language = /language-([\w-]+)/.exec(className || '')
            if (language) {
              const langKey = language[1].toLowerCase()
              const rawCode = String(children).replace(/\n$/, '')
              const visual = parseVisualBlock(langKey, rawCode)
              if (visual) {
                visualCounter += 1
                return visual.type === 'diagram' ? (
                  <ArchitectureDiagramBlock spec={visual.spec as DiagramSpec} figureIndex={visualCounter} />
                ) : (
                  <BenchmarkDashboardBlock spec={visual.spec as BenchmarkDashboardSpec} figureIndex={visualCounter} />
                )
              }
              return <CodeBlock language={langKey} code={rawCode} />
            }
            return (
              <code className={className} {...props}>
                {children}
              </code>
            )
          },
        }}
      >
        {text + '\n\n' + definitions}
      </ReactMarkdown>
    )
  }

  if (!readerReport && !deliveryView?.pages.length && !isEditing && !baseSavedReport) {
    return (
      <div className="reader-empty">
        {streaming ? <TraceLoader /> : <Icon name="book" size={32} />}
        <h3>{emptyTitle || t('研究报告')}</h3>
        {emptyDescription && <p>{emptyDescription}</p>}
      </div>
    )
  }

  const showStickyToc = !isEditing && !structured && tocItems.length > 0 && pubFormat !== 'ieee' && pubFormat !== 'slides'
  const showConstellationRail =
    !isEditing &&
    !streaming &&
    pubFormat !== 'slides' &&
    (citations.length > 0 || (crawlStats?.discovered ?? 0) > 0 || Boolean(reportAudit))

  // Never combine a required-claim denominator with an all-claims numerator.
  const requiredOnly = reportAudit?.required_claims != null || reportAudit?.required_supported_claims != null
  const total = requiredOnly ? reportAudit?.required_claims : reportAudit?.total_claims
  const supported = requiredOnly ? reportAudit?.required_supported_claims : reportAudit?.supported_claims
  const verifyRatio = !reportAudit?.audit_incomplete && !reportAudit?.needs_review &&
    typeof total === 'number' && Number.isSafeInteger(total) && total > 0 &&
    typeof supported === 'number' && Number.isSafeInteger(supported) && supported >= 0 && supported <= total
    ? supported / total : null
  const pendingLabel = manualPending
    ? (en ? 'Edited · Awaiting verification' : '人工已修改 · 待核验')
    : (en ? 'Not reviewed' : '未复核')
  const verifiedLabel = verifyRatio === null ? pendingLabel : `${supported}/${total}`
  const percentage = verifyRatio === null ? pendingLabel
    : verifyRatio === 1 ? '100%' : `${Math.min(99, Math.round(verifyRatio * 100))}%`
  const ringRadius = 21
  const ringCircumference = 2 * Math.PI * ringRadius
  const discoveredCount = crawlStats?.discovered ?? '—'
  const fetchedCount = crawlStats?.fetched ?? '—'
  const domainCount = crawlStats?.uniqueDomains
  const citedCount = citations.length

  const scrollToAnchor = (id: string) => {
    playSound('ui.click')
    const target = document.getElementById(id)
    target?.focus({ preventScroll: true })
    target?.scrollIntoView({
      behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
      block: 'start',
    })
    setActiveHeading(id)
  }

  return (
    <div className="report-reader editorial-studio" ref={readerRootRef}>
      <div
        className={`editorial-studio-grid ${showStickyToc ? 'has-toc' : ''} ${showConstellationRail ? 'has-rail' : ''}`}
      >
        {/* ZONE 1: Left Floating Borderless TOC Spine */}
        {showStickyToc && (
          <nav className="studio-toc-spine" aria-label={t('报告目录')} data-app-only>
            <div className="studio-toc-kicker">{en ? 'CONTENTS' : '目录大纲'}</div>
            <div className="studio-toc-track" ref={tocListRef}>
              {tocItems.map((item, idx) => {
                const isActive = (activeHeading || tocItems[0]?.id) === item.id
                return (
                  <a
                    key={item.line}
                    href={`#${item.id}`}
                    data-toc-id={item.id}
                    data-level={item.level}
                    className={isActive ? 'is-active' : ''}
                    aria-current={isActive ? 'location' : undefined}
                    onClick={(event) => {
                      event.preventDefault()
                      scrollToAnchor(item.id)
                    }}
                  >
                    {item.level <= 2 && (
                      <span className="studio-toc-num tabular-nums">
                        {String(idx + 1).padStart(2, '0')}
                      </span>
                    )}
                    <span className="studio-toc-label">{item.title}</span>
                  </a>
                )
              })}
            </div>

            <div className="studio-toc-foot">
              <button
                type="button"
                className="studio-toc-action"
                onClick={() => {
                  playSound('ui.modalOpen')
                  setRecords(true)
                }}
              >
                <Icon name="source" size={13} />
                <span>{t('研究记录')}</span>
              </button>
              <button
                type="button"
                className="studio-toc-action"
                onClick={() => {
                  playSound('ui.click')
                  window.scrollTo({
                    top: 0,
                    behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
                  })
                }}
              >
                <Icon name="upload" size={13} />
                <span>{en ? 'Back to top' : '回到顶部'}</span>
              </button>
            </div>
          </nav>
        )}

        {/* ZONE 2: Center Live 5-Format Publication Studio */}
        <div className="studio-center-column report-content" data-pub-format={pubFormat}>
          {Boolean(baseSavedReport || activeDraft || isEditing) && (
            <div className="pub-format-switcher-bar" data-app-only>
              <div className="pub-format-pills" role="tablist" aria-label={en ? 'Publication Format' : '切换报告出版版式'}>
                {hasTemplate && !manualPending && !isEditing && (
                  <button type="button" role="tab" aria-selected={structured}
                    className={`pub-format-pill ${structured ? 'is-active' : ''}`}
                    onClick={() => { setShowTemplate(true); setPubFormat('panorama') }}>
                    {en ? 'Original layout' : '原始版式'}
                  </button>
                )}
                {FORMAT_OPTIONS.map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    role="tab"
                    aria-selected={!structured && pubFormat === opt.id}
                    title={en ? opt.hintEn : opt.hintZh}
                    className={`pub-format-pill ${!structured && pubFormat === opt.id ? 'is-active' : ''}`}
                    onClick={() => {
                      playSound('card.snap')
                      setShowTemplate(false)
                      setPubFormat(opt.id)
                    }}
                  >
                    {en ? opt.en : opt.zh}
                  </button>
                ))}
              </div>
              <div className="pub-format-bar-right">
                {!readOnly && !streaming && (
                  <button
                    type="button"
                    className={`pub-format-quick-export ${isEditing ? 'is-active' : ''}`}
                    onClick={() => {
                      playSound('ui.click')
                      if (!isEditing) handleDraftUpdate(activeDraft)
                      setEditing(!isEditing)
                    }}
                  >
                    <Icon name="edit" size={12} />
                    <span>{isEditing ? (en ? 'Exit Editor' : '退出编辑') : en ? 'Edit Before Export' : '导出前手动修改'}</span>
                  </button>
                )}
                {pubFormat === 'ieee' && sessionId && (
                  <button
                    type="button"
                    className="pub-format-quick-export"
                    disabled={savingDraft || localSaving}
                    onClick={() => void downloadIeee()}
                    title={en ? 'Download IEEEtran Two-Column LaTeX (.tex)' : '下载 IEEEtran 双栏 LaTeX 源码 (.tex)'}
                  >
                    <Icon name="download" size={12} />
                    <span>{en ? 'IEEE LaTeX' : '导出 IEEE 双栏 .tex'}</span>
                  </button>
                )}
              </div>
            </div>
          )}

          {manualPending && <p role="status" className="field-hint">{pendingLabel}</p>}
          {isEditing ? (
            <ReportPreExportEditor
              draft={activeDraft}
              originalSaved={baseSavedReport}
              dirty={isDirty}
              auditStatus={status}
              saving={savingDraft || localSaving}
              canResetServerOriginal={Boolean(sessionId && onResetOriginal)}
              onChange={handleDraftUpdate}
              onSave={() => saveCurrentDraft(activeDraft)}
              onSaveAndExport={
                onSaveAndExport
                  ? async (kind) => {
                      const ok = await prepareExport()
                      if (ok) await onSaveAndExport(kind, activeDraft)
                    }
                  : undefined
              }
              onResetToBaseline={() => {
                if (onResetOriginal) {
                  void onResetOriginal()
                } else {
                  handleDraftUpdate(report)
                }
              }}
              onClose={() => setEditing(false)}
              renderLivePreview={(liveMd) => {
                const liveBody = liveMd.replace(/^#\s+.+?\r?\n/, '')
                const liveTitleMatch = /^#\s+(.+?)(?:\s+#+)?$/m.exec(liveMd)
                const liveTitle = liveTitleMatch ? liveTitleMatch[1].replace(/[*_`]/g, '') : leadExtraction.title
                return (
                  <div className={`editorial-paper-canvas is-format-${pubFormat} is-live-preview-pane`}>
                    <header className={`pub-paper-header is-${pubFormat}`}>
                      <h1 className={pubFormat === 'ieee' ? 'ieee-paper-title' : 'pub-paper-title'}>{liveTitle}</h1>
                    </header>
                    <article className={`reader-prose is-format-${pubFormat}`}>
                      {renderMarkdown(liveBody, false)}
                    </article>
                  </div>
                )
              }}
            />
          ) : null}

          <div
            className={`editorial-paper-canvas is-format-${pubFormat}`}
            ref={paperRef}
            data-report-paper
            style={isEditing ? { display: 'none' } : undefined}
          >
            {!!figuresBeforeHeading.size && <style>{deliveryStyles}</style>}

            {!structured && pubFormat === 'slides' ? (
              <>
                {/* The deck accepts numeric props only. Omit unavailable or mislabeled cover metrics. */}
                <style>{`
                  ${discoveredCount === '—' ? `[data-deck="${prefix}"] .slide-cover-stats > div:first-child { display: none }` : ''}
                  [data-deck="${prefix}"] .slide-cover-stats > div:nth-child(2) { display: none }
                `}</style>
                <div data-deck={prefix}>
                <ReportSlideDeckView
                  title={leadExtraction.title}
                  markdown={readerReport}
                  citations={citations}
                  discoveredCount={crawlStats?.discovered ?? 0}
                  fetchedCount={crawlStats?.fetched ?? 0}
                  verifiedLabel={verifiedLabel}
                  onSelectCitation={handleSelectCitation}
                />
                </div>
              </>
            ) : (
              <>
                {/* Publication-Specific Masthead / Paper Header */}
                {!structured && pubFormat === 'panorama' && (
                  <header className="pub-paper-header is-panorama">
                    <h1 className="pub-paper-title" id={leadExtraction.mastheadId} tabIndex={-1}>
                      {leadExtraction.title}
                    </h1>
                    <div className="pub-paper-meta-row tabular-nums" data-app-only>
                      <span>{en ? `~${estimatedMinutes} min read` : `约 ${estimatedMinutes} 分钟阅读`}</span>
                      <i>·</i>
                      <span>{en ? `${discoveredCount} sources swept` : `${discoveredCount} 网页扫源`}</span>
                      <i>·</i>
                      <span>{en ? `${fetchedCount} fetched` : `抓取 ${fetchedCount} 页`}</span>
                      {domainCount != null && (
                        <>
                          <i>·</i>
                          <span>{en ? `${domainCount} sites fetched` : `正文覆盖 ${domainCount} 个注册域`}</span>
                        </>
                      )}
                      {crawlStats?.citedDomains != null && (
                        <>
                          <i>·</i>
                          <span>{en ? `${crawlStats.citedDomains} sites cited` : `引用覆盖 ${crawlStats.citedDomains} 个注册域`}</span>
                        </>
                      )}
                      <i>·</i>
                      <span className={verifyRatio === null ? undefined : 'pub-meta-verified'}>
                        {verifiedLabel} {verifyRatio !== null && (en ? 'claims verified' : '主张核验通过')}
                      </span>
                      {domainConstellation.length > 0 && (
                        <span className="pub-meta-domains">
                          {domainConstellation.slice(0, 4).map((d) => d.domain).join(' · ')}
                        </span>
                      )}
                    </div>
                  </header>
                )}

                {!structured && pubFormat === 'ieee' && (
                  <header className="pub-paper-header is-ieee">
                    <div className="ieee-journal-bar">
                      IEEE TRANSACTIONS STYLE RESEARCH MONOGRAPH · DEEPINTEL AUTONOMOUS SYNTHESIS
                    </div>
                    <h1 className="ieee-paper-title" id={leadExtraction.mastheadId} tabIndex={-1}>
                      {leadExtraction.title}
                    </h1>
                    <div className="ieee-author-line">
                      DeepIntel · {discoveredCount} Discovered / {fetchedCount} Fetched / {citedCount} References · {verifiedLabel}
                    </div>
                    {editorialExtract.abstractText && (
                      <div className="ieee-abstract-block">
                        <p>
                          <strong><em>Abstract</em>—</strong>
                          {editorialExtract.abstractText}
                        </p>
                        {editorialExtract.indexTerms.length > 0 && (
                          <p className="ieee-index-terms">
                            <strong><em>Index Terms</em>—</strong>
                            {editorialExtract.indexTerms.join(', ')}.
                          </p>
                        )}
                      </div>
                    )}
                  </header>
                )}

                {!structured && pubFormat === 'mckinsey' && (
                  <header className="pub-paper-header is-mckinsey">
                    <div className="mckinsey-kicker">
                      {en ? 'EXECUTIVE CONSULTING BRIEF · PYRAMID SYNTHESIS' : '咨询洞察简报 · 结论先行评估'}
                    </div>
                    <h1 className="pub-paper-title" id={leadExtraction.mastheadId} tabIndex={-1}>
                      {leadExtraction.title}
                    </h1>
                    {editorialExtract.abstractText && (
                      <div className="mckinsey-verdict-box">
                        <span className="mckinsey-verdict-label">{en ? 'EXECUTIVE VERDICT' : '核心决策判断'}</span>
                        <p>{editorialExtract.abstractText}</p>
                      </div>
                    )}
                    <div className="mckinsey-hero-strip tabular-nums">
                      <div><strong>{discoveredCount}</strong><span>{en ? 'Web & Academic Sources' : '扫源覆盖规模'}</span></div>
                      <div><strong>{fetchedCount}</strong><span>{en ? 'Pages fetched' : '已抓取网页'}</span></div>
                      <div><strong>{percentage}</strong><span>{en ? 'Claim Verification' : '主张核验通过率'}</span></div>
                      <div><strong>{citedCount}</strong><span>{en ? 'Traceable Citations' : '可回查引用源'}</span></div>
                    </div>
                  </header>
                )}

                {!structured && pubFormat === 'nature' && (
                  <header className="pub-paper-header is-nature">
                    <div className="nature-article-type">
                      <span>{en ? 'REVIEW ARTICLE' : '深度综述 · REVIEW ARTICLE'}</span>
                      <em>DeepIntel Research Monograph</em>
                    </div>
                    <h1 className="pub-paper-title" id={leadExtraction.mastheadId} tabIndex={-1}>
                      {leadExtraction.title}
                    </h1>
                    {editorialExtract.keyPoints.length > 0 && (
                      <aside className="nature-keypoints-box">
                        <h4>{en ? 'Key Points' : '核心要点 · Key Points'}</h4>
                        <ul>
                          {editorialExtract.keyPoints.map((pt, i) => (
                            <li key={i}>{pt}</li>
                          ))}
                        </ul>
                      </aside>
                    )}
                  </header>
                )}

                {structured &&
                deliveryView &&
                deliveryView.layout_binding?.schema_version === 'adrs-report-layout-binding-v1' ? (
                  <ReportLayoutView
                    key={deliveryView.artifact_id}
                    view={deliveryView}
                    renderMarkdown={(text) =>
                      renderMarkdown(text, false, deliveryView.layout_binding?.layout.interactions || [])
                    }
                    renderCitation={renderCitation}
                  />
                ) : structured && deliveryView ? (
                  <ReportDeliveryView
                    key={deliveryView.artifact_id}
                    view={deliveryView}
                    renderMarkdown={(text) => renderMarkdown(text)}
                  />
                ) : null}

                {!structured && (
                  <article className={`reader-prose is-format-${pubFormat}`}>
                    {renderMarkdown(leadExtraction.bodyMarkdown, true)}
                    {figuresBeforeHeading.get(Infinity)}
                  </article>
                )}

                {/* Formal Numbered Bibliography Section directly on the paper (like user reference PDF pp. 15–18) */}
                {!structured && citations.length > 0 && (
                  <section className={`pub-paper-references is-format-${pubFormat}`} data-report-references="">
                    <h3>{pubFormat === 'ieee' ? 'REFERENCES' : en ? 'References' : '引用的著作'}</h3>
                    <ol>
                      {citations.map((c) => {
                        const num = citationNumber(c.citation_id)
                        const extUrl = safeExternalUrl(c.source_url)
                        return (
                          <li key={c.citation_id} id={`report-source-${c.citation_id.replace(/[^a-zA-Z0-9-]/g, '-')}`}>
                            <span className="pub-ref-num tabular-nums">{pubFormat === 'ieee' ? `[${num}]` : `${num}.`}</span>
                            <div className="pub-ref-body">
                              <button
                                type="button"
                                className="pub-ref-title-btn"
                                onClick={() => handleSelectCitation(c)}
                              >
                                {c.source_title || c.source_url}
                              </button>
                              {extUrl && (
                                <a href={extUrl} target="_blank" rel="noopener noreferrer" className="pub-ref-url">
                                  {extUrl}
                                </a>
                              )}
                            </div>
                          </li>
                        )
                      })}
                    </ol>
                  </section>
                )}
              </>
            )}

            {!structured &&
              deliveryView &&
              (!!deliveryView.source_media?.pages.length ||
                (!!figuresBeforeHeading.size && !!deliveryView.appendix_markdown)) && (
                <div
                  className="adrs-delivery"
                  data-report-appendix={figuresBeforeHeading.size ? true : undefined}
                >
                  <SourcePageGallery
                    taskId={deliveryView.task_id}
                    pages={deliveryView.source_media?.pages || []}
                  />
                </div>
              )}

            {structured && (
              <details className="reader-fulltext" data-full-report>
                <summary>{t('全文')}</summary>
                <article className="reader-prose">{renderMarkdown(readerReport)}</article>
              </details>
            )}

            {/* Mobile / Tablet fallback citation cards + Research Records trigger */}
            <div className="studio-inline-evidence-fallback" data-app-only>
              <EvidenceCards
                citations={citations}
                onSelect={(item) => {
                  playSound('ui.drawerOpen')
                  setDeepRailCitation(item)
                }}
              />
            </div>

            {!showStickyToc && (
              <div data-app-only className="reader-record-link">
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => {
                    playSound('ui.modalOpen')
                    setRecords(true)
                  }}
                >
                  <Icon name="source" size={15} />
                  <span>{t('研究记录')}</span>
                </button>
              </div>
            )}
          </div>

          {!readOnly && !streaming && sessionId && (
            <ReportInteractionBar
              sessionId={sessionId}
              reportMarkdown={activeDraft}
              paperContainerRef={paperRef}
              onBeginEdit={() => handleDraftUpdate(activeDraft)}
              onSaveDraft={saveCurrentDraft}
              onOpenShare={() => setShareOpen(true)}
              onOpenSchedule={async () => {
                try {
                  const res = await fetch('/api/v1/research/schedules', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                      title: (queryTitle || leadExtraction.title).slice(0, 180),
                      query: queryTitle || leadExtraction.title,
                      scope_tier: scopeTier ?? 'standard',
                      cadence: 'weekly',
                    }),
                  })
                  if (!res.ok) throw new Error('schedule_failed')
                  playSound('card.snap')
                  notify(en ? 'Weekly recurring monitor created (view in History → Monitors)' : '已设为每周自动追踪（可在研究历史 → 定期追踪中管理）', 'success')
                } catch {
                  notify(en ? 'Could not create schedule' : '创建定期追踪失败，请稍后重试', 'error')
                }
              }}
            />
          )}

          {sessionId && (
            <ReportShareModal
              open={shareOpen}
              sessionId={sessionId}
              reportTitle={queryTitle || leadExtraction.title}
              onClose={() => setShareOpen(false)}
            />
          )}
        </div>

        {/* ZONE 3: Right Living Evidence & Source Constellation Rail */}
        {showConstellationRail && (
          <aside
            className="studio-constellation-rail"
            aria-label={en ? 'Evidence & Source Constellation' : '证据核验与来源星图'}
            data-app-only
          >
            {/* Telemetry Module: Circular SVG Verification Ring + 3-Step Mini Funnel */}
            <div className="rail-telemetry-card" data-cindy-spot="">
              {verifyRatio === null ? <span className="field-hint">{pendingLabel}</span> : (
                <div className="rail-verify-ring" aria-label={en ? 'Claim verification ratio' : '主张核验率'}>
                  <svg viewBox="0 0 54 54" width="56" height="56">
                    <circle
                      className="rail-ring-bg"
                      cx="27"
                      cy="27"
                      r={ringRadius}
                      fill="none"
                      strokeWidth="4"
                    />
                    <circle
                      className="rail-ring-fill"
                      cx="27"
                      cy="27"
                      r={ringRadius}
                      fill="none"
                      strokeWidth="4"
                      strokeLinecap="round"
                      strokeDasharray={ringCircumference}
                      strokeDashoffset={ringCircumference * (1 - verifyRatio)}
                      transform="rotate(-90 27 27)"
                    />
                  </svg>
                  <div className="rail-ring-label tabular-nums">
                    <strong>{percentage}</strong>
                    <span>{verifiedLabel}</span>
                  </div>
                </div>
              )}

              <div className="rail-mini-metrics tabular-nums">
                <div className="rail-metric-chip is-sky">
                  <strong>{discoveredCount}</strong>
                  <span>{en ? 'Swept' : '扫源'}</span>
                </div>
                <div className="rail-metric-chip is-teal">
                  <strong>{fetchedCount}</strong>
                  <span>{en ? 'Fetched' : '抓取'}</span>
                </div>
                <div className="rail-metric-chip is-rose">
                  <strong>{citedCount}</strong>
                  <span>{en ? 'Cited' : '引用'}</span>
                </div>
              </div>
            </div>

            {/* Dual-Mode Living Source Inspector */}
            {activeInspectorCitation ? (
              <div className="rail-spotlight-panel cindy-view-enter" data-cindy-spot="">
                <div className="rail-panel-head">
                  <span className="rail-spotlight-tag tabular-nums">
                    {en ? 'CITATION' : '行内引用'} [{citationNumber(activeInspectorCitation.citation_id)}]
                  </span>
                  <div className="rail-panel-actions">
                    {lockedCitation && (
                      <button
                        type="button"
                        className="rail-link-btn"
                        onClick={() => {
                          playSound('ui.click')
                          setLockedCitation(null)
                        }}
                      >
                        {en ? 'All sources' : '← 全部来源'}
                      </button>
                    )}
                  </div>
                </div>

                {(() => {
                  const host = extractDomain(activeInspectorCitation.source_url)
                  const badge = domainBadge(host)
                  const extUrl = safeExternalUrl(activeInspectorCitation.source_url)
                  return (
                    <div className="rail-spotlight-body">
                      <div className="rail-source-host-row">
                        <span
                          className="rail-domain-orb"
                          style={{ background: badge.bg, color: badge.fg, borderColor: badge.ring }}
                        >
                          {badge.short}
                        </span>
                        <span className="rail-source-host">{host}</span>
                        {citationSourceType(activeInspectorCitation) && (
                          <span className="rail-type-pill">{citationSourceType(activeInspectorCitation)}</span>
                        )}
                      </div>

                      <h4 className="rail-spotlight-title">
                        {activeInspectorCitation.source_title || host}
                      </h4>

                      {activeInspectorCitation.extracted_evidence && (
                        <blockquote className="rail-spotlight-quote">
                          {activeInspectorCitation.extracted_evidence}
                        </blockquote>
                      )}

                      <div className="rail-spotlight-footer">
                        <button
                          type="button"
                          className="rail-inspect-btn cindy-press"
                          onClick={() => {
                            playSound('ui.drawerOpen')
                            setDeepRailCitation(activeInspectorCitation)
                          }}
                        >
                          <Icon name="source" size={13} />
                          <span>{en ? 'Full Evidence Span' : '查看保留原文锚点'}</span>
                        </button>
                        {extUrl && (
                          <a
                            href={extUrl}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="rail-ext-link"
                            onClick={() => playSound('ui.click')}
                          >
                            <span>{en ? 'Open' : '原文'}</span>
                            <Icon name="external" size={13} />
                          </a>
                        )}
                      </div>
                    </div>
                  )
                })()}
              </div>
            ) : (
              <div className="rail-constellation-list-wrap">
                <div className="rail-panel-head">
                  <span className="rail-list-heading">
                    {en ? 'SOURCE CONSTELLATION' : '可回查来源星图'}
                    <em className="tabular-nums">{citations.length}</em>
                  </span>
                  {sourceTypeCounts.academic > 0 && sourceTypeCounts.web > 0 && (
                    <div className="rail-filter-pills" role="group" aria-label={en ? 'Filter sources' : '筛选来源类型'}>
                      {(
                        [
                          ['all', en ? 'All' : '全部'],
                          ['academic', en ? 'Papers' : '学术'],
                          ['web', en ? 'Web' : '网页'],
                        ] as const
                      ).map(([key, label]) => (
                        <button
                          key={key}
                          type="button"
                          className={sourceFilter === key ? 'is-active' : ''}
                          onClick={() => {
                            playSound('ui.click')
                            setSourceFilter(key)
                          }}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                <div className="rail-source-stack">
                  {filteredCitations.map((citation) => {
                    const host = extractDomain(citation.source_url)
                    const badge = domainBadge(host)
                    const num = citationNumber(citation.citation_id)
                    return (
                      <button
                        key={citation.citation_id}
                        type="button"
                        className="rail-source-card"
                        data-cindy-spot=""
                        onClick={() => {
                          playSound('card.snap')
                          setLockedCitation(citation)
                        }}
                      >
                        <div className="rail-source-top">
                          <span
                            className="rail-domain-orb"
                            style={{ background: badge.bg, color: badge.fg, borderColor: badge.ring }}
                            aria-hidden="true"
                          >
                            {badge.short}
                          </span>
                          <span className="rail-source-host">{host}</span>
                          <span className="rail-cite-num tabular-nums">[{num}]</span>
                        </div>
                        <strong className="rail-source-title">{citation.source_title || host}</strong>
                        {citation.extracted_evidence && (
                          <p className="rail-source-snippet">{citation.extracted_evidence}</p>
                        )}
                      </button>
                    )
                  })}
                </div>
              </div>
            )}
          </aside>
        )}
      </div>

      <EvidenceRail
        key={`${sessionId || ''}-${deepRailCitation?.citation_id || ''}`}
        citation={deepRailCitation}
        sessionId={sessionId}
        sourcePages={deliveryView?.source_media?.pages}
        onClose={() => {
          playSound('ui.drawerClose')
          setDeepRailCitation(null)
        }}
      />

      <Modal
        open={records}
        onClose={() => {
          playSound('ui.drawerClose')
          setRecords(false)
        }}
        title={t('研究记录')}
        wide
      >
        <div className="report-records">
          <ResearchJudgmentsView
            value={contextEvidence?.judgments}
            strategy={contextEvidence?.strategy}
            sessionId={sessionId}
          />
          <ContextEvidenceSummary
            analyst={contextEvidence?.analyst}
            report={contextEvidence?.report}
            sessionId={sessionId}
          />
          {reportAudit && (
            <section>
              <h3>{t('内容核对')}</h3>
              <p>
                {verifiedLabel} {verifyRatio !== null && t(' 项支持')}
              </p>
              {!!reportAudit.excluded_claims && (
                <p>{t('按核验范围免核 {0} 项，未计作事实支持', reportAudit.excluded_claims)}</p>
              )}
              {typeof reportAudit.source_supported_claims === 'number' && (
                <p>
                  {t('原文支持 ')}
                  {reportAudit.source_supported_claims}
                  {t(' · 方法依据 ')}
                  {reportAudit.method_supported_claims ?? '—'}
                </p>
              )}
              {!!reportAudit.revision_requests?.length && (
                <details>
                  <summary>{t('待处理陈述')}</summary>
                  <ol>
                    {reportAudit.revision_requests.map((item) => (
                      <li key={item.claim_id}>
                        <p>{item.text}</p>
                        <p>{item.reason}</p>
                      </li>
                    ))}
                  </ol>
                </details>
              )}
            </section>
          )}
          {budgetState && (
            <section>
              <h3>{t('用量')}</h3>
              <p>
                {budgetState.used_total_tokens?.toLocaleString() ?? '—'} /{' '}
                {budgetState.unlimited ? t('无上限') : (budgetState.max_total_tokens?.toLocaleString() ?? '—')} Token
              </p>
              {(budgetState.model_stop_reason || budgetState.hard_stop_reason) && (
                <p>
                  {t('停止原因：')}
                  {budgetState.model_stop_reason || budgetState.hard_stop_reason}
                </p>
              )}
              {!!budgetState.model_requests?.some((item) => item.routing) && (
                <details>
                  <summary>{t('模型路径')}</summary>
                  {budgetState.model_requests
                    .filter((item) => item.routing)
                    .slice(-50)
                    .map((item, index) => (
                      <p key={index}>
                        {item.routing?.stage} · {item.routing?.provider} / {item.routing?.model} ·{' '}
                        {item.routing?.reason}
                      </p>
                    ))}
                </details>
              )}
              {!!budgetState.routing_decisions?.length && (
                <details>
                  <summary>{t('路由调整')}</summary>
                  {budgetState.routing_decisions.map((item, index) => (
                    <p key={item.upgrade_id || index}>
                      {item.stage} · {item.status} · {item.reason}
                      {item.to_model && ` · ${item.from_model} → ${item.to_model}`}
                    </p>
                  ))}
                </details>
              )}
            </section>
          )}
          {!!deliveryView?.layout_binding?.missing?.length && (
            <details>
              <summary>{t('版式资料')}</summary>
              <ul>
                {deliveryView.layout_binding.missing.map((item, index) => (
                  <li key={index}>
                    {t('第 {0} 章 · 第 {1} 个组件', item.section_index, item.block_index)} ·{' '}
                    {item.status === 'omitted'
                      ? t('已省略')
                      : item.status === 'required_missing'
                        ? t('等待资料')
                        : t('暂无匹配资料')}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {deliveryView?.template_revision && (
            <section>
              <h3>{t('报告样式')}</h3>
              <p>
                {t('使用第 {0} 次保存的样式', deliveryView.template_revision.version)}
                {deliveryView.template_revision.modified_for_task ? ' · ' + t('本次有调整') : ''}
              </p>
            </section>
          )}
          {reportSummary && <OrganizationReportSummary snapshot={reportSummary} />}
          {developerMode && deliveryView && (
            <details>
              <summary>{t('生成与交付记录')}</summary>
              <p>
                {t('产物：')}
                {deliveryView.artifact_id}
              </p>
              {reportEditorial?.note && <p>{reportEditorial.note}</p>}
              {deliveryView.gaps.map((gap, index) => (
                <p key={index}>{gap}</p>
              ))}
              <pre>
                {JSON.stringify(
                  {
                    audit: manualPending ? null : deliveryView.audit,
                    module_results: deliveryView.module_results,
                    drawing: deliveryView.drawing,
                    formats: deliveryView.formats,
                  },
                  null,
                  2
                )}
              </pre>
            </details>
          )}
          {developerMode && readerReport !== report && (
            <details>
              <summary>{t('原始报告')}</summary>
              <pre>{report}</pre>
            </details>
          )}
        </div>
      </Modal>

      {streaming && <span className="reader-stream-caret" aria-label={t('内容更新中')} />}
    </div>
  )
}

export default ReportPreview
