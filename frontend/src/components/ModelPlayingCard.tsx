import { useEffect, useRef } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent } from 'react'
import { t, useLocale } from '../i18n'
import { playSound } from '../lib/soundscape'
import { Icon, TraceLoader } from './Interface'
import { computeDragTilt, testErrorRecoveryHint } from './cardDeckCatalog'
import type { CardModelOption, DeckCardId, DeckCardSpec } from './cardDeckCatalog'
import { getModelPriceBadge } from '../lib/modelPricing'

/** Bespoke subtle geometric line-art watermark etched into each provider card face */
function ProviderCardEmblem({ cardId }: { cardId: DeckCardId }) {
  switch (cardId) {
    case 'qwen':
      return (
        <svg className="playing-card-emblem" viewBox="0 0 120 120" fill="none" aria-hidden="true">
          <circle cx="60" cy="60" r="42" stroke="currentColor" strokeWidth="1" strokeDasharray="3 4" />
          <polygon points="60,16 98,60 60,104 22,60" stroke="currentColor" strokeWidth="1.2" />
          <polygon points="60,30 84,60 60,90 36,60" stroke="currentColor" strokeWidth="0.9" />
          <circle cx="60" cy="60" r="7" stroke="currentColor" strokeWidth="1.2" />
        </svg>
      )
    case 'deepseek':
      return (
        <svg className="playing-card-emblem" viewBox="0 0 120 120" fill="none" aria-hidden="true">
          <ellipse cx="60" cy="60" rx="44" ry="22" stroke="currentColor" strokeWidth="1.1" transform="rotate(-24 60 60)" />
          <ellipse cx="60" cy="60" rx="44" ry="22" stroke="currentColor" strokeWidth="1.1" transform="rotate(24 60 60)" />
          <circle cx="60" cy="60" r="14" stroke="currentColor" strokeWidth="1" />
          <circle cx="60" cy="60" r="3.5" fill="currentColor" />
        </svg>
      )
    case 'openai':
      return (
        <svg className="playing-card-emblem" viewBox="0 0 120 120" fill="none" aria-hidden="true">
          <polygon points="60,18 96,39 96,81 60,102 24,81 24,39" stroke="currentColor" strokeWidth="1.15" />
          <polygon points="60,30 86,45 86,75 60,90 34,75 34,45" stroke="currentColor" strokeWidth="0.9" />
          <circle cx="60" cy="60" r="11" stroke="currentColor" strokeWidth="1.1" />
        </svg>
      )
    case 'anthropic':
      return (
        <svg className="playing-card-emblem" viewBox="0 0 120 120" fill="none" aria-hidden="true">
          <path d="M60 16 L96 98 M60 16 L24 98 M36 72 H84" stroke="currentColor" strokeWidth="1.25" />
          <circle cx="60" cy="48" r="24" stroke="currentColor" strokeWidth="0.9" strokeDasharray="2 4" />
        </svg>
      )
    case 'gemini':
      return (
        <svg className="playing-card-emblem" viewBox="0 0 120 120" fill="none" aria-hidden="true">
          <path d="M60 14 C64 46 74 56 106 60 C74 64 64 74 60 106 C56 74 46 64 14 60 C46 56 56 46 60 14 Z" stroke="currentColor" strokeWidth="1.2" />
          <circle cx="60" cy="60" r="36" stroke="currentColor" strokeWidth="0.85" strokeDasharray="3 5" />
        </svg>
      )
    case 'openrouter':
      return (
        <svg className="playing-card-emblem" viewBox="0 0 120 120" fill="none" aria-hidden="true">
          <circle cx="28" cy="60" r="7" stroke="currentColor" strokeWidth="1.2" />
          <circle cx="92" cy="34" r="7" stroke="currentColor" strokeWidth="1.2" />
          <circle cx="92" cy="86" r="7" stroke="currentColor" strokeWidth="1.2" />
          <path d="M35 60 C56 60 58 34 85 34 M35 60 C56 60 58 86 85 86" stroke="currentColor" strokeWidth="1.15" />
        </svg>
      )
    case 'ollama':
      return (
        <svg className="playing-card-emblem" viewBox="0 0 120 120" fill="none" aria-hidden="true">
          <rect x="26" y="28" width="68" height="64" rx="18" stroke="currentColor" strokeWidth="1.15" />
          <circle cx="48" cy="56" r="6" stroke="currentColor" strokeWidth="1.2" />
          <circle cx="72" cy="56" r="6" stroke="currentColor" strokeWidth="1.2" />
          <path d="M46 74 Q60 82 74 74" stroke="currentColor" strokeWidth="1.1" />
        </svg>
      )
    default:
      return (
        <svg className="playing-card-emblem" viewBox="0 0 120 120" fill="none" aria-hidden="true">
          <circle cx="60" cy="60" r="38" stroke="currentColor" strokeWidth="1.1" />
          <circle cx="60" cy="60" r="22" stroke="currentColor" strokeWidth="0.95" strokeDasharray="3 4" />
          <path d="M60 16 V104 M16 60 H104" stroke="currentColor" strokeWidth="0.85" />
        </svg>
      )
  }
}

