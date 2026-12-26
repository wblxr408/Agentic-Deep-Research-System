import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { t, useLocale, uiMessage } from '../i18n'
import { Icon, Modal } from './Interface'
import { collectionRequest, jsonOptions, useCollectionAction } from './CollectionUI'
import { useToast } from './Toast'
import { requestMcpDrawing } from './ReportVisualBlocks'

export interface McpToolItem {
  name: string
  description?: string
}

export interface McpServerRecord {
  id: string
  slug: string
  name: string
  description: string
  category: 'drawing' | 'presentation' | 'research' | 'custom'
  transport: 'stdio' | 'http_sse'
  command: string
  args: string[]
  endpoint_url: string
  allow_local_loopback: boolean
  enabled: boolean
  trust_status: 'verified' | 'drifted' | 'unverified' | 'quarantined'
  tools: McpToolItem[]
  approved_tools_sha256?: string | null
  observed_tools_sha256?: string | null
  last_probe_status: string
  last_probe_at: string | null
  last_error: string
  is_builtin: boolean
}

function verified(server: McpServerRecord) {
  return server.trust_status === 'verified' && Boolean(server.approved_tools_sha256) &&
    server.approved_tools_sha256 === server.observed_tools_sha256 && server.last_probe_status === 'ok'
}

interface HostCapabilities {
  platform: string
  visio_com_available: boolean
  powerpoint_com_available: boolean
  python_pptx_available: boolean
  python_executable?: string
}

interface McpListResponse {
  capabilities: HostCapabilities
  items: McpServerRecord[]
}

const SAMPLE_ARCH_SPEC = {
  layers: [
    {
      name: '算法与表示层',
      tag: 'Algorithm & Representation',
      nodes: [
        { title: '动态稀疏注意力', detail: '长上下文 KV 压缩' },
        { title: '混合精度量化', detail: 'W4A8 / INT4 协同' },
        { title: '投机解码加速', detail: '草稿模型并行校验' },
      ],
    },
    {
      name: '系统与端边云调度层',
      tag: 'System & Edge-Cloud',
      nodes: [
        { title: 'Prefill/Decode 解耦', detail: '弹性 SLO 吞吐调度' },
        { title: '异构带宽感知卸载', detail: '端边云流水线协同' },
        { title: '自适应批处理引擎', detail: '毫秒级尾延迟控制' },
      ],
    },
    {
      name: '芯片与存算硬件层',
      tag: 'Silicon & CIM Hardware',
      nodes: [
        { title: 'SRAM/RRAM 存算阵列', detail: '高能效矩阵乘加' },
        { title: '3D 堆叠近存互联', detail: '突破访存墙瓶颈' },
        { title: '片上动态功耗管理', detail: '亚毫焦耳/Token 优化' },
      ],
    },
  ],
  side_notes: ['软硬协同设计（自顶向下编译映射）', '硬件感知反馈（自底向上精度约束）'],
}

