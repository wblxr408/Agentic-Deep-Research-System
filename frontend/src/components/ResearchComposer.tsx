import { useLocale, t } from '../i18n'
import { createContext, useContext, useImperativeHandle, useLayoutEffect, useRef, useState } from 'react'
import type { DragEvent, RefObject, KeyboardEvent, MouseEvent, ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { QuickResolveScaleContext, UnderstandingSummary } from './QueryUnderstandingPanel'
import type { UnderstandingSnapshot } from './QueryUnderstandingPanel'
import { Icon, Modal, TraceLoader } from './Interface'
import { ConfirmDialog } from './ConfirmDialog'
import ResearchOptionsEditor from './ResearchOptionsEditor'
import type { ChoiceSection } from './ResearchOptionsEditor'
import type { ResearchSetup } from './researchSetup'
import { setupSummary } from './researchSetup'
import '../research-choices.css'
import ResearchBudgetPicker, { validLimits } from './ResearchBudgetPicker'
import ResearchScopeRibbon, { applyScopeTier, type ScopeTierKey } from './ResearchScopeRibbon'
import ResearchMissionRail from './ResearchMissionRail'
import ResearchMissionSandbox from './ResearchMissionSandbox'
import { ShowcaseReportModal } from './ShowcaseAndSharedViews'
import { useToast } from './Toast'
import { playSound } from '../lib/soundscape'

export type ResolveScale = (patch: string, tier?: ScopeTierKey) => void
export const RestartScaleContext = createContext<React.Ref<ResolveScale> | null>(null)

interface Props {
  value: ResearchSetup
  onChange: (value: ResearchSetup) => void
  onStart: () => void
  onPreview: () => void
  onBack?: () => void
  onOpenHistory?: () => void
  onNavigate?: (view: 'settings' | 'documents') => void
  onSelectSession?: (sessionId: string) => void
  inputRef: RefObject<HTMLTextAreaElement>
  onKeyDown?: (event: KeyboardEvent<HTMLTextAreaElement>) => void
  busy: boolean
  starting: boolean
  understanding: UnderstandingSnapshot | null
  previewCurrent: boolean
  error?: string
  skills: Array<{
    id: string
    name: string
    enabled: boolean
    stages?: string[]
    agent_hints?: Record<string, string | null>
  }>
  restart?: boolean
  draftRestored?: boolean
  preferences?: ReactNode
}

interface StarterScenario {
  label: string
  tag: string
  tier: ScopeTierKey
  query: string
}

const STARTER_SCENARIOS_ZH: readonly StarterScenario[] = [
  {
    label: '百源全网深潜 · 2026 Agentic 架构',
    tag: 'DEEP WEB',
    tier: 'deep_web',
    query: '大规模全网调研 2025–2026 多智能体深度研究系统（Deep Research Agents）的广域扫源架构、评测基准与核心瓶颈，搜 200 个网页并精读代表技术报告',
  },
  {
    label: '小规模摸底 · 清华 LLM 推理 3–5 篇',
    tag: 'PILOT',
    tier: 'pilot',
    query: '先小规模摸底清华大学近年 LLM 推理系统优化代表论文（如 DistServe / dLoRA），只看 3–5 篇高引代表作并提炼核心结论',
  },
  {
    label: '深度全景 · 向量检索基准对比',
    tag: 'PANORAMIC',
    tier: 'comprehensive',
    query: '深度全景对比分析主流向量数据库与混合检索架构（BM25 + Dense + Late Interaction）在百万级文档 RAG 场景下的延迟、召回与运维成本',
  },
]

const STARTER_SCENARIOS_EN: readonly StarterScenario[] = [
  {
    label: '100+ Deep Web · 2026 Agentic Architectures',
    tag: 'DEEP WEB',
    tier: 'deep_web',
    query: 'Conduct a Google Deep Research style survey of 200+ webpages on 2025-2026 multi-agent deep research systems, wide-web orchestration, and verification benchmarks',
  },
  {
    label: 'Quick Pilot · Tsinghua LLM Serving (3-5 papers)',
    tag: 'PILOT',
    tier: 'pilot',
    query: 'Quick small-scale pilot scan of 3-5 representative Tsinghua LLM inference serving papers (DistServe, dLoRA) with key architectural takeaways',
  },
  {
    label: 'Panoramic · Hybrid RAG & Vector DB Benchmarks',
    tag: 'PANORAMIC',
    tier: 'comprehensive',
    query: 'Comprehensive panoramic benchmark comparison of hybrid retrieval (BM25 + Dense + Rerank) and vector databases for million-scale RAG latency and recall',
  },
]

export default function ResearchComposer(p: Props) {
  const locale = useLocale()
  const en = locale === 'en'
  const queryClient = useQueryClient()
  const { notify } = useToast()
  const [editing, setEditing] = useState<ResearchSetup | null>(null)
  const [initialEditingJson, setInitialEditingJson] = useState('')
  const [confirmDiscard, setConfirmDiscard] = useState(false)
  const [section, setSection] = useState<ChoiceSection>('focus')
  const [hoveredTier, setHoveredTier] = useState<ScopeTierKey | null>(null)
  const [showcaseOpen, setShowcaseOpen] = useState(false)
  const [draggingFiles, setDraggingFiles] = useState(false)
  const [uploadingFiles, setUploadingFiles] = useState(false)
  const [attachedFiles, setAttachedFiles] = useState<Array<{ id: string; name: string }>>([])
  const [attachedUrls, setAttachedUrls] = useState<string[]>([])
  const [urlQuickOpen, setUrlQuickOpen] = useState(false)
  const [quickUrlText, setQuickUrlText] = useState('')
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const previewButton = useRef<HTMLButtonElement | null>(null)
  const plan = useRef<HTMLElement>(null)
  const failure = useRef<HTMLParagraphElement>(null)

  const { data: llmReadyStatus } = useQuery<{ is_configured?: boolean; provider?: string; model?: string } | null>({
    queryKey: ['studio-rail-llm-status'],
    queryFn: async () => {
      const res = await fetch('/api/v1/config/llm')
      return res.ok ? ((await res.json()) as { is_configured?: boolean; provider?: string; model?: string }) : null
    },
    staleTime: 30_000,
  })

  async function uploadInlineFiles(fileList: FileList | File[]) {
    const files = Array.from(fileList).filter((f) => /\.(pdf|docx|txt|md|json)$/i.test(f.name))
    if (!files.length) {
      notify(en ? 'Supported formats: PDF, Word (.docx), TXT, Markdown, JSON' : '仅支持直接拖入 PDF、Word (.docx)、TXT、Markdown 或 JSON 文件', 'info')
      return
    }
    setUploadingFiles(true)
    const added: Array<{ id: string; name: string }> = []
    try {
      for (const file of files.slice(0, 6)) {
        const form = new FormData()
        form.append('file', file)
        form.append('name', file.name)
        form.append('group_name', en ? 'Quick Attachments' : '快捷附件')
        form.append('chunk_size', '500')
        form.append('chunk_overlap', '80')
        form.append('allow_ocr', 'false')
        form.append('retention_policy_json', JSON.stringify({ reuse_scope: 'owner' }))
        const res = await fetch('/api/v1/documents/upload', { method: 'POST', body: form })
        if (res.ok) {
          const body = (await res.json().catch(() => ({}))) as { source_id?: string }
          added.push({ id: body.source_id || `${Date.now()}-${file.name}`, name: file.name })
        }
      }
      if (added.length) {
        setAttachedFiles((prev) => [...prev, ...added])
        if (!p.value.useInternal) {
          p.onChange({ ...p.value, useInternal: true })
        }
        void queryClient.invalidateQueries({ queryKey: ['document-sources'] })
        playSound('card.snap')
        notify(
          en ? `Mounted ${added.length} file(s) directly to this research` : `已直接解析并挂载 ${added.length} 份附件到本次研究`,
          'success'
        )
      } else {
        notify(en ? 'Upload failed — check login or file size' : '上传未成功，请检查文件格式或稍后重试', 'error')
      }
    } finally {
      setUploadingFiles(false)
    }
  }

  const handleBoxDragOver = (event: DragEvent<HTMLDivElement>) => {
    if (event.dataTransfer.types.includes('Files')) {
      event.preventDefault()
      setDraggingFiles(true)
    }
  }

  const handleBoxDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    setDraggingFiles(false)
    if (p.starting || !event.dataTransfer.files?.length) return
    void uploadInlineFiles(event.dataTransfer.files)
  }

  const handleAddQuickUrl = () => {
    const raw = quickUrlText.trim()
    if (!/^https?:\/\//i.test(raw)) {
      notify(en ? 'Please enter a valid http(s) URL' : '请输入以 http:// 或 https:// 开头的完整网址', 'info')
      return
    }
    if (!attachedUrls.includes(raw)) {
      const nextList = [...attachedUrls, raw]
      setAttachedUrls(nextList)
      const existing = p.value.queryDraft.constraints.trim()
      const line = `优先参考网页: ${raw}`
      const nextConstraints = existing.includes(raw) ? existing : (existing ? `${existing}\n${line}` : line)
      p.onChange({ ...p.value, queryDraft: { ...p.value.queryDraft, constraints: nextConstraints } })
    }
    setQuickUrlText('')
    setUrlQuickOpen(false)
    playSound('ui.click')
    notify(en ? 'Added webpage to seed sources' : '已将该网页加入优先参考来源', 'success')
  }

  function preview(event?: MouseEvent<HTMLButtonElement>) {
    if (event) {
      // Some browsers leave focus in the text field on a pointer click.
      event.currentTarget.focus({ preventScroll: true })
      previewButton.current = event.currentTarget
    }
    playSound('ui.click')
    p.onPreview()
  }

  useLayoutEffect(() => {
    const trigger = previewButton.current
    if (!trigger || p.busy) return
    const outcome = failure.current ?? plan.current
    if (!outcome) return
    previewButton.current = null
    if (document.activeElement !== trigger && document.activeElement !== document.body) return
    outcome.focus({ preventScroll: true })
    outcome.scrollIntoView?.({ block: 'nearest', behavior: 'instant' })
  }, [p.busy, p.understanding, p.previewCurrent, p.error])

  const summary = setupSummary(p.value)
  const trimmedLen = p.value.query.trim().length
  const cannotSubmit =
    p.busy ||
    trimmedLen < 5 ||
    !!(p.value.budgetLimits && !validLimits(p.value.budgetLimits))

  // Preview only after the parent has committed the new request and its key.
  const pendingPreview = useRef<ResearchSetup['queryDraft'] | null>(null)
  function applyAndPreview(next: ResearchSetup) {
    if (p.busy) return
    pendingPreview.current = next.queryDraft
    p.onChange(next)
  }
  useLayoutEffect(() => {
    if (!pendingPreview.current) return
    const matches = pendingPreview.current === p.value.queryDraft
    pendingPreview.current = null
    if (matches && !cannotSubmit) p.onPreview()
  }, [p.value.queryDraft, cannotSubmit, p.onPreview])

  function onQuickResolveScale(patch: string, tier?: ScopeTierKey) {
    const next = tier ? applyScopeTier(p.value, tier) : p.value
    const previous = next.queryDraft.constraints
    const constraints = previous.split('\n').includes(patch) ? previous : [previous, patch].filter(Boolean).join('\n')
    if (constraints.length > 1500) {
      notify(en ? 'Shorten the constraints to 1,500 characters.' : '请先将补充约束缩短到 1500 字以内。', 'error')
      return
    }
    applyAndPreview({ ...next, queryDraft: { ...next.queryDraft, constraints } })
  }
  const restartScale = useContext(RestartScaleContext)
  useImperativeHandle(p.restart ? restartScale : null, () => onQuickResolveScale)

  const resolution = p.previewCurrent && !p.restart ? p.understanding?.delivery_resolution : null
  const open = (next: ChoiceSection) => {
    if (p.starting) return
    playSound('ui.modalOpen')
    const cloned = structuredClone(p.value)
    if (resolution && p.understanding) {
      cloned.outputLength = resolution.output_length
      cloned.queryDraft.formats = [...p.understanding.delivery.formats]
      cloned.queryDraft.outputKind = p.understanding.delivery.output_kind || cloned.queryDraft.outputKind
    }
    setSection(next)
    setInitialEditingJson(JSON.stringify(cloned))
    setEditing(cloned)
  }

  const requestCloseOptions = () => {
    if (editing && JSON.stringify(editing) !== initialEditingJson) {
      setConfirmDiscard(true)
    } else {
      setEditing(null)
    }
  }

  const scenarios = en ? STARTER_SCENARIOS_EN : STARTER_SCENARIOS_ZH

  const applyStarterScenario = (scenario: StarterScenario, idx: number) => {
    if (p.starting) return
    playSound('scope.select', { pitchIndex: idx })
    const tiered = applyScopeTier({ ...p.value, query: scenario.query }, scenario.tier)
    p.onChange(tiered)
    p.inputRef.current?.focus()
  }

  const composerModals = (
    <>
      <Modal open={!!editing} onClose={requestCloseOptions} title={t('这次怎样研究')} wide>
        {editing && (
          <ResearchOptionsEditor
            key={section}
            initial={section}
            value={editing}
            onChange={(next) => {
              if (next.deliveryExplicitFields) {
                const fields = new Set(next.deliveryExplicitFields)
                if (next.outputLength !== editing.outputLength) fields.add('output_length')
                if (JSON.stringify(next.channels) !== JSON.stringify(editing.channels)) fields.add('channels')
                setEditing({ ...next, deliveryExplicitFields: Array.from(fields) })
              } else setEditing(next)
            }}
            skills={p.skills}
            onCancel={requestCloseOptions}
            onApply={() => {
              const manual = editing.deliveryExplicitFields
              if (resolution && manual) {
                const draft = { ...editing.queryDraft }
                if (!manual.includes('formats')) draft.formats = p.value.queryDraft.formats
                if (!manual.includes('output_kind')) draft.outputKind = p.value.queryDraft.outputKind
                p.onChange({
                  ...editing,
                  queryDraft: draft,
                  outputLength: manual.includes('output_length') ? editing.outputLength : p.value.outputLength,
                })
              } else p.onChange(editing)
              setEditing(null)
            }}
          />
        )}
      </Modal>

      <ConfirmDialog
        open={confirmDiscard}
        title={t('有未保存的选项修改，确认放弃？')}
        message={t('当前配置表单存在未应用的改动，关闭后将不会生效。')}
        confirmLabel={t('放弃更改')}
        cancelLabel={t('继续编辑')}
        danger
        onConfirm={() => {
          setConfirmDiscard(false)
          setEditing(null)
        }}
        onCancel={() => setConfirmDiscard(false)}
      />
    </>
  )

  // Compact single-column restart variant (embedded inside ResearchConfigurationEditor)
  if (p.restart) {
    return (
      <div className="research-composer research-composer--restart">
        {p.onBack && (
          <button className="composer-back" type="button" onClick={p.onBack}>
            <Icon name="back" size={16} />
            <span>{t('首页')}</span>
          </button>
        )}
        <div className="composer-heading">
          <h1>{t('重新安排这项研究')}</h1>
        </div>
        <div className="question-box" data-cindy-spot="">
          <label className="sr-only" htmlFor="restart-question">
            {t('研究问题')}
          </label>
          <textarea
            id="restart-question"
            ref={p.inputRef}
            disabled={p.starting}
            value={p.value.query}
            onChange={(event) => p.onChange({ ...p.value, query: event.target.value })}
            onKeyDown={p.onKeyDown}
            placeholder={t('写下你想弄清楚的问题。')}
            rows={4}
          />
          <div className="question-actions">
            <button type="button" className="composer-config" disabled={p.starting} onClick={() => open('focus')}>
              <Icon name="settings" size={15} />
              <span>{t('研究选项')}</span>
            </button>
            <div className="question-submit">
              <button type="button" className="btn-secondary" disabled={cannotSubmit} onClick={preview}>
                {p.busy && !p.starting ? t('预览中…') : t('预览计划')}
              </button>
              <button
                type="button"
                className="btn-primary"
                disabled={cannotSubmit || !p.previewCurrent || !p.understanding?.ready}
                onClick={() => {
                  playSound('research.start')
                  p.onStart()
                }}
              >
                {p.starting ? <TraceLoader /> : <Icon name="arrow" size={16} />}
                <span>{t('创建新研究')}</span>
              </button>
            </div>
          </div>
        </div>
        <ResearchScopeRibbon
          value={p.value}
          onChange={p.onChange}
          understanding={p.understanding}
          previewCurrent={p.previewCurrent}
          disabled={p.starting}
          onOpenAdvanced={(sec) => open(sec || 'focus')}
          onApplyAndPreview={applyAndPreview}
        />
        {p.error && (
          <p ref={failure} tabIndex={-1} role="alert" className="composer-error" style={{ marginTop: 14 }}>
            {p.error}
          </p>
        )}
        {p.understanding && p.previewCurrent && (
          <div className="composer-preview cindy-view-enter">
            <UnderstandingSummary value={p.understanding} focusRef={plan} onQuickResolveScale={onQuickResolveScale} />
          </div>
        )}
        <ResearchBudgetPicker value={p.value} onChange={p.onChange} disabled={p.starting} />
        {composerModals}
      </div>
    )
  }

  // FULL-BLEED 1440px 3-ZONE CINDY ARCHITECTURAL COMMAND STUDIO (Zero Empty Side Margins!)
  return (
    <div className="cindy-command-studio cindy-view-enter">
      {/* ZONE 1 (264px): Left Architectural Mission & Model Rail */}
      <ResearchMissionRail
        skillsCount={p.skills.filter((s) => s.enabled).length}
        useInternalDocs={p.value.useInternal}
        onOpenModelDeck={p.onNavigate ? () => p.onNavigate?.('settings') : undefined}
        onOpenDocuments={p.onNavigate ? () => p.onNavigate?.('documents') : undefined}
        onOpenHistory={p.onOpenHistory}
        onSelectSession={p.onSelectSession}
        onToggleInternalDocs={() => p.onChange({ ...p.value, useInternal: !p.value.useInternal })}
      />

      {/* ZONE 2 (minmax(0, 1fr)): Center Architectural Command Stage */}
      <main className="studio-center-stage" aria-label={t('新建研究任务')}>
        <div className="studio-stage-header">
          <div className="studio-stage-title-bar">
            <h1>{t('你想研究什么？')}</h1>
            <div className="studio-stage-nav-pills">
              <button
                className="studio-mini-pill"
                type="button"
                onClick={() => {
                  playSound('ui.modalOpen')
                  setShowcaseOpen(true)
                }}
              >
                <Icon name="sparkles" size={13} />
                <span>{en ? 'Sample Reports' : '样板报告'}</span>
              </button>
              {p.onBack && (
                <button
                  className="studio-mini-pill"
                  type="button"
                  onClick={() => {
                    playSound('ui.click')
                    p.onBack?.()
                  }}
                >
                  <Icon name="back" size={13} />
                  <span>{t('首页')}</span>
                </button>
              )}
              {p.onOpenHistory && (
                <button
                  className="studio-mini-pill"
                  type="button"
                  onClick={() => {
                    playSound('ui.drawerOpen')
                    p.onOpenHistory?.()
                  }}
                >
                  <Icon name="history" size={13} />
                  <span>{t('研究历史')}</span>
                </button>
              )}
            </div>
          </div>

          {/* First-Run Onboarding Guide when no LLM API key is configured yet */}
          {llmReadyStatus?.is_configured === false && (
            <div className="studio-onboarding-banner cindy-view-enter" role="status">
              <div className="studio-onboarding-copy">
                <strong>{en ? 'Quick Start · 30-Second Setup' : '首次使用引导 · 30 秒就绪'}</strong>
                <span>
                  {en
                    ? '1. Draw a model card & add an API key (or free local Ollama) → 2. Ask or drop PDFs → 3. Or preview an interactive sample report right now.'
                    : '1. 抽一张模型卡填密钥（或选免密钥本机 Ollama）→ 2. 提问或直接拖入 PDF → 3. 也可以免配置先体验成品样板。'}
                </span>
              </div>
              <div className="studio-onboarding-actions">
                {p.onNavigate && (
                  <button
                    type="button"
                    className="btn-primary"
                    onClick={() => {
                      playSound('card.draw')
                      p.onNavigate?.('settings')
                    }}
                  >
                    <span>{en ? 'Draw Model Card' : '去抽卡配模型'}</span>
                  </button>
                )}
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => {
                    playSound('ui.modalOpen')
                    setShowcaseOpen(true)
                  }}
                >
                  <span>{en ? 'View Sample' : '先看样板报告'}</span>
                </button>
              </div>
            </div>
          )}

          {/* 1-Click Playable Starter Scenario Pills (auto-sync matching scope tier & morph Sandbox!) */}
          <div className="studio-starter-scenarios" aria-label={en ? 'Starter scenarios' : '一键体验场景'}>
            {scenarios.map((scenario, idx) => (
              <button
                key={scenario.label}
                type="button"
                className={`starter-scenario-pill is-${scenario.tier}`}
                data-cindy-spot=""
                disabled={p.starting}
                onClick={() => applyStarterScenario(scenario, idx)}
              >
                <span className="starter-tier-tag">{scenario.tag}</span>
                <span className="starter-tier-label">{scenario.label}</span>
              </button>
            ))}
          </div>
        </div>

        {/* Full-Width Tactile Command Composer with Direct File Drag-and-Drop */}
        <div
          className={`question-box studio-question-box ${draggingFiles ? 'is-drop-active' : ''}`}
          data-cindy-spot=""
          onDragOver={handleBoxDragOver}
          onDragLeave={() => setDraggingFiles(false)}
          onDrop={handleBoxDrop}
        >
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept=".pdf,.docx,.txt,.md,.json"
            style={{ display: 'none' }}
            onChange={(event) => {
              if (event.target.files?.length) {
                void uploadInlineFiles(event.target.files)
                event.target.value = ''
              }
            }}
          />
          <label className="sr-only" htmlFor="research-question">
            {t('研究问题')}
          </label>
          <textarea
            id="research-question"
            ref={p.inputRef}
            disabled={p.starting}
            value={p.value.query}
            onChange={(event) => p.onChange({ ...p.value, query: event.target.value })}
            onKeyDown={p.onKeyDown}
            placeholder={
              en
                ? 'Write what you want to investigate — or drop PDF / Word / Markdown files right here.'
                : '写下你想弄清楚的问题，也可直接把 PDF / Word / Markdown 资料拖进输入框…'
            }
            rows={4}
          />

          {(attachedFiles.length > 0 || attachedUrls.length > 0 || urlQuickOpen || draggingFiles) && (
            <div className="composer-attachments-bar">
              {draggingFiles && (
                <span className="composer-drop-hint">
                  <Icon name="upload" size={13} />
                  <span>{en ? 'Drop files here to attach directly to this research' : '松手即可直接解析并挂载到本次研究'}</span>
                </span>
              )}
              {attachedFiles.map((file) => (
                <span key={file.id} className="composer-attach-chip">
                  <Icon name="source" size={12} />
                  <span>{file.name}</span>
                  <button
                    type="button"
                    aria-label={t('移除')}
                    onClick={() => setAttachedFiles((prev) => prev.filter((item) => item.id !== file.id))}
                  >
                    ×
                  </button>
                </span>
              ))}
              {attachedUrls.map((url) => (
                <span key={url} className="composer-attach-chip is-url">
                  <Icon name="external" size={11} />
                  <span>{url.replace(/^https?:\/\//, '').slice(0, 34)}</span>
                  <button
                    type="button"
                    aria-label={t('移除')}
                    onClick={() => {
                      setAttachedUrls((prev) => prev.filter((item) => item !== url))
                      const cleaned = p.value.queryDraft.constraints
                        .split('\n')
                        .filter((line) => !line.includes(url))
                        .join('\n')
                        .trim()
                      p.onChange({ ...p.value, queryDraft: { ...p.value.queryDraft, constraints: cleaned } })
                    }}
                  >
                    ×
                  </button>
                </span>
              ))}
              {urlQuickOpen && (
                <div className="composer-quick-url-row">
                  <input
                    type="url"
                    value={quickUrlText}
                    onChange={(e) => setQuickUrlText(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault()
                        handleAddQuickUrl()
                      }
                    }}
                    placeholder="https://..."
                    autoFocus
                  />
                  <button type="button" className="btn-secondary" onClick={handleAddQuickUrl}>
                    {en ? 'Add' : '添加'}
                  </button>
                  <button type="button" className="btn-ghost" onClick={() => setUrlQuickOpen(false)}>
                    ×
                  </button>
                </div>
              )}
            </div>
          )}

          <div className="question-actions">
            <div style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
              <button
                type="button"
                className="composer-config"
                disabled={p.starting}
                onClick={() => open('focus')}
              >
                <Icon name="settings" size={14} />
                <span>{t('研究选项')}</span>
              </button>
              <button
                type="button"
                className="composer-rag-chip"
                disabled={p.starting || uploadingFiles}
                onClick={() => fileInputRef.current?.click()}
                title={en ? 'Upload PDF, Word, Markdown, or TXT directly' : '直接上传 PDF / Word / Markdown / TXT 并挂载'}
              >
                {uploadingFiles ? <TraceLoader /> : <Icon name="upload" size={13} />}
                <span>{uploadingFiles ? (en ? 'Uploading…' : '解析中…') : (en ? 'Attach File' : '传附件')}</span>
              </button>
              <button
                type="button"
                className="composer-rag-chip"
                disabled={p.starting}
                onClick={() => setUrlQuickOpen((v) => !v)}
                title={en ? 'Pin a specific webpage URL as seed source' : '粘贴指定参考网页链接'}
              >
                <Icon name="external" size={12} />
                <span>{en ? '+ URL' : '+ 网址'}</span>
              </button>
              <button
                type="button"
                className={`composer-rag-chip ${p.value.useInternal ? 'is-on' : ''}`}
                disabled={p.starting}
                onClick={() => {
                  playSound('ui.toggle', { pitchIndex: p.value.useInternal ? 0 : 1 })
                  p.onChange({ ...p.value, useInternal: !p.value.useInternal })
                }}
              >
                <Icon name="database" size={13} />
                <span>{p.value.useInternal ? (en ? 'Local RAG On' : '本地库已挂载') : (en ? 'Local RAG' : '挂载本地库')}</span>
              </button>
              {trimmedLen > 0 && trimmedLen < 5 && (
                <span className="composer-hint">{t('至少输入 5 个字符以启动研究')}</span>
              )}
              {p.draftRestored && trimmedLen >= 5 && (
                <span className="composer-hint">{t('已自动保存草稿')}</span>
              )}
            </div>

            <div className="question-submit">
              <span className="composer-shortcut" aria-hidden="true">⌘/Ctrl + Enter</span>
              <button
                type="button"
                className="btn-secondary"
                disabled={cannotSubmit}
                onClick={preview}
                aria-live="polite"
              >
                {p.busy && !p.starting ? t('预览中…') : t('预览计划')}
              </button>
              <button
                type="button"
                className="btn-primary studio-launch-btn cindy-press"
                disabled={cannotSubmit}
                onClick={() => {
                  playSound('research.start')
                  p.onStart()
                }}
              >
                {p.starting ? <TraceLoader /> : <Icon name="arrow" size={15} />}
                <span>{t('开始研究')}</span>
              </button>
            </div>
          </div>
        </div>

        {/* Full-Width 4-Tier Kinetic Scope & Scale Selector (card-deck-ui) */}
        <ResearchScopeRibbon
          variant="studio"
          value={p.value}
          onChange={p.onChange}
          understanding={p.understanding}
          previewCurrent={p.previewCurrent}
          disabled={p.starting}
          onHoverTier={setHoveredTier}
          onOpenAdvanced={(sec) => open(sec || 'focus')}
          onApplyAndPreview={applyAndPreview}
        />

        {p.error && (
          <p ref={failure} tabIndex={-1} role="alert" className="composer-error" style={{ marginTop: 12 }}>
            {p.error}
          </p>
        )}

        {/* Compact Architectural Controls Strip */}
        <div className="research-quick-choices studio-quick-choices" role="group" aria-label={t('常用研究选择')}>
          {(
            [
              { id: 'focus', label: t('研究深度'), value: summary.depth, icon: 'layers' },
              { id: 'scope', label: t('研究范围'), value: summary.scope, icon: 'search' },
              { id: 'report', label: t('报告样式'), value: summary.report, icon: 'chart' },
            ] as const
          ).map((item) => (
            <button
              key={item.id}
              type="button"
              data-cindy-spot=""
              disabled={p.starting}
              aria-label={`${item.label}：${item.value}`}
              onClick={() => open(item.id)}
            >
              <Icon name={item.icon} size={16} />
              <span>
                <small>{item.label}</small>
                <strong>{item.value}</strong>
              </span>
              <Icon name="chevron" size={13} />
            </button>
          ))}
        </div>

        <div className="research-choice-summary">
          <button type="button" onClick={() => open('sources')}>
            <Icon name="book" size={14} />
            <span>{summary.sources}</span>
          </button>
          {summary.time !== '按问题确定' && (
            <button type="button" onClick={() => open('scope')}>
              {summary.time}
            </button>
          )}
          {p.value.queryDraft.constraints && (
            <button type="button" onClick={() => open('focus')}>
              {t('已补充研究重点')}
            </button>
          )}
        </div>

        <ResearchBudgetPicker value={p.value} onChange={p.onChange} disabled={p.starting} />
        {p.preferences}
      </main>

      {/* ZONE 3 (368px): Interactive Morandi Astrolabe Execution Sandbox */}
      <QuickResolveScaleContext.Provider value={onQuickResolveScale}>
        <ResearchMissionSandbox
          value={p.value}
          hoveredTier={hoveredTier}
          understanding={p.understanding}
          previewCurrent={p.previewCurrent}
          busy={p.busy}
          starting={p.starting}
          cannotSubmit={cannotSubmit}
          planRef={plan}
          onChange={p.onChange}
          onPreview={() => preview()}
          onOpenAdvanced={(sec) => open(sec)}
        />
      </QuickResolveScaleContext.Provider>

      {composerModals}
      <ShowcaseReportModal
        open={showcaseOpen}
        onClose={() => setShowcaseOpen(false)}
        onTryQuery={(q) => {
          p.onChange({ ...p.value, query: q })
          p.inputRef.current?.focus()
        }}
      />
    </div>
  )
}