export interface CardTestResult {
  ok: boolean
  latency_ms: number
  status_code: number | null
  category: string
  message: string
}

export interface HandPlayingCardProps {
  card: DeckCardSpec
  index: number
  total: number
  isMaster: boolean
  isFallback: boolean
  isDrawn: boolean
  hasSavedKey: boolean
  displayModel: string
  testResult?: CardTestResult | null
  focusedIndex: number
  reducedMotion: boolean
  wrapRef: (el: HTMLDivElement | null) => void
  onHoverChange: (index: number | null) => void
  onFocusIndex: (index: number) => void
  onDraw: (cardId: DeckCardId) => void
  onDragStart?: (cardId: DeckCardId) => void
  onDragMove?: (cardId: DeckCardId, clientX: number, clientY: number) => void
  onDragEnd?: (cardId: DeckCardId, clientX: number, clientY: number) => void
}

export function HandPlayingCard({
  card,
  index,
  total,
  isMaster,
  isFallback,
  isDrawn,
  hasSavedKey,
  displayModel,
  testResult,
  focusedIndex,
  reducedMotion,
  wrapRef,
  onHoverChange,
  onFocusIndex,
  onDraw,
  onDragStart,
  onDragMove,
  onDragEnd,
}: HandPlayingCardProps) {
  useLocale()
  const btnRef = useRef<HTMLButtonElement | null>(null)
  const dragRef = useRef<{
    pointerId: number
    startX: number
    startY: number
    lastX: number
    lastTime: number
    vx: number
    dragging: boolean
  } | null>(null)

  const ledClass = testResult
    ? testResult.ok
      ? 'is-ok'
      : 'is-err'
    : hasSavedKey || !card.requiresKey
      ? 'is-saved'
      : ''

  const roleBadge = isMaster
    ? t('主模型')
    : isFallback
      ? t('故障备用')
      : hasSavedKey
        ? t('已存密钥')
        : !card.requiresKey
          ? t('本机免密钥')
          : card.recommended
            ? t('推荐')
            : ''

  const handlePointerMoveHover = (event: ReactPointerEvent<HTMLButtonElement>) => {
    const drag = dragRef.current
    if (drag && drag.pointerId === event.pointerId) {
      const dx = event.clientX - drag.startX
      const dy = event.clientY - drag.startY
      if (!drag.dragging && Math.hypot(dx, dy) > 6) {
        drag.dragging = true
        event.currentTarget.classList.add('is-dragging')
        onDragStart?.(card.cardId)
      }
      if (drag.dragging) {
        const now = performance.now()
        const dt = Math.max(8, now - drag.lastTime)
        const instVx = ((event.clientX - drag.lastX) / dt) * 16
        drag.vx = drag.vx * 0.65 + instVx * 0.35
        drag.lastX = event.clientX
        drag.lastTime = now
        const tilt = reducedMotion ? 0 : computeDragTilt(drag.vx)
        event.currentTarget.style.transform = `translate3d(${dx}px, ${dy}px, 0) rotate(${tilt}deg) scale(1.06)`
        onDragMove?.(card.cardId, event.clientX, event.clientY)
      }
      return
    }
    if (reducedMotion) return
    const rect = event.currentTarget.getBoundingClientRect()
    const px = ((event.clientX - rect.left) / Math.max(1, rect.width)) * 2 - 1
    const py = ((event.clientY - rect.top) / Math.max(1, rect.height)) * 2 - 1
    event.currentTarget.style.setProperty('--card-mx', `${((px + 1) * 50).toFixed(1)}%`)
    event.currentTarget.style.setProperty('--card-my', `${((py + 1) * 50).toFixed(1)}%`)
    event.currentTarget.style.transform = `rotateX(${(-py * 6.5).toFixed(2)}deg) rotateY(${(px * 7.5).toFixed(2)}deg)`
  }

  const handlePointerLeave = (event: ReactPointerEvent<HTMLButtonElement>) => {
    if (dragRef.current?.dragging) return
    event.currentTarget.style.transform = ''
    onHoverChange(null)
  }

  const handlePointerDown = (event: ReactPointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0) return
    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      lastX: event.clientX,
      lastTime: performance.now(),
      vx: 0,
      dragging: false,
    }
    try {
      event.currentTarget.setPointerCapture(event.pointerId)
    } catch {
      /* Synthetic pointer events may not support capture. */
    }
  }

  const finishPointer = (event: ReactPointerEvent<HTMLButtonElement>, cancelled: boolean) => {
    const drag = dragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    dragRef.current = null
    event.currentTarget.classList.remove('is-dragging')
    event.currentTarget.style.transform = ''
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId)
      }
    } catch {
      /* Ignore release errors. */
    }
    if (drag.dragging) {
      onDragEnd?.(card.cardId, cancelled ? -1 : event.clientX, cancelled ? -1 : event.clientY)
    } else if (!cancelled) {
      onDraw(card.cardId)
    }
  }

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (event.key === 'ArrowRight') {
      event.preventDefault()
      const next = (index + 1) % total
      onFocusIndex(next)
      onHoverChange(next)
      playSound('card.hover', { pitchIndex: next })
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault()
      const next = (index - 1 + total) % total
      onFocusIndex(next)
      onHoverChange(next)
      playSound('card.hover', { pitchIndex: next })
    } else if (event.key === 'Home') {
      event.preventDefault()
      onFocusIndex(0)
      onHoverChange(0)
      playSound('card.hover', { pitchIndex: 0 })
    } else if (event.key === 'End') {
      event.preventDefault()
      onFocusIndex(total - 1)
      onHoverChange(total - 1)
      playSound('card.hover', { pitchIndex: total - 1 })
    } else if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      onDraw(card.cardId)
    }
  }

  return (
    <div ref={wrapRef} className="playing-card-wrap" data-card-tone={card.tone}>
      <button
        ref={btnRef}
        type="button"
        role="option"
        aria-selected={isDrawn}
        aria-roledescription={t('模型卡牌')}
        aria-label={`${t(card.name)} · ${displayModel || t('未选模型')}${roleBadge ? ` · ${roleBadge}` : ''}`}
        tabIndex={focusedIndex === index ? 0 : -1}
        className={`playing-card ${isDrawn ? 'is-drawn' : ''} ${isMaster ? 'is-master' : ''}`}
        onPointerEnter={() => {
          if (!dragRef.current?.dragging) {
            onHoverChange(index)
            playSound('card.hover', { pitchIndex: index })
          }
        }}
        onPointerMove={handlePointerMoveHover}
        onPointerLeave={handlePointerLeave}
        onPointerDown={handlePointerDown}
        onPointerUp={(event) => finishPointer(event, false)}
        onPointerCancel={(event) => finishPointer(event, true)}
        onFocus={() => {
          onFocusIndex(index)
          onHoverChange(index)
        }}
        onBlur={() => onHoverChange(null)}
        onKeyDown={handleKeyDown}
      >
        <span className="playing-card-holo" aria-hidden="true" />
        <span className="playing-card-filigree" aria-hidden="true" />
        <ProviderCardEmblem cardId={card.cardId} />

        <div className="playing-card-corner">
          <div className="playing-card-pip" aria-hidden="true">
            <strong>{card.rank}</strong>
            <span>{card.suit}</span>
          </div>
          <div className="playing-card-badges">
            {roleBadge && <span className="playing-card-role-tag">{roleBadge}</span>}
            <span className={`playing-card-led ${ledClass}`} aria-hidden="true" />
          </div>
        </div>

        <div className="playing-card-center">
          <span className="playing-card-name">{t(card.name)}</span>
          <span className="playing-card-model">{displayModel || t('点击抽牌填写')}</span>
        </div>

        <div className="playing-card-foot">
          <span className="playing-card-proto">
            {testResult?.ok && testResult.latency_ms > 0
              ? `${testResult.latency_ms}ms`
              : getModelPriceBadge(card.wireProvider, displayModel)}
          </span>
          <div className="playing-card-pip is-inverted" aria-hidden="true">
            <strong>{card.rank}</strong>
            <span>{card.suit}</span>
          </div>
        </div>
      </button>
    </div>
  )
}

