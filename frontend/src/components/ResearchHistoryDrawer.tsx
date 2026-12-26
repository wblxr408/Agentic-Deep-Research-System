import { useCallback, useEffect, useMemo, useState } from 'react'
import { Drawer } from './Drawer'
import { Icon, TraceLoader } from './Interface'
import { fetchResearchSessions, formatRelativeTime } from './http'
import type { ResearchSessionSummary } from './http'
import { playSound } from '../lib/soundscape'
import { useToast } from './Toast'
import { t, useLocale } from '../i18n'

const STATUS_FILTERS = [
  { id: '', label: '全部' },
  { id: 'running', label: '进行中' },
  { id: 'completed', label: '完成' },
  { id: 'paused', label: '已暂停' },
  { id: 'failed', label: '失败' },
] as const

function statusDotMeta(status: string, pendingApproval: boolean, en: boolean): { tone: string; label: string } {
  if (pendingApproval) return { tone: 'warn', label: en ? 'Approval' : '待审批' }
  if (status === 'completed') return { tone: 'done', label: en ? 'Completed' : '已完成' }
  if (status === 'running' || status === 'pending') return { tone: 'running', label: en ? 'Running' : '运行中' }
  if (status === 'paused') return { tone: 'warn', label: en ? 'Paused' : '已暂停' }
  if (status === 'canceled' || status === 'cancelled') return { tone: 'idle', label: en ? 'Canceled' : '已取消' }
  if (status === 'failed') return { tone: 'fail', label: en ? 'Failed' : '失败' }
  return { tone: 'idle', label: status }
}

function formatCompactTokens(tokens: number): string {
  if (tokens >= 1000) return `${(tokens / 1000).toFixed(1)}k tok`
  return `${tokens} tok`
}

interface ScheduleItem {
  id: string
  title: string
  query: string
  scope_tier: string
  cadence: 'daily' | 'weekly' | 'monthly' | string
  enabled: boolean
  next_run_at: string | null
  last_run_at: string | null
  last_error?: string | null
  last_session_id: string | null
  has_webhook?: boolean
}

function scheduleTime(value: string | null, en: boolean) {
  if (!value) return '—'
  const date = new Date(/(?:Z|[+-]\d{2}:\d{2})$/i.test(value) ? value : value + 'Z')
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString(en ? 'en-US' : 'zh-CN')
}

interface ReportDiffResult {
  left: { session_id?: string; title?: string; completed_at?: string | null }
  right: { session_id?: string; title?: string; completed_at?: string | null }
  summary: {
    sections_added: number
    sections_removed: number
    sections_changed: number
    citations_added: number
    citations_removed: number
    new_domains: string[]
    char_delta: number
  }
  sections_added: string[]
  sections_removed: string[]
  sections_changed: Array<{
    heading: string
    similarity: number
    added_numbers: string[]
    removed_numbers: string[]
    right_excerpt: string
  }>
  citations_added: Array<{ title: string; url: string; domain: string }>
}

