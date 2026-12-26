import { useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { t, useLocale } from '../i18n'
import { Icon } from './Interface'
import { playSound } from '../lib/soundscape'

const SNIPPET_TABLE = `\n| 对比维度 | 方案 A | 方案 B | 口径与来源 |\n| :--- | :--- | :--- | :--- |\n| 核心机制 | 待补充 | 待补充 | [1] |\n| 实测指标 | 待补充 | 待补充 | [1] |\n`

const SNIPPET_DIAGRAM = `\n\`\`\`diagram
{
  "kind": "architecture",
  "title": "自定义系统分层架构图",
  "subtitle": "支持导出至本地 Microsoft Visio (.vsdx) 或 PowerPoint (.pptx)",
  "side_notes": ["顶层目标与约束", "底层指标反馈"],
  "layers": [
    {
      "name": "应用与算法层",
      "tag": "Layer 1",
      "nodes": [
        { "title": "核心模块 A", "detail": "关键机制说明" },
        { "title": "核心模块 B", "detail": "关键机制说明" }
      ]
    },
    {
      "name": "系统与基础设施层",
      "tag": "Layer 2",
      "nodes": [
        { "title": "调度与缓存", "detail": "吞吐与延迟优化" },
        { "title": "硬件算力底座", "detail": "能效与带宽支撑" }
      ]
    }
  ],
  "source_note": "数据来源：手动校对补充"
}
\`\`\`\n`

const SNIPPET_CHART = `\n\`\`\`chart
{
  "kind": "benchmark_dashboard",
  "title": "关键性能实测对比仪表盘",
  "subtitle": "以基线方案为 1.0× 参照",
  "kpis": [
    { "value": "2.80×", "label": "端到端加速比", "sublabel": "对比对照组" },
    { "value": "-42%", "label": "尾延迟下降", "sublabel": "P99 实测" }
  ],
  "baseline": 1.0,
  "baseline_label": "1.0× 基线",
  "unit": "×",
  "bars": [
    { "label": "优化方案", "value": 2.80, "group": "核心赛道", "highlight": true },
    { "label": "对照基线", "value": 1.00, "group": "对照组", "baseline": true }
  ],
  "note": "口径说明：请确认各组测试硬件与序列长度一致。",
  "source_note": "数据来源：手动补充核验 [1]"
}
\`\`\`\n`

export type QuickExportKind = 'docx' | 'pdf' | 'pptx' | 'ieee_tex' | 'html' | 'md' | 'print'

export interface ReportPreExportEditorProps {
  draft: string
  originalSaved: string
  dirty: boolean
  auditStatus?: string | null
  saving: boolean
  canResetServerOriginal?: boolean
  onChange: (next: string) => void
  onSave: () => Promise<boolean>
  onSaveAndExport?: (kind: QuickExportKind) => Promise<void>
  onResetToBaseline: () => void
  onClose: () => void
  renderLivePreview: (markdown: string) => ReactNode
}

export default function ReportPreExportEditor({
  draft,
  originalSaved,
  dirty,
  auditStatus,
  saving,
  canResetServerOriginal = false,
  onChange,
  onSave,
  onSaveAndExport,
  onResetToBaseline,
  onClose,
  renderLivePreview,
}: ReportPreExportEditorProps) {
  const locale = useLocale()
  const en = locale === 'en'
  const manualDraft = dirty || auditStatus === 'manually_edited_unaudited'
  const exportLabel = manualDraft
    ? (en ? 'Save & Export Edited Draft' : '保存并导出修订草稿')
    : (en ? 'Save & Export' : '保存并导出')
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)
  const exportMenuRef = useRef<HTMLDivElement | null>(null)

  const [layoutMode, setLayoutMode] = useState<'split' | 'write'>('split')
  const [exportMenuOpen, setExportMenuOpen] = useState(false)
  const [exporting, setExporting] = useState(false)

  // Ctrl/Cmd + S saves directly from inside the editor
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
        event.preventDefault()
        if (dirty && !saving && !exporting) void onSave()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [dirty, exporting, onSave, saving])

  useEffect(() => {
    if (!exportMenuOpen) return
    const onDown = (e: MouseEvent) => {
      if (exportMenuRef.current && !exportMenuRef.current.contains(e.target as Node)) {
        setExportMenuOpen(false)
      }
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [exportMenuOpen])

  const stats = useMemo(() => {
    const chars = draft.replace(/\s+/g, '').length
    const headings = (draft.match(/^#{1,3}\s+.+$/gm) || []).length
    return { chars, headings }
  }, [draft])

  function applyWrap(prefix: string, suffix: string, fallbackText: string) {
    if (saving || exporting) return
    const el = textareaRef.current
    if (!el) {
      onChange(`${draft}\n${prefix}${fallbackText}${suffix}`)
      return
    }
    const start = el.selectionStart
    const end = el.selectionEnd
    const selected = draft.slice(start, end) || fallbackText
    const next = draft.slice(0, start) + prefix + selected + suffix + draft.slice(end)
    onChange(next)
    playSound('ui.click')
    window.requestAnimationFrame(() => {
      el.focus()
      const cursorStart = start + prefix.length
      el.setSelectionRange(cursorStart, cursorStart + selected.length)
    })
  }

  function insertAtCursor(snippet: string) {
    if (saving || exporting) return
    const el = textareaRef.current
    if (!el) {
      onChange(draft + snippet)
      return
    }
    const pos = el.selectionEnd
    const next = draft.slice(0, pos) + snippet + draft.slice(pos)
    onChange(next)
    playSound('ui.click')
    window.requestAnimationFrame(() => {
      el.focus()
      el.setSelectionRange(pos + snippet.length, pos + snippet.length)
    })
  }

  async function handleExportChoice(kind: QuickExportKind) {
    setExportMenuOpen(false)
    if (!onSaveAndExport || saving || exporting) return
    setExporting(true)
    try {
      await onSaveAndExport(kind)
    } finally {
      setExporting(false)
    }
  }

  return (
    <section className="pre-export-editor-shell" data-app-only aria-label={en ? 'Pre-export report editor' : '导出前手动编辑工作台'}>
      {/* Sticky Editorial Formatting & Save/Export Bar */}
      <div className="pre-export-toolbar">
        <div className="pre-export-toolbar-left">
          <div className="pre-export-insert-group" role="toolbar" aria-label={en ? 'Formatting tools' : '排版与插图工具'}>
            <button type="button" onClick={() => applyWrap('\n## ', '\n', en ? 'New Section' : '新增章节')} title={en ? 'Section Heading' : '插入二级章节'}>
              H2
            </button>
            <button type="button" onClick={() => applyWrap('**', '**', en ? 'Key point' : '重点内容')} title={en ? 'Bold' : '加粗'}>
              <strong>B</strong>
            </button>
            <button
              type="button"
              className="is-hl-btn"
              onClick={() => applyWrap('==', '==', en ? 'Highlighted thesis statement' : '核心判断高亮句')}
              title={en ? 'Warm Editorial Highlight (==text==)' : '暖色荧光重点高亮 (==文本==)'}
            >
              {en ? 'Highlight' : '高亮'}
            </button>
            <button type="button" onClick={() => insertAtCursor(SNIPPET_TABLE)} title={en ? 'Insert Comparison Table' : '插入结构化对比表格'}>
              {en ? 'Table' : '表格'}
            </button>
            <button type="button" onClick={() => insertAtCursor(SNIPPET_DIAGRAM)} title={en ? 'Insert Layered Architecture Diagram (Visio/PPT MCP compatible)' : '插入分层架构图块（支持 Visio / PPT MCP）'}>
              {en ? '+ Diagram' : '+ 架构图'}
            </button>
            <button type="button" onClick={() => insertAtCursor(SNIPPET_CHART)} title={en ? 'Insert KPI Benchmark Dashboard' : '插入 KPI 对比仪表盘块'}>
              {en ? '+ Chart' : '+ 图表'}
            </button>
            <button type="button" onClick={() => insertAtCursor(' [1]')} title={en ? 'Insert Citation Reference' : '插入引用角标'}>
              [1]
            </button>
          </div>

          <div className="pre-export-mode-toggle" role="group" aria-label={en ? 'Editor layout' : '编辑视图切换'}>
            <button
              type="button"
              className={layoutMode === 'split' ? 'is-active' : ''}
              onClick={() => setLayoutMode('split')}
            >
              {en ? 'Split Preview' : '分屏预览'}
            </button>
            <button
              type="button"
              className={layoutMode === 'write' ? 'is-active' : ''}
              onClick={() => setLayoutMode('write')}
            >
              {en ? 'Focus Write' : '专注编辑'}
            </button>
          </div>
        </div>

        <div className="pre-export-toolbar-right">
          <span className={`pre-export-status-pill ${dirty ? 'is-dirty' : 'is-synced'} tabular-nums`}>
            <i aria-hidden="true" />
            <span>
              {dirty
                ? en
                  ? `Unsaved · ${stats.chars.toLocaleString()} chars`
                  : `有未保存修改 · ${stats.chars.toLocaleString()} 字`
                : en
                  ? `Saved · ${stats.chars.toLocaleString()} chars`
                  : `已保存 · ${stats.chars.toLocaleString()} 字`}
            </span>
          </span>

          {(dirty || canResetServerOriginal) && (
            <button
              type="button"
              className="pre-export-ghost-btn"
              disabled={saving || exporting}
              onClick={() => {
                playSound('ui.click')
                if (dirty) onChange(originalSaved)
                else onResetToBaseline()
              }}
              title={dirty ? (en ? 'Discard unsaved edits' : '撤销本次未保存改动') : (en ? 'Restore original AI draft' : '还原至原始生成初稿')}
            >
              {dirty ? (en ? 'Discard' : '撤销改动') : (en ? 'Reset Original' : '还原初稿')}
            </button>
          )}

          <button
            type="button"
            className="pre-export-ghost-btn"
            disabled={saving || exporting}
            onClick={onClose}
          >
            {en ? 'Done' : '退出编辑'}
          </button>

          <button
            type="button"
            className="pre-export-save-btn"
            disabled={saving || exporting || !dirty}
            onClick={() => void onSave()}
          >
            <Icon name="check" size={13} />
            <span>{saving ? (en ? 'Saving…' : '保存中…') : en ? 'Save' : '保存'}</span>
          </button>

          {onSaveAndExport && (
            <div className="pre-export-dropdown-wrap" ref={exportMenuRef}>
              <button
                type="button"
                className="pre-export-primary-btn"
                disabled={saving || exporting}
                aria-expanded={exportMenuOpen}
                onClick={() => setExportMenuOpen((prev) => !prev)}
              >
                <Icon name="download" size={13} />
                <span>{exporting ? (en ? 'Exporting…' : '导出中…') : exportLabel}</span>
                <Icon name="chevron" size={12} />
              </button>
              {exportMenuOpen && (
                <div className="dropdown-menu pre-export-menu" role="menu">
                  {manualDraft && <strong role="note">{en ? 'Manually Edited Draft — Unaudited' : '人工修订草稿 · 未经自动核验'}</strong>}
                  <button type="button" className="dropdown-item" onClick={() => void handleExportChoice('docx')}>
                    <Icon name="download" size={14} />
                    <span>{exportLabel} · Word (.docx)</span>
                  </button>
                  <button type="button" className="dropdown-item" onClick={() => void handleExportChoice('pdf')}>
                    <Icon name="download" size={14} />
                    <span>{exportLabel} · {en ? 'PDF' : '主文 PDF'}</span>
                  </button>
                  <button type="button" className="dropdown-item" onClick={() => void handleExportChoice('pptx')}>
                    <Icon name="download" size={14} />
                    <span>{exportLabel} · PPTX</span>
                  </button>
                  <button type="button" className="dropdown-item" onClick={() => void handleExportChoice('ieee_tex')}>
                    <Icon name="source" size={14} />
                    <span>{exportLabel} · IEEE .tex</span>
                  </button>
                  <div className="dropdown-sep" />
                  <button type="button" className="dropdown-item" onClick={() => void handleExportChoice('html')}>
                    <Icon name="source" size={14} />
                    <span>{exportLabel} · {en ? 'Offline HTML' : '离线 HTML'}</span>
                  </button>
                  <button type="button" className="dropdown-item" onClick={() => void handleExportChoice('md')}>
                    <Icon name="source" size={14} />
                    <span>{exportLabel} · Markdown</span>
                  </button>
                  <button type="button" className="dropdown-item" onClick={() => void handleExportChoice('print')}>
                    <Icon name="source" size={14} />
                    <span>{manualDraft ? (en ? 'Save & Print Edited Draft' : '保存并打印修订草稿') : t('保存并打印 / 另存 PDF')}</span>
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Split Workspace: Left Markdown Source + Right Live Publication Preview */}
      <div className={`pre-export-split-body is-${layoutMode}`}>
        <div className="pre-export-source-pane">
          <div className="pre-export-pane-head">
            <span>{en ? 'MARKDOWN SOURCE · CTRL+S TO SAVE' : '正文源码（支持直接修改文字、表格、==高亮== 与图表 JSON · Ctrl+S 保存）'}</span>
            <span className="tabular-nums">{stats.headings} {en ? 'headings' : '个章节'}</span>
          </div>
          <textarea
            ref={textareaRef}
            className="pre-export-textarea"
            value={draft}
            readOnly={saving || exporting}
            spellCheck={false}
            aria-label={en ? 'Edit report markdown before export' : '导出前手动编辑报告正文'}
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Tab') {
                e.preventDefault()
                insertAtCursor('  ')
              }
            }}
          />
        </div>

        {layoutMode === 'split' && (
          <div className="pre-export-preview-pane">
            <div className="pre-export-pane-head">
              <span>{en ? 'LIVE PUBLICATION PREVIEW (EXACT EXPORT APPEARANCE)' : '实时排版预览（所见即所得，导出时按此正文生成）'}</span>
            </div>
            <div className="pre-export-preview-scroll">
              {renderLivePreview(draft)}
            </div>
          </div>
        )}
      </div>
    </section>
  )
}