export interface DrawnCardEditorProps {
  card: DeckCardSpec
  flipped: boolean
  models: CardModelOption[]
  model: string
  customModel: string
  apiKey: string
  apiBase: string
  savedApiBase: string | null
  apiKeyMasked: string
  hasSavedKey: boolean
  showApiKey: boolean
  temperature: number
  maxTokens: number
  isMaster: boolean
  canAssignFallback: boolean
  testing: boolean
  saving: boolean
  savingProfile: boolean
  testResult: CardTestResult | null
  keyOk: boolean
  onToggleFlip: () => void
  onDiscard: () => void
  onSelectModel: (modelId: string) => void
  onChangeCustomModel: (value: string) => void
  onChangeApiKey: (value: string) => void
  onToggleShowApiKey: () => void
  onChangeApiBase: (value: string) => void
  onChangeTemperature: (value: number) => void
  onChangeMaxTokens: (value: number) => void
  onTest: () => void
  onSaveMaster: () => void
  onSaveProfile: () => void
  onAssignFallback: () => void
}

export function DrawnCardEditor({
  card,
  flipped,
  models,
  model,
  customModel,
  apiKey,
  apiBase,
  savedApiBase,
  apiKeyMasked,
  hasSavedKey,
  showApiKey,
  temperature,
  maxTokens,
  isMaster,
  canAssignFallback,
  testing,
  saving,
  savingProfile,
  testResult,
  keyOk,
  onToggleFlip,
  onDiscard,
  onSelectModel,
  onChangeCustomModel,
  onChangeApiKey,
  onToggleShowApiKey,
  onChangeApiBase,
  onChangeTemperature,
  onChangeMaxTokens,
  onTest,
  onSaveMaster,
  onSaveProfile,
  onAssignFallback,
}: DrawnCardEditorProps) {
  useLocale()
  const firstInputRef = useRef<HTMLInputElement | null>(null)
  const effectiveModel = customModel.trim() || model
  const normalizedBase = apiBase.trim().replace(/\/+$/, '')
  const normalizedSavedBase = (savedApiBase || card.defaultApiBase || '').trim().replace(/\/+$/, '')
  const baseChangedFromSaved = Boolean(
    hasSavedKey &&
      card.requiresKey &&
      normalizedBase &&
      normalizedSavedBase &&
      normalizedBase !== normalizedSavedBase
  )
  const recoveryHint = testResult && !testResult.ok
    ? testErrorRecoveryHint(testResult.category, card.wireProvider)
    : null

  useEffect(() => {
    if (!flipped) return
    const timer = window.setTimeout(() => {
      firstInputRef.current?.focus({ preventScroll: true })
    }, 60)
    return () => window.clearTimeout(timer)
  }, [card.cardId, flipped])

  const handleContainerKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault()
      onDiscard()
    } else if (event.altKey && (event.key === 'f' || event.key === 'F')) {
      event.preventDefault()
      onToggleFlip()
    } else if (event.altKey && (event.key === 't' || event.key === 'T')) {
      event.preventDefault()
      if (!testing && keyOk) onTest()
    }
  }

  return (
    <div
      className="deck-flip-scene"
      data-card-tone={card.tone}
      onKeyDown={handleContainerKeyDown}
    >
      <div className={`deck-flip-card ${flipped ? 'is-flipped' : ''}`}>
        {/* FRONT FACE — Collectible Summary & Status */}
        <article
          className="deck-flip-face deck-flip-face--front"
          aria-hidden={flipped}
          aria-label={t('{0} 卡面概览', t(card.name))}
        >
          <div className="deck-mat-card-bar">
            <div className="deck-mat-card-identity">
              <span className="deck-suit-seal" aria-hidden="true">
                {card.suit}
              </span>
              <div>
                <h3>
                  {t(card.name)}{' '}
                  {isMaster && <span className="tag-accent">{t('当前主模型')}</span>}
                </h3>
                <small>{t(card.tagline)}</small>
              </div>
            </div>
            <div className="deck-mat-card-toolbar">
              <button type="button" className="btn-secondary" onClick={onToggleFlip}>
                <Icon name="edit" size={14} />
                <span>{t('翻到背面填写')}</span>
              </button>
              <button type="button" className="btn-ghost" onClick={onDiscard}>
                <Icon name="close" size={14} />
                <span>{t('放回手牌')}</span>
              </button>
            </div>
          </div>

          <div className="deck-mat-card-content">
            <div className="deck-front-summary-grid">
              <div className="deck-front-stat">
                <span>{t('模型 ID')}</span>
                <strong>{effectiveModel || t('待填写')}</strong>
              </div>
              <div className="deck-front-stat">
                <span>{t('凭据状态')}</span>
                <strong>
                  {!card.requiresKey
                    ? t('本机免密钥')
                    : apiKeyMasked || (hasSavedKey ? t('已加密保存') : t('尚未填写'))}
                </strong>
              </div>
              <div className="deck-front-stat">
                <span>API Base</span>
                <strong>{apiBase.trim() || card.defaultApiBase || t('自定义地址')}</strong>
              </div>
              <div className="deck-front-stat">
                <span>{t('生成参数')}</span>
                <strong>
                  T={temperature.toFixed(1)} · Max {maxTokens.toLocaleString()}
                </strong>
              </div>
            </div>

            {testResult && (
              <div className={`deck-test-feedback ${testResult.ok ? 'is-ok' : 'is-err'}`} role="status">
                <strong>
                  {testResult.ok ? '✓ ' : '✗ '}
                  {testResult.message}
                  {testResult.latency_ms > 0 ? ` · ${testResult.latency_ms}ms` : ''}
                </strong>
                {recoveryHint && <small>{t(recoveryHint)}</small>}
              </div>
            )}

            <div className="deck-test-row">
              <div className="deck-test-left">
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={testing || !keyOk || !effectiveModel}
                  onClick={onTest}
                >
                  {testing ? <TraceLoader /> : <Icon name="zap" size={14} />}
                  <span>{testing ? t('测试中…') : t('测试连接')}</span>
                </button>
              </div>
              <div className="deck-test-right">
                {canAssignFallback && (
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={!effectiveModel}
                    onClick={onAssignFallback}
                  >
                    <Icon name="shield" size={14} />
                    <span>{t('设为备用模型')}</span>
                  </button>
                )}
                <button
                  type="button"
                  className="btn-primary"
                  disabled={saving || !keyOk || !effectiveModel}
                  onClick={onSaveMaster}
                >
                  {saving ? <TraceLoader /> : <Icon name="check" size={14} />}
                  <span>{t('设为主模型并保存')}</span>
                </button>
              </div>
            </div>
          </div>
        </article>

        {/* BACK FACE — Interactive Credential & Parameter Config */}
        <article
          className="deck-flip-face deck-flip-face--back"
          aria-hidden={!flipped}
          aria-label={t('{0} 卡片配置面', t(card.name))}
        >
          <div className="deck-mat-card-bar">
            <div className="deck-mat-card-identity">
              <span className="deck-suit-seal" aria-hidden="true">
                {card.suit}
              </span>
              <div>
                <h3>
                  {t(card.name)} <span className="tag">{card.protocolBadge}</span>
                </h3>
                <small>{t(card.tagline)}</small>
              </div>
            </div>
            <div className="deck-mat-card-toolbar">
              <button
                type="button"
                className="btn-ghost"
                title="Alt+F"
                onClick={onToggleFlip}
              >
                <Icon name="refresh" size={14} />
                <span>{t('翻看卡面')}</span>
              </button>
              <button
                type="button"
                className="btn-ghost"
                title="Esc"
                onClick={onDiscard}
              >
                <Icon name="close" size={14} />
                <span>{t('放回手牌')}</span>
              </button>
            </div>
          </div>

          <div className="deck-mat-card-content">
            {card.usesSharedOpenAiSlot && (
              <p className="deck-field-hint" style={{ margin: 0 }}>
                {t('此预设通过 OpenAI 兼容协议接入，可选配置档位与 OpenAI 共享同一服务端槽位。')}
              </p>
            )}

            {models.length > 0 && (
              <div className="deck-field">
                <span>{t('快速点选模型')}</span>
                <div className="deck-model-chips" role="group" aria-label={t('快速点选模型')}>
                  {models.map((item) => {
                    const active = !customModel.trim() && model === item.id
                    return (
                      <button
                        key={item.id}
                        type="button"
                        className="deck-model-chip"
                        aria-pressed={active}
                        onClick={() => {
                          playSound('ui.click')
                          onSelectModel(item.id)
                        }}
                      >
                        <span>{item.name}</span>
                        <small>{t(item.description)}</small>
                      </button>
                    )
                  })}
                </div>
              </div>
            )}

            <div className="deck-config-grid">
              <label className="deck-field">
                <span>{t('模型 ID（可直接手填或由上方点选）')}</span>
                <input
                  ref={firstInputRef}
                  className="input-field"
                  value={customModel || model}
                  maxLength={100}
                  placeholder={models[0]?.id || 'e.g. gpt-4.1'}
                  onChange={(event) => onChangeCustomModel(event.target.value)}
                />
                <span className="deck-field-hint">
                  {t('支持填入该服务商下任意最新模型名称。')}
                </span>
              </label>

              <label className="deck-field">
                <span>
                  API Base URL{' '}
                  {card.defaultApiBase && apiBase.trim() !== card.defaultApiBase && (
                    <button
                      type="button"
                      className="choice-text-button"
                      style={{ marginLeft: 8 }}
                      onClick={() => onChangeApiBase(card.defaultApiBase)}
                    >
                      {t('恢复默认')}
                    </button>
                  )}
                </span>
                <input
                  className="input-field"
                  value={apiBase}
                  placeholder={card.defaultApiBase || 'https://your-gateway.example.com/v1'}
                  onChange={(event) => onChangeApiBase(event.target.value)}
                />
                <span className="deck-field-hint">
                  {card.wireProvider === 'ollama'
                    ? t('本机 Ollama 默认 http://localhost:11434/v1。')
                    : t('填写 HTTPS 接口根地址；支持代理或企业网关。')}
                </span>
              </label>
            </div>

            <label className="deck-field">
              <span>
                API Key{' '}
                {hasSavedKey && apiKeyMasked && (
                  <span className="deck-field-hint">({apiKeyMasked})</span>
                )}
              </span>
              <div className="auth-password-wrap">
                <input
                  className="input-field"
                  type={showApiKey ? 'text' : 'password'}
                  value={apiKey}
                  autoComplete="off"
                  placeholder={
                    !card.requiresKey
                      ? t('本机 Ollama 通常无需 API Key（可留空）')
                      : baseChangedFromSaved
                        ? t('已修改 API Base，请重新填写对应的新 API Key')
                        : hasSavedKey
                          ? t('留空将沿用已保存的同服务商 API Key')
                          : t('输入 API Key')
                  }
                  onChange={(event) => onChangeApiKey(event.target.value)}
                />
                <button
                  type="button"
                  className="auth-password-toggle"
                  onClick={onToggleShowApiKey}
                  aria-label={showApiKey ? t('隐藏') : t('显示')}
                >
                  <Icon name={showApiKey ? 'eyeOff' : 'eye'} size={16} />
                </button>
              </div>
              {baseChangedFromSaved && !apiKey.trim() ? (
                <span className="deck-field-warning" role="status">
                  {t('修改 API Base 地址后需重新填写 API Key（安全策略禁止跨地址复用旧密钥）。')}
                </span>
              ) : (
                <span className="deck-field-hint">
                  {hasSavedKey
                    ? t('已保存同服务商密钥，修改模型或参数时无需重复填写。')
                    : t('API Key 加密存储于数据库，不会明文显示')}
                </span>
              )}
            </label>

            <div className="deck-sliders-row tabular-nums">
              <label>
                <span>
                  Temperature · <strong>{temperature.toFixed(1)}</strong>
                </span>
                <input
                  type="range"
                  min="0"
                  max="2"
                  step="0.1"
                  value={temperature}
                  onChange={(event) => onChangeTemperature(parseFloat(event.target.value))}
                />
              </label>
              <label>
                <span>
                  Max Tokens · <strong>{maxTokens.toLocaleString()}</strong>
                </span>
                <input
                  type="range"
                  min="256"
                  max="32768"
                  step="256"
                  value={maxTokens}
                  onChange={(event) => onChangeMaxTokens(parseInt(event.target.value, 10))}
                />
              </label>
            </div>

            {testResult && (
              <div className={`deck-test-feedback ${testResult.ok ? 'is-ok' : 'is-err'}`} role="status">
                <strong>
                  {testResult.ok ? '✓ ' : '✗ '}
                  {testResult.message}
                  {testResult.latency_ms > 0 ? ` · ${testResult.latency_ms}ms` : ''}
                </strong>
                {recoveryHint && <small>{t(recoveryHint)}</small>}
              </div>
            )}

            <div className="deck-test-row">
              <div className="deck-test-left">
                <button
                  type="button"
                  className="btn-secondary"
                  title="Alt+T"
                  disabled={testing || !keyOk || !effectiveModel}
                  onClick={onTest}
                >
                  {testing ? <TraceLoader /> : <Icon name="zap" size={14} />}
                  <span>{testing ? t('测试中…') : t('测试连接')}</span>
                </button>
                {canAssignFallback && (
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={!effectiveModel}
                    onClick={onAssignFallback}
                  >
                    <Icon name="shield" size={14} />
                    <span>{t('设为备用模型')}</span>
                  </button>
                )}
              </div>

              <div className="deck-test-right">
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={saving || savingProfile || !keyOk || !effectiveModel}
                  onClick={onSaveProfile}
                >
                  {savingProfile ? t('保存中') : t('存入牌组（可选配置）')}
                </button>
                <button
                  type="button"
                  className="btn-primary"
                  disabled={saving || savingProfile || !keyOk || !effectiveModel}
                  onClick={onSaveMaster}
                >
                  {saving ? (
                    <>
                      <TraceLoader />
                      <span>{t('保存中')}</span>
                    </>
                  ) : (
                    <>
                      <Icon name="check" size={14} />
                      <span>{t('设为主模型并保存')}</span>
                    </>
                  )}
                </button>
              </div>
            </div>
          </div>
        </article>
      </div>
    </div>
  )
}
