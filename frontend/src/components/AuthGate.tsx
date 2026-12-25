import { t, useLocale, uiMessage } from '../i18n'
import { FormEvent, useState } from 'react'
import { useAppearance } from './Appearance'
import { PasswordRecovery } from './EmailRecovery'
import { Icon } from './Interface'
import BrandMark from './BrandMark'
import { safeJson } from './http'

export type Account = { id: string; username: string; role: 'user' | 'admin'; auth_type: string }
export type AuthState = {
  initialized: boolean
  authenticated: boolean
  registration_enabled?: boolean
  user?: Account
  auth_enabled?: boolean
  email_recovery_available?: boolean
}

async function readDetail(response: Response): Promise<string> {
  const body = ((await safeJson<{ detail?: unknown }>(response)) || {}) as { detail?: unknown }
  const messages: Record<string, string> = {
    invalid_credentials: t('用户名或密码不正确。'),
    username_unavailable: t('用户名已被使用。'),
    username_invalid_or_reserved: t('请换一个用户名。'),
    registration_closed: t('注册暂未开放。'),
    administrator_setup_required: t('请先创建管理员。'),
    rate_limited: t('操作较频繁，请稍后再试。'),
    administrator_already_initialized: t('管理员已创建，请登录。'),
  }
  if (typeof body.detail === 'string') return messages[body.detail] || t('请求未成功，请重试。')
  return response.status === 422 ? t('请检查用户名和密码格式。') : t('请求未成功，请重试。')
}

