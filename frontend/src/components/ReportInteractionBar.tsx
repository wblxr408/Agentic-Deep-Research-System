import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { t, useLocale } from '../i18n'
import { playSound } from '../lib/soundscape'
import { Icon, Modal, TraceLoader } from './Interface'
import { useToast } from './Toast'

type FollowUpAction = 'ask' | 'expand' | 'concise' | 'verify' | 'rewrite'

interface FollowUpEntry {
  id: string
  question: string
  selectedText?: string
  action: FollowUpAction
  answer: string
  suggestedPatch?: string | null
  citedIds: string[]
  modelUsed?: string
  degraded: boolean
  unverified: boolean
}

export interface ReportInteractionBarProps {
  sessionId?: string
  reportMarkdown: string
  paperContainerRef: React.RefObject<HTMLDivElement | null>
  readOnly?: boolean
  onBeginEdit?: () => void
  onSaveDraft: (nextMarkdown: string) => Promise<boolean>
  onOpenShare?: () => void
  onOpenSchedule?: () => void
}

export default function ReportInteractionBar({
  sessionId,
  reportMarkdown,
  paperContainerRef,
  readOnly = false,
  onBeginEdit,
  onSaveDraft,
  onOpenShare,
  onOpenSchedule,
}: ReportInteractionBarProps) {
  const locale = useLocale()
  const en = locale === 'en'
  const { notify } = useToast()

  const [question, setQuestion] = useState('')
  const [busy, setBusy] = useState(false)
  const [entries, setEntries] = useState<FollowUpEntry[]>([])
  const [selectionState, setSelectionState] = useState<{
    text: string
    x: number
    y: number
  } | null>(null)
  const [editingOpen, setEditingOpen] = useState(false)
  const [draftMarkdown, setDraftMarkdown] = useState(reportMarkdown)
  const [savingEdit, setSavingEdit] = useState(false)
  const followUpSectionRef = useRef<HTMLDivElement | null>(null)

  function beginEdit() {
    onBeginEdit?.()
    setDraftMarkdown(reportMarkdown)
    setEditingOpen(true)
  }

  // Floating selection toolbar ("划词追问 / 扩写 / 提炼 / 核查")
  useEffect(() => {
    if (readOnly || !sessionId) return
    const handleMouseUp = () => {
      const container = paperContainerRef.current
      if (!container) return
      const sel = window.getSelection()
      if (!sel || sel.isCollapsed || !sel.rangeCount) {
        setSelectionState(null)
        return
      }
      const range = sel.getRangeAt(0)
      if (!container.contains(range.commonAncestorContainer)) {
        setSelectionState(null)
        return
      }
      const text = sel.toString().trim()
      if (text.length < 6 || text.length > 1800) {
        setSelectionState(null)
        return
      }
      const rect = range.getBoundingClientRect()
      if (!rect.width && !rect.height) return
      setSelectionState({
        text,
        x: Math.min(window.innerWidth - 180, Math.max(180, rect.left + rect.width / 2)),
        y: Math.max(76, rect.top - 10),
      })
    }
    const handleScroll = () => setSelectionState(null)
    document.addEventListener('mouseup', handleMouseUp)
    window.addEventListener('scroll', handleScroll, { passive: true })
    return () => {
      document.removeEventListener('mouseup', handleMouseUp)
      window.removeEventListener('scroll', handleScroll)
    }
  }, [paperContainerRef, readOnly, sessionId])

  async function runFollowUp(promptText: string, action: FollowUpAction, selectedText?: string) {
    if (!sessionId || busy || !promptText.trim()) return
    setBusy(true)
    setSelectionState(null)
    playSound('ui.click')
    try {
      const res = await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}/report/ask`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          question: promptText.trim(),
          selected_text: selectedText || null,
          action,
        }),
      })
      if (!res.ok) {
        throw new Error(en ? 'Follow-up request failed' : '追问暂未成功，请重试')
      }
      const data = (await res.json()) as {
        answer_markdown: string
        cited_ids?: string[]
        suggested_patch_markdown?: string | null
        model_used?: string
        degraded?: boolean
        verified_status?: string
      }
      const degraded = data.degraded === true || data.model_used?.includes('fallback') === true
      const unverified = degraded || data.verified_status === 'unverified' ||
        (action === 'verify' && !data.verified_status)
      setEntries((prev) => [
        ...prev,
        {
          id: `${Date.now()}`,
          question: promptText.trim(),
          selectedText,
          action,
          modelUsed: data.model_used,
          degraded,
          unverified,
          answer: action === 'verify' && unverified
            ? (en ? 'Verification was inconclusive. Check the cited sources directly.' : '未能核实这段内容，请查阅原始来源。')
            : data.answer_markdown || '',
          suggestedPatch: data.suggested_patch_markdown,
          citedIds: data.cited_ids || [],
        },
      ])
      setQuestion('')
      window.setTimeout(() => {
        followUpSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
      }, 60)
    } catch (err) {
      notify(err instanceof Error ? err.message : t('操作未完成，请重试。'), 'error')
    } finally {
      setBusy(false)
    }
  }

  async function persistReportMarkdown(nextMarkdown: string) {
    if (!sessionId || savingEdit) return
    setSavingEdit(true)
    try {
      if (await onSaveDraft(nextMarkdown)) setEditingOpen(false)
    } finally {
      setSavingEdit(false)
    }
  }

  if (readOnly || !sessionId) return null

  const applyPatchToReport = (entry: FollowUpEntry) => {
    if (entry.unverified) return
    const patch = (entry.suggestedPatch || entry.answer).trim()
    if (!patch) return
    let nextMarkdown: string
    if (entry.selectedText && reportMarkdown.includes(entry.selectedText)) {
      nextMarkdown = reportMarkdown.replace(entry.selectedText, () => patch)
    } else {
      nextMarkdown = `${reportMarkdown.trimEnd()}\n\n### ${en ? 'Follow-up Note' : '补充分析'}\n\n${patch}\n`
    }
    void persistReportMarkdown(nextMarkdown)
  }

  return (
    <>
      {/* Floating Selection Micro-Toolbar */}
      {selectionState && (
        <div
          className="report-selection-popover"
          role="toolbar"
          aria-label={en ? 'Selection actions' : '划词操作'}
          style={{ left: selectionState.x, top: selectionState.y }}
          onMouseDown={(e) => e.preventDefault()}
        >
          <button
            type="button"
            onClick={() =>
              void runFollowUp(
                en ? 'Explain the reasoning and source support behind this excerpt.' : '详细解释这段结论背后的依据与来源。',
                'ask',
                selectionState.text
              )
            }
          >
            <Icon name="sparkles" size={12} />
            <span>{en ? 'Ask' : '追问'}</span>
          </button>
          <button
            type="button"
            onClick={() =>
              void runFollowUp(
                en ? 'Expand this excerpt with deeper mechanisms and metrics from retained sources.' : '基于已保留证据对这段内容进行深度扩写与数据补充。',
                'expand',
                selectionState.text
              )
            }
          >
            <span>{en ? 'Expand' : '扩写'}</span>
          </button>
          <button
            type="button"
            onClick={() =>
              void runFollowUp(
                en ? 'Condense this excerpt into crisp executive bullet points keeping all citations.' : '把这段提炼为更紧凑的执行要点，保留全部引用编号。',
                'concise',
                selectionState.text
              )
            }
          >
            <span>{en ? 'Tighten' : '精简'}</span>
          </button>
          <button
            type="button"
            onClick={() =>
              void runFollowUp(
                en ? 'Verify every number and claim in this excerpt against cited originals.' : '逐句核查这段中的数字和结论是否与引用原文完全一致。',
                'verify',
                selectionState.text
              )
            }
          >
            <Icon name="shield" size={12} />
            <span>{en ? 'Verify' : '核查'}</span>
          </button>
        </div>
      )}

      {/* Docked Grounded Follow-Up & Inline Polish Bar */}
      <section className="report-followup-studio" ref={followUpSectionRef} data-app-only>
        <div className="report-followup-head">
          <div className="report-followup-title">
            <Icon name="sparkles" size={15} />
            <strong>{en ? 'Continue & Refine This Report' : '基于本报告继续追问与微调'}</strong>
            <span className="report-followup-tip">
              {en ? 'Highlight any paragraph above to rewrite or verify inline' : '选中上方任意段落即可划词扩写、精简或核查'}
            </span>
          </div>
          <div className="report-followup-tools">
            <button
              type="button"
              className="studio-mini-pill"
              onClick={() => {
                playSound('ui.modalOpen')
                beginEdit()
              }}
            >
              <Icon name="edit" size={13} />
              <span>{en ? 'Edit Prose' : '微调正文'}</span>
            </button>
            {onOpenShare && (
              <button
                type="button"
                className="studio-mini-pill"
                onClick={() => {
                  playSound('ui.modalOpen')
                  onOpenShare()
                }}
              >
                <Icon name="external" size={13} />
                <span>{en ? 'Share Link' : '只读分享'}</span>
              </button>
            )}
            {onOpenSchedule && (
              <button
                type="button"
                className="studio-mini-pill"
                onClick={() => {
                  playSound('ui.modalOpen')
                  onOpenSchedule()
                }}
              >
                <Icon name="clock" size={13} />
                <span>{en ? 'Track Weekly' : '定期追踪'}</span>
              </button>
            )}
          </div>
        </div>

        {entries.length > 0 && (
          <div className="report-followup-thread">
            {entries.map((entry) => (
              <article key={entry.id} className="report-followup-item">
                <div className="report-followup-q">
                  <span className="report-followup-badge">
                    {entry.action === 'verify' ? (en ? 'Verification request' : '核查请求') : entry.action.toUpperCase()}
                  </span>
                  <strong>{entry.question}</strong>
                </div>
                {entry.unverified && (
                  <span role="status" className="report-followup-badge" style={{ color: 'var(--warning)' }}>
                    {entry.degraded ? (en ? 'Fallback answer · Unverified' : '降级回答 · 未核验') : (en ? 'Unverified' : '未核验')}
                  </span>
                )}
                {entry.modelUsed && <small> {en ? 'Model' : '模型'} · {entry.modelUsed}</small>}
                {entry.selectedText && (
                  <p className="report-followup-quote">“{entry.selectedText.slice(0, 160)}{entry.selectedText.length > 160 ? '…' : ''}”</p>
                )}
                <div className="report-followup-a">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{entry.answer}</ReactMarkdown>
                </div>
                <div className="report-followup-item-actions">
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={savingEdit || entry.unverified}
                    title={entry.unverified ? (en ? 'Unverified answers cannot be applied' : '未核验回答不能直接写入报告') : undefined}
                    onClick={() => applyPatchToReport(entry)}
                  >
                    <Icon name="check" size={13} />
                    <span>
                      {entry.selectedText && reportMarkdown.includes(entry.selectedText)
                        ? en ? 'Replace Selected Paragraph' : '替换原段并保存'
                        : en ? 'Append to Report' : '追加到报告末尾'}
                    </span>
                  </button>
                </div>
              </article>
            ))}
          </div>
        )}

        <form
          className="report-followup-form"
          onSubmit={(e) => {
            e.preventDefault()
            void runFollowUp(question, 'ask')
          }}
        >
          <input
            type="text"
            className="report-followup-input"
            value={question}
            disabled={busy}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder={
              en
                ? 'Ask a grounded follow-up question, compare two cited sources, or request an executive takeaway…'
                : '继续追问某个细节、对比两条引用数据，或让助手生成一段高层执行摘要…'
            }
          />
          <button type="submit" className="btn-primary report-followup-send" disabled={busy || question.trim().length < 2}>
            {busy ? <TraceLoader /> : <Icon name="arrow" size={14} />}
            <span>{busy ? (en ? 'Thinking…' : '核查中…') : (en ? 'Ask' : '追问')}</span>
          </button>
        </form>
      </section>

      {/* Mobile Compact Floating Bottom Reading Pill (<= 960px) */}
      <nav className="mobile-reading-dock" aria-label={en ? 'Quick report controls' : '移动端阅读快捷栏'} data-app-only>
        <button
          type="button"
          onClick={() => followUpSectionRef.current?.scrollIntoView({ behavior: 'smooth' })}
        >
          <Icon name="sparkles" size={14} />
          <span>{en ? 'Follow-up' : '追问'}</span>
        </button>
        <button
          type="button"
          onClick={beginEdit}
        >
          <Icon name="edit" size={14} />
          <span>{en ? 'Edit' : '微调'}</span>
        </button>
        {onOpenShare && (
          <button type="button" onClick={onOpenShare}>
            <Icon name="external" size={14} />
            <span>{en ? 'Share' : '分享'}</span>
          </button>
        )}
        <button type="button" onClick={() => window.scrollTo({ top: 0, behavior: 'smooth' })}>
          <Icon name="upload" size={14} />
          <span>{en ? 'Top' : '回顶'}</span>
        </button>
      </nav>

      {/* Inline Markdown Report Editor Modal */}
      <Modal
        open={editingOpen}
        onClose={() => !savingEdit && setEditingOpen(false)}
        title={en ? 'Edit Report Markdown' : '在线微调报告正文'}
        wide
      >
        <div className="report-inline-editor">
          <p className="field-hint" style={{ marginTop: 0 }}>
            {en
              ? 'Saving creates a new report revision that needs verification before publication.'
              : '保存后将更新当前报告，新版本需要重新核验后才能正式交付。'}
          </p>
          <textarea
            className="report-inline-textarea"
            rows={18}
            value={draftMarkdown}
            disabled={savingEdit}
            onChange={(e) => setDraftMarkdown(e.target.value)}
          />
          <div className="report-inline-editor-foot">
            <span className="field-hint tabular-nums">{draftMarkdown.length.toLocaleString()} {en ? 'chars' : '字'}</span>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="btn-ghost" disabled={savingEdit} onClick={() => setEditingOpen(false)}>
                {t('取消')}
              </button>
              <button
                type="button"
                className="btn-primary"
                disabled={savingEdit || draftMarkdown === reportMarkdown || draftMarkdown.trim().length < 10}
                onClick={() => void persistReportMarkdown(draftMarkdown)}
              >
                {savingEdit ? <TraceLoader /> : <Icon name="check" size={14} />}
                <span>{en ? 'Save Changes' : '保存修改'}</span>
              </button>
            </div>
          </div>
        </div>
      </Modal>
    </>
  )
}
