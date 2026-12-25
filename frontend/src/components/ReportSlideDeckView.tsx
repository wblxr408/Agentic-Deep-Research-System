import { useEffect, useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { useLocale } from '../i18n'
import type { RetainedCitation } from './RetainedCitations'
import {
  ArchitectureDiagramBlock,
  BenchmarkDashboardBlock,
  parseVisualBlock,
  type BenchmarkDashboardSpec,
  type DiagramSpec,
} from './ReportVisualBlocks'
import { playSound } from '../lib/soundscape'

interface SlidePage {
  id: string
  kicker: string
  title: string
  kind: 'cover' | 'section' | 'visual' | 'references'
  markdown?: string
  visual?: { type: 'diagram' | 'chart'; spec: DiagramSpec | BenchmarkDashboardSpec }
  leadSummary?: string
}

function splitMarkdownToSlides(
  title: string,
  markdown: string,
  citations: RetainedCitation[],
  en: boolean
): SlidePage[] {
  const slides: SlidePage[] = []
  const lines = markdown.split('\n')

  let currentTitle = en ? 'Executive Overview' : '核心结论概览'
  let currentBuf: string[] = []
  const sections: Array<{ title: string; body: string }> = []

  let inFence = false
  for (const line of lines) {
    if (/^\s*```/.test(line)) {
      inFence = !inFence
      currentBuf.push(line)
      continue
    }
    if (!inFence && /^#\s+/.test(line)) {
      continue
    }
    if (!inFence && /^##\s+(.+)$/.test(line)) {
      const body = currentBuf.join('\n').trim()
      if (body) sections.push({ title: currentTitle, body })
      currentTitle = line.replace(/^##\s+/, '').trim()
      currentBuf = []
      continue
    }
    currentBuf.push(line)
  }
  const tail = currentBuf.join('\n').trim()
  if (tail) sections.push({ title: currentTitle, body: tail })

  // Extract first short takeaway for cover subtitle
  const firstBody = sections[0]?.body || ''
  const leadLine = firstBody
    .split('\n')
    .map((l) => l.replace(/^>\s*/, '').replace(/==/g, '').trim())
    .find((l) => l.length > 20 && !l.startsWith('```') && !l.startsWith('|'))

  slides.push({
    id: 'cover',
    kicker: en ? 'EXECUTIVE PRESENTATION · DEEPINTEL' : '深度研究汇报幻灯 · DEEPINTEL',
    title,
    kind: 'cover',
    leadSummary: leadLine?.slice(0, 180),
  })

  const fenceRe = /```([\w-]+)\n([\s\S]*?)```/g
  sections.forEach((sec, idx) => {
    const visuals: Array<{ type: 'diagram' | 'chart'; spec: DiagramSpec | BenchmarkDashboardSpec }> = []
    const textOnly = sec.body.replace(fenceRe, (match, lang: string, code: string) => {
      const parsed = parseVisualBlock(lang, code)
      if (parsed) {
        visuals.push(parsed)
        return ''
      }
      return match
    }).trim()

    if (textOnly) {
      slides.push({
        id: `sec-${idx}`,
        kicker: `${String(idx + 1).padStart(2, '0')} / ${sec.title.slice(0, 32)}`,
        title: sec.title,
        kind: 'section',
        markdown: textOnly.slice(0, 1450),
      })
    }
    visuals.forEach((vis, vIdx) => {
      slides.push({
        id: `vis-${idx}-${vIdx}`,
        kicker: vis.type === 'diagram' ? (en ? 'SYSTEM ARCHITECTURE' : '系统架构与流程') : (en ? 'BENCHMARK DASHBOARD' : '实测数据仪表盘'),
        title: vis.spec.title || sec.title,
        kind: 'visual',
        visual: vis,
      })
    })
  })

  if (citations.length > 0) {
    slides.push({
      id: 'refs',
      kicker: en ? 'VERIFIED SOURCES' : '可回查文献来源',
      title: en ? `Key Citations (${citations.length})` : `核心引用的著作（共 ${citations.length} 项）`,
      kind: 'references',
    })
  }
  return slides
}

export default function ReportSlideDeckView({
  title,
  markdown,
  citations,
  discoveredCount,
  fetchedCount,
  verifiedLabel,
  onSelectCitation,
}: {
  title: string
  markdown: string
  citations: RetainedCitation[]
  discoveredCount: number
  fetchedCount: number
  verifiedLabel?: string
  onSelectCitation?: (citation: RetainedCitation) => void
}) {
  const locale = useLocale()
  const en = locale === 'en'
  const slides = useMemo(
    () => splitMarkdownToSlides(title, markdown, citations, en),
    [title, markdown, citations, en]
  )
  const [index, setIndex] = useState(0)

  const clamped = Math.min(index, Math.max(0, slides.length - 1))
  const current = slides[clamped]

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return
      if (e.key === 'ArrowRight') {
        setIndex((i) => Math.min(slides.length - 1, i + 1))
      } else if (e.key === 'ArrowLeft') {
        setIndex((i) => Math.max(0, i - 1))
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [slides.length])

  if (!current) return null

  return (
    <div className="slide-deck-reader">
      <div className="slide-deck-stage" data-slide-kind={current.kind}>
        <div className="slide-deck-top-bar">
          <span className="slide-deck-kicker">{current.kicker}</span>
          <span className="slide-deck-counter tabular-nums">
            {String(clamped + 1).padStart(2, '0')} / {String(slides.length).padStart(2, '0')}
          </span>
        </div>

        <div className="slide-deck-body">
          {current.kind === 'cover' && (
            <div className="slide-cover-content">
              <h2>{current.title}</h2>
              {current.leadSummary && <p className="slide-cover-lead">{current.leadSummary}</p>}
              <div className="slide-cover-stats tabular-nums">
                <div>
                  <strong>{discoveredCount}</strong>
                  <span>{en ? 'Sources Swept' : '扫源网页'}</span>
                </div>
                <div>
                  <strong>{fetchedCount}</strong>
                  <span>{en ? 'Deep Read' : '全文精读'}</span>
                </div>
                <div>
                  <strong>{citations.length}</strong>
                  <span>{en ? 'Citations' : '可回查引用'}</span>
                </div>
                {verifiedLabel && (
                  <div>
                    <strong>{verifiedLabel}</strong>
                    <span>{en ? 'Claims Audited' : '主张核验'}</span>
                  </div>
                )}
              </div>
            </div>
          )}

          {current.kind === 'section' && (
            <div className="slide-section-content">
              <h3>{current.title}</h3>
              <div className="slide-markdown-prose">
                <ReactMarkdown remarkPlugins={[remarkGfm]}>
                  {(current.markdown || '').replace(/==([^=\n]+)==/g, '**$1**')}
                </ReactMarkdown>
              </div>
            </div>
          )}

          {current.kind === 'visual' && current.visual && (
            <div className="slide-visual-content">
              {current.visual.type === 'diagram' ? (
                <ArchitectureDiagramBlock spec={current.visual.spec as DiagramSpec} />
              ) : (
                <BenchmarkDashboardBlock spec={current.visual.spec as BenchmarkDashboardSpec} />
              )}
            </div>
          )}

          {current.kind === 'references' && (
            <div className="slide-refs-content">
              <h3>{current.title}</h3>
              <ol className="slide-refs-grid">
                {citations.slice(0, 12).map((c) => (
                  <li key={c.citation_id}>
                    <button
                      type="button"
                      className="slide-ref-btn"
                      onClick={() => onSelectCitation?.(c)}
                    >
                      <strong>[{c.citation_id.replace('citation:', '')}]</strong>
                      <span>{c.source_title || c.source_url}</span>
                    </button>
                  </li>
                ))}
              </ol>
            </div>
          )}
        </div>
      </div>

      {/* Interactive Filmstrip & Controls */}
      <div className="slide-deck-controls" data-app-only>
        <button
          type="button"
          className="btn-secondary"
          disabled={clamped <= 0}
          onClick={() => {
            playSound('ui.click')
            setIndex((i) => Math.max(0, i - 1))
          }}
        >
          ← {en ? 'Prev' : '上一页'}
        </button>

        <div className="slide-filmstrip" role="tablist" aria-label={en ? 'Slide Navigator' : '幻灯片缩略导航'}>
          {slides.map((s, i) => (
            <button
              key={s.id}
              type="button"
              role="tab"
              aria-selected={i === clamped}
              className={`slide-thumb ${i === clamped ? 'is-active' : ''}`}
              onClick={() => {
                playSound('ui.click')
                setIndex(i)
              }}
              title={s.title}
            >
              <span className="tabular-nums">{String(i + 1).padStart(2, '0')}</span>
              <em>{s.title.slice(0, 12)}</em>
            </button>
          ))}
        </div>

        <button
          type="button"
          className="btn-secondary"
          disabled={clamped >= slides.length - 1}
          onClick={() => {
            playSound('ui.click')
            setIndex((i) => Math.min(slides.length - 1, i + 1))
          }}
        >
          {en ? 'Next' : '下一页'} →
        </button>
      </div>
    </div>
  )
}
