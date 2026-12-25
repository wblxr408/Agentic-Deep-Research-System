import { useQuery } from '@tanstack/react-query'
import { useLocale } from '../i18n'
import { Icon } from './Interface'
import { safeJson } from './http'
import { playSound } from '../lib/soundscape'

interface LlmConfigSummary {
  is_configured?: boolean
  provider?: string
  model?: string
  fallback_provider?: string | null
  fallback_model?: string | null
  routing_policy?: {
    stages?: Record<string, unknown>
  } | null
}

interface RecentSessionItem {
  session_id: string
  query: string
  status: string
  has_report?: boolean
  citation_count?: number
  used_total_tokens?: number
  discovered_urls_count?: number
  created_at?: string
  updated_at?: string
}

export interface ResearchMissionRailProps {
  skillsCount: number
  useInternalDocs: boolean
  onOpenModelDeck?: () => void
  onOpenDocuments?: () => void
  onOpenHistory?: () => void
  onSelectSession?: (sessionId: string) => void
  onToggleInternalDocs?: () => void
}

function relativeTimeLabel(iso: string | undefined, en: boolean): string {
  if (!iso) return ''
  const ms = Date.parse(/[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : iso + 'Z')
  if (!Number.isFinite(ms)) return ''
  const diffMin = Math.max(1, Math.round((Date.now() - ms) / 60000))
  if (diffMin < 60) return en ? `${diffMin}m ago` : `${diffMin} 分钟前`
  const diffHr = Math.round(diffMin / 60)
  if (diffHr < 24) return en ? `${diffHr}h ago` : `${diffHr} 小时前`
  const diffDay = Math.round(diffHr / 24)
  return en ? `${diffDay}d ago` : `${diffDay} 天前`
}

function providerCode(provider?: string | null): { suit: string; label: string; tone: string } {
  const key = (provider || '').toLowerCase()
  if (key.includes('openai')) return { suit: '♠', label: 'OpenAI', tone: 'emerald' }
  if (key.includes('anthropic') || key.includes('claude')) return { suit: '♥', label: 'Anthropic', tone: 'coral' }
  if (key.includes('gemini') || key.includes('google')) return { suit: '♦', label: 'Gemini', tone: 'sky' }
  if (key.includes('deepseek')) return { suit: '♣', label: 'DeepSeek', tone: 'indigo' }
  if (key.includes('qwen') || key.includes('dashscope')) return { suit: '♦', label: 'Qwen', tone: 'amber' }
  if (key.includes('ollama') || key.includes('local')) return { suit: '♣', label: 'Ollama', tone: 'slate' }
  return { suit: '♠', label: provider || 'LLM', tone: 'emerald' }
}

export default function ResearchMissionRail({
  skillsCount,
  useInternalDocs,
  onOpenModelDeck,
  onOpenDocuments,
  onOpenHistory,
  onSelectSession,
  onToggleInternalDocs,
}: ResearchMissionRailProps) {
  const locale = useLocale()
  const en = locale === 'en'

  const { data: llmConfig } = useQuery<LlmConfigSummary | null>({
    queryKey: ['studio-rail-llm-status'],
    queryFn: async () => {
      const res = await fetch('/api/v1/config/llm')
      if (!res.ok) return null
      return safeJson<LlmConfigSummary>(res)
    },
    staleTime: 30_000,
  })

  const { data: recentData } = useQuery<{ items: RecentSessionItem[] } | null>({
    queryKey: ['studio-rail-recent-sessions'],
    queryFn: async () => {
      const res = await fetch('/api/v1/research?limit=6')
      if (!res.ok) return null
      return safeJson<{ items: RecentSessionItem[] }>(res)
    },
    staleTime: 15_000,
  })

  const masterProv = providerCode(llmConfig?.provider)
  const fallbackProv = llmConfig?.fallback_provider ? providerCode(llmConfig.fallback_provider) : null
  const modelName = llmConfig?.model || (en ? 'Default Route' : '默认模型路由')
  const recentItems = recentData?.items?.slice(0, 5) || []
  const configuredStages = llmConfig?.routing_policy?.stages
    ? Object.keys(llmConfig.routing_policy.stages).length
    : 0

  return (
    <aside className="studio-mission-rail" aria-label={en ? 'Mission & Model Rail' : '任务与模型侧栏'}>
      {/* Section 1: Active Model Hand Mini-Deck */}
      <section className="rail-module rail-model-module" data-cindy-spot="">
        <div className="rail-module-head">
          <span className="rail-kicker">{en ? 'MODEL HAND' : '当前出牌阵容'}</span>
          <span className={`rail-live-pill ${llmConfig?.is_configured !== false ? 'is-ready' : ''}`}>
            <i aria-hidden="true" />
            <span>{llmConfig?.is_configured !== false ? (en ? 'Ready' : '就绪') : (en ? 'Setup' : '待配置')}</span>
          </span>
        </div>

        {/* Miniature Fanned 3-Card Hand Visual */}
        <div className="mini-hand-fan" aria-hidden="true">
          <div className="mini-card is-back-left">
            <span>{fallbackProv ? fallbackProv.suit : '♦'}</span>
            <small>{fallbackProv ? fallbackProv.label : 'Fallback'}</small>
          </div>
          <div className="mini-card is-back-right">
            <span>♣</span>
            <small>{configuredStages > 0 ? `${configuredStages} Stages` : '5-Stage'}</small>
          </div>
          <div className={`mini-card is-master is-${masterProv.tone}`}>
            <div className="mini-card-top">
              <span className="mini-card-suit">{masterProv.suit}</span>
              <span className="mini-card-role">MASTER</span>
            </div>
            <strong className="mini-card-prov">{masterProv.label}</strong>
            <span className="mini-card-model">{modelName}</span>
          </div>
        </div>

        {/* 5-Stage Active Routing Micro Dots */}
        <div className="mini-stage-dots" aria-label={en ? '5-stage routing status' : '五阶段模型路由'}>
          {[
            ['P', en ? 'Plan' : '规划'],
            ['S', en ? 'Search' : '扫源'],
            ['A', en ? 'Analyze' : '精读'],
            ['V', en ? 'Verify' : '核验'],
            ['R', en ? 'Report' : '成稿'],
          ].map(([code, tip]) => (
            <span key={code} className="mini-stage-dot" title={tip}>
              <i aria-hidden="true" />
              <span>{code}</span>
            </span>
          ))}
        </div>

        {onOpenModelDeck && (
          <button
            type="button"
            className="rail-deck-cta cindy-press"
            onClick={() => {
              playSound('card.draw')
              onOpenModelDeck()
            }}
          >
            <Icon name="sparkles" size={13} />
            <span>{en ? 'Draw & Route Deck' : '抽卡配模型'}</span>
            <Icon name="external" size={12} />
          </button>
        )}
      </section>

      {/* Section 2: Recent Research Missions */}
      <section className="rail-module rail-missions-module">
        <div className="rail-module-head">
          <span className="rail-kicker">{en ? 'RECENT MISSIONS' : '近期研究任务'}</span>
          {onOpenHistory && (
            <button
              type="button"
              className="rail-inline-link"
              onClick={() => {
                playSound('ui.drawerOpen')
                onOpenHistory()
              }}
            >
              <span>{en ? 'All' : '全部'}</span>
              <Icon name="arrow" size={11} />
            </button>
          )}
        </div>

        {recentItems.length > 0 ? (
          <div className="rail-mission-list">
            {recentItems.map((item) => {
              const isRunning = item.status === 'running' || item.status === 'pending'
              const isDone = item.status === 'completed'
              return (
                <button
                  key={item.session_id}
                  type="button"
                  className="rail-mission-row"
                  data-cindy-spot=""
                  onClick={() => {
                    playSound('ui.click')
                    onSelectSession?.(item.session_id)
                  }}
                >
                  <div className="rail-mission-top">
                    <span className={`rail-mission-dot ${isRunning ? 'is-live' : isDone ? 'is-done' : 'is-paused'}`} />
                    <span className="rail-mission-state">
                      {isRunning
                        ? (en ? 'Live' : '执行中')
                        : isDone
                          ? (en ? 'Completed' : '已完成')
                          : (en ? 'Saved' : '已保存')}
                    </span>
                    <span className="rail-mission-time tabular-nums">
                      {relativeTimeLabel(item.updated_at || item.created_at, en)}
                    </span>
                  </div>
                  <strong className="rail-mission-query">{item.query}</strong>
                  <div className="rail-mission-chips tabular-nums">
                    {typeof item.discovered_urls_count === 'number' && item.discovered_urls_count > 0 && (
                      <span>{item.discovered_urls_count} {en ? 'pages' : '网页'}</span>
                    )}
                    {typeof item.citation_count === 'number' && item.citation_count > 0 && (
                      <span>{item.citation_count} {en ? 'cites' : '引用'}</span>
                    )}
                    {typeof item.used_total_tokens === 'number' && item.used_total_tokens > 0 && (
                      <span>{(item.used_total_tokens / 1000).toFixed(1)}k tok</span>
                    )}
                  </div>
                </button>
              )
            })}
          </div>
        ) : (
          <div className="rail-mission-empty">
            <p>{en ? 'Your multi-wave research runs & resumable checkpoints will appear here.' : '发起研究后，可随时在此一键续接断点、对比历史版本或复盘证据链。'}</p>
          </div>
        )}
      </section>

      {/* Section 3: Live Search & Corpus Engines Pulse */}
      <section className="rail-module rail-engines-module">
        <div className="rail-module-head">
          <span className="rail-kicker">{en ? 'ENGINE MATRIX' : '检索与知识脉冲'}</span>
          <span className="rail-engine-badge tabular-nums">15+</span>
        </div>

        <div className="rail-engine-grid">
          <div className="rail-engine-tile is-active">
            <span className="rail-engine-pulse" aria-hidden="true" />
            <div>
              <strong>{en ? '15 Web Engines' : '15 路公网引擎'}</strong>
              <small>{en ? 'Multi-wave fan-out' : '并发去重与快取'}</small>
            </div>
          </div>

          <div className="rail-engine-tile is-active">
            <span className="rail-engine-pulse" aria-hidden="true" />
            <div>
              <strong>OpenAlex · arXiv</strong>
              <small>{en ? 'Academic OA PDF' : '学术元数据与原文'}</small>
            </div>
          </div>

          <button
            type="button"
            className={`rail-engine-tile is-interactive ${useInternalDocs ? 'is-active' : ''}`}
            onClick={() => {
              playSound('ui.toggle', { pitchIndex: useInternalDocs ? 0 : 1 })
              if (onToggleInternalDocs) onToggleInternalDocs()
              else onOpenDocuments?.()
            }}
          >
            <span className="rail-engine-pulse" aria-hidden="true" />
            <div>
              <strong>{en ? 'Local RAG Corpus' : '本地 RAG 资料库'}</strong>
              <small>{useInternalDocs ? (en ? 'Mounted in query' : '已挂载本次检索') : (en ? 'Click to mount' : '点击挂载私有库')}</small>
            </div>
          </button>

          <div className="rail-engine-tile is-active">
            <span className="rail-engine-pulse" aria-hidden="true" />
            <div>
              <strong>{en ? 'Method Skills' : 'Skills 方法库'}</strong>
              <small className="tabular-nums">
                {skillsCount > 0
                  ? (en ? `${skillsCount} active skills` : `${skillsCount} 项可用技能`)
                  : (en ? 'Auto-matched' : '按阶段自动匹配')}
              </small>
            </div>
          </div>
        </div>
      </section>
    </aside>
  )
}
