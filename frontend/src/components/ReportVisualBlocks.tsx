import { useState } from 'react'
import { useLocale } from '../i18n'
import { useToast } from './Toast'
import { Icon } from './Interface'
import { playSound } from '../lib/soundscape'

export interface DiagramLayerNode {
  title: string
  detail?: string
}

export interface DiagramLayer {
  name: string
  tag?: string
  nodes: DiagramLayerNode[]
}

export interface FlowchartNode {
  id: string
  label: string
  detail?: string
  kind?: 'start' | 'process' | 'decision' | 'data' | 'end'
}

export interface FlowchartEdge {
  source: string
  target: string
  label?: string
}

export interface DiagramSpec {
  kind?: 'architecture' | 'flowchart'
  title: string
  subtitle?: string
  layers?: DiagramLayer[]
  side_notes?: string[]
  nodes?: FlowchartNode[]
  edges?: FlowchartEdge[]
  source_note?: string
}

export interface BenchmarkKpi {
  value: string
  label: string
  sublabel?: string
}

export interface BenchmarkBar {
  label: string
  value: number
  unit?: string
  group?: string
  highlight?: boolean
  baseline?: boolean
}

export interface BenchmarkSecondaryBar {
  label: string
  value: number
  unit?: string
  highlight?: boolean
}

export interface BenchmarkDashboardSpec {
  kind?: 'benchmark_dashboard' | 'bar' | 'kpi'
  title: string
  subtitle?: string
  kpis?: BenchmarkKpi[]
  chart_title?: string
  baseline?: number
  baseline_label?: string
  unit?: string
  direction_hint?: string
  bars?: BenchmarkBar[]
  secondary_title?: string
  secondary_unit?: string
  secondary_bars?: BenchmarkSecondaryBar[]
  note?: string
  source_note?: string
}

const ARCH_PALETTES = [
  { bg: '#edf3fb', border: '#6b94d1', badge: '#2d5a9e', text: '#16243a' },
  { bg: '#ebf6ef', border: '#5aa684', badge: '#256e50', text: '#152e23' },
  { bg: '#fbf2e7', border: '#d69754', badge: '#a36120', text: '#382210' },
  { bg: '#f4eef9', border: '#9c7bc4', badge: '#634091', text: '#281b3b' },
]

const KPI_ACCENTS = ['#2d5a9e', '#256e50', '#b8631f', '#7d4b7a']

const TRACK_COLORS: Record<string, string> = {
  baseline: '#94a3b8',
  对照组: '#94a3b8',
  基线: '#94a3b8',
}

function barColor(bar: BenchmarkBar, idx: number): string {
  if (bar.baseline) return '#94a3b8'
  const g = (bar.group || '').toLowerCase()
  if (TRACK_COLORS[g] || TRACK_COLORS[bar.group || '']) {
    return TRACK_COLORS[g] || TRACK_COLORS[bar.group || '']
  }
  if (bar.highlight === false) return '#94a3b8'
  const palette = ['#2d5a9e', '#2e7d63', '#c4712c', '#7c539e', '#b55666']
  if (bar.group) {
    let hash = 0
    for (let i = 0; i < bar.group.length; i++) hash = (hash * 31 + bar.group.charCodeAt(i)) | 0
    return palette[Math.abs(hash) % palette.length]
  }
  return palette[idx % palette.length]
}

interface McpDrawing {
  text_only?: boolean
  engine?: string
  svg?: string
  artifact_id?: string
  download_url?: string
  vsdx_download_url?: string
  pptx_download_url?: string
  svg_download_url?: string
  vsdx_filename?: string
  pptx_filename?: string
  svg_filename?: string
}

function artifactUrl(value: unknown): string | undefined {
  if (typeof value !== 'string' || !value.trim()) return
  try {
    const url = new URL(value, window.location.origin)
    if (url.origin === window.location.origin && /^\/api\/v1\/mcp\/artifacts\/[\w-]+$/.test(url.pathname)) {
      return url.pathname
    }
  } catch {
    return
  }
}

