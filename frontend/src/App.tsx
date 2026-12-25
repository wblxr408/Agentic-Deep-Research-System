import { useLocale, t, uiMessage } from './i18n'
import { lazy, Suspense, useState, useCallback, useEffect, useRef } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { AuthState, Account } from './components/AuthGate'
import { AppearanceProvider, AppearanceControls, useAppearance } from './components/Appearance'
import { Icon, PageSkeleton, StatusPill, TraceLoader } from './components/Interface'
import { ToastProvider } from './components/Toast'
import { ErrorBoundary } from './components/ErrorBoundary'
import { CommandPalette } from './components/CommandPalette'
import { ResearchHistoryDrawer } from './components/ResearchHistoryDrawer'
import { fetchLLMStatus, fetchResearchSessions, formatRelativeTime } from './components/http'
import type { LLMStatusSummary, ResearchSessionSummary } from './components/http'
import BrandMark from './components/BrandMark'
import EditorialLanding from './components/EditorialLanding'
import { SharedReportView } from './components/ShowcaseAndSharedViews'
import { startCindyMotion } from './lib/cindyMotion'
import { playSound, useSoundscape } from './lib/soundscape'

const ResearchDashboard = lazy(() => import('./components/ResearchDashboard'))
const LLMConfigPanel = lazy(() => import('./components/LLMConfigPanel'))
const DocumentManager = lazy(() => import('./components/DocumentManager'))
const SkillManager = lazy(() => import('./components/SkillManager'))
const AuthGate = lazy(() => import('./components/AuthGate'))
const AccountPanel = lazy(() => import('./components/AccountPanel'))
const AdminConsole = lazy(() => import('./components/AdminConsole'))
const TechnicalDocs = lazy(() => import('./components/TechnicalDocs'))

const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 60_000, retry: 1 } } })

export type View =
  | 'home'
  | 'research'
  | 'settings'
  | 'documents'
  | 'skills'
  | 'technology'
  | 'login'
  | 'register'
  | 'account'
  | 'admin'

const VALID_VIEWS: readonly View[] = [
  'home', 'research', 'settings', 'documents', 'skills',
  'technology', 'login', 'register', 'account', 'admin',
]

function initialView(): View {
  const params = new URLSearchParams(window.location.search)
  const view = params.get('view')
  if (view && VALID_VIEWS.includes(view as View)) return view as View
  return params.has('session') ? 'research' : 'home'
}

function initialSessionFromUrl(): string | null {
  return new URLSearchParams(window.location.search).get('session')
}

function initialShareTokenFromUrl(): string | null {
  return new URLSearchParams(window.location.search).get('share')
}

const HOME_PRESETS_ZH = [
  { label: '行业格局分析', query: '深度分析 2025 年全球 AI 编程助手市场的竞争格局、定价策略与企业落地瓶颈' },
  { label: '学术文献综述', query: '梳理近两年多智能体深度研究系统（Deep Research Agents）的评测基准、架构演进与主要局限' },
  { label: '竞品与技术对比', query: '对比分析主流向量数据库与混合检索架构在百万级文档 RAG 场景下的延迟、召回与运维成本' },
  { label: '机构与团队研究', query: '调研头部开源大模型实验室在长上下文推理与工具调用方向的近期论文与技术路线' },
]

const HOME_PRESETS_EN = [
  { label: 'Market landscape', query: 'Analyze the 2025 global AI coding assistant market landscape, pricing tiers, and enterprise adoption blockers' },
  { label: 'Literature review', query: 'Survey recent multi-agent Deep Research architectures, evaluation benchmarks, and reliability bottlenecks' },
  { label: 'Tech comparison', query: 'Compare hybrid search and vector database architectures for million-scale document RAG latency and recall' },
  { label: 'Organization profile', query: 'Profile leading open-weights AI labs focusing on long-context reasoning and tool-use reliability' },
]

function SoundscapeToggle({ en }: { en: boolean }) {
  const { mode, cycleMode } = useSoundscape()
  const label =
    mode === 'off'
      ? en
        ? 'Sound: Off (click to enable subtle UI audio)'
        : '声效：关闭（点击开启轻柔微交互音效）'
      : mode === 'subtle'
        ? en
          ? 'Sound: Subtle (click for standard)'
          : '声效：轻柔（点击切换为标准）'
        : en
          ? 'Sound: Standard (click to mute)'
          : '声效：标准（点击静音）'

  return (
    <button
      type="button"
      className="soundscape-toggle"
      data-sound-mode={mode}
      onClick={() => cycleMode()}
      aria-label={label}
      title={label}
    >
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M11 5 6 9H3v6h3l5 4V5Z" />
        {mode === 'off' ? (
          <path d="m16 9 5 6m0-6-5 6" />
        ) : mode === 'subtle' ? (
          <path d="M15.5 8.5a5 5 0 0 1 0 7" />
        ) : (
          <>
            <path d="M15.5 8.5a5 5 0 0 1 0 7" />
            <path d="M18.5 5.5a9 9 0 0 1 0 13" />
          </>
        )}
      </svg>
      <span className="soundscape-toggle-dot" aria-hidden="true" />
    </button>
  )
}