export default function AuthGate({
  state,
  onAuthenticated,
  mode = 'login',
  onModeChange,
  onHome,
}: {
  state: AuthState
  onAuthenticated: () => void
  mode?: 'login' | 'register'
  onModeChange?: (mode: 'login' | 'register') => void
  onHome?: () => void
}) {
  useLocale()

  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [recovering, setRecovering] = useState(false)
  const initialize = !state.initialized
  const register = !initialize && mode === 'register'
  const creating = initialize || register
  const { language, setLanguage } = useAppearance()
  const en = language === 'en'

  async function submit(event: FormEvent) {
    event.preventDefault()
    setError(null)
    if (creating && password !== confirmPassword) {
      setError(t('两次输入的密码不一致。'))
      return
    }
    if (creating && new TextEncoder().encode(password).length > 72) {
      setError(t('密码请控制在 72 字节以内。'))
      return
    }
    setSubmitting(true)
    try {
      const response = await fetch(
        initialize ? '/api/v1/auth/initialize' : register ? '/api/v1/auth/register' : '/api/v1/auth/login',
        {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username: username.trim(), password }),
        }
      )
      if (!response.ok) throw new Error(await readDetail(response))
      onAuthenticated()
    } catch (cause) {
      setError(cause instanceof Error ? uiMessage(cause.message) : t('认证失败。'))
    } finally {
      setSubmitting(false)
    }
  }

  const title = recovering
    ? t('找回密码')
    : initialize
      ? t('创建管理员')
      : register
        ? en ? 'Create your account' : t('创建你的工作区')
        : en ? 'Welcome back' : t('继续你的研究')
  const subtitle = recovering
    ? t('使用已验证的邮箱重置密码。')
    : initialize
      ? t('完成首次设置。')
      : register
        ? en ? 'Start your research workspace — it takes less than a minute.' : t('让问题、资料与发现有处可循。')
        : en ? 'Sign in to resume your plans, sources, and reports.' : t('登录你的个人工作区。')

  const passwordScore = (() => {
    if (!password) return 0
    let s = 0
    if (password.length >= 8) s += 1
    if (password.length >= 12) s += 1
    if (/[A-Z]/.test(password) && /[a-z]/.test(password)) s += 1
    if (/\d/.test(password) || /[^A-Za-z0-9]/.test(password)) s += 1
    return Math.min(4, s)
  })()
  const strengthLabel = [
    '',
    en ? 'Weak' : '偏弱',
    en ? 'Fair' : '可用',
    en ? 'Good' : '较强',
    en ? 'Strong' : '很强',
  ][passwordScore]

  const goHome = () => (onHome ? onHome() : (window.location.href = '/'))

  return (
    <main className="auth-page">
      <header className="auth-topbar">
        <button type="button" className="brand" onClick={goHome} aria-label={t('DeepIntel 首页')}>
          <BrandMark size={26} />
          <span>
            DeepIntel<span className="brand-period">.</span>
          </span>
        </button>
        <button
          type="button"
          className="language-switch"
          onClick={() => setLanguage(en ? 'zh' : 'en')}
          aria-label={en ? 'Switch to Chinese' : t('切换到英文')}
        >
          {en ? '中文' : 'EN'}
        </button>
      </header>

      <div className="auth-main">
        <section className="auth-card" aria-labelledby="auth-title">
          <div className="auth-card-head">
            <h1 id="auth-title">{title}</h1>
            <p>{subtitle}</p>
          </div>

          {recovering ? (
            <>
              <PasswordRecovery
                available={state.email_recovery_available === true}
                onBack={() => setRecovering(false)}
              />
              <div className="auth-footer-links">
                <button type="button" onClick={() => setRecovering(false)}>
                  {t('返回登录')}
                </button>
              </div>
            </>
          ) : register && !state.registration_enabled ? (
            <div className="auth-form">
              <p className="auth-info">{t('注册暂未开放。')}</p>
              <button type="button" className="btn-primary auth-submit" onClick={() => onModeChange?.('login')}>
                {t('返回登录')}
              </button>
            </div>
          ) : (
            <form className="auth-form" onSubmit={submit}>
              <div className="auth-field">
                <label htmlFor="auth-username">{t('用户名')}</label>
                <input
                  id="auth-username"
                  className="input-field"
                  autoComplete="username"
                  autoCapitalize="none"
                  spellCheck={false}
                  placeholder={en ? 'researcher_id' : '输入工作区用户名'}
                  value={username}
                  onChange={(event) => setUsername(event.target.value)}
                  required
                  minLength={creating ? 3 : 1}
                  maxLength={120}
                  pattern={creating ? '[A-Za-z0-9_.-]+' : undefined}
                  aria-describedby={creating ? 'username-format' : undefined}
                />
                {creating && (
                  <p id="username-format" className="field-hint">
                    {t('3–120 位字母、数字、下划线、点或短横线。')}
                  </p>
                )}
              </div>

              <div className="auth-field">
                <label htmlFor="auth-password">{t('密码')}</label>
                <div className="auth-password-wrap">
                  <input
                    id="auth-password"
                    className="input-field"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete={creating ? 'new-password' : 'current-password'}
                    placeholder={
                      creating
                        ? en ? 'Create a password (8+ chars)' : '设置至少 8 位密码'
                        : en ? 'Enter your password' : '输入登录密码'
                    }
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                    required
                    minLength={creating ? 8 : 1}
                    aria-describedby={creating ? 'password-format' : undefined}
                  />
                  <button
                    type="button"
                    className="auth-password-toggle"
                    onClick={() => setShowPassword((v) => !v)}
                    aria-label={showPassword ? t('隐藏密码') : t('显示密码')}
                  >
                    <Icon name={showPassword ? 'eyeOff' : 'eye'} size={16} />
                  </button>
                </div>
                {creating && (
                  <div id="password-format" className="auth-strength-row">
                    <span className="field-hint">{en ? '8+ characters recommended.' : '至少 8 个字符，支持字母与数字组合。'}</span>
                    {password.length > 0 && (
                      <span className={`auth-strength-pill is-lvl-${passwordScore}`}>
                        {strengthLabel}
                      </span>
                    )}
                  </div>
                )}
              </div>

              {creating && (
                <div className="auth-field">
                  <label htmlFor="auth-confirm-password">{t('确认密码')}</label>
                  <input
                    id="auth-confirm-password"
                    className="input-field"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete="new-password"
                    placeholder={en ? 'Repeat your password' : '再次输入密码'}
                    value={confirmPassword}
                    onChange={(event) => setConfirmPassword(event.target.value)}
                    required
                    minLength={8}
                  />
                </div>
              )}

              {error && (
                <p className="auth-alert" role="alert">
                  {uiMessage(error)}
                </p>
              )}

              <button className="btn-primary auth-submit" type="submit" disabled={submitting}>
                {submitting
                  ? t('正在提交…')
                  : initialize
                    ? t('创建管理员并继续')
                    : register
                      ? en ? 'Create account' : t('注册并进入')
                      : en ? 'Sign in' : t('登录')}
              </button>
            </form>
          )}

          {!initialize && !recovering && (
            <div className="auth-footer-links">
              {!register && state.email_recovery_available === true && (
                <button
                  type="button"
                  onClick={() => {
                    setError(null)
                    setRecovering(true)
                  }}
                >
                  {en ? 'Forgot password?' : t('找回密码')}
                </button>
              )}
              <span>
                {register ? t('已有账号？') : t('还没有账号？')}{' '}
                {register || state.registration_enabled ? (
                  <button type="button" onClick={() => onModeChange?.(register ? 'login' : 'register')}>
                    {register ? (en ? 'Log in' : t('登录')) : en ? 'Create account' : t('创建账号')}
                  </button>
                ) : (
                  <span>{t('注册暂未开放')}</span>
                )}
              </span>
              <button type="button" onClick={goHome}>
                ← {en ? 'Back to home' : t('返回首页')}
              </button>
            </div>
          )}
        </section>
      </div>
    </main>
  )
}