// Remote SVGs are registered by the API. For an inline-only response accept
// standalone drawing primitives, never active content or external references.
function inlineDrawingUrl(value: unknown) {
  if (typeof value !== 'string' || !value.trim() || value.length > 2_097_152) return
  const root = new window.DOMParser().parseFromString(value, 'image/svg+xml').documentElement
  if (root.localName !== 'svg' || root.ownerDocument.doctype) return
  const primitives = new Set(['svg', 'g', 'title', 'desc', 'defs', 'path', 'circle', 'rect', 'ellipse',
    'line', 'polygon', 'polyline', 'text', 'tspan', 'marker', 'linearGradient', 'radialGradient', 'stop'])
  for (const node of [root, ...Array.from(root.querySelectorAll('*'))]) {
    if (!primitives.has(node.localName) || (node.namespaceURI && node.namespaceURI !== 'http://www.w3.org/2000/svg')) return
    for (const attr of Array.from(node.attributes)) {
      if (/^(on|href$|style$|base$)/i.test(attr.localName) || /url\(\s*[^#]/i.test(attr.value)) return
    }
  }
  root.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
  return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new window.XMLSerializer().serializeToString(root))
}

export async function requestMcpDrawing(payload: Record<string, unknown>, en: boolean) {
  const response = await fetch('/api/v1/mcp/draw', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  const body = await response.json().catch(() => null)
  if (body?.text_only || body?.detail?.error === 'mcp_text_only') {
    throw new Error(en ? 'The drawing tool returned only text.' : '绘图工具仅返回了文字，未生成图形。')
  }
  if (!response.ok || body?.error || body?.isError) {
    const detail = body?.detail ?? body?.error
    const reason = typeof detail === 'string' ? detail : detail?.error || detail?.message
    const message = response.status === 409
      ? (en ? 'MCP manifest or server changed. Probe and approve it again.' : 'MCP 清单或服务配置已变化，请重新探测并批准清单。')
      : response.status === 403
        ? (en ? 'MCP access denied. Check manifest approval and permissions.' : 'MCP 拒绝绘图，请检查清单审批状态和调用权限。')
        : (en ? 'MCP drawing failed.' : 'MCP 绘图失败。')
    throw new Error(`HTTP ${response.status} · ${message}${reason ? ' (' + reason + ')' : ''}`)
  }
  const data: McpDrawing = body ?? {}
  const id = data.artifact_id
  const url = artifactUrl(data.download_url) ?? artifactUrl(data.svg_download_url) ??
    artifactUrl(data.pptx_download_url) ?? artifactUrl(data.vsdx_download_url) ??
    (typeof id === 'string' && /^[\w-]+$/.test(id) ? `/api/v1/mcp/artifacts/${id}` : undefined) ??
    inlineDrawingUrl(data.svg)
  if (!url) throw new Error(en ? 'MCP returned no downloadable artifact.' : 'MCP 未返回有效的下载地址或产物 ID，无法导出。')
  return {
    ...data,
    download_url: url,
    vsdx_download_url: artifactUrl(data.vsdx_download_url),
    pptx_download_url: artifactUrl(data.pptx_download_url),
    svg_download_url: artifactUrl(data.svg_download_url) ?? (url.startsWith('data:') ? url : undefined),
  }
}

async function triggerMcpExport(
  target: 'visio' | 'ppt',
  diagramKind: 'architecture' | 'flowchart' | 'kpi_dashboard',
  title: string,
  subtitle: string,
  spec: Record<string, unknown>,
  en: boolean
) {
  const data = await requestMcpDrawing({ target, diagram_kind: diagramKind, title, subtitle, spec }, en)
  const nativeUrl = target === 'ppt' ? data.pptx_download_url : data.vsdx_download_url
  const filename = nativeUrl
    ? (target === 'ppt' ? data.pptx_filename : data.vsdx_filename)
    : data.svg_download_url ? data.svg_filename : undefined
  const link = document.createElement('a')
  link.href = nativeUrl || data.svg_download_url || data.download_url
  link.download = filename || ''
  document.body.append(link)
  link.click()
  link.remove()
  return filename
}

export function ArchitectureDiagramBlock({
  spec,
  figureIndex,
}: {
  spec: DiagramSpec
  figureIndex?: number
}) {
  const locale = useLocale()
  const en = locale === 'en'
  const { notify } = useToast()
  const [busy, setBusy] = useState<'visio' | 'ppt' | null>(null)

  const isFlow = spec.kind === 'flowchart' || (!spec.layers?.length && Boolean(spec.nodes?.length))

  async function handleExport(target: 'visio' | 'ppt') {
    setBusy(target)
    try {
      playSound('ui.click')
      const filename = await triggerMcpExport(
        target,
        isFlow ? 'flowchart' : 'architecture',
        spec.title,
        spec.subtitle || '',
        isFlow
          ? { nodes: spec.nodes || [], edges: spec.edges || [] }
          : { layers: spec.layers || [], side_notes: spec.side_notes || [] },
        en
      )
      notify((en ? 'Diagram download requested' : '已请求下载图表') + (filename ? ' · ' + filename : ''), 'success')
    } catch (error) {
      notify(error instanceof Error ? error.message : (en ? 'Diagram export failed' : '图表导出失败'), 'error')
    } finally {
      setBusy(null)
    }
  }

  return (
    <figure className="pub-visual-figure pub-diagram-figure" data-pub-figure="diagram">
      <div className="pub-figure-toolbar" data-app-only>
        <span className="pub-figure-badge">
          {figureIndex ? `FIG. ${figureIndex}` : isFlow ? 'FLOWCHART' : 'ARCHITECTURE'}
        </span>
        <div className="pub-figure-mcp-actions">
          <button
            type="button"
            className="pub-mcp-mini-btn"
            disabled={busy !== null}
            onClick={() => void handleExport('visio')}
            title={en ? 'Send to Local Microsoft Visio MCP (.vsdx / .svg)' : '调用本地 Microsoft Visio MCP 绘制并下载可编辑 .vsdx / .svg'}
          >
            <Icon name="layers" size={12} />
            <span>{busy === 'visio' ? (en ? 'Drawing…' : '绘图中…') : 'Visio MCP'}</span>
          </button>
          <button
            type="button"
            className="pub-mcp-mini-btn"
            disabled={busy !== null}
            onClick={() => void handleExport('ppt')}
            title={en ? 'Export editable 16:9 slide via Local PowerPoint MCP (.pptx)' : '调用本地 PowerPoint MCP 导出可编辑 16:9 矢量页 (.pptx)'}
          >
            <Icon name="chart" size={12} />
            <span>{busy === 'ppt' ? (en ? 'Exporting…' : '导出中…') : 'PPT MCP'}</span>
          </button>
        </div>
      </div>

      <div className="pub-figure-head">
        <h4>{spec.title}</h4>
        {spec.subtitle && <p>{spec.subtitle}</p>}
      </div>

      {isFlow ? (
        <FlowchartCanvas nodes={spec.nodes || []} edges={spec.edges || []} />
      ) : (
        <div className={`pub-arch-stage ${spec.side_notes?.length ? 'has-sides' : ''}`}>
          {spec.side_notes?.[0] && (
            <div className="pub-arch-side-rail is-left" aria-hidden="true">
              <span className="pub-arch-side-arrow">↕</span>
              <span className="pub-arch-side-text">{spec.side_notes[0]}</span>
            </div>
          )}

          <div className="pub-arch-layers">
            {(spec.layers || []).map((layer, idx) => {
              const pal = ARCH_PALETTES[idx % ARCH_PALETTES.length]
              return (
                <div key={layer.name + idx} className="pub-arch-layer-wrap">
                  <div
                    className="pub-arch-layer"
                    style={{
                      background: pal.bg,
                      borderColor: pal.border,
                    }}
                  >
                    <div className="pub-arch-layer-head">
                      <span className="pub-arch-layer-pill" style={{ background: pal.badge }}>
                        {layer.name}
                      </span>
                      {layer.tag && (
                        <span className="pub-arch-layer-tag" style={{ color: pal.badge }}>
                          {layer.tag}
                        </span>
                      )}
                    </div>
                    <div
                      className="pub-arch-node-grid"
                      style={{
                        gridTemplateColumns: `repeat(${Math.min(4, Math.max(1, layer.nodes.length))}, minmax(0, 1fr))`,
                      }}
                    >
                      {layer.nodes.map((node, nIdx) => (
                        <div
                          key={node.title + nIdx}
                          className="pub-arch-node"
                          style={{ borderColor: pal.border, color: pal.text }}
                        >
                          <strong>{node.title}</strong>
                          {node.detail && <span>{node.detail}</span>}
                        </div>
                      ))}
                    </div>
                  </div>
                  {idx < (spec.layers?.length || 0) - 1 && (
                    <div className="pub-arch-connector" aria-hidden="true">
                      <svg width="24" height="18" viewBox="0 0 24 18" fill="none">
                        <path d="M12 1V14M12 14L7.5 9.5M12 14L16.5 9.5" stroke="#5b6f86" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                      </svg>
                    </div>
                  )}
                </div>
              )
            })}
          </div>

          {(spec.side_notes?.[1] || spec.side_notes?.[0]) && spec.side_notes?.length ? (
            <div className="pub-arch-side-rail is-right" aria-hidden="true">
              <span className="pub-arch-side-arrow">↕</span>
              <span className="pub-arch-side-text">{spec.side_notes[1] || spec.side_notes[0]}</span>
            </div>
          ) : null}
        </div>
      )}

      {spec.source_note && <figcaption className="pub-figure-source">{spec.source_note}</figcaption>}
    </figure>
  )
}

function FlowchartCanvas({ nodes, edges }: { nodes: FlowchartNode[]; edges: FlowchartEdge[] }) {
  const cols = Math.min(4, Math.max(2, nodes.length))
  const rows = Math.max(1, Math.ceil(nodes.length / cols))
  const cellW = 228
  const cellH = 104
  const padX = 28
  const padY = 24
  const width = padX * 2 + cols * cellW
  const height = padY * 2 + rows * cellH

  const pos = new Map<string, { x: number; y: number }>()
  nodes.forEach((n, idx) => {
    const r = Math.floor(idx / cols)
    const c = r % 2 === 0 ? idx % cols : cols - 1 - (idx % cols)
    pos.set(n.id, { x: padX + c * cellW + cellW / 2, y: padY + r * cellH + cellH / 2 })
  })

  const effectiveEdges: FlowchartEdge[] =
    edges.length > 0
      ? edges
      : nodes.slice(0, -1).map((n, i) => ({ source: n.id, target: nodes[i + 1].id }))

  const styleByKind: Record<string, { fill: string; stroke: string; rx: number }> = {
    start: { fill: '#e8f5ee', stroke: '#2f7c58', rx: 24 },
    end: { fill: '#fbeeee', stroke: '#bf4c4c', rx: 24 },
    decision: { fill: '#fef5e6', stroke: '#c77d1f', rx: 10 },
    data: { fill: '#f3ecf8', stroke: '#7b53ae', rx: 10 },
    process: { fill: '#eaf1fa', stroke: '#3b6cb7', rx: 10 },
  }

  return (
    <div className="pub-flow-svg-wrap">
      <svg viewBox={`0 0 ${width} ${height}`} width="100%" role="img" aria-label="Flowchart diagram">
        <defs>
          <marker id="pub-flow-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#4b6b8a" />
          </marker>
        </defs>
        {effectiveEdges.map((edge, idx) => {
          const s = pos.get(edge.source)
          const t = pos.get(edge.target)
          if (!s || !t) return null
          const dx = t.x - s.x
          const dy = t.y - s.y
          const horizontal = Math.abs(dx) >= Math.abs(dy)
          const x1 = horizontal ? s.x + (dx > 0 ? 86 : -86) : s.x
          const y1 = horizontal ? s.y : s.y + (dy > 0 ? 28 : -28)
          const x2 = horizontal ? t.x + (dx > 0 ? -90 : 90) : t.x
          const y2 = horizontal ? t.y : t.y + (dy > 0 ? -32 : 32)
          return (
            <g key={idx}>
              <line x1={x1} y1={y1} x2={x2} y2={y2} stroke="#4b6b8a" strokeWidth="1.6" markerEnd="url(#pub-flow-arrow)" />
              {edge.label && (
                <text x={(x1 + x2) / 2} y={(y1 + y2) / 2 - 5} textAnchor="middle" fontSize="10.5" fontWeight="600" fill="#4b6b8a">
                  {edge.label}
                </text>
              )}
            </g>
          )
        })}
        {nodes.map((node) => {
          const p = pos.get(node.id)
          if (!p) return null
          const st = styleByKind[node.kind || 'process'] || styleByKind.process
          return (
            <g key={node.id}>
              <rect x={p.x - 86} y={p.y - 27} width={172} height={54} rx={st.rx} fill={st.fill} stroke={st.stroke} strokeWidth="1.4" />
              <text x={p.x} y={node.detail ? p.y - 3 : p.y + 4} textAnchor="middle" fontSize="12.5" fontWeight="700" fill="#18202c">
                {node.label.slice(0, 18)}
              </text>
              {node.detail && (
                <text x={p.x} y={p.y + 14} textAnchor="middle" fontSize="10.5" fill="#526070">
                  {node.detail.slice(0, 22)}
                </text>
              )}
            </g>
          )
        })}
      </svg>
    </div>
  )
}

export function BenchmarkDashboardBlock({
  spec,
  figureIndex,
}: {
  spec: BenchmarkDashboardSpec
  figureIndex?: number
}) {
  const locale = useLocale()
  const en = locale === 'en'
  const { notify } = useToast()
  const [busy, setBusy] = useState(false)

  const bars = spec.bars || []
  const hasDecimals = bars.some((b) => !Number.isInteger(Number(b.value)))
  const maxVal = Math.max(spec.baseline ?? 0, ...bars.map((b) => Number(b.value) || 0), 1)
  const scaleMax = maxVal * 1.14
  const baselinePct = spec.baseline !== undefined ? Math.min(95, (spec.baseline / scaleMax) * 100) : null

  const secondaryBars = spec.secondary_bars || []
  const secMax = Math.max(...secondaryBars.map((b) => Number(b.value) || 0), 1)

  async function handleExportPpt() {
    setBusy(true)
    try {
      playSound('ui.click')
      const filename = await triggerMcpExport('ppt', 'kpi_dashboard', spec.title, spec.subtitle || '', {
        kpis: spec.kpis || [],
        bars: bars.map((b) => ({
          label: b.label,
          value: b.value,
          unit: b.unit || spec.unit || '',
          group: b.group || '',
        })),
        baseline: spec.baseline,
        source_note: spec.source_note || spec.note || '',
      }, en)
      notify((en ? 'KPI download requested' : '已请求下载 KPI 图表') + (filename ? ' · ' + filename : ''), 'success')
    } catch (error) {
      notify(error instanceof Error ? error.message : (en ? 'KPI export failed' : 'KPI 图表导出失败'), 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <figure className="pub-visual-figure pub-dashboard-figure" data-pub-figure="chart">
      <div className="pub-figure-toolbar" data-app-only>
        <span className="pub-figure-badge">{figureIndex ? `FIG. ${figureIndex} · BENCHMARK` : 'BENCHMARK DASHBOARD'}</span>
        <div className="pub-figure-mcp-actions">
          <button
            type="button"
            className="pub-mcp-mini-btn"
            disabled={busy}
            onClick={() => void handleExportPpt()}
          >
            <Icon name="chart" size={12} />
            <span>{busy ? (en ? 'Exporting…' : '导出中…') : en ? 'Export Slide (.pptx)' : 'PPT MCP 导出可编辑页'}</span>
          </button>
        </div>
      </div>

      <div className="pub-figure-head">
        <h4>{spec.title}</h4>
        {spec.subtitle && <p>{spec.subtitle}</p>}
      </div>

      {/* Top Row: KPI Highlight Tiles (modeled after user reference PDF p.6) */}
      {Boolean(spec.kpis?.length) && (
        <div
          className="pub-kpi-grid"
          style={{
            gridTemplateColumns: `repeat(${Math.min(4, spec.kpis!.length)}, minmax(0, 1fr))`,
          }}
        >
          {spec.kpis!.slice(0, 4).map((kpi, idx) => (
            <div key={kpi.label + idx} className="pub-kpi-tile">
              <strong className="tabular-nums" style={{ color: KPI_ACCENTS[idx % KPI_ACCENTS.length] }}>
                {kpi.value}
              </strong>
              <span className="pub-kpi-label">{kpi.label}</span>
              {kpi.sublabel && <em className="pub-kpi-sub">{kpi.sublabel}</em>}
            </div>
          ))}
        </div>
      )}

      {/* Middle Panel: Grouped Horizontal Benchmark Bars with Optional Baseline Line (PDF p.10) */}
      {bars.length > 0 && (
        <div className="pub-bars-panel">
          {(spec.chart_title || spec.direction_hint) && (
            <div className="pub-bars-panel-head">
              <strong>{spec.chart_title || (en ? 'Benchmark Comparison' : '实测基准对比')}</strong>
              {spec.direction_hint && <span>{spec.direction_hint}</span>}
            </div>
          )}

          <div className="pub-bars-canvas">
            {baselinePct !== null && (
              <div
                className="pub-baseline-guide"
                style={{ left: `calc(188px + (100% - 252px) * ${(baselinePct / 100).toFixed(4)})` }}
                aria-hidden="true"
              >
                <span>{spec.baseline_label || `${spec.baseline}${spec.unit || ''} 基线`}</span>
              </div>
            )}

            {bars.map((bar, idx) => {
              const pct = Math.max(4, Math.min(100, ((Number(bar.value) || 0) / scaleMax) * 100))
              const color = barColor(bar, idx)
              const unit = bar.unit ?? spec.unit ?? ''
              return (
                <div key={bar.label + idx} className={`pub-bar-row ${bar.baseline ? 'is-baseline' : ''}`}>
                  <div className="pub-bar-meta">
                    <span className="pub-bar-name">{bar.label}</span>
                    {bar.group && <em className="pub-bar-group">{bar.group}</em>}
                  </div>
                  <div className="pub-bar-track">
                    <div className="pub-bar-fill" style={{ width: `${pct}%`, background: color }} />
                  </div>
                  <strong className="pub-bar-value tabular-nums">
                    {hasDecimals ? Number(bar.value).toFixed(2) : Number(bar.value).toLocaleString()}
                    {unit}
                  </strong>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {/* Optional Secondary Vertical Metric Panel (modeled after PDF p.6 bottom charts) */}
      {secondaryBars.length > 0 && (
        <div className="pub-secondary-panel">
          {spec.secondary_title && <div className="pub-bars-panel-head"><strong>{spec.secondary_title}</strong></div>}
          <div className="pub-vbar-grid">
            {secondaryBars.map((sb, idx) => {
              const hPct = Math.max(12, Math.min(100, (sb.value / secMax) * 100))
              const unit = sb.unit ?? spec.secondary_unit ?? ''
              return (
                <div key={sb.label + idx} className="pub-vbar-col">
                  <strong className="pub-vbar-num tabular-nums">
                    {sb.value}
                    {unit}
                  </strong>
                  <div className="pub-vbar-track">
                    <div
                      className="pub-vbar-fill"
                      style={{
                        height: `${hPct}%`,
                        background: sb.highlight === false ? '#9aa6b5' : KPI_ACCENTS[idx % KPI_ACCENTS.length],
                      }}
                    />
                  </div>
                  <span className="pub-vbar-lbl">{sb.label}</span>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {spec.note && <div className="pub-dashboard-note">{spec.note}</div>}
      {spec.source_note && <figcaption className="pub-figure-source">{spec.source_note}</figcaption>}
    </figure>
  )
}

/** Try to parse a fenced `diagram` or `chart` JSON block cleanly without throwing. */
export function parseVisualBlock(language: string, code: string): {
  type: 'diagram' | 'chart'
  spec: DiagramSpec | BenchmarkDashboardSpec
} | null {
  const lang = language.toLowerCase()
  if (!['diagram', 'adrs-diagram', 'architecture', 'flowchart', 'chart', 'adrs-chart', 'benchmark', 'kpi'].includes(lang)) {
    return null
  }
  try {
    const parsed = JSON.parse(code)
    if (!parsed || typeof parsed !== 'object') return null
    if (lang === 'diagram' || lang === 'adrs-diagram' || lang === 'architecture' || lang === 'flowchart' || parsed.layers || parsed.nodes) {
      return { type: 'diagram', spec: parsed as DiagramSpec }
    }
    if (parsed.kpis || parsed.bars || parsed.secondary_bars) {
      return { type: 'chart', spec: parsed as BenchmarkDashboardSpec }
    }
    return null
  } catch {
    return null
  }
}

/** Render clean inline LaTeX-like expressions (e.g. O(\sqrt{T \log T})) into crisp typographic math without external CDN. */
export function formatMathInline(raw: string): string {
  return raw
    .replace(/\\mathcal\{([^}]+)\}/g, '$1')
    .replace(/\\sqrt\{([^}]+)\}/g, '√($1)')
    .replace(/\\frac\{([^}]+)\}\{([^}]+)\}/g, '($1)/($2)')
    .replace(/\\log/g, 'log')
    .replace(/\\ln/g, 'ln')
    .replace(/\\exp/g, 'exp')
    .replace(/\\times/g, '×')
    .replace(/\\cdot/g, '·')
    .replace(/\\le/g, '≤')
    .replace(/\\ge/g, '≥')
    .replace(/\\approx/g, '≈')
    .replace(/\\pm/g, '±')
    .replace(/\\infty/g, '∞')
    .replace(/\\alpha/g, 'α')
    .replace(/\\beta/g, 'β')
    .replace(/\\gamma/g, 'γ')
    .replace(/\\delta/g, 'δ')
    .replace(/\\epsilon/g, 'ε')
    .replace(/\\theta/g, 'θ')
    .replace(/\\lambda/g, 'λ')
    .replace(/\\mu/g, 'μ')
    .replace(/\\sigma/g, 'σ')
    .replace(/\\tau/g, 'τ')
    .replace(/\\omega/g, 'ω')
    .replace(/\\Omega/g, 'Ω')
    .replace(/\\Theta/g, 'Θ')
    .replace(/\^\{([^}]+)\}/g, '^($1)')
    .replace(/_\{([^}]+)\}/g, '_$1')
    .replace(/\\/g, '')
    .trim()
}