function Header({
  view,
  navigate,
  auth,
  llmStatus,
  runningSession,
  onOpenSession,
  isEditorialLanding,
  isDarkHero,
  onOpenCommand,
  onOpenHistory,
  onOpenNavDrawer,
}: {
  view: View
  navigate: (view: View, opts?: { sessionId?: string | null; resetSession?: boolean }) => void
  auth: AuthState | null
  llmStatus: LLMStatusSummary | null
  runningSession?: ResearchSessionSummary | null
  onOpenSession?: (sessionId: string) => void
  isEditorialLanding: boolean
  isDarkHero: boolean
  onOpenCommand: () => void
  onOpenHistory: () => void
  onOpenNavDrawer: () => void
}) {
  useLocale()
  const { language } = useAppearance()
  const en = language === 'en'

  return (
    <header
      className={`site-header ${isEditorialLanding ? 'is-editorial-landing' : ''} ${
        isDarkHero ? 'is-dark-hero' : ''
      }`}
    >
      <a
        className="brand"
        href="?view=home"
        onClick={(event) => {
          event.preventDefault()
          navigate('home')
        }}
        aria-label={t('DeepIntel 首页')}
      >
        <BrandMark size={26} />
        <span>
          DeepIntel<span className="brand-period">.</span>
        </span>
        <span className="brand-edition-tag">2026</span>
      </a>

      <nav className="primary-nav" aria-label={t('主导航')}>
        <button
          type="button"
          aria-current={view === 'research' ? 'page' : undefined}
          onClick={() => navigate('research')}
        >
          {en ? 'Research' : t('研究')}
        </button>
        <button
          type="button"
          aria-current={view === 'documents' ? 'page' : undefined}
          onClick={() => navigate('documents')}
        >
          {en ? 'Sources' : t('资料')}
        </button>
        <button
          type="button"
          aria-current={view === 'skills' ? 'page' : undefined}
          onClick={() => navigate('skills')}
        >
          Skills
        </button>
        {auth?.user?.role === 'admin' && (
          <button
            type="button"
            aria-current={view === 'admin' ? 'page' : undefined}
            onClick={() => navigate('admin')}
          >
            {t('控制台')}
          </button>
        )}
        <a
          href="?view=technology"
          onClick={(event) => {
            event.preventDefault()
            navigate('technology')
          }}
        >
          {en ? 'Architecture' : t('技术原理')}
        </a>
      </nav>

      <div className="header-tools">
        {runningSession && onOpenSession && (
          <button
            type="button"
            className="header-running-pill"
            onClick={() => onOpenSession(runningSession.session_id)}
            title={runningSession.query}
          >
            <span className="header-running-dot" aria-hidden="true" />
            <span>
              {runningSession.pending_approval_count > 0
                ? (en ? 'Approval needed' : '待你确认')
                : (en ? 'Researching…' : '研究进行中')}
            </span>
          </button>
        )}

        <button
          type="button"
          className="header-cmd-trigger"
          onClick={onOpenCommand}
          aria-label={t('快捷命令面板')}
          title={`${t('快捷命令')} (Ctrl+K)`}
        >
          <Icon name="search" size={14} />
          <span>{t('快捷命令')}</span>
          <kbd>⌘K</kbd>
        </button>

        {auth?.authenticated && (
          <button
            type="button"
            className="icon-button"
            aria-label={t('研究历史')}
            title={t('研究历史')}
            onClick={onOpenHistory}
          >
            <Icon name="history" size={17} />
          </button>
        )}

        <SoundscapeToggle en={en} />

        <AppearanceControls />

        {auth?.authenticated && (
          <button
            type="button"
            className="icon-button"
            aria-current={view === 'settings' ? 'page' : undefined}
            aria-label={t('模型设置')}
            title={
              llmStatus?.is_configured
                ? `${t('模型设置')} · ${llmStatus.provider}/${llmStatus.model}`
                : `${t('模型设置')} · ${t('未配置')}`
            }
            onClick={() => navigate('settings')}
          >
            <Icon name="settings" size={17} />
            {llmStatus && (
              <span
                className={`icon-button-badge ${llmStatus.is_configured ? 'is-ready' : ''}`}
                aria-hidden="true"
              />
            )}
          </button>
        )}

        <div className="header-auth">
          {auth?.authenticated && auth.user ? (
            <button
              type="button"
              className="header-account"
              onClick={() => navigate('account')}
              aria-label={t('账号：{0}', auth.user.username)}
            >
              <span>{auth.user.username}</span>
              <span className="header-role">
                {auth.user.role === 'admin' ? t('管理员') : t('普通用户')}
              </span>
            </button>
          ) : (
            <>
              <button
                type="button"
                className="header-login-btn"
                onClick={() => navigate('login')}
              >
                {en ? 'Log in' : t('登录')}
              </button>
              {auth?.registration_enabled && (
                <button
                  type="button"
                  className="header-register"
                  onClick={() => navigate('register')}
                >
                  {en ? 'Sign up' : t('注册')}
                </button>
              )}
            </>
          )}
        </div>

        <button
          type="button"
          className="header-drawer-btn"
          onClick={onOpenNavDrawer}
          aria-label={en ? 'Navigation menu' : '打开导航菜单'}
          title={en ? 'Navigation menu' : '导航菜单'}
        >
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M2 5h12M2 11h12" stroke="currentColor" strokeWidth="1.6" strokeLinecap="square" />
          </svg>
        </button>
      </div>
    </header>
  )
}