export function ResearchHistoryDrawer({
  open,
  onClose,
  activeSessionId,
  onSelectSession,
  onNewResearch,
  onCloneQuery,
}: {
  open: boolean
  onClose: () => void
  activeSessionId?: string | null
  onSelectSession: (sessionId: string) => void
  onNewResearch: () => void
  onCloneQuery?: (query: string) => void
}) {
  const locale = useLocale()
  const en = locale === 'en'
  const { notify } = useToast()

  const [drawerTab, setDrawerTab] = useState<'history' | 'schedules' | 'diff'>('history')
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [pinnedOnly, setPinnedOnly] = useState(false)
  const [folderFilter, setFolderFilter] = useState('')
  const [items, setItems] = useState<ResearchSessionSummary[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Inline rename / delete confirm state
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editingTitle, setEditingTitle] = useState('')
  const [editingFolder, setEditingFolder] = useState('')
  const [editingTags, setEditingTags] = useState('')
  const [savingMetadata, setSavingMetadata] = useState(false)
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)

  // Recurring schedules state
  const [schedules, setSchedules] = useState<ScheduleItem[]>([])
  const [schedLoading, setSchedLoading] = useState(false)
  const [newSchedTitle, setNewSchedTitle] = useState('')
  const [newSchedQuery, setNewSchedQuery] = useState('')
  const scheduleQueryValid = newSchedQuery.trim().length >= 5 && newSchedQuery.length <= 2000
  const [newSchedCadence, setNewSchedCadence] = useState<'daily' | 'weekly' | 'monthly'>('weekly')
  const [newSchedWebhook, setNewSchedWebhook] = useState('')

  // 2-Report diff state
  const [leftId, setLeftId] = useState('')
  const [rightId, setRightId] = useState('')
  const [diffLoading, setDiffLoading] = useState(false)
  const [diffResult, setDiffResult] = useState<ReportDiffResult | null>(null)

  const load = useCallback(
    async (offset = 0, append = false, signal?: AbortSignal) => {
      if (append) setLoadingMore(true)
      else setLoading(true)
      setError(null)
      try {
        const res = await fetchResearchSessions({
          q: query,
          status: statusFilter || undefined,
          pinnedOnly,
          folder: folderFilter || undefined,
          limit: 20,
          offset,
          signal,
        })
        setTotal(res.total)
        setItems((prev) => (append ? [...prev, ...res.items] : res.items))
      } catch (err) {
        if ((err as { name?: string })?.name === 'AbortError') return
        setError(err instanceof Error ? err.message : t('加载失败'))
      } finally {
        setLoading(false)
        setLoadingMore(false)
      }
    },
    [query, statusFilter, pinnedOnly, folderFilter]
  )

  const loadSchedules = useCallback(async () => {
    setSchedLoading(true)
    try {
      const res = await fetch('/api/v1/research/schedules')
      if (res.ok) {
        const data = (await res.json()) as { items?: ScheduleItem[] }
        setSchedules(data.items || [])
      }
    } finally {
      setSchedLoading(false)
    }
  }, [])

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void load(0, false, controller.signal)
    }, query ? 220 : 0)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [open, query, statusFilter, pinnedOnly, folderFilter, load])

  useEffect(() => {
    if (open && drawerTab === 'schedules') {
      void loadSchedules()
    }
  }, [open, drawerTab, loadSchedules])

  const folders = useMemo(
    () => Array.from(new Set(items.map((i) => i.folder?.trim() || '').filter(Boolean))),
    [items]
  )

  const completedReports = useMemo(() => items.filter((i) => i.has_report), [items])

  async function togglePin(item: ResearchSessionSummary) {
    const nextPinned = !item.pinned
    setItems((prev) =>
      prev
        .map((row) => (row.session_id === item.session_id ? { ...row, pinned: nextPinned } : row))
        .sort((a, b) => Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)))
    )
    playSound('ui.toggle', { pitchIndex: nextPinned ? 1 : 0 })
    const res = await fetch(`/api/v1/research/${encodeURIComponent(item.session_id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pinned: nextPinned }),
    })
    if (!res.ok) void load(0, false)
  }

  async function saveRename(sessionId: string) {
    if (savingMetadata) return
    const tags = [...new Set(editingTags.split(/[,，\n]/).map(tag => tag.trim()).filter(Boolean))]
    if (tags.length > 12) {
      notify(en ? 'Use up to 12 tags.' : '每条研究最多可设置 12 个标签。', 'error')
      return
    }
    setSavingMetadata(true)
    try {
      const existing = items.find(item => item.session_id === sessionId)
      const res = await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...(editingTitle !== (existing?.title || existing?.query) && { title: editingTitle.trim() }),
          ...(editingFolder !== (existing?.folder || '') && { folder: editingFolder.trim() }),
          ...(editingTags !== (existing?.tags ?? []).join(', ') && { tags }),
        }),
      })
      if (!res.ok) throw new Error('metadata_update_failed')
      setEditingId(current => current === sessionId ? null : current)
      playSound('card.snap')
      notify(en ? 'Session updated' : '已更新标题、分组与标签', 'success')
      void load(0, false)
    } catch {
      notify(en ? 'Failed to save changes.' : '无法保存标题、分组与标签，请重试。', 'error')
    } finally {
      setSavingMetadata(false)
    }
  }

  async function deleteSession(sessionId: string) {
    const res = await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}`, { method: 'DELETE' })
    if (res.ok) {
      setConfirmDeleteId(null)
      setItems((prev) => prev.filter((row) => row.session_id !== sessionId))
      setTotal((prev) => Math.max(0, prev - 1))
      playSound('card.discard')
      notify(en ? 'Research session deleted' : '已删除该研究记录', 'info')
    } else {
      notify(en ? 'Delete failed' : '删除失败，请重试', 'error')
    }
  }

  async function createSchedule(e: React.FormEvent) {
    e.preventDefault()
    if (!scheduleQueryValid) return
    const res = await fetch('/api/v1/research/schedules', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title: (newSchedTitle.trim() || newSchedQuery.trim()).slice(0, 180),
        query: newSchedQuery.trim(),
        scope_tier: 'standard',
        cadence: newSchedCadence,
        webhook_url: newSchedWebhook.trim() || null,
      }),
    })
    if (res.ok) {
      setNewSchedTitle('')
      setNewSchedQuery('')
      setNewSchedWebhook('')
      playSound('card.snap')
      notify(en ? 'Recurring monitor created' : '已创建定期追踪任务', 'success')
      void loadSchedules()
    } else {
      notify(en ? 'Failed to create schedule (check webhook URL)' : '创建失败，请检查输入或 Webhook 地址', 'error')
    }
  }

  async function toggleSchedule(sched: ScheduleItem) {
    const res = await fetch(`/api/v1/research/schedules/${encodeURIComponent(sched.id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !sched.enabled }),
    })
    if (res.ok) void loadSchedules()
  }

  async function removeSchedule(id: string) {
    const res = await fetch(`/api/v1/research/schedules/${encodeURIComponent(id)}`, { method: 'DELETE' })
    if (res.ok) void loadSchedules()
  }

  async function runDiff() {
    if (!leftId || !rightId || leftId === rightId) return
    setDiffLoading(true)
    setDiffResult(null)
    try {
      const res = await fetch(
        `/api/v1/research/diff?left=${encodeURIComponent(leftId)}&right=${encodeURIComponent(rightId)}`
      )
      if (!res.ok) throw new Error('diff_failed')
      setDiffResult((await res.json()) as ReportDiffResult)
    } catch {
      notify(en ? 'Could not compare reports' : '报告对比失败，请确认两份任务均已生成正文', 'error')
    } finally {
      setDiffLoading(false)
    }
  }

  return (
    <Drawer
      open={open}
      onClose={onClose}
      side="left"
      className="history-studio-drawer"
      title={t('研究历史')}
      subtitle={`${total} ${t('条研究记录')}`}
    >
      {/* Top 3-Mode Switcher: History CRUD | Recurring Monitors | Report Diff */}
      <div className="history-drawer-tabs" role="tablist">
        {(
          [
            ['history', en ? 'Sessions' : '历史任务'],
            ['schedules', en ? 'Monitors' : '定期追踪'],
            ['diff', en ? 'Compare' : '报告对比'],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={drawerTab === id}
            className={drawerTab === id ? 'is-active' : ''}
            onClick={() => {
              playSound('ui.tab')
              setDrawerTab(id)
            }}
          >
            {label}
          </button>
        ))}
      </div>

      {drawerTab === 'history' && (
        <>
          <div className="history-drawer-toolbar">
            <div className="history-search-row">
              <div className="history-search-box">
                <Icon name="search" size={14} />
                <input
                  type="search"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={t('按标题或问题搜索历史研究…')}
                />
              </div>
              <button
                type="button"
                className="history-new-btn"
                onClick={() => {
                  onClose()
                  onNewResearch()
                }}
              >
                <Icon name="plus" size={14} />
                <span>{t('新建')}</span>
              </button>
            </div>

            <div className="history-filter-row">
              <div className="history-filter-chips" role="group" aria-label={t('状态筛选')}>
                {STATUS_FILTERS.map((item) => (
                  <button
                    key={item.id || 'all'}
                    type="button"
                    aria-pressed={statusFilter === item.id}
                    onClick={() => setStatusFilter(item.id)}
                  >
                    {t(item.label)}
                  </button>
                ))}
              </div>
              <button
                type="button"
                className={`history-pin-filter ${pinnedOnly ? 'is-active' : ''}`}
                aria-pressed={pinnedOnly}
                onClick={() => setPinnedOnly((v) => !v)}
                title={en ? 'Show pinned only' : '仅看星标置顶'}
              >
                <span>{pinnedOnly ? '★' : '☆'}</span>
                <span>{en ? 'Pinned' : '星标'}</span>
              </button>
            </div>

            {folders.length > 0 && (
              <div className="history-folder-strip" role="group" aria-label={en ? 'Folders' : '分组筛选'}>
                {folders.map((f) => (
                  <button
                    key={f}
                    type="button"
                    className={`history-folder-filter ${folderFilter === f ? 'is-active' : ''}`}
                    aria-pressed={folderFilter === f}
                    onClick={() => setFolderFilter((prev) => (prev === f ? '' : f))}
                  >
                    <span aria-hidden="true">#</span>
                    <span>{f}</span>
                  </button>
                ))}
              </div>
            )}
          </div>

          {error && (
            <p className="composer-error" role="alert" style={{ marginBottom: 12 }}>
              {error}
            </p>
          )}

          {loading ? (
            <div className="source-loading" style={{ padding: '24px 0', justifyContent: 'center' }}>
              <TraceLoader />
              <span>{t('加载历史研究中…')}</span>
            </div>
          ) : items.length === 0 ? (
            <div className="collection-empty" style={{ padding: '40px 16px' }}>
              <Icon name="history" size={24} />
              <h3>{t('还没有历史研究记录')}</h3>
              <p>{t('在上方输入研究问题，即可启动你的第一份可追溯深度报告。')}</p>
            </div>
          ) : (
            <div className="history-list">
              {items.map((item) => {
                const isEditing = editingId === item.session_id
                const isConfirmingDelete = confirmDeleteId === item.session_id
                const displayTitle = item.title || item.query
                return (
                  <div
                    key={item.session_id}
                    className={`history-item-card ${activeSessionId === item.session_id ? 'is-active' : ''}`}
                  >
                    {isEditing ? (
                      <div className="history-inline-edit">
                        <input
                          type="text"
                          className="input-field"
                          value={editingTitle}
                          disabled={savingMetadata}
                          onChange={(e) => setEditingTitle(e.target.value)}
                          placeholder={en ? 'Custom title' : '自定义标题'}
                        />
                        <input
                          type="text"
                          className="input-field"
                          value={editingFolder}
                          disabled={savingMetadata}
                          onChange={(e) => setEditingFolder(e.target.value)}
                          placeholder={en ? 'Folder / Project tag (optional)' : '分组名称（可选，如：行业调研）'}
                        />
                        <input
                          type="text"
                          className="input-field"
                          aria-label={en ? 'Tags' : '标签'}
                          disabled={savingMetadata}
                          value={editingTags}
                          onChange={event => setEditingTags(event.target.value)}
                          placeholder={en ? 'Tags, separated by commas (up to 12)' : '标签，用逗号分隔（最多 12 个）'}
                        />
                        <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
                          <button type="button" className="btn-ghost" onClick={() => setEditingId(null)}>
                            {t('取消')}
                          </button>
                          <button
                            type="button"
                            className="history-new-btn"
                            disabled={savingMetadata}
                            onClick={() => void saveRename(item.session_id)}
                          >
                            {t('保存')}
                          </button>
                        </div>
                      </div>
                    ) : (
                      <>
                        {(() => {
                          const st = statusDotMeta(item.status, item.pending_approval_count > 0, en)
                          return (
                            <button
                              type="button"
                              className="history-item-open"
                              onClick={() => {
                                onClose()
                                onSelectSession(item.session_id)
                              }}
                            >
                              <div className="history-item-head">
                                <div className="history-item-head-left">
                                  <span className={`history-status-dot is-${st.tone}`}>
                                    <i aria-hidden="true" />
                                    <span>{st.label}</span>
                                  </span>
                                  {item.folder && <span className="history-folder-pill">{item.folder}</span>}
                                </div>
                                <span className="history-time-label tabular-nums">
                                  {formatRelativeTime(item.updated_at || item.created_at, locale)}
                                </span>
                              </div>
                              <strong className="history-item-title">
                                {item.pinned && <span className="history-inline-star" aria-hidden="true">★</span>}
                                {displayTitle}
                              </strong>
                              {!!item.tags?.length && (
                                <span style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                                  {item.tags.map((tag, index) => <span className="history-folder-pill" key={index}>#{tag}</span>)}
                                </span>
                              )}
                            </button>
                          )
                        })()}

                        <div className="history-item-footer">
                          <div className="history-item-meta tabular-nums">
                            {item.citation_count > 0 && (
                              <span>
                                {item.citation_count} {t('引用')}
                              </span>
                            )}
                            {item.used_total_tokens > 0 && (
                              <span>{formatCompactTokens(item.used_total_tokens)}</span>
                            )}
                            {item.has_report && <span className="history-has-report">{t('已成稿')}</span>}
                          </div>

                          <div className="history-item-actions">
                            <button
                              type="button"
                              className={`history-action-btn ${item.pinned ? 'is-pinned' : ''}`}
                              title={item.pinned ? (en ? 'Unpin' : '取消星标') : (en ? 'Pin to top' : '星标置顶')}
                              onClick={() => void togglePin(item)}
                            >
                              {item.pinned ? '★' : '☆'}
                            </button>
                            <button
                              type="button"
                              className="history-action-btn"
                              title={en ? 'Edit title, folder and tags' : '修改标题、分组与标签'}
                              onClick={() => {
                                setEditingId(item.session_id)
                                setEditingTitle(displayTitle)
                                setEditingFolder(item.folder || '')
                                setEditingTags((item.tags ?? []).join(', '))
                              }}
                            >
                              <Icon name="edit" size={12} />
                            </button>
                            {onCloneQuery && (
                              <button
                                type="button"
                                className="history-action-btn"
                                title={en ? 'Re-run with this prompt' : '一键复跑同款问题'}
                                onClick={() => {
                                  onClose()
                                  onCloneQuery(item.query)
                                }}
                              >
                                <Icon name="refresh" size={12} />
                              </button>
                            )}
                            {isConfirmingDelete ? (
                              <span className="history-delete-confirm">
                                <button
                                  type="button"
                                  className="history-action-btn is-danger"
                                  onClick={() => void deleteSession(item.session_id)}
                                >
                                  {en ? 'Confirm' : '确认删'}
                                </button>
                                <button
                                  type="button"
                                  className="history-action-btn"
                                  onClick={() => setConfirmDeleteId(null)}
                                >
                                  {en ? 'No' : '取消'}
                                </button>
                              </span>
                            ) : (
                              <button
                                type="button"
                                className="history-action-btn"
                                title={en ? 'Delete session' : '删除记录'}
                                onClick={() => setConfirmDeleteId(item.session_id)}
                              >
                                <Icon name="close" size={12} />
                              </button>
                            )}
                          </div>
                        </div>
                      </>
                    )}
                  </div>
                )
              })}

              {items.length < total && (
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={loadingMore}
                  onClick={() => void load(items.length, true)}
                  style={{ width: '100%', marginTop: 6 }}
                >
                  {loadingMore ? t('加载中…') : t('加载更多')}
                </button>
              )}
            </div>
          )}
        </>
      )}

      {drawerTab === 'schedules' && (
        <div className="history-schedules-pane">
          <form className="history-schedule-form" onSubmit={(e) => void createSchedule(e)}>
            <strong>{en ? 'New Recurring Monitor' : '新建定期自动追踪'}</strong>
            <input
              type="text"
              className="input-field"
              value={newSchedTitle}
              onChange={(e) => setNewSchedTitle(e.target.value)}
              placeholder={en ? 'Monitor name (e.g. Weekly AI Agent Radar)' : '追踪名称（如：每周多智能体架构进展）'}
            />
            <textarea
              className="input-field"
              rows={2}
              maxLength={2000}
              value={newSchedQuery}
              onChange={(e) => setNewSchedQuery(e.target.value)}
              placeholder={en ? 'Research prompt to run automatically…' : '定期自动执行的研究问题…'}
            />
            <div style={{ display: 'flex', gap: 8 }}>
              <select
                className="input-field"
                value={newSchedCadence}
                onChange={(e) => setNewSchedCadence(e.target.value as 'daily' | 'weekly' | 'monthly')}
              >
                <option value="daily">{en ? 'Daily' : '每日追踪'}</option>
                <option value="weekly">{en ? 'Weekly' : '每周追踪'}</option>
                <option value="monthly">{en ? 'Monthly' : '每月追踪'}</option>
              </select>
              <button type="submit" className="history-new-btn" disabled={!scheduleQueryValid}>
                {en ? 'Add' : '添加'}
              </button>
            </div>
            <input
              type="url"
              className="input-field"
              value={newSchedWebhook}
              onChange={(e) => setNewSchedWebhook(e.target.value)}
              placeholder={en ? 'Optional completion webhook URL (Feishu / Slack)' : '可选：完成后推送 Webhook URL（飞书/钉钉/Slack）'}
            />
          </form>

          {schedLoading ? (
            <p className="field-hint">{t('加载定期追踪…')}</p>
          ) : schedules.length === 0 ? (
            <p className="field-hint">{en ? 'No recurring monitors yet.' : '暂未设置定期追踪，可在上方新建或在报告页一键添加。'}</p>
          ) : (
            <div className="history-list">
              {schedules.map((s) => (
                <div key={s.id} className="history-item-card">
                  <div className="history-item-open" style={{ cursor: 'default' }}>
                    <div className="history-item-head">
                      <span className="history-folder-pill">
                        {s.cadence === 'daily' ? (en ? 'Daily' : '每日') : s.cadence === 'monthly' ? (en ? 'Monthly' : '每月') : (en ? 'Weekly' : '每周')}
                      </span>
                      <span className="field-hint">
                        {!s.enabled ? (en ? 'Paused' : '已暂停')
                          : s.last_error ? (en ? 'Last run failed' : '上次运行失败')
                          : (en ? 'Enabled' : '已启用')}
                      </span>
                    </div>
                    <strong>{s.title}</strong>
                    <div className="history-item-meta">
                      <span>{s.query.slice(0, 72)}</span>
                    </div>
                    <div className="field-hint tabular-nums">
                      {en ? 'Last run' : '上次运行'} · {scheduleTime(s.last_run_at, en)}
                    </div>
                    <div className="field-hint tabular-nums">
                      {en ? 'Next scheduled time' : '下次计划时间'} · {scheduleTime(s.next_run_at, en)}
                    </div>
                    {s.last_error && (
                      <div role="alert" style={{ color: 'var(--warning)', overflowWrap: 'anywhere' }}>
                        {en ? 'Last error' : '最近错误'} · {s.last_error}
                      </div>
                    )}
                  </div>
                  <div className="history-item-actions">
                    <button type="button" className="history-action-btn" onClick={() => void toggleSchedule(s)}>
                      {s.enabled ? (en ? 'Pause' : '暂停') : (en ? 'Resume' : '恢复')}
                    </button>
                    <button
                      type="button"
                      className="history-action-btn is-danger"
                      onClick={() => void removeSchedule(s.id)}
                    >
                      {en ? 'Delete' : '删除'}
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {drawerTab === 'diff' && (
        <div className="history-diff-pane">
          <p className="field-hint" style={{ marginTop: 0 }}>
            {en
              ? 'Compare two completed reports to see new sections, changed metrics, and newly discovered sources.'
              : '选择两份已完成的报告，自动对比新增章节、关键数值变化与新增来源域名。'}
          </p>
          <div className="history-schedule-form">
            <label className="deck-field">
              <span>{en ? 'Baseline Report (Earlier)' : '基准报告（较早）'}</span>
              <select className="input-field" value={leftId} onChange={(e) => setLeftId(e.target.value)}>
                <option value="">{en ? 'Choose report…' : '选择一份已完成报告…'}</option>
                {completedReports.map((r) => (
                  <option key={r.session_id} value={r.session_id}>
                    {(r.title || r.query).slice(0, 48)}
                  </option>
                ))}
              </select>
            </label>
            <label className="deck-field">
              <span>{en ? 'Target Report (Newer)' : '对比报告（较新）'}</span>
              <select className="input-field" value={rightId} onChange={(e) => setRightId(e.target.value)}>
                <option value="">{en ? 'Choose report…' : '选择另一份已完成报告…'}</option>
                {completedReports.map((r) => (
                  <option key={r.session_id} value={r.session_id}>
                    {(r.title || r.query).slice(0, 48)}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              className="history-new-btn"
              style={{ width: '100%', justifyContent: 'center' }}
              disabled={diffLoading || !leftId || !rightId || leftId === rightId}
              onClick={() => void runDiff()}
            >
              {diffLoading ? <TraceLoader /> : <Icon name="layers" size={14} />}
              <span>{en ? 'Compare Reports' : '生成差异对比'}</span>
            </button>
          </div>

          {diffResult && (
            <div className="history-diff-result">
              <div className="history-diff-kpis tabular-nums">
                <div><strong>+{diffResult.summary.sections_added}</strong><span>{en ? 'New sections' : '新增章节'}</span></div>
                <div><strong>{diffResult.summary.sections_changed}</strong><span>{en ? 'Updated' : '变动章节'}</span></div>
                <div><strong>+{diffResult.summary.citations_added}</strong><span>{en ? 'New cites' : '新增引用'}</span></div>
              </div>
              {diffResult.sections_added.length > 0 && (
                <div className="history-diff-block">
                  <strong>{en ? 'Added Sections' : '新增章节'}</strong>
                  <ul>{diffResult.sections_added.map((h) => <li key={h}>+ {h}</li>)}</ul>
                </div>
              )}
              {diffResult.sections_changed.length > 0 && (
                <div className="history-diff-block">
                  <strong>{en ? 'Changed Sections & Metrics' : '内容与数据变动'}</strong>
                  {diffResult.sections_changed.map((c) => (
                    <div key={c.heading} className="history-diff-sec">
                      <span>{c.heading} ({Math.round(c.similarity * 100)}%)</span>
                      {c.added_numbers.length > 0 && (
                        <small>{en ? 'New metrics: ' : '新增数值：'}{c.added_numbers.join(', ')}</small>
                      )}
                    </div>
                  ))}
                </div>
              )}
              {diffResult.summary.new_domains.length > 0 && (
                <div className="history-diff-block">
                  <strong>{en ? 'Newly Discovered Domains' : '新覆盖来源域名'}</strong>
                  <p className="field-hint">{diffResult.summary.new_domains.join(' · ')}</p>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </Drawer>
  )
}

/** Friendly owner-scoped Session Picker replacing raw UUID copy-pasting */
export function SessionPicker({
  value,
  onChange,
  disabled = false,
  placeholder,
}: {
  value: string
  onChange: (sessionId: string) => void
  disabled?: boolean
  placeholder?: string
}) {
  const locale = useLocale()
  const [sessions, setSessions] = useState<ResearchSessionSummary[]>([])
  const [loading, setLoading] = useState(false)

  const refresh = useCallback(async () => {
    setLoading(true)
    try {
      const res = await fetchResearchSessions({ limit: 30 })
      setSessions(res.items)
    } catch {
      /* fallback gracefully if unauthenticated or offline */
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const knownValue = sessions.some((s) => s.session_id === value)

  return (
    <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
      <select
        className="input-field"
        value={value}
        disabled={disabled || loading}
        onChange={(event) => onChange(event.target.value)}
        aria-label={t('选择已有研究会话')}
      >
        <option value="">{placeholder || t('不限定（新建或后续指定）')}</option>
        {value && !knownValue && (
          <option value={value}>{value}</option>
        )}
        {sessions.map((s) => (
          <option key={s.session_id} value={s.session_id}>
            {`${(s.title || s.query).slice(0, 44)}${(s.title || s.query).length > 44 ? '…' : ''} (${formatRelativeTime(s.updated_at || s.created_at, locale)})`}
          </option>
        ))}
      </select>
      <button
        type="button"
        className="icon-button"
        disabled={disabled || loading}
        title={t('刷新列表')}
        aria-label={t('刷新列表')}
        onClick={() => void refresh()}
      >
        <Icon name="refresh" size={15} />
      </button>
    </div>
  )
}