export default function McpDrawingHub() {
  const locale = useLocale()
  const en = locale === 'en'
  const client = useQueryClient()
  const action = useCollectionAction()
  const { notify } = useToast()

  const [addOpen, setAddOpen] = useState(false)
  const [probingId, setProbingId] = useState<string | null>(null)
  const [approvingId, setApprovingId] = useState<string | null>(null)
  const [drawingId, setDrawingId] = useState<string | null>(null)
  const [previewArtifact, setPreviewArtifact] = useState<{
    title: string
    engine: string
    svg?: string
    download_url: string
    svg_download_url?: string
    vsdx_download_url?: string
    pptx_download_url?: string
  } | null>(null)

  const [form, setForm] = useState({
    name: '',
    description: '',
    category: 'drawing' as McpServerRecord['category'],
    transport: 'stdio' as 'stdio' | 'http_sse',
    command: 'python',
    argsText: '',
    endpoint_url: 'http://127.0.0.1:8765/mcp',
    allow_local_loopback: true,
  })

  const query = useQuery<McpListResponse>({
    queryKey: ['mcp-servers'],
    queryFn: ({ signal }) => collectionRequest('/api/v1/mcp/servers', { signal }),
  })

  const items = query.data?.items || []
  const caps = query.data?.capabilities
  const busy = Boolean(probingId || approvingId || drawingId || action.busy)

  const refresh = async () => {
    await client.invalidateQueries({ queryKey: ['mcp-servers'] })
  }

  async function handleProbe(server: McpServerRecord) {
    setProbingId(server.id)
    try {
      const res = (await collectionRequest(`/api/v1/mcp/servers/${server.id}/probe`, {
        method: 'POST',
      })) as { server: McpServerRecord; manifest_drift?: boolean }
      await refresh()
      notify(
        verified(res.server)
          ? (en ? 'Observed tools match the approved manifest.' : '探测清单与已批准清单一致。')
          : (en ? 'Review and approve the observed tools before drawing.' : '请核对探测到的工具并批准清单后再绘图。'),
        verified(res.server) ? 'success' : 'info'
      )
    } catch (err) {
      await refresh()
      notify(uiMessage((err as Error).message || '探测失败'), 'error')
    } finally {
      setProbingId(null)
    }
  }

  async function handleApprove(server: McpServerRecord) {
    const digest = server.observed_tools_sha256
    if (busy || !server.enabled || server.last_probe_status !== 'ok' || !digest) return
    setApprovingId(server.id)
    try {
      const params = new URLSearchParams({ observed_tools_sha256: digest })
      const approved = await collectionRequest(
        `/api/v1/mcp/servers/${encodeURIComponent(server.id)}/approve?${params}`, { method: 'POST' }
      ) as McpServerRecord
      if (!verified(approved) || approved.approved_tools_sha256 !== digest) throw new Error('mcp_current_probe_required')
      notify(en ? 'Tool manifest approved.' : '已批准当前工具清单。', 'success')
    } catch (error) {
      const reason = error instanceof Error ? error.message : ''
      notify((en ? 'Approval failed. Probe and review the manifest again.' : '批准失败，请重新探测并核对清单。') + ' ' + reason, 'error')
    } finally {
      await refresh()
      setApprovingId(null)
    }
  }

  async function handleQuickDraw(server: McpServerRecord) {
    if (busy || !server.enabled || !verified(server)) return
    setDrawingId(server.id)
    setPreviewArtifact(null)
    try {
      const isPpt = server.category === 'presentation' || server.slug.includes('ppt')
      const res = await requestMcpDrawing({
        target: isPpt ? 'ppt' : 'visio',
        server_id: server.id,
        diagram_kind: 'architecture',
        title: en ? 'Full-Stack LLM Inference Co-Design Architecture' : '大模型推理全栈软硬协同架构图',
        subtitle: en ? 'Generated via Local Desktop MCP Bridge' : '通过本地桌面绘图 MCP 实时生成',
        spec: SAMPLE_ARCH_SPEC,
      }, en)
      setPreviewArtifact({
        ...res,
        title: server.name,
        engine: res.engine || 'mcp',
      })
      notify(en ? 'Diagram available for download.' : '图表已生成，可下载。', 'success')
    } catch (err) {
      notify(err instanceof Error ? err.message : (en ? 'Drawing failed' : '绘图失败'), 'error')
      await refresh()
    } finally {
      setDrawingId(null)
    }
  }

  async function handleToggle(server: McpServerRecord) {
    await action.run(async () => {
      await collectionRequest(
        `/api/v1/mcp/servers/${server.id}`,
        jsonOptions({ enabled: !server.enabled }, 'PATCH')
      )
      await refresh()
    })
  }

  async function handleDelete(server: McpServerRecord) {
    await action.run(async () => {
      await collectionRequest(`/api/v1/mcp/servers/${server.id}`, { method: 'DELETE' })
      await refresh()
      notify(en ? `Removed ${server.name}` : `已移除 MCP「${server.name}」`, 'info')
    })
  }

  async function handleCreate() {
    if (!form.name.trim()) return
    await action.run(async () => {
      const args = form.argsText
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean)
      await collectionRequest(
        '/api/v1/mcp/servers',
        jsonOptions(
          {
            name: form.name.trim(),
            description: form.description.trim(),
            category: form.category,
            transport: form.transport,
            command: form.transport === 'stdio' ? form.command.trim() : '',
            args: form.transport === 'stdio' ? args : [],
            endpoint_url: form.transport === 'http_sse' ? form.endpoint_url.trim() : '',
            allow_local_loopback: form.allow_local_loopback,
            enabled: true,
          },
          'POST'
        )
      )
      setAddOpen(false)
      setForm({
        name: '',
        description: '',
        category: 'drawing',
        transport: 'stdio',
        command: 'python',
        argsText: '',
        endpoint_url: 'http://127.0.0.1:8765/mcp',
        allow_local_loopback: true,
      })
      await refresh()
      notify(en ? 'Custom MCP server added' : '已添加自定义 MCP 服务，可点击探测验证连接', 'success')
    })
  }

  function applyQuickPreset(preset: 'visio_http' | 'ppt_http' | 'drawio' | 'excalidraw') {
    if (preset === 'visio_http') {
      setForm({
        name: 'Visio 本地 HTTP 守护桥接',
        description: '连接本机 `visio_mcp_server.py --http 127.0.0.1:8765` 常驻绘图服务',
        category: 'drawing',
        transport: 'http_sse',
        command: '',
        argsText: '',
        endpoint_url: 'http://127.0.0.1:8765/mcp',
        allow_local_loopback: true,
      })
    } else if (preset === 'ppt_http') {
      setForm({
        name: 'PowerPoint 本地 HTTP 守护桥接',
        description: '连接本机 `ppt_mcp_server.py --http 127.0.0.1:8766` 常驻幻灯片绘图服务',
        category: 'presentation',
        transport: 'http_sse',
        command: '',
        argsText: '',
        endpoint_url: 'http://127.0.0.1:8766/mcp',
        allow_local_loopback: true,
      })
    } else if (preset === 'drawio') {
      setForm({
        name: 'Draw.io / Diagrams.net MCP',
        description: '通过本地 npx 启动 Draw.io MCP，用于绘制工程拓扑与泳道流程图',
        category: 'drawing',
        transport: 'stdio',
        command: 'npx',
        argsText: '-y\n@drawio/mcp-server',
        endpoint_url: '',
        allow_local_loopback: true,
      })
    } else {
      setForm({
        name: 'Excalidraw 手绘架构 MCP',
        description: '本地手绘风格系统架构图与技术路线图 MCP 服务',
        category: 'drawing',
        transport: 'stdio',
        command: 'npx',
        argsText: '-y\n@excalidraw/mcp-server',
        endpoint_url: '',
        allow_local_loopback: true,
      })
    }
    setAddOpen(true)
  }

  return (
    <div className="mcp-hub-root">
      {/* Local Windows Desktop Capability Strip */}
      <div className="mcp-host-strip">
        <div className="mcp-host-strip-main">
          <strong>{en ? 'Local Desktop Drawing & Custom MCP Bridge' : '本地桌面绘图与自定义 MCP 桥接中心'}</strong>
          <p>
            {en
              ? 'Connect local Microsoft Visio (.vsdx) and PowerPoint (.pptx) MCP bridges to render editable flowcharts, architecture layers, and KPI dashboards directly from reports — or register any custom stdio/HTTP MCP server.'
              : '直连本机 Microsoft Visio（.vsdx）与 PowerPoint（.pptx）绘图 MCP，直接在报告中绘制可二次编辑的架构图、流程图与 KPI 仪表盘；也支持自由添加 Draw.io、Excalidraw 或任意自研 stdio / HTTP MCP。'}
          </p>
        </div>
        <div className="mcp-host-badges">
          <span className={`mcp-cap-pill ${caps?.visio_com_available ? 'is-ready' : 'is-fallback'}`}>
            <i />
            {caps?.visio_com_available
              ? en
                ? 'Visio COM Ready'
                : 'Visio COM 已就绪'
              : en
                ? 'Visio: Vector SVG Mode'
                : 'Visio：矢量 SVG 兼容模式'}
          </span>
          <span className={`mcp-cap-pill ${caps?.python_pptx_available || caps?.powerpoint_com_available ? 'is-ready' : 'is-fallback'}`}>
            <i />
            {caps?.python_pptx_available
              ? en
                ? 'PowerPoint (.pptx) Ready'
                : 'PowerPoint (.pptx) 可编辑就绪'
              : en
                ? 'PPTX Engine Pending'
                : 'PPTX 引擎待安装'}
          </span>
          <button
            type="button"
            className="btn-primary"
            onClick={() => {
              action.setError('')
              setAddOpen(true)
            }}
          >
            <Icon name="plus" size={15} />
            <span>{en ? 'Add Custom MCP' : '添加自定义 MCP'}</span>
          </button>
        </div>
      </div>

      {/* 1-Click Quick Templates */}
      <div className="mcp-quick-presets">
        <span className="mcp-quick-label">{en ? 'Quick Templates:' : '快速接入模板：'}</span>
        <button type="button" className="mcp-preset-chip" onClick={() => applyQuickPreset('visio_http')}>
          + Visio HTTP 守护桥接
        </button>
        <button type="button" className="mcp-preset-chip" onClick={() => applyQuickPreset('ppt_http')}>
          + PowerPoint HTTP 守护桥接
        </button>
        <button type="button" className="mcp-preset-chip" onClick={() => applyQuickPreset('drawio')}>
          + Draw.io MCP
        </button>
        <button type="button" className="mcp-preset-chip" onClick={() => applyQuickPreset('excalidraw')}>
          + Excalidraw MCP
        </button>
      </div>

      {/* Server Cards Grid */}
      {query.isPending ? (
        <p className="collection-results">{en ? 'Loading MCP bridges…' : '正在加载绘图 MCP 配置…'}</p>
      ) : (
        <div className="mcp-server-grid">
          {items.map((server) => (
            <article key={server.id} className={`mcp-server-card ${server.enabled ? '' : 'is-disabled'}`}>
              <header className="mcp-server-head">
                <div className="mcp-server-title-wrap">
                  <span className={`mcp-cat-badge is-${server.category}`}>
                    {server.category === 'presentation'
                      ? 'PPTX'
                      : server.category === 'drawing'
                        ? 'VISIO / SVG'
                        : server.category.toUpperCase()}
                  </span>
                  <h3>{server.name}</h3>
                </div>
                <span className={`mcp-trust-pill is-${verified(server) ? 'verified' : ['drifted', 'quarantined'].includes(server.trust_status) ? 'drift' : 'pending'}`}>
                  {server.trust_status === 'quarantined'
                    ? (en ? 'Quarantined' : '已隔离')
                    : server.trust_status === 'drifted'
                    ? (en ? 'Manifest drift · reapprove' : '清单已变更 · 待重新批准')
                    : verified(server)
                      ? (en ? 'ETDI verified' : 'ETDI 清单已核对')
                      : (en ? 'Unverified' : '清单未验证')}
                </span>
              </header>

              <p className="mcp-server-desc">{server.description}</p>

              <div className="mcp-server-meta">
                <code>
                  {server.transport === 'stdio'
                    ? `stdio · ${server.command.split(/[\\/]/).pop()} ${(server.args || []).map((a) => a.split(/[\\/]/).pop()).join(' ')}`
                    : `http · ${server.endpoint_url}`}
                </code>
              </div>
              <div style={{ fontSize: 12, overflowWrap: 'anywhere' }}>
                <div>{en ? 'Approved SHA-256' : '已批准 SHA-256'} · <code>{server.approved_tools_sha256 || '—'}</code></div>
                <div>{en ? 'Observed SHA-256' : '本次探测 SHA-256'} · <code>{server.observed_tools_sha256 || '—'}</code></div>
              </div>

              {server.tools.length > 0 && (
                <div className="mcp-tool-chips">
                  {server.tools.map((tool) => (
                    <span key={tool.name} className="mcp-tool-chip" title={tool.description}>
                      {tool.name}
                    </span>
                  ))}
                </div>
              )}

              {server.last_error && (
                <p className="mcp-server-error" role="alert">
                  {server.last_error}
                </p>
              )}

              {server.tools.length > 0 && (
                <details>
                  <summary>{en ? 'Review observed tool definitions' : '查看探测到的工具定义与参数'}</summary>
                  <pre style={{ maxHeight: 240, overflow: 'auto', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
                    {JSON.stringify(server.tools, null, 2)}
                  </pre>
                </details>
              )}
              <footer className="mcp-server-footer">
                <div className="mcp-server-actions">
                  <button
                    type="button"
                    className="btn-ghost"
                    disabled={busy || server.trust_status === 'quarantined'}
                    onClick={() => void handleProbe(server)}
                  >
                    <Icon name="search" size={14} />
                    <span>{probingId === server.id ? (en ? 'Probing…' : '探测中…') : en ? 'Probe Tools' : '探测工具'}</span>
                  </button>
                  {server.trust_status !== 'quarantined' && !verified(server) && (
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busy || !server.enabled || server.last_probe_status !== 'ok' || !server.observed_tools_sha256}
                      onClick={() => void handleApprove(server)}
                    >
                      {approvingId === server.id ? (en ? 'Approving…' : '批准中…') : (en ? 'Approve manifest' : '批准清单')}
                    </button>
                  )}
                  {(server.category === 'drawing' || server.category === 'presentation') && (
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busy || !server.enabled || !verified(server)}
                      onClick={() => void handleQuickDraw(server)}
                    >
                      <Icon name="chart" size={14} />
                      <span>{drawingId === server.id ? (en ? 'Drawing…' : '绘图中…') : en ? 'Test Draw' : '试画架构图'}</span>
                    </button>
                  )}
                </div>
                <div className="mcp-server-toggles">
                  <button
                    type="button"
                    role="switch"
                    disabled={busy || server.trust_status === 'quarantined'}
                    aria-checked={server.enabled}
                    className="collection-switch"
                    onClick={() => void handleToggle(server)}
                  >
                    <span />
                    {server.enabled ? t('已启用') : t('已停用')}
                  </button>
                  {!server.is_builtin && (
                    <button
                      type="button"
                      className="btn-ghost collection-danger"
                      onClick={() => void handleDelete(server)}
                    >
                      {en ? 'Remove' : '移除'}
                    </button>
                  )}
                </div>
              </footer>
            </article>
          ))}
        </div>
      )}

      {/* Live Generated Diagram Preview Drawer/Card */}
      {previewArtifact && (
        <section className="mcp-preview-panel">
          <div className="mcp-preview-head">
            <div>
              <strong>{previewArtifact.title} · {en ? 'Live MCP Output' : '本地 MCP 实时绘图产物'}</strong>
              <span className="mcp-engine-tag">{previewArtifact.engine}</span>
            </div>
            <div className="mcp-preview-links">
              {!previewArtifact.vsdx_download_url && !previewArtifact.pptx_download_url && !previewArtifact.svg_download_url && (
                <a className="btn-primary" href={previewArtifact.download_url} download>
                  {en ? 'Download diagram' : '下载图表'}
                </a>
              )}
              {previewArtifact.vsdx_download_url && (
                <a className="btn-primary" href={previewArtifact.vsdx_download_url} download>
                  {en ? 'Download .vsdx (Visio)' : '下载可编辑 Visio (.vsdx)'}
                </a>
              )}
              {previewArtifact.pptx_download_url && (
                <a className="btn-primary" href={previewArtifact.pptx_download_url} download>
                  {en ? 'Download .pptx (PowerPoint)' : '下载可编辑 PPT (.pptx)'}
                </a>
              )}
              {previewArtifact.svg_download_url && (
                <a className="btn-secondary" href={previewArtifact.svg_download_url} download>
                  {en ? 'Download .svg' : '下载矢量 SVG'}
                </a>
              )}
              <button type="button" className="btn-ghost" onClick={() => setPreviewArtifact(null)}>
                {en ? 'Close' : '收起'}
              </button>
            </div>
          </div>
          {previewArtifact.svg && (
            <div className="mcp-preview-svg">
              <img
                src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(previewArtifact.svg)}`}
                alt={previewArtifact.title}
                style={{ maxWidth: '100%', height: 'auto' }}
              />
            </div>
          )}
        </section>
      )}

      {/* Add Custom MCP Modal */}
      <Modal
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title={en ? 'Register Local or Custom MCP Server' : '添加本地 / 自定义绘图与研究 MCP'}
        wide
      >
        <div className="collection-dialog collection-form">
          <label className="collection-field">
            {en ? 'Server Name' : 'MCP 名称'}
            <input
              value={form.name}
              placeholder={en ? 'e.g. Local Visio Studio / Draw.io MCP' : '例如：本地 Visio 绘图服务 / Draw.io MCP'}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />
          </label>
          <label className="collection-field">
            {en ? 'Description' : '用途说明'}
            <input
              value={form.description}
              placeholder={en ? 'Flowcharts, system architecture diagrams, editable slides…' : '用于绘制系统架构图、泳道流程图或导出可编辑幻灯片'}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
            />
          </label>
          <div className="mcp-form-row">
            <label className="collection-field">
              {en ? 'Category' : '工具类型'}
              <select
                value={form.category}
                onChange={(e) => setForm({ ...form, category: e.target.value as McpServerRecord['category'] })}
              >
                <option value="drawing">{en ? 'Diagramming (Visio / Draw.io / SVG)' : '架构与流程图（Visio / Draw.io）'}</option>
                <option value="presentation">{en ? 'Slides (PowerPoint / PPTX)' : '幻灯与图表（PowerPoint / PPTX）'}</option>
                <option value="research">{en ? 'Research & Data Source' : '研究与数据源'}</option>
                <option value="custom">{en ? 'Custom Tool' : '其他自定义工具'}</option>
              </select>
            </label>
            <label className="collection-field">
              {en ? 'Transport' : '通信协议'}
              <select
                value={form.transport}
                onChange={(e) => setForm({ ...form, transport: e.target.value as 'stdio' | 'http_sse' })}
              >
                <option value="stdio">{en ? 'Local Stdio Process' : '本地进程 (Stdio)'}</option>
                <option value="http_sse">{en ? 'HTTP / Local Bridge' : 'HTTP / 本地守护桥接'}</option>
              </select>
            </label>
          </div>

          {form.transport === 'stdio' ? (
            <>
              <label className="collection-field">
                {en ? 'Executable (python / node / npx / uvx)' : '可执行命令（支持 python / node / npx / uvx）'}
                <input
                  value={form.command}
                  placeholder="python 或 npx"
                  onChange={(e) => setForm({ ...form, command: e.target.value })}
                />
              </label>
              <label className="collection-field">
                {en ? 'Arguments (one per line)' : '启动参数（每行一个参数）'}
                <textarea
                  rows={3}
                  value={form.argsText}
                  placeholder={'mcp_bridges/visio_mcp_server.py'}
                  onChange={(e) => setForm({ ...form, argsText: e.target.value })}
                />
              </label>
            </>
          ) : (
            <>
              <label className="collection-field">
                {en ? 'MCP JSON-RPC Endpoint URL' : 'MCP 服务地址（HTTPS 或本机回环）'}
                <input
                  value={form.endpoint_url}
                  placeholder="http://127.0.0.1:8765/mcp"
                  onChange={(e) => setForm({ ...form, endpoint_url: e.target.value })}
                />
              </label>
              <label className="mcp-checkbox-row">
                <input
                  type="checkbox"
                  checked={form.allow_local_loopback}
                  onChange={(e) => setForm({ ...form, allow_local_loopback: e.target.checked })}
                />
                <span>
                  {en
                    ? 'Explicitly allow local loopback (127.0.0.1 / localhost) for desktop Visio/PPT bridges'
                    : '显式允许本机回环地址（127.0.0.1 / localhost）连接桌面 Visio / PPT 桥接服务'}
                </span>
              </label>
            </>
          )}

          {action.error && <p role="alert" className="collection-danger">{uiMessage(action.error)}</p>}
          <div className="mcp-modal-foot">
            <button type="button" className="btn-ghost" onClick={() => setAddOpen(false)}>
              {t('取消')}
            </button>
            <button
              type="button"
              className="btn-primary"
              disabled={action.busy || !form.name.trim()}
              onClick={() => void handleCreate()}
            >
              {en ? 'Save MCP Server' : '保存并接入'}
            </button>
          </div>
        </div>
      </Modal>
    </div>
  )
}