function Home({
  navigate,
  auth,
  llmStatus,
  onLaunchPrompt,
  onOpenSession,
  onOpenHistory,
  onHeroVisibilityChange,
}: {
  navigate: (view: View, opts?: { sessionId?: string | null; resetSession?: boolean }) => void
  auth: AuthState | null
  llmStatus: LLMStatusSummary | null
  onLaunchPrompt: (prompt: string, autoStart: boolean) => void
  onOpenSession: (sessionId: string) => void
  onOpenHistory: () => void
  onHeroVisibilityChange: (overHero: boolean) => void
}) {
  const locale = useLocale()
  const en = locale === 'en'
  const [quickPrompt, setQuickPrompt] = useState('')
  const [recentSessions, setRecentSessions] = useState<ResearchSessionSummary[]>([])
  const [loadingRecent, setLoadingRecent] = useState(false)

  useEffect(() => {
    if (!auth?.authenticated) {
      setRecentSessions([])
      return
    }
    onHeroVisibilityChange(false)
    const controller = new AbortController()
    setLoadingRecent(true)
    fetchResearchSessions({ limit: 6, signal: controller.signal })
      .then((res) => setRecentSessions(res.items))
      .catch(() => {})
      .finally(() => setLoadingRecent(false))
    return () => controller.abort()
  }, [auth?.authenticated, auth?.user?.id, onHeroVisibilityChange])

  const presets = en ? HOME_PRESETS_EN : HOME_PRESETS_ZH

  if (!auth?.authenticated) {
    return (
      <EditorialLanding
        registrationEnabled={Boolean(auth?.registration_enabled ?? true)}
        onNavigate={(target) => navigate(target)}
        onHeroVisibilityChange={onHeroVisibilityChange}
      />
    )
  }

  const totalCitations = recentSessions.reduce((acc, s) => acc + (s.citation_count || 0), 0)
  const totalTokens = recentSessions.reduce((acc, s) => acc + (s.used_total_tokens || 0), 0)
  const completedCount = recentSessions.filter((s) => s.has_report).length

  return (
    <>
      <div className="home-shell">
        {llmStatus && !llmStatus.is_configured && (
          <div className="home-setup-banner" role="status">
            <div className="home-setup-banner-copy">
              <Icon name="alert" size={18} />
              <span>{t('尚未配置个人模型密钥，发起研究前请先完成模型配置。')}</span>
            </div>
            <button type="button" className="btn-primary" onClick={() => navigate('settings')}>
              {t('立即配置模型')}
            </button>
          </div>
        )}

        <div className="di-home-hero-band">
          <div className="home-command-head">
            <div>
              <div className="di-workspace-kicker">
                <span className="di-eyebrow-num">ADRS v1.3</span>
                <span>{en ? 'ACTIVE WORKSPACE' : '可信续接研究工作台'}</span>
              </div>
              <h1>{t('研究工作台')}</h1>
              <p>{t('输入研究问题，系统将自动规划路径、检索多源证据并生成可追溯报告。')}</p>
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="btn-secondary" onClick={onOpenHistory}>
                <Icon name="history" size={15} />
                <span>{t('全部历史')}</span>
              </button>
            </div>
          </div>

          <div className="di-kpi-strip" aria-label={en ? 'Workspace metrics' : '工作区概览'}>
            <div className="di-kpi-cell">
              <div className="di-kpi-label">{en ? 'ACTIVE MODEL' : '当前模型路由'}</div>
              <div
                className="di-kpi-val"
                title={llmStatus?.is_configured ? `${llmStatus.provider}/${llmStatus.model}` : undefined}
              >
                {llmStatus?.is_configured ? `${llmStatus.provider}/${llmStatus.model}` : (en ? 'Not configured' : '待配置')}
              </div>
            </div>
            <div className="di-kpi-cell">
              <div className="di-kpi-label">{en ? 'RECENT REPORTS' : '近期已成稿'}</div>
              <div className="di-kpi-val">
                {completedCount} / {recentSessions.length}
              </div>
            </div>
            <div className="di-kpi-cell">
              <div className="di-kpi-label">{en ? 'CITED SOURCES' : '累计核验引用'}</div>
              <div className="di-kpi-val">{totalCitations}</div>
            </div>
            <div className="di-kpi-cell">
              <div className="di-kpi-label">{en ? 'RECENT TOKENS' : '近期 Token 用量'}</div>
              <div className="di-kpi-val">{totalTokens.toLocaleString()}</div>
            </div>
          </div>
        </div>

        <form
          className="home-quick-box"
          onSubmit={(event) => {
            event.preventDefault()
            onLaunchPrompt(quickPrompt.trim(), false)
          }}
        >
          <textarea
            value={quickPrompt}
            onChange={(event) => setQuickPrompt(event.target.value)}
            onKeyDown={(event) => {
              if ((event.metaKey || event.ctrlKey) && event.key === 'Enter' && quickPrompt.trim().length >= 5) {
                event.preventDefault()
                onLaunchPrompt(quickPrompt.trim(), false)
              }
            }}
            placeholder={t('输入想深入研究的问题，例如：比较 2025 年多智能体检索增强框架的评测方法与局限…')}
            aria-label={t('快速发起研究')}
          />
          <div className="home-quick-footer">
            <div className="home-quick-presets">
              {presets.map((preset) => (
                <button
                  key={preset.label}
                  type="button"
                  className="preset-chip"
                  onClick={() => setQuickPrompt(preset.query)}
                >
                  <Icon name="sparkles" size={12} />
                  <span>{preset.label}</span>
                </button>
              ))}
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => onLaunchPrompt(quickPrompt.trim(), false)}
              >
                {t('完整选项发起')}
              </button>
              <button
                type="submit"
                className="btn-primary"
                disabled={quickPrompt.trim().length < 5}
                onClick={(event) => {
                  event.preventDefault()
                  onLaunchPrompt(quickPrompt.trim(), true)
                }}
              >
                <span>{t('开始深度研究')}</span>
                <Icon name="arrow" size={15} />
              </button>
            </div>
          </div>
        </form>

        <section className="home-section" aria-label={t('最近研究')}>
          <div className="home-section-head">
            <h2>{t('最近研究')}</h2>
            <button type="button" className="btn-ghost" onClick={onOpenHistory}>
              <span>{t('查看全部历史')}</span>
              <Icon name="arrow" size={14} />
            </button>
          </div>
          {loadingRecent ? (
            <div className="home-session-grid">
              {[0, 1, 2].map((idx) => (
                <div key={idx} className="skeleton-block" style={{ height: 112 }} />
              ))}
            </div>
          ) : recentSessions.length === 0 ? (
            <div className="collection-empty" style={{ padding: '36px 20px' }}>
              <Icon name="sparkles" size={22} />
              <h3>{t('还没有历史研究记录')}</h3>
              <p>{t('在上方输入研究问题，即可启动你的第一份可追溯深度报告。')}</p>
            </div>
          ) : (
            <div className="home-session-grid">
              {recentSessions.map((item) => (
                <button
                  key={item.session_id}
                  type="button"
                  className="home-session-card"
                  data-cindy-spot=""
                  onClick={() => onOpenSession(item.session_id)}
                >
                  <div className="home-session-card-top">
                    <StatusPill
                      status={item.pending_approval_count > 0 ? 'awaiting_approval' : item.status}
                    />
                    <span className="field-hint">
                      {formatRelativeTime(item.updated_at || item.created_at, locale)}
                    </span>
                  </div>
                  <strong>{item.query}</strong>
                  <div className="home-session-meta">
                    {item.citation_count > 0 && (
                      <span>
                        {item.citation_count} {t('篇引用')}
                      </span>
                    )}
                    {item.used_total_tokens > 0 && (
                      <span>{item.used_total_tokens.toLocaleString()} tokens</span>
                    )}
                    {item.has_report && <span>{t('已生成报告')}</span>}
                  </div>
                </button>
              ))}
            </div>
          )}
        </section>

        <section className="home-section" aria-label={t('工作区入口')}>
          <div className="home-pillars">
            <button type="button" className="home-pillar-card" data-cindy-spot="" onClick={() => navigate('documents')}>
              <div className="home-pillar-head">
                <span className="home-pillar-icon"><Icon name="book" size={18} /></span>
                <Icon name="arrow" size={15} />
              </div>
              <h3>{t('资料库管理')}</h3>
              <p>{t('上传并索引本地 PDF、文档与网页来源，作为研究时的私域证据池。')}</p>
            </button>

            <button type="button" className="home-pillar-card" data-cindy-spot="" onClick={() => navigate('skills')}>
              <div className="home-pillar-head">
                <span className="home-pillar-icon"><Icon name="layers" size={18} /></span>
                <Icon name="arrow" size={15} />
              </div>
              <h3>{t('技能方法库')}</h3>
              <p>{t('按研究阶段组合检索、分析、评测与绘图方法，控制研究风格。')}</p>
            </button>

            <button type="button" className="home-pillar-card" data-cindy-spot="" onClick={() => navigate('settings')}>
              <div className="home-pillar-head">
                <span className="home-pillar-icon"><Icon name="settings" size={18} /></span>
                <Icon name="arrow" size={15} />
              </div>
              <h3>{t('模型与路由')}</h3>
              <p>{t('配置多服务商模型、回退策略与连接测试，按个人账户安全隔离。')}</p>
            </button>
          </div>
        </section>
      </div>

      <footer className="site-footer">
        <span className="footer-brand">
          <BrandMark size={22} />
          <span>DeepIntel.</span>
        </span>
        <button type="button" onClick={() => navigate('technology')}>
          {t('了解系统架构')} →
        </button>
      </footer>
    </>
  )
}

