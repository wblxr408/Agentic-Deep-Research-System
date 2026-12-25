import { useEffect, useMemo, useRef, useState } from 'react'
import { Icon, StatusPill } from './Interface'
import { useAppearance } from './Appearance'
import { fetchResearchSessions, formatRelativeTime } from './http'
import type { ResearchSessionSummary } from './http'
import { t, useLocale } from '../i18n'

interface CommandEntry {
  id: string
  group: string
  label: string
  hint?: string
  icon: string
  run: () => void
}

export function CommandPalette({
  open,
  onClose,
  authenticated,
  isAdmin,
  onNavigate,
  onOpenHistory,
  onOpenSession,
}: {
  open: boolean
  onClose: () => void
  authenticated: boolean
  isAdmin: boolean
  onNavigate: (view: string) => void
  onOpenHistory: () => void
  onOpenSession: (sessionId: string) => void
}) {
  const locale = useLocale()
  const { theme, setTheme, developerMode, setDeveloperMode, language, setLanguage } = useAppearance()
  const [query, setQuery] = useState('')
  const [selectedIndex, setSelectedIndex] = useState(0)
  const [recentSessions, setRecentSessions] = useState<ResearchSessionSummary[]>([])
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!open) return
    setQuery('')
    setSelectedIndex(0)
    const timer = window.setTimeout(() => inputRef.current?.focus(), 10)
    const controller = new AbortController()
    if (authenticated) {
      fetchResearchSessions({ limit: 8, signal: controller.signal })
        .then((res) => setRecentSessions(res.items))
        .catch(() => {})
    }
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [open, authenticated])

  const entries = useMemo<CommandEntry[]>(() => {
    const items: CommandEntry[] = []
    if (authenticated) {
      items.push(
        { id: 'new-research', group: t('快速操作'), label: t('新建研究任务'), hint: t('研究'), icon: 'sparkles', run: () => onNavigate('research-new') },
        { id: 'open-history', group: t('快速操作'), label: t('打开研究历史抽屉'), hint: t('历史'), icon: 'history', run: () => onOpenHistory() },
        { id: 'nav-home', group: t('页面导航'), label: t('前往首页'), icon: 'target', run: () => onNavigate('home') },
        { id: 'nav-documents', group: t('页面导航'), label: t('前往资料库'), icon: 'book', run: () => onNavigate('documents') },
        { id: 'nav-skills', group: t('页面导航'), label: t('前往技能方法'), icon: 'layers', run: () => onNavigate('skills') },
        { id: 'nav-settings', group: t('页面导航'), label: t('前往模型设置'), icon: 'settings', run: () => onNavigate('settings') },
        { id: 'nav-account', group: t('页面导航'), label: t('前往账户与协作'), icon: 'user', run: () => onNavigate('account') },
      )
      if (isAdmin) {
        items.push({ id: 'nav-admin', group: t('页面导航'), label: t('前往管理台'), icon: 'chart', run: () => onNavigate('admin') })
      }
    }
    items.push(
      { id: 'nav-technical', group: t('页面导航'), label: t('查看技术原理与架构'), icon: 'network', run: () => onNavigate('technical') },
      {
        id: 'toggle-dark',
        group: t('显示设置'),
        label: theme === 'ink-teal' ? t('切换为浅色主题（纸白 · 苔绿）') : t('切换为深色主题（墨黑 · 青绿）'),
        icon: 'sparkles',
        run: () => setTheme(theme === 'ink-teal' ? 'paper-moss' : 'ink-teal'),
      },
      {
        id: 'toggle-dev',
        group: t('显示设置'),
        label: developerMode ? t('关闭工程检视模式') : t('开启工程检视模式'),
        hint: developerMode ? 'ON' : 'OFF',
        icon: 'terminal',
        run: () => setDeveloperMode(!developerMode),
      },
      {
        id: 'toggle-lang',
        group: t('显示设置'),
        label: language === 'zh' ? 'Switch to English' : '切换为中文',
        icon: 'command',
        run: () => setLanguage(language === 'zh' ? 'en' : 'zh'),
      },
    )
    for (const s of recentSessions) {
      items.push({
        id: `session:${s.session_id}`,
        group: t('最近研究'),
        label: s.query,
        hint: formatRelativeTime(s.updated_at || s.created_at, locale),
        icon: 'source',
        run: () => onOpenSession(s.session_id),
      })
    }
    return items
  }, [authenticated, isAdmin, theme, developerMode, language, recentSessions, locale, onNavigate, onOpenHistory, onOpenSession, setTheme, setDeveloperMode, setLanguage])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return entries
    return entries.filter(
      (entry) =>
        entry.label.toLowerCase().includes(q) ||
        entry.group.toLowerCase().includes(q) ||
        (entry.hint || '').toLowerCase().includes(q)
    )
  }, [entries, query])

  useEffect(() => {
    setSelectedIndex(0)
  }, [query])

  if (!open) return null

  const execute = (entry: CommandEntry | undefined) => {
    if (!entry) return
    onClose()
    entry.run()
  }

  let runningIndex = 0
  const groups = Array.from(new Set(filtered.map((item) => item.group)))

  return (
    <div
      className="cmdk-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div
        className="cmdk-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t('快捷命令面板')}
        onKeyDown={(event) => {
          if (event.key === 'Escape') {
            event.preventDefault()
            onClose()
          } else if (event.key === 'ArrowDown') {
            event.preventDefault()
            setSelectedIndex((prev) => (filtered.length ? (prev + 1) % filtered.length : 0))
          } else if (event.key === 'ArrowUp') {
            event.preventDefault()
            setSelectedIndex((prev) => (filtered.length ? (prev - 1 + filtered.length) % filtered.length : 0))
          } else if (event.key === 'Enter') {
            event.preventDefault()
            execute(filtered[selectedIndex])
          }
        }}
      >
        <div className="cmdk-input-row">
          <Icon name="search" size={16} />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t('输入页面、操作或历史研究关键词…')}
          />
          <button type="button" className="icon-button" aria-label={t('关闭窗口')} onClick={onClose}>
            <Icon name="close" size={15} />
          </button>
        </div>
        <div className="cmdk-list">
          {filtered.length === 0 ? (
            <div className="cmdk-empty">{t('没有匹配的命令或历史记录')}</div>
          ) : (
            groups.map((group) => (
              <div key={group}>
                <div className="cmdk-group-label">{group}</div>
                {filtered
                  .filter((item) => item.group === group)
                  .map((item) => {
                    const idx = runningIndex++
                    const sessionMatch = item.id.startsWith('session:')
                      ? recentSessions.find((s) => `session:${s.session_id}` === item.id)
                      : undefined
                    return (
                      <button
                        key={item.id}
                        type="button"
                        className={`cmdk-item ${idx === selectedIndex ? 'is-selected' : ''}`}
                        onMouseEnter={() => setSelectedIndex(idx)}
                        onClick={() => execute(item)}
                      >
                        <Icon name={item.icon} size={15} />
                        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1 }}>
                          {item.label}
                        </span>
                        {sessionMatch && <StatusPill status={sessionMatch.status} />}
                        {item.hint && <span className="cmdk-item-hint">{item.hint}</span>}
                      </button>
                    )
                  })}
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  )
}
