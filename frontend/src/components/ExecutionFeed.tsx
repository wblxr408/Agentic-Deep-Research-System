import { useLocale, t, localeCode } from '../i18n'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { SSEvent } from '../hooks/useSSE'
import { Icon } from './Interface'
import { playSound } from '../lib/soundscape'

import { agentNames, executionItems } from './researchExecution'
export { agentNames } from './researchExecution'

function roleCategory(role?: string): string {
  const key = (role || '').toLowerCase()
  if (key.includes('plan')) return 'planner'
  if (key.includes('search')) return 'search'
  if (key.includes('browser') || key.includes('read')) return 'browser'
  if (key.includes('rag') || key.includes('retriev')) return 'rag'
  if (key.includes('analy')) return 'analyst'
  if (key.includes('reflect') || key.includes('verif') || key.includes('audit')) return 'reflection'
  if (key.includes('report') || key.includes('deliver')) return 'report'
  return 'default'
}

export default function ExecutionFeed({
  events,
  connection,
  status,
}: {
  events: SSEvent[]
  connection: string
  status: string
}) {
  const locale = useLocale()
  const [agent, setAgent] = useState('all')
  const [following, setFollowing] = useState(true)
  const [limit, setLimit] = useState(100)
  const scroller = useRef<HTMLDivElement>(null)
  const items = useMemo(() => executionItems(events), [events, locale])
  const roles = [...new Set(items.map((item) => item.role).filter(Boolean))]
  const filtered = items.filter((item) => agent === 'all' || item.role === agent)
  const shown = filtered.slice(-limit)

  useEffect(() => {
    if (following && scroller.current) {
      scroller.current.scrollTop = scroller.current.scrollHeight
    }
  }, [items, following, agent])

  const handleScroll = () => {
    const el = scroller.current
    if (!el) return
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
    if (distanceFromBottom > 36 && following) {
      setFollowing(false)
    } else if (distanceFromBottom <= 20 && !following) {
      setFollowing(true)
    }
  }

  const jumpToLatest = () => {
    playSound('ui.click')
    setFollowing(true)
    if (scroller.current) {
      scroller.current.scrollTo({
        top: scroller.current.scrollHeight,
        behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
      })
    }
  }

  const live = ['running', 'pending'].includes(status)
  return (
    <section className="execution-feed" aria-label={t('SSE 实时执行反馈')}>
      <header className="execution-feed-heading">
        <div>
          <Icon name="network" size={17} />
          <h2>{t('执行反馈')}</h2>
          <span className={`feed-connection ${live && connection === 'connected' ? 'is-live' : ''}`}>
            {live
              ? connection === 'connected'
                ? t('SSE 实时推送')
                : connection === 'error'
                  ? t('正在重连')
                  : t('连接中')
              : t('执行记录')}
          </span>
          {filtered.length > 0 && (
            <span className="tag tabular-nums">{filtered.length}</span>
          )}
        </div>
        <div>
          <label>
            {t('角色')}
            <select
              aria-label={t('筛选执行角色')}
              value={agent}
              onChange={(event) => {
                playSound('ui.click')
                setAgent(event.target.value)
                setLimit(100)
              }}
            >
              <option value="all">{t('全部')}</option>
              {roles.map((role) => (
                <option key={role} value={role}>
                  {agentNames[role] || role}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className="btn-ghost"
            aria-pressed={following}
            onClick={() => {
              playSound('ui.toggle', { pitchIndex: following ? 0 : 1 })
              setFollowing((value) => !value)
            }}
          >
            {following ? t('停止跟随') : t('跟随最新')}
          </button>
        </div>
      </header>
      <div className="execution-feed-body">
        <div
          className="execution-feed-scroll"
          ref={scroller}
          onScroll={handleScroll}
          tabIndex={0}
          aria-label={t('执行事件列表')}
        >
          {filtered.length > limit && (
            <button
              type="button"
              className="btn-ghost"
              onClick={() => {
                playSound('ui.click')
                setFollowing(false)
                setLimit((value) => value + 100)
              }}
            >
              {t('显示更早事件')}
            </button>
          )}
          {!shown.length && (
            <p className="feed-empty">{live ? t('等待执行事件') : t('暂无保留事件')}</p>
          )}
          <ol>
            {shown.map((item) => (
              <li
                key={item.id}
                data-role={roleCategory(item.role)}
                className={`${item.error ? 'is-error' : ''} ${live ? 'is-live-row' : ''}`}
              >
                <time>
                  {item.time && Number.isFinite(Date.parse(item.time))
                    ? new Date(item.time).toLocaleTimeString(localeCode(), { hour12: false })
                    : '—'}
                </time>
                <div>
                  <div className="feed-event-heading">
                    <span className="feed-role-pill" data-role={roleCategory(item.role)}>
                      {agentNames[item.role] || item.role || t('研究流程')}
                    </span>
                    <span className="feed-event-label">{item.label}</span>
                    {item.tool && <code>{item.tool}</code>}
                  </div>
                  {item.query && <p className="feed-query">{item.query}</p>}
                  {item.detail && <p className="feed-detail">{item.detail}</p>}
                </div>
              </li>
            ))}
          </ol>
        </div>

        {!following && shown.length > 4 && (
          <button type="button" className="feed-jump-pill" onClick={jumpToLatest}>
            <span>↓ {locale === 'en' ? 'Jump to latest' : '回到最新事件'}</span>
          </button>
        )}
      </div>
    </section>
  )
}