function Workspace() {
  const locale = useLocale()
  const [shareToken, setShareToken] = useState<string | null>(initialShareTokenFromUrl)
  const [view, setView] = useState<View>(initialView)
  const [activeSessionId, setActiveSessionId] = useState<string | null>(initialSessionFromUrl)
  const [researchVisited, setResearchVisited] = useState(() => initialView() === 'research')
  const [auth, setAuth] = useState<AuthState | null>(null)
  const [authError, setAuthError] = useState<string | null>(null)
  const [llmStatus, setLlmStatus] = useState<LLMStatusSummary | null>(null)
  const [runningSession, setRunningSession] = useState<ResearchSessionSummary | null>(null)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [commandOpen, setCommandOpen] = useState(false)
  const [navDrawerOpen, setNavDrawerOpen] = useState(false)
  const [overHero, setOverHero] = useState(() => initialView() === 'home')
  const [pendingPrompt, setPendingPrompt] = useState<{ text: string; autoStart: boolean; id: number } | null>(null)
  const prevRunningIdRef = useRef<string | null>(null)

  const authRequest = useRef(0)
  const identity = useRef<string | null>(null)
  const identityKnown = useRef(false)
  const lastAuthRefreshRef = useRef(0)

  const refreshLLMStatus = useCallback(async () => {
    const status = await fetchLLMStatus()
    if (status) setLlmStatus(status)
  }, [])

  const clearPrivateState = useCallback(async () => {
    setAuth(null)
    setLlmStatus(null)
    setResearchVisited(false)
    setActiveSessionId(null)
    await queryClient.cancelQueries()
    queryClient.clear()
    const url = new URL(window.location.href)
    url.searchParams.delete('session')
    window.history.replaceState(null, '', url)
  }, [])

  const refreshAuth = useCallback(async (background = false) => {
    const now = Date.now()
    if (background && now - lastAuthRefreshRef.current < 60_000) return
    lastAuthRefreshRef.current = now

    const request = ++authRequest.current
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 10000)
    if (!background) setAuthError(null)
    try {
      const response = await fetch('/api/v1/auth/status', { credentials: 'include', signal: controller.signal })
      if (!response.ok) throw new Error(t('无法读取登录状态，请重试。'))
      const status = (await response.json()) as {
        initialized?: unknown
        registration_enabled?: boolean
        auth_enabled?: boolean
        email_recovery_available?: boolean
      }
      if (typeof status.initialized !== 'boolean') throw new Error(t('登录状态无效，请重试。'))
      let authenticated = false
      let user: Account | undefined
      if (status.initialized || status.auth_enabled === false) {
        const me = await fetch('/api/v1/auth/me', { credentials: 'include', signal: controller.signal })
        if (!me.ok && ![401, 403].includes(me.status)) throw new Error(t('会话连接失败，请重试。'))
        authenticated = me.ok
        if (me.ok) user = (await me.json()) as Account
      }
      if (request === authRequest.current) {
        if (identity.current !== (user?.id || null)) {
          await queryClient.cancelQueries()
          queryClient.clear()
          setResearchVisited(false)
          if (identityKnown.current) {
            setActiveSessionId(null)
            const url = new URL(window.location.href)
            url.searchParams.delete('session')
            window.history.replaceState(null, '', url)
          }
        }
        if (request !== authRequest.current) return
        identity.current = user?.id || null
        identityKnown.current = true
        setAuth({
          initialized: status.initialized,
          authenticated,
          user,
          registration_enabled: status.registration_enabled === true,
          auth_enabled: status.auth_enabled,
          email_recovery_available: status.email_recovery_available === true,
        })
        if (authenticated) {
          void refreshLLMStatus()
        } else {
          setLlmStatus(null)
        }
      }
    } catch (error) {
      if (request === authRequest.current) {
        // Never wipe active work on transient background tab-focus errors
        if (background) return
        setAuth(null)
        setResearchVisited(false)
        queryClient.clear()
        setAuthError(
          controller.signal.aborted
            ? t('连接超时，请重试。')
            : error instanceof Error
              ? uiMessage(error.message)
              : t('无法连接研究服务。')
        )
      }
    } finally {
      window.clearTimeout(timeout)
    }
  }, [refreshLLMStatus])

  const broadcastAuth = useCallback(() => {
    try {
      localStorage.setItem('deepintel.auth-event.v1', `${Date.now()}:${Math.random()}`)
    } catch {
      /* storage can be disabled */
    }
  }, [])

  const navigate = useCallback(
    (next: View, opts?: { sessionId?: string | null; resetSession?: boolean }) => {
      const url = new URL(window.location.href)
      url.searchParams.set('view', next)
      if (next !== 'admin') url.searchParams.delete('adminTab')
      if (opts?.resetSession) {
        url.searchParams.delete('session')
        setActiveSessionId(null)
      } else if (opts?.sessionId !== undefined) {
        if (opts.sessionId) {
          url.searchParams.set('session', opts.sessionId)
          setActiveSessionId(opts.sessionId)
        } else {
          url.searchParams.delete('session')
          setActiveSessionId(null)
        }
      } else if (next !== 'research') {
        url.searchParams.delete('session')
      }
      window.history.pushState(null, '', url)
      playSound('ui.tab')
      setView(next)
      window.scrollTo({ top: 0 })
    },
    []
  )

  const handleAuthenticated = useCallback(async () => {
    await clearPrivateState()
    broadcastAuth()
    await refreshAuth(false)
    if (['login', 'register'].includes(initialView())) {
      const url = new URL(window.location.href)
      url.searchParams.set('view', 'home')
      url.searchParams.delete('session')
      window.history.replaceState(null, '', url)
      setView('home')
    }
  }, [clearPrivateState, broadcastAuth, refreshAuth])

  const logout = useCallback(async () => {
    const response = await fetch('/api/v1/auth/logout', { method: 'POST' })
    if (!response.ok && response.status !== 401) throw new Error(t('退出未完成，请重试。'))
    ++authRequest.current
    identity.current = null
    await clearPrivateState()
    broadcastAuth()
    const url = new URL(window.location.href)
    url.searchParams.set('view', 'login')
    window.history.replaceState(null, '', url)
    setView('login')
    await refreshAuth(false)
  }, [clearPrivateState, broadcastAuth, refreshAuth])

  // Normalize authenticated users away from ?view=login / ?view=register
  useEffect(() => {
    if (auth?.authenticated && (view === 'login' || view === 'register')) {
      const url = new URL(window.location.href)
      url.searchParams.set('view', 'home')
      window.history.replaceState(null, '', url)
      setView('home')
    }
  }, [auth?.authenticated, view])

  // Update dynamic document title
  useEffect(() => {
    const titles: Record<View, string> = {
      home: locale === 'en' ? 'DeepIntel · Workspace' : 'DeepIntel · 研究工作台',
      research: locale === 'en' ? 'Research · DeepIntel' : '深度研究 · DeepIntel',
      documents: locale === 'en' ? 'Sources · DeepIntel' : '资料库 · DeepIntel',
      skills: locale === 'en' ? 'Skills · DeepIntel' : '技能方法 · DeepIntel',
      settings: locale === 'en' ? 'Model Settings · DeepIntel' : '模型设置 · DeepIntel',
      account: locale === 'en' ? 'Account · DeepIntel' : '账户与协作 · DeepIntel',
      admin: locale === 'en' ? 'Admin Console · DeepIntel' : '管理台 · DeepIntel',
      technology: locale === 'en' ? 'Architecture · DeepIntel' : '系统架构 · DeepIntel',
      login: locale === 'en' ? 'Sign in · DeepIntel' : '登录 · DeepIntel',
      register: locale === 'en' ? 'Create Account · DeepIntel' : '注册 · DeepIntel',
    }
    document.title = titles[view] || 'DeepIntel'
  }, [view, locale])

  // Global Cindy zero-rerender DOM motion controller (`[data-cindy-spot]`, `[data-reveal]`, `[data-stage]`)
  useEffect(() => startCindyMotion(), [])

  // Global Cmd+K / Ctrl+K shortcut
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setCommandOpen((open) => {
          playSound(open ? 'ui.drawerClose' : 'ui.modalOpen')
          return !open
        })
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  useEffect(() => {
    void refreshAuth(false)
  }, [refreshAuth])

  useEffect(() => {
    const invalidate = () => {
      void clearPrivateState().then(() => refreshAuth(false))
    }
    const changed = (event: StorageEvent) => {
      if (event.key === 'deepintel.auth-event.v1') invalidate()
    }
    const refocus = () => {
      if (document.visibilityState === 'visible') void refreshAuth(true)
    }
    window.addEventListener('storage', changed)
    window.addEventListener('deepintel:session-expired', invalidate)
    window.addEventListener('deepintel:auth-policy-changed', invalidate)
    document.addEventListener('visibilitychange', refocus)
    return () => {
      window.removeEventListener('storage', changed)
      window.removeEventListener('deepintel:session-expired', invalidate)
      window.removeEventListener('deepintel:auth-policy-changed', invalidate)
      document.removeEventListener('visibilitychange', refocus)
    }
  }, [clearPrivateState, refreshAuth])

  useEffect(() => {
    const onPopState = () => {
      setView(initialView())
      setActiveSessionId(initialSessionFromUrl())
    }
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [])

  useEffect(() => {
    if (!navDrawerOpen) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setNavDrawerOpen(false)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [navDrawerOpen])

  useEffect(() => {
    if (view === 'research') setResearchVisited(true)
  }, [view])

  // Global background watcher for active long-running research tasks (header pill + opt-in desktop alert)
  useEffect(() => {
    if (!auth?.authenticated) {
      setRunningSession(null)
      return
    }
    let cancelled = false
    const checkRunning = async () => {
      try {
        const res = await fetchResearchSessions({ status: 'running', limit: 3 })
        if (cancelled) return
        const current = res.items[0] || null
        const prevId = prevRunningIdRef.current
        if (prevId && (!current || current.session_id !== prevId)) {
          // Previously tracked active task finished!
          playSound('research.complete')
          if (typeof Notification !== 'undefined' && Notification.permission === 'granted' && document.hidden) {
            new Notification('DeepIntel', {
              body: locale === 'en' ? 'Your deep research report is ready.' : '你的深度研究任务已完成，可查看完整报告。',
            })
          }
        }
        prevRunningIdRef.current = current?.session_id || null
        setRunningSession(current)
      } catch {
        /* non-blocking background poll */
      }
    }
    void checkRunning()
    const timer = window.setInterval(() => {
      if (!document.hidden) void checkRunning()
    }, 18_000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [auth?.authenticated, locale])

  const openSession = useCallback(
    (sessionId: string) => {
      setResearchVisited(true)
      navigate('research', { sessionId })
    },
    [navigate]
  )

  const launchPrompt = useCallback(
    (text: string, autoStart: boolean) => {
      setResearchVisited(true)
      if (text) {
        setPendingPrompt({ text, autoStart, id: Date.now() })
      }
      navigate('research', { resetSession: true })
    },
    [navigate]
  )

  const handleSessionChange = useCallback((nextSessionId: string | null) => {
    setActiveSessionId(nextSessionId)
  }, [])

  if (shareToken) {
    return (
      <SharedReportView
        token={shareToken}
        onGoHome={() => {
          const url = new URL(window.location.href)
          url.searchParams.delete('share')
          window.history.replaceState(null, '', url)
          setShareToken(null)
        }}
      />
    )
  }

  if (view === 'technology') {
    return (
      <Suspense fallback={<PageSkeleton />}>
        <TechnicalDocs onBack={() => navigate('home')} />
      </Suspense>
    )
  }

  if ((view === 'login' || view === 'register') && (!auth || !auth.authenticated) && (auth || authError)) {
    const authState: AuthState = auth || {
      initialized: true,
      authenticated: false,
      registration_enabled: true,
      email_recovery_available: false,
    }
    return (
      <Suspense fallback={<PageSkeleton />}>
        <AuthGate
          key={`${authState.initialized}:${view === 'register'}`}
          state={authState}
          mode={view === 'register' ? 'register' : 'login'}
          onModeChange={(next) => navigate(next)}
          onHome={() => navigate('home')}
          onAuthenticated={() => void handleAuthenticated()}
        />
      </Suspense>
    )
  }

  if (!auth && view !== 'home') {
    return (
      <main className="connection-screen">
        {authError ? (
          <>
            <p role="alert">{uiMessage(authError)}</p>
            <div className="flex items-center gap-3">
              <button className="btn-primary" onClick={() => void refreshAuth(false)}>
                {t('重新连接')}
              </button>
              <button className="btn-secondary" onClick={() => navigate('home')}>
                {t('返回首页')}
              </button>
            </div>
          </>
        ) : (
          <p role="status">
            <TraceLoader />
            {t('连接研究工作区')}
          </p>
        )}
      </main>
    )
  }

  if (auth && !auth.authenticated && view !== 'home') {
    return (
      <Suspense fallback={<PageSkeleton />}>
        <AuthGate
          key={`${auth.initialized}:${view === 'register'}`}
          state={auth}
          mode={view === 'register' ? 'register' : 'login'}
          onModeChange={(next) => navigate(next)}
          onHome={() => navigate('home')}
          onAuthenticated={() => void handleAuthenticated()}
        />
      </Suspense>
    )
  }

  return (
    <div className="app-shell">
      <a href="#main-content" className="skip-link">
        {t('跳到内容')}
      </a>
      <Header
        view={view}
        navigate={navigate}
        auth={auth}
        llmStatus={llmStatus}
        runningSession={runningSession}
        onOpenSession={openSession}
        isEditorialLanding={view === 'home' && !auth?.authenticated}
        isDarkHero={view === 'home' && !auth?.authenticated && overHero}
        onOpenCommand={() => {
          playSound('ui.modalOpen')
          setCommandOpen(true)
        }}
        onOpenHistory={() => {
          playSound('ui.drawerOpen')
          setHistoryOpen(true)
        }}
        onOpenNavDrawer={() => {
          playSound('ui.drawerOpen')
          setNavDrawerOpen(true)
        }}
      />

      <main id="main-content">
        <ErrorBoundary onReset={() => navigate('home')}>
          {view === 'home' && (
            <div className="cindy-view-enter" key="view-home">
              <Home
                navigate={navigate}
                auth={auth}
                llmStatus={llmStatus}
                onLaunchPrompt={launchPrompt}
                onOpenSession={openSession}
                onOpenHistory={() => {
                  playSound('ui.drawerOpen')
                  setHistoryOpen(true)
                }}
                onHeroVisibilityChange={setOverHero}
              />
            </div>
          )}

          {auth?.authenticated && (researchVisited || view === 'research') && (
            <div
              key={auth.user?.id}
              hidden={view !== 'research'}
              className="research-surface"
            >
              <Suspense fallback={<PageSkeleton />}>
                <ResearchDashboard
                  ownerId={auth.user?.id}
                  username={auth.user?.username}
                  externalSessionId={activeSessionId}
                  pendingPrompt={pendingPrompt}
                  onConsumePendingPrompt={() => setPendingPrompt(null)}
                  onSessionChange={handleSessionChange}
                  onOpenHistory={() => setHistoryOpen(true)}
                  onNavigate={(next) => navigate(next as View)}
                  onBack={() => navigate('home')}
                />
              </Suspense>
            </div>
          )}

          {view === 'settings' && (
            <section className="management-surface cindy-view-enter">
              <Suspense fallback={<PageSkeleton />}>
                <LLMConfigPanel
                  key={auth?.user?.id || 'anon'}
                  onSaved={() => void refreshLLMStatus()}
                />
              </Suspense>
            </section>
          )}

          {view === 'documents' && (
            <section className="management-surface cindy-view-enter">
              <Suspense fallback={<PageSkeleton />}>
                <DocumentManager key={auth?.user?.id || 'anon'} />
              </Suspense>
            </section>
          )}

          {view === 'skills' && (
            <section className="management-surface cindy-view-enter">
              <Suspense fallback={<PageSkeleton />}>
                <SkillManager key={auth?.user?.id || 'anon'} />
              </Suspense>
            </section>
          )}

          {view === 'account' && auth?.user && (
            <section className="management-surface cindy-view-enter">
              <Suspense fallback={<PageSkeleton />}>
                <AccountPanel
                  key={auth.user.id}
                  account={auth.user}
                  onLogout={logout}
                  onAdmin={() => navigate('admin')}
                />
              </Suspense>
            </section>
          )}

          {view === 'admin' && auth?.user && (
            <section className="management-surface admin-surface">
              <Suspense fallback={<PageSkeleton />}>
                {auth.user.role === 'admin' ? (
                  <AdminConsole key={auth.user.id} account={auth.user} />
                ) : (
                  <div className="account-panel">
                    <h1>{t('需要管理员权限')}</h1>
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => navigate('account')}
                    >
                      {t('返回账号')}
                    </button>
                  </div>
                )}
              </Suspense>
            </section>
          )}
        </ErrorBoundary>
      </main>

      {auth?.authenticated && (
        <ResearchHistoryDrawer
          open={historyOpen}
          onClose={() => {
            playSound('ui.drawerClose')
            setHistoryOpen(false)
          }}
          activeSessionId={activeSessionId}
          onSelectSession={openSession}
          onNewResearch={() => navigate('research', { resetSession: true })}
          onCloneQuery={(q) => launchPrompt(q, false)}
        />
      )}

      <CommandPalette
        open={commandOpen}
        onClose={() => {
          playSound('ui.drawerClose')
          setCommandOpen(false)
        }}
        authenticated={Boolean(auth?.authenticated)}
        isAdmin={auth?.user?.role === 'admin'}
        onNavigate={(target) => {
          if (target === 'research-new') {
            navigate('research', { resetSession: true })
          } else if (target === 'technical') {
            navigate('technology')
          } else {
            navigate(target as View)
          }
        }}
        onOpenHistory={() => setHistoryOpen(true)}
        onOpenSession={openSession}
      />

      {navDrawerOpen && (
        <>
          <div className="di-nav-backdrop" onClick={() => setNavDrawerOpen(false)} />
          <aside className="di-nav-drawer" role="dialog" aria-modal="true" aria-label={t('导航菜单')}>
            <div>
              <div className="di-nav-drawer-head">
                <span className="di-nav-kicker">DEEPINTEL · DIRECTORY</span>
                <button
                  type="button"
                  className="di-nav-close"
                  onClick={() => setNavDrawerOpen(false)}
                  aria-label={t('关闭')}
                >
                  ×
                </button>
              </div>
              <nav className="di-nav-list">
                {[
                  { num: '01', label: locale === 'en' ? 'Home' : '首页全景', target: 'home' as View },
                  { num: '02', label: locale === 'en' ? 'Research Workspace' : '深度研究工作台', target: 'research' as View },
                  { num: '03', label: locale === 'en' ? 'Private Sources & RAG' : '私域资料库管理', target: 'documents' as View },
                  { num: '04', label: locale === 'en' ? 'Research Skills' : '技能方法库 Skills', target: 'skills' as View },
                  { num: '05', label: locale === 'en' ? 'Interactive Architecture' : '交互式技术原理', target: 'technology' as View },
                  ...(auth?.authenticated
                    ? [
                        { num: '06', label: locale === 'en' ? 'Models & Routing' : '模型与路由配置', target: 'settings' as View },
                        { num: '07', label: locale === 'en' ? 'Account & Spaces' : '账号与协作空间', target: 'account' as View },
                      ]
                    : [
                        { num: '06', label: locale === 'en' ? 'Log in' : '登录工作区', target: 'login' as View },
                      ]),
                ].map((item) => (
                  <button
                    key={item.num}
                    type="button"
                    className="di-nav-item"
                    onClick={() => {
                      setNavDrawerOpen(false)
                      navigate(item.target)
                    }}
                  >
                    <span className="di-nav-item-num">{item.num}</span>
                    <span className="di-nav-item-label">{item.label}</span>
                    <span aria-hidden="true">↗</span>
                  </button>
                ))}
              </nav>
            </div>
            <div className="di-nav-drawer-foot">
              <span>ADRS v1.3 · BM25s · RAPTOR · LATS · MCP SDK · PPTX</span>
              <span>{locale === 'en' ? 'Press Ctrl+K / ⌘K for Command Palette' : '随时按 Ctrl+K / ⌘K 打开快捷命令面板'}</span>
            </div>
          </aside>
        </>
      )}
    </div>
  )
}

export default function App() {
  useLocale()
  return (
    <AppearanceProvider>
      <ToastProvider>
        <QueryClientProvider client={queryClient}>
          <div className="morandi-mist-backdrop" aria-hidden="true">
            <div className="morandi-mist-basin">
              <span className="morandi-ribbon" />
              <span className="morandi-cloud is-sage" />
              <span className="morandi-cloud is-rose" />
              <span className="morandi-cloud is-mist" />
              <span className="morandi-cloud is-mauve" />
              <span className="morandi-cloud is-sand" />
            </div>
          </div>
          <Workspace />
        </QueryClientProvider>
      </ToastProvider>
    </AppearanceProvider>
  )
}
