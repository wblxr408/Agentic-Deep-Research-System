import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { localeCode, t, uiMessage, useLocale } from '../i18n'
import { playSound } from '../lib/soundscape'
import { ConfirmDialog } from './ConfirmDialog'
import { Icon, TraceLoader } from './Interface'
import { safeJson } from './http'
import { useToast } from './Toast'
import { DrawnCardEditor, HandPlayingCard } from './ModelPlayingCard'
import type { CardTestResult } from './ModelPlayingCard'
import {
  DECK_CARDS,
  RESEARCH_STAGES,
  buildRecommendedHand,
  buildSpeedHand,
  compileRouting,
  computeCardTargets,
  createSpringBody,
  decompileRouting,
  getCardSpec,
  inferCardId,
  mergeCardModels,
  stepSpringBody,
} from './cardDeckCatalog'
import type { CardSpringBody, DeckCardId, StageId, WireProvider } from './cardDeckCatalog'
import '../card-deck.css'

interface LLMConfig {
  routing?: Record<string, unknown>
  decision?: {
    enabled?: boolean
    model?: string
    allow_private?: boolean
    min_confidence?: number
    has_api_key?: boolean
  }
  provider: string
  model: string
  api_key_masked: string
  api_base: string | null
  temperature: number
  max_tokens: number
  fallback_provider: string | null
  fallback_model: string | null
  has_fallback_api_key: boolean
  updated_at: string | null
}

interface LLMStatus {
  is_configured: boolean
  provider: string | null
  model: string | null
  has_api_key: boolean
  last_updated: string | null
}

interface Provider {
  id: string
  name: string
  description: string
  models: Array<{ id: string; name: string; description: string }>
  api_base_default: string
  recommended: boolean
}

interface ProvidersResponse {
  providers: Provider[]
  default: { provider: string; model: string }
}

interface SavedModelProfile {
  provider: string
  model: string
  api_base: string | null
  has_api_key: boolean
  updated_at: string
}

type SavePayload = {
  provider: string
  model: string
  api_key: string
  api_base: string | null
  temperature: number
  max_tokens: number
  fallback_provider?: string | null
  fallback_model?: string | null
  fallback_api_key?: string | null
  routing?: Record<string, unknown>
  decision?: {
    enabled: boolean
    model: string
    api_key: string
    allow_private: boolean
    min_confidence: number
  }
}

async function readErrorMessage(res: Response, fallback: string) {
  const data = await safeJson<{ detail?: string | Array<{ msg?: string; loc?: Array<string | number> }> }>(res)
  if (!data) return fallback
  if (typeof data.detail === 'string') {
    if (data.detail === 'api_key_required') return t('请输入 API Key（此服务商尚无已保存的密钥）')
    if (data.detail === 'api_key_required_when_api_base_changes') {
      return t('修改 API Base 地址后需重新填写 API Key（安全策略禁止跨地址复用旧密钥）。')
    }
    if (data.detail === 'decision_api_key_required') return t('请填写 Jev API Key，或关闭 Jev 语义比较。')
    return data.detail
  }
  if (Array.isArray(data.detail)) {
    return data.detail
      .map((item) => `${item.loc?.join('.') || t('配置')}：${item.msg || t('格式无效')}`)
      .join('；')
  }
  return fallback
}

interface LLMConfigPanelProps {
  onClose?: () => void
  onSaved?: () => void
}

function LLMConfigPanel({ onClose, onSaved }: LLMConfigPanelProps) {
  useLocale()
  const queryClient = useQueryClient()
  const { notify } = useToast()

  const [drawnCardId, setDrawnCardId] = useState<DeckCardId | null>('qwen')
  const [cardFlipped, setCardFlipped] = useState(true)
  const [hoveredIndex, setHoveredIndex] = useState<number | null>(null)
  const [focusedIndex, setFocusedIndex] = useState(0)
  const [draggingCardId, setDraggingCardId] = useState<DeckCardId | null>(null)
  const [dropHoverTarget, setDropHoverTarget] = useState<'master' | 'fallback' | 'mat' | null>(null)

  const [provider, setProvider] = useState<WireProvider>('qwen')
  const [model, setModel] = useState('qwen-plus')
  const [customModel, setCustomModel] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [apiBase, setApiBase] = useState('')
  const [temperature, setTemperature] = useState(0.7)
  const [maxTokens, setMaxTokens] = useState(8192)
  const [showApiKey, setShowApiKey] = useState(false)

  const [stageModels, setStageModels] = useState<Partial<Record<StageId, string>>>({})
  const [routingText, setRoutingText] = useState('{}')
  const [routingJsonDirty, setRoutingJsonDirty] = useState(false)

  const [jevEnabled, setJevEnabled] = useState(false)
  const [jevOpen, setJevOpen] = useState(false)
  const [jevModel, setJevModel] = useState('jev-1.14.0')
  const [jevKey, setJevKey] = useState('')
  const [jevPrivate, setJevPrivate] = useState(false)
  const [jevConfidence, setJevConfidence] = useState(0.85)

  const [enableFallback, setEnableFallback] = useState(false)
  const [fallbackProvider, setFallbackProvider] = useState<WireProvider | null>(null)
  const [fallbackModel, setFallbackModel] = useState('')
  const [fallbackApiKey, setFallbackApiKey] = useState('')
  const [fallbackEditorOpen, setFallbackEditorOpen] = useState(false)
  const [stagesOpen, setStagesOpen] = useState(false)

  const [confirmReset, setConfirmReset] = useState(false)
  const [testResultsByCard, setTestResultsByCard] = useState<Partial<Record<DeckCardId, CardTestResult>>>({})
  const [formError, setFormError] = useState('')

  const [reducedMotion, setReducedMotion] = useState(() =>
    typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
  const [stageWidth, setStageWidth] = useState(960)
  const handStageRef = useRef<HTMLDivElement | null>(null)
  const cardWrapRefs = useRef<Array<HTMLDivElement | null>>([])
  const masterSlotRef = useRef<HTMLDivElement | null>(null)
  const fallbackSlotRef = useRef<HTMLDivElement | null>(null)
  const drawnStageRef = useRef<HTMLDivElement | null>(null)
  const springsRef = useRef<CardSpringBody[] | null>(null)
  const dealBoostRef = useRef(true)

  useEffect(() => {
    if (typeof window === 'undefined') return
    const media = window.matchMedia('(prefers-reduced-motion: reduce)')
    const onChange = () => setReducedMotion(media.matches)
    media.addEventListener?.('change', onChange)
    return () => media.removeEventListener?.('change', onChange)
  }, [])

  const { data: config, isLoading: configLoading, error: configError } = useQuery<LLMConfig>({
    queryKey: ['llm-config'],
    queryFn: async () => {
      const res = await fetch('/api/v1/config/llm')
      const body = await safeJson<LLMConfig>(res)
      if (!res.ok || !body) throw new Error(t('无法读取模型配置'))
      return body
    },
  })
  const { data: status } = useQuery<LLMStatus>({
    queryKey: ['llm-status'],
    queryFn: async () => {
      const res = await fetch('/api/v1/config/llm/status')
      const body = await safeJson<LLMStatus>(res)
      if (!res.ok || !body) throw new Error(t('无法读取模型状态'))
      return body
    },
  })
  const savedProfiles = useQuery<{ profiles: SavedModelProfile[] }>({
    queryKey: ['llm-profiles'],
    queryFn: async () => {
      const res = await fetch('/api/v1/config/llm/profiles')
      const body = await safeJson<{ profiles: SavedModelProfile[] }>(res)
      if (!res.ok || !body) throw new Error(t('无法读取已保存模型'))
      return body
    },
  })
  const {
    data: providers,
    error: providersError,
    refetch: refetchProviders,
  } = useQuery<ProvidersResponse>({
    queryKey: ['llm-providers'],
    queryFn: async () => {
      const res = await fetch('/api/v1/config/llm/providers')
      const body = await safeJson<ProvidersResponse>(res)
      if (!res.ok || !body) throw new Error(t('无法读取模型提供商'))
      return body
    },
  })

  const refreshAll = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ['llm-config'] })
    void queryClient.invalidateQueries({ queryKey: ['llm-status'] })
    void queryClient.invalidateQueries({ queryKey: ['llm-profiles'] })
    onSaved?.()
  }, [onSaved, queryClient])

  const updateMutation = useMutation({
    mutationFn: async (data: SavePayload) => {
      const res = await fetch('/api/v1/config/llm', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      })
      if (!res.ok) throw new Error(await readErrorMessage(res, t('无法保存模型配置')))
      return safeJson<LLMConfig>(res)
    },
    onSuccess: () => {
      setApiKey('')
      setFallbackApiKey('')
      setJevKey('')
      setRoutingJsonDirty(false)
      playSound('card.snap')
      refreshAll()
      notify(t('配置已保存'), 'success')
    },
    onError: (err: Error) => {
      playSound('test.error')
      notify(uiMessage(err.message), 'error')
    },
  })

  const saveProfileMutation = useMutation({
    mutationFn: async (data: SavePayload) => {
      const res = await fetch(`/api/v1/config/llm/profiles/${encodeURIComponent(data.provider)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      })
      if (!res.ok) throw new Error(await readErrorMessage(res, t('无法保存可选配置')))
      return safeJson(res)
    },
    onSuccess: () => {
      setApiKey('')
      setJevKey('')
      playSound('card.snap')
      refreshAll()
      notify(t('可选模型配置已保存'), 'success')
    },
    onError: (err: Error) => {
      playSound('test.error')
      notify(uiMessage(err.message), 'error')
    },
  })

  const activateProfileMutation = useMutation({
    mutationFn: async (selected: string) => {
      const res = await fetch(`/api/v1/config/llm/profiles/${encodeURIComponent(selected)}/activate`, {
        method: 'POST',
      })
      if (!res.ok) throw new Error(await readErrorMessage(res, t('无法应用模型配置')))
      return safeJson(res)
    },
    onSuccess: () => {
      setApiKey('')
      setFallbackApiKey('')
      setJevKey('')
      playSound('card.snap')
      refreshAll()
      notify(t('配置已保存'), 'success')
    },
    onError: (err: Error) => {
      playSound('test.error')
      notify(uiMessage(err.message), 'error')
    },
  })

  const resetMutation = useMutation({
    mutationFn: async () => {
      const res = await fetch('/api/v1/config/llm', { method: 'DELETE' })
      if (!res.ok) throw new Error(await readErrorMessage(res, t('无法重置模型配置')))
      return safeJson(res)
    },
    onSuccess: () => {
      setApiKey('')
      setFallbackApiKey('')
      setJevKey('')
      setEnableFallback(false)
      setFallbackProvider(null)
      setFallbackModel('')
      setStageModels({})
      setRoutingText('{}')
      setRoutingJsonDirty(false)
      setTestResultsByCard({})
      playSound('card.discard')
      refreshAll()
      notify(t('已重置模型配置'), 'success')
    },
    onError: (err: Error) => notify(uiMessage(err.message), 'error'),
  })

  const testMutation = useMutation({
    mutationFn: async (targetCardId: DeckCardId) => {
      const spec = getCardSpec(targetCardId)
      const res = await fetch('/api/v1/config/llm/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: spec.wireProvider,
          model: customModel.trim() || model,
          api_key: apiKey,
          api_base: apiBase.trim() || null,
        }),
      })
      if (!res.ok) {
        const msg = await readErrorMessage(res, t('连接测试未完成'))
        return {
          cardId: targetCardId,
          result: {
            ok: false,
            latency_ms: 0,
            status_code: res.status,
            category: msg.includes('API Base') ? 'api_key_required_when_api_base_changes' : 'error',
            message: msg,
          } satisfies CardTestResult,
        }
      }
      const body = await safeJson<CardTestResult>(res)
      if (!body) throw new Error(t('连接测试未完成'))
      return { cardId: targetCardId, result: body }
    },
    onSuccess: ({ cardId, result }) => {
      setTestResultsByCard((prev) => ({ ...prev, [cardId]: result }))
      playSound(result.ok ? 'test.ok' : 'test.error')
    },
    onError: (err: Error, targetCardId) => {
      playSound('test.error')
      setTestResultsByCard((prev) => ({
        ...prev,
        [targetCardId]: {
          ok: false,
          latency_ms: 0,
          status_code: null,
          category: 'error',
          message: uiMessage(err.message),
        },
      }))
    },
  })

  // Hydrate initial state from server config
  useEffect(() => {
    if (!config) return
    const activeId = inferCardId(config.provider, config.api_base)
    const activeSpec = getCardSpec(activeId)
    // Keep the 9-card fanned collector deck front-and-center above the fold on initial visit;
    // auto-open the card editor only when the user still needs to configure their first API key.
    const needsSetup = !config.api_key_masked && config.provider !== 'ollama'
    setDrawnCardId(needsSetup ? activeId : null)
    setCardFlipped(needsSetup)
    setProvider(activeSpec.wireProvider)
    setModel(config.model)
    setCustomModel('')
    setApiBase(config.api_base || activeSpec.defaultApiBase)
    setTemperature(config.temperature)
    setMaxTokens(config.max_tokens)
    const decompiled = decompileRouting(config.routing, config.provider)
    setStageModels(decompiled.stageModels)
    setRoutingText(JSON.stringify(config.routing || {}, null, 2))
    setRoutingJsonDirty(false)
    setJevEnabled(Boolean(config.decision?.enabled))
    setJevModel(config.decision?.model || 'jev-1.14.0')
    setJevPrivate(Boolean(config.decision?.allow_private))
    setJevConfidence(config.decision?.min_confidence ?? 0.85)
    setEnableFallback(Boolean(config.fallback_provider))
    setFallbackProvider((config.fallback_provider as WireProvider | null) || null)
    setFallbackModel(config.fallback_model || '')
    const idx = DECK_CARDS.findIndex((c) => c.cardId === activeId)
    if (idx >= 0) setFocusedIndex(idx)
  }, [config])

  // Track fanned hand container width
  useEffect(() => {
    const el = handStageRef.current
    if (!el) return
    const update = () => setStageWidth(el.clientWidth || 960)
    update()
    const observer = new ResizeObserver(update)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  const drawnIndex = useMemo(
    () => (drawnCardId ? DECK_CARDS.findIndex((c) => c.cardId === drawnCardId) : null),
    [drawnCardId]
  )

  // Zero-dependency critically-damped rAF spring loop for fanned hand physics
  useEffect(() => {
    const targets = computeCardTargets(
      DECK_CARDS.length,
      stageWidth,
      hoveredIndex,
      drawnIndex !== null && drawnIndex >= 0 ? drawnIndex : null,
      reducedMotion
    )

    if (reducedMotion || stageWidth <= 720) {
      DECK_CARDS.forEach((_, i) => {
        const node = cardWrapRefs.current[i]
        if (node) {
          node.style.transform = ''
          node.style.zIndex = String(targets[i]?.zIndex ?? 10 + i)
        }
      })
      springsRef.current = targets.map(createSpringBody)
      return
    }

    if (!springsRef.current || springsRef.current.length !== DECK_CARDS.length) {
      springsRef.current = targets.map((target) =>
        createSpringBody({ ...target, y: target.y + 42, scale: 0.92 })
      )
    }

    const stiffness = dealBoostRef.current ? 220 : 280
    const damping = dealBoostRef.current ? 23 : 24
    dealBoostRef.current = false

    let rafId = 0
    let lastTime = performance.now()

    const frame = (now: number) => {
      const dt = (now - lastTime) / 1000
      lastTime = now
      let allSettled = true
      const bodies = springsRef.current!
      for (let i = 0; i < bodies.length; i++) {
        const target = targets[i]
        const settled = stepSpringBody(bodies[i], target, stiffness, damping, dt)
        if (!settled) allSettled = false
        const node = cardWrapRefs.current[i]
        if (node) {
          node.style.zIndex = String(target.zIndex)
          node.style.transform = `translate3d(${bodies[i].x.toFixed(2)}px, ${bodies[i].y.toFixed(2)}px, 0) rotate(${bodies[i].rot.toFixed(2)}deg) scale(${bodies[i].scale.toFixed(4)})`
        }
      }
      if (!allSettled) {
        rafId = window.requestAnimationFrame(frame)
      }
    }

    rafId = window.requestAnimationFrame(frame)
    return () => window.cancelAnimationFrame(rafId)
  }, [stageWidth, hoveredIndex, drawnIndex, reducedMotion])

  const activeMasterCardId = useMemo(
    () => (config ? inferCardId(config.provider, config.api_base) : 'qwen'),
    [config]
  )
  const drawnSpec = drawnCardId ? getCardSpec(drawnCardId) : null
  const activeModels = useMemo(() => {
    const spec = getCardSpec(drawnCardId || activeMasterCardId)
    return mergeCardModels(spec, providers?.providers)
  }, [drawnCardId, activeMasterCardId, providers?.providers])

  const masterModels = useMemo(() => {
    const spec = getCardSpec(activeMasterCardId)
    return mergeCardModels(spec, providers?.providers)
  }, [activeMasterCardId, providers?.providers])

  const fallbackSpec = fallbackProvider ? getCardSpec(inferCardId(fallbackProvider, null)) : null
  const fallbackModels = useMemo(
    () => (fallbackSpec ? mergeCardModels(fallbackSpec, providers?.providers) : []),
    [fallbackSpec, providers?.providers]
  )

  const cardSavedInfo = useCallback(
    (spec: typeof DECK_CARDS[number]) => {
      const activeMatch =
        config?.provider === spec.wireProvider &&
        inferCardId(config.provider, config.api_base) === spec.cardId
      const savedProfile = savedProfiles.data?.profiles.find((p) => {
        if (p.provider !== spec.wireProvider) return false
        if (spec.wireProvider === 'openai') {
          return inferCardId(p.provider, p.api_base) === spec.cardId
        }
        return true
      })
      const hasAnyWireKey =
        Boolean(config?.provider === spec.wireProvider && config.api_key_masked) ||
        Boolean(savedProfiles.data?.profiles.some((p) => p.provider === spec.wireProvider && p.has_api_key))
      const hasExactKey = activeMatch
        ? Boolean(config?.api_key_masked)
        : Boolean(savedProfile?.has_api_key)
      const savedBase = activeMatch
        ? config?.api_base ?? null
        : savedProfile?.api_base ?? null
      const displayModel = activeMatch
        ? config?.model || ''
        : savedProfile?.model || spec.fallbackModels[0]?.id || ''
      return { activeMatch, savedProfile, hasExactKey, hasAnyWireKey, savedBase, displayModel }
    },
    [config, savedProfiles.data?.profiles]
  )

  const drawCardToMat = useCallback(
    (cardId: DeckCardId, flipToEdit = true) => {
      const spec = getCardSpec(cardId)
      const info = cardSavedInfo(spec)
      const models = mergeCardModels(spec, providers?.providers)
      const idx = DECK_CARDS.findIndex((c) => c.cardId === cardId)

      playSound('card.draw')
      if (flipToEdit) {
        window.setTimeout(() => playSound('card.flip'), 110)
      }

      setDrawnCardId(cardId)
      setCardFlipped(flipToEdit)
      if (idx >= 0) setFocusedIndex(idx)
      setProvider(spec.wireProvider)
      setApiKey('')
      setFormError('')

      const hydratedModel = info.activeMatch
        ? config?.model || models[0]?.id || ''
        : info.savedProfile?.model || models[0]?.id || ''
      const inList = models.some((m) => m.id === hydratedModel)
      setModel(inList ? hydratedModel : models[0]?.id || hydratedModel)
      setCustomModel(inList ? '' : hydratedModel)
      setApiBase(info.savedBase ?? spec.defaultApiBase)

      // Reset visual stage map when inspecting a different wire provider
      if (config && spec.wireProvider === config.provider) {
        setStageModels(decompileRouting(config.routing, config.provider).stageModels)
      } else {
        setStageModels({})
      }
      setRoutingJsonDirty(false)
    },
    [cardSavedInfo, config, providers?.providers]
  )

  const handleDragMove = useCallback((_cardId: DeckCardId, clientX: number, clientY: number) => {
    const inside = (el: HTMLElement | null) => {
      if (!el) return false
      const rect = el.getBoundingClientRect()
      return clientX >= rect.left && clientX <= rect.right && clientY >= rect.top && clientY <= rect.bottom
    }
    if (inside(masterSlotRef.current)) setDropHoverTarget('master')
    else if (inside(fallbackSlotRef.current)) setDropHoverTarget('fallback')
    else if (inside(drawnStageRef.current)) setDropHoverTarget('mat')
    else setDropHoverTarget(null)
  }, [])

  const handleDragEnd = useCallback(
    (cardId: DeckCardId, clientX: number, clientY: number) => {
      const target = clientX < 0 || clientY < 0 ? null : dropHoverTarget
      setDraggingCardId(null)
      setDropHoverTarget(null)

      if (!target) {
        playSound('card.discard')
        return
      }

      const spec = getCardSpec(cardId)
      if (target === 'fallback') {
        if (spec.wireProvider === provider) {
          notify(t('备用模型需选择与当前主模型不同的提供商卡片'), 'warning')
          playSound('card.discard')
          return
        }
        const info = cardSavedInfo(spec)
        setEnableFallback(true)
        setFallbackProvider(spec.wireProvider)
        setFallbackModel(info.displayModel || spec.fallbackModels[0]?.id || '')
        setFallbackEditorOpen(true)
        playSound('card.snap')
        notify(t('已将 {0} 放入故障备用槽，保存配置后生效', t(spec.name)), 'info')
        return
      }

      if (target === 'master') {
        const info = cardSavedInfo(spec)
        if (info.savedProfile && !info.activeMatch && !spec.usesSharedOpenAiSlot) {
          activateProfileMutation.mutate(spec.wireProvider)
          return
        }
        drawCardToMat(cardId, true)
        return
      }

      drawCardToMat(cardId, true)
    },
    [activateProfileMutation, cardSavedInfo, dropHoverTarget, drawCardToMat, notify, provider]
  )

  const drawnInfo = drawnSpec ? cardSavedInfo(drawnSpec) : null
  const effectiveModel = customModel.trim() || model
  const keyOk = Boolean(
    !drawnSpec?.requiresKey ||
      apiKey.trim() ||
      (drawnInfo?.hasExactKey ?? false) ||
      (drawnInfo?.hasAnyWireKey && !drawnSpec?.usesSharedOpenAiSlot)
  )
  const busy = updateMutation.isPending || saveProfileMutation.isPending
  const loadError = (providersError || configError) as Error | null

  const compiledRoutingPreview = useMemo(() => {
    if (routingJsonDirty) {
      try {
        const parsed = JSON.parse(routingText)
        return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
          ? (parsed as Record<string, unknown>)
          : null
      } catch {
        return null
      }
    }
    return compileRouting(stageModels, provider, effectiveModel, config?.routing, activeModels)
  }, [activeModels, config?.routing, effectiveModel, provider, routingJsonDirty, routingText, stageModels])

  useEffect(() => {
    if (!routingJsonDirty && compiledRoutingPreview) {
      setRoutingText(JSON.stringify(compiledRoutingPreview, null, 2))
    }
  }, [compiledRoutingPreview, routingJsonDirty])

  const nativeRoutes = useMemo(
    () => decompileRouting(config?.routing, provider).nativeRoutes,
    [config?.routing, provider]
  )

  const overriddenStagesCount = useMemo(
    () =>
      RESEARCH_STAGES.filter((stage) => {
        const val = stageModels[stage.id]?.trim()
        return Boolean(val && val !== effectiveModel)
      }).length,
    [effectiveModel, stageModels]
  )

  const buildPayload = (): SavePayload | null => {
    setFormError('')
    if (!effectiveModel) {
      setFormError(t('请选择或填写模型 ID'))
      return null
    }
    if (!keyOk) {
      setFormError(t('请输入 API Key'))
      return null
    }
    if (jevEnabled && !jevKey.trim() && !config?.decision?.has_api_key) {
      setFormError(t('请填写 Jev API Key，或关闭 Jev 语义比较。'))
      return null
    }

    let routing: Record<string, unknown>
    if (routingJsonDirty) {
      try {
        if (routingText.length > 65536) throw new Error('long')
        const parsed: unknown = JSON.parse(routingText)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('shape')
        routing = parsed as Record<string, unknown>
      } catch {
        setFormError(t('模型路由配置应为有效JSON对象；可以填写 {} 使用当前主模型。'))
        return null
      }
    } else {
      routing = compileRouting(stageModels, provider, effectiveModel, config?.routing, activeModels)
    }

    return {
      provider,
      model: effectiveModel,
      api_key: apiKey,
      api_base: apiBase.trim() || null,
      temperature,
      max_tokens: maxTokens,
      fallback_provider: enableFallback ? fallbackProvider : null,
      fallback_model: enableFallback && fallbackProvider ? fallbackModel.trim() || null : null,
      fallback_api_key: enableFallback && fallbackProvider ? fallbackApiKey : null,
      routing,
      decision: {
        enabled: jevEnabled,
        model: jevModel.trim(),
        api_key: jevKey,
        allow_private: jevPrivate,
        min_confidence: jevConfidence,
      },
    }
  }

  const handleSave = (target: 'active' | 'profile' = 'active') => {
    const payload = buildPayload()
    if (!payload) return
    if (target === 'profile') saveProfileMutation.mutate(payload)
    else updateMutation.mutate(payload)
  }

  const handleDealHand = (preset: 'balanced' | 'speed' | 'unified') => {
    const targetCard = drawnSpec || getCardSpec(activeMasterCardId)
    const models = mergeCardModels(targetCard, providers?.providers)
    dealBoostRef.current = true
    DECK_CARDS.slice(0, 5).forEach((_, i) => {
      window.setTimeout(() => playSound('card.deal', { pitchIndex: i }), i * 48)
    })

    if (!drawnCardId) {
      setDrawnCardId(targetCard.cardId)
      setProvider(targetCard.wireProvider)
    }

    if (preset === 'unified') {
      setStageModels({})
      setRoutingJsonDirty(false)
      notify(t('已切回统一主模型：全部 5 个阶段沿用主模型'), 'info')
      return
    }

    const dealt =
      preset === 'balanced'
        ? buildRecommendedHand(targetCard, models, effectiveModel)
        : buildSpeedHand(models, effectiveModel)

    if (dealt.primaryModel) {
      const inList = models.some((m) => m.id === dealt.primaryModel)
      setModel(inList ? dealt.primaryModel : models[0]?.id || dealt.primaryModel)
      setCustomModel(inList ? '' : dealt.primaryModel)
    }
    setStageModels(dealt.stageModels)
    setRoutingJsonDirty(false)
    setCardFlipped(true)
    notify(
      preset === 'balanced'
        ? t('已发牌「均衡研究牌组」：快速规划/渲染 + 旗舰深读/写作，保存后生效')
        : t('已发牌「极速摸底牌组」：全阶段低延迟轻量模型，保存后生效'),
      'success'
    )
  }

  const fallbackHasSavedKey = Boolean(
    fallbackProvider &&
      ((config?.fallback_provider === fallbackProvider && config.has_fallback_api_key) ||
        (config?.provider === fallbackProvider && config.api_key_masked) ||
        savedProfiles.data?.profiles.some((p) => p.provider === fallbackProvider && p.has_api_key))
  )

  if (configLoading) {
    return (
      <div className="page-skeleton" aria-busy="true">
        <div className="skeleton-block" style={{ height: 34, width: '32%' }} />
        <div className="skeleton-block" style={{ height: 220 }} />
        <div className="skeleton-block" style={{ height: 240 }} />
      </div>
    )
  }

  const updated = status?.last_updated || config?.updated_at
  const masterCardSpec = getCardSpec(activeMasterCardId)
  const stageChoiceModels = drawnCardId ? activeModels : masterModels

  return (
    <div className="model-deck-shell">
      <header className="model-deck-header">
        <div className="model-deck-title-group">
          <span className="model-deck-eyebrow">
            <span>ADRS MODEL DECK</span>
            <span className="state-pill" data-status={status?.is_configured ? 'completed' : 'paused'}>
              {status?.is_configured ? t('已就绪') : t('未配置')}
            </span>
          </span>
          <h1>{t('我的模型牌组')}</h1>
          <p>{t('像打牌一样从下方牌堆抽卡到桌面填写、测试并分配到研究角色槽位。')}</p>
        </div>

        <div className="model-deck-header-actions">
          <div className="deck-deal-menu" role="group" aria-label={t('一键发牌预设')}>
            <button
              type="button"
              className="deck-deal-btn is-primary"
              onClick={() => handleDealHand('balanced')}
            >
              <Icon name="sparkles" size={14} />
              <span>{t('一键发牌 · 均衡牌组')}</span>
            </button>
            <button
              type="button"
              className="deck-deal-btn"
              onClick={() => handleDealHand('speed')}
            >
              <span>{t('极速摸底')}</span>
            </button>
            <button
              type="button"
              className="deck-deal-btn"
              onClick={() => handleDealHand('unified')}
            >
              <span>{t('统一主模型')}</span>
            </button>
          </div>
          {onClose && (
            <button type="button" className="btn-secondary" onClick={onClose}>
              {t('返回')}
            </button>
          )}
        </div>
      </header>

      {loadError && (
        <p role="alert" className="auth-alert">
          {t('读取配置失败：')}
          {uiMessage(loadError.message)}{' '}
          <button
            type="button"
            className="btn-secondary"
            onClick={() => {
              refreshAll()
              void refetchProviders()
            }}
          >
            {t('重新加载')}
          </button>
        </p>
      )}

      {/* ==================== TABLETOP MAT (OBSIDIAN STUDIO STAGE) ==================== */}
      <section
        className={`deck-tabletop-mat ${draggingCardId ? 'is-drag-active' : ''}`}
        data-cindy-spot=""
        aria-label={t('模型配置牌桌')}
      >
        <span className="deck-mat-cross deck-mat-cross--tl" aria-hidden="true">+</span>
        <span className="deck-mat-cross deck-mat-cross--tr" aria-hidden="true">+</span>
        <span className="deck-mat-cross deck-mat-cross--bl" aria-hidden="true">+</span>
        <span className="deck-mat-cross deck-mat-cross--br" aria-hidden="true">+</span>
        {/* Row 1: Primary Role Slots (Master + Fallback Shield + Jev Auxiliary) */}
        <div className="deck-primary-slots">
          <div
            ref={masterSlotRef}
            className={`deck-role-slot is-master ${status?.is_configured ? 'is-filled' : ''} ${draggingCardId ? 'is-drop-ready' : ''} ${dropHoverTarget === 'master' ? 'is-drop-hover' : ''}`}
            data-card-tone={masterCardSpec.tone}
          >
            <div className="deck-role-slot-head">
              <span className="deck-role-slot-kicker">
                <span aria-hidden="true">{masterCardSpec.suit}</span>
                <span>{t('主模型槽位 · MASTER')}</span>
              </span>
              <span className="state-pill" data-status={status?.is_configured ? 'completed' : 'paused'}>
                {status?.is_configured ? t('已激活') : t('待配置')}
              </span>
            </div>
            <div className="deck-role-slot-body">
              <strong className="deck-role-slot-main">
                {status?.provider && status?.model
                  ? `${t(masterCardSpec.name)} · ${status.model}`
                  : t('拖入或点击下方任意模型卡')}
              </strong>
              <div className="deck-role-slot-meta">
                <span>{config?.api_key_masked || (config?.provider === 'ollama' ? t('本机免密钥') : t('未填密钥'))}</span>
                {updated && <span>{new Date(updated).toLocaleString(localeCode())}</span>}
              </div>
            </div>
            <div className="deck-role-slot-actions">
              <button
                type="button"
                className="choice-text-button"
                onClick={() => drawCardToMat(activeMasterCardId, true)}
              >
                <Icon name="edit" size={13} />
                <span>{t('抽到桌面编辑')}</span>
              </button>
            </div>
          </div>

          <div
            ref={fallbackSlotRef}
            className={`deck-role-slot ${enableFallback && fallbackProvider ? 'is-filled' : ''} ${draggingCardId ? 'is-drop-ready' : ''} ${dropHoverTarget === 'fallback' ? 'is-drop-hover' : ''}`}
          >
            <div className="deck-role-slot-head">
              <span className="deck-role-slot-kicker">
                <Icon name="shield" size={13} />
                <span>{t('故障备用 · FALLBACK')}</span>
              </span>
              <span className="tag">{enableFallback && fallbackProvider ? t('已启用') : t('可选')}</span>
            </div>
            <div className="deck-role-slot-body">
              <strong className="deck-role-slot-main">
                {enableFallback && fallbackProvider
                  ? `${t(fallbackSpec?.name || fallbackProvider)} · ${fallbackModel || t('待填模型')}`
                  : t('拖入其他服务商卡以容灾切换')}
              </strong>
              <div className="deck-role-slot-meta">
                <span>
                  {enableFallback && fallbackProvider
                    ? fallbackHasSavedKey || fallbackProvider === 'ollama'
                      ? t('可复用已存密钥')
                      : t('需填备用密钥')
                    : t('主服务失败时自动接管')}
                </span>
              </div>
            </div>
            <div className="deck-role-slot-actions">
              <button
                type="button"
                className="choice-text-button"
                onClick={() => {
                  playSound('ui.toggle')
                  setFallbackEditorOpen((prev) => !prev)
                }}
              >
                <span>{fallbackEditorOpen ? t('收起备用槽') : t('配置备用槽')}</span>
              </button>
            </div>
          </div>

          <div className={`deck-role-slot ${jevEnabled ? 'is-filled' : ''}`}>
            <div className="deck-role-slot-head">
              <span className="deck-role-slot-kicker">
                <Icon name="target" size={13} />
                <span>{t('语义比较 · JEV')}</span>
              </span>
              <span className="tag">{jevEnabled ? t('已启用') : t('可选')}</span>
            </div>
            <div className="deck-role-slot-body">
              <strong className="deck-role-slot-main">
                {jevEnabled ? jevModel || 'jev-1.14.0' : t('沿用当前研究模型')}
              </strong>
              <div className="deck-role-slot-meta">
                <span>
                  {jevEnabled
                    ? t('置信阈值 ≥ {0}', jevConfidence.toFixed(2))
                    : t('资料库原文相似性辅助')}
                </span>
              </div>
            </div>
            <div className="deck-role-slot-actions">
              <button
                type="button"
                className="choice-text-button"
                onClick={() => {
                  playSound('ui.toggle')
                  setJevOpen((prev) => !prev)
                }}
              >
                <span>{jevOpen ? t('收起设置') : t('翻开配置')}</span>
              </button>
            </div>
          </div>
        </div>

        {/* Inline Fallback Drawer (supports custom model ID for Anthropic/Ollama!) */}
        {fallbackEditorOpen && (
          <div className="deck-aux-drawer">
            <div className="account-form" style={{ maxWidth: 'none' }}>
              <label className="personal-connection-check">
                <input
                  type="checkbox"
                  checked={enableFallback}
                  onChange={(event) => {
                    playSound('ui.toggle')
                    setEnableFallback(event.target.checked)
                  }}
                />
                <span>{t('启用备用模型（当主模型失败时自动切换）')}</span>
              </label>
              {enableFallback && (
                <div className="deck-config-grid">
                  <label className="deck-field">
                    <span>{t('备用提供商')}</span>
                    <select
                      className="input-field"
                      value={fallbackProvider || ''}
                      onChange={(event) => {
                        const next = (event.target.value || null) as WireProvider | null
                        setFallbackProvider(next)
                        if (next) {
                          const nextSpec = getCardSpec(inferCardId(next, null))
                          const nextModels = mergeCardModels(nextSpec, providers?.providers)
                          const saved = savedProfiles.data?.profiles.find((p) => p.provider === next)
                          setFallbackModel(saved?.model || nextModels[0]?.id || '')
                        } else {
                          setFallbackModel('')
                        }
                      }}
                    >
                      <option value="">{t('选择...')}</option>
                      {(['qwen', 'deepseek', 'openai', 'anthropic', 'ollama', 'agnes'] as WireProvider[])
                        .filter((id) => id !== provider)
                        .map((id) => (
                          <option key={id} value={id}>
                            {t(getCardSpec(inferCardId(id, null)).name)}
                          </option>
                        ))}
                    </select>
                  </label>
                  {fallbackProvider && (
                    <>
                      <label className="deck-field">
                        <span>{t('备用模型 ID（支持自定义）')}</span>
                        <input
                          className="input-field"
                          list="fallback-model-suggestions"
                          value={fallbackModel}
                          placeholder={fallbackModels[0]?.id || 'e.g. claude-sonnet-4-5'}
                          onChange={(event) => setFallbackModel(event.target.value)}
                        />
                        <datalist id="fallback-model-suggestions">
                          {fallbackModels.map((item) => (
                            <option key={item.id} value={item.id}>
                              {item.name}
                            </option>
                          ))}
                        </datalist>
                      </label>
                      <label className="deck-field">
                        <span>{t('备用 API Key')}</span>
                        <input
                          className="input-field"
                          type="password"
                          value={fallbackApiKey}
                          autoComplete="off"
                          placeholder={
                            fallbackProvider === 'ollama'
                              ? t('本机 Ollama 可留空')
                              : fallbackHasSavedKey
                                ? t('留空将沿用已保存的同服务商 API Key')
                                : t('输入备用 API Key')
                          }
                          onChange={(event) => setFallbackApiKey(event.target.value)}
                        />
                      </label>
                    </>
                  )}
                </div>
              )}
            </div>
          </div>
        )}

        {/* Inline Jev Drawer */}
        {jevOpen && (
          <div className="deck-aux-drawer" aria-label={t('Jev 语义比较')}>
            <p className="field-hint" style={{ marginTop: 0 }}>
              {t('用于资料库中两段原文的相似性判断。启用并允许发送资料后使用 Jev，否则使用当前研究模型。')}
            </p>
            <label className="checkbox-label">
              <input
                type="checkbox"
                checked={jevEnabled}
                onChange={(event) => {
                  playSound('ui.toggle')
                  setJevEnabled(event.target.checked)
                }}
              />
              {t('启用 Jev 语义比较')}
            </label>
            {jevEnabled && (
              <div className="deck-config-grid" style={{ marginTop: 12 }}>
                <label className="deck-field">
                  <span>{t('Jev 模型版本')}</span>
                  <input
                    className="input-field"
                    value={jevModel}
                    onChange={(event) => setJevModel(event.target.value)}
                    placeholder="jev-1.14.0"
                  />
                </label>
                <label className="deck-field">
                  <span>{t('Jev API Key')}</span>
                  <input
                    type="password"
                    className="input-field"
                    value={jevKey}
                    autoComplete="off"
                    placeholder={
                      config?.decision?.has_api_key
                        ? t('留空将沿用本人保存的 Jev 密钥')
                        : t('输入 API Key')
                    }
                    onChange={(event) => setJevKey(event.target.value)}
                  />
                </label>
                <label className="deck-field">
                  <span>{t('最低置信度')}</span>
                  <input
                    type="number"
                    className="input-field"
                    min={0.5}
                    max={1}
                    step={0.05}
                    value={jevConfidence}
                    onChange={(event) => setJevConfidence(Number(event.target.value))}
                  />
                </label>
                <label className="checkbox-label" style={{ alignSelf: 'end', paddingBottom: 10 }}>
                  <input
                    type="checkbox"
                    checked={jevPrivate}
                    onChange={(event) => setJevPrivate(event.target.checked)}
                  />
                  {t('允许把所选内部资料片段发送给 TypeSafe')}
                </label>
              </div>
            )}
          </div>
        )}

        {/* ==================== HERO ROW: FANNED 9-CARD COLLECTOR HAND (ABOVE THE FOLD!) ==================== */}
        <div className="deck-hand-section" aria-label={t('模型提供商牌堆')}>
          <div className="deck-hand-label">
            <span>
              {t('模型牌堆 · 共 {0} 张收藏卡牌（悬停展开，点击抽牌或拖入上方槽位）', DECK_CARDS.length)}
            </span>
            <span className="tabular-nums">← / → · Enter · Alt+F · Esc</span>
          </div>

          <div
            ref={handStageRef}
            className="deck-hand-stage"
            role="listbox"
            aria-label={t('模型提供商牌堆')}
          >
            {DECK_CARDS.map((card, index) => {
              const info = cardSavedInfo(card)
              return (
                <HandPlayingCard
                  key={card.cardId}
                  card={card}
                  index={index}
                  total={DECK_CARDS.length}
                  isMaster={activeMasterCardId === card.cardId && Boolean(status?.is_configured)}
                  isFallback={enableFallback && fallbackProvider === card.wireProvider && !card.usesSharedOpenAiSlot}
                  isDrawn={drawnCardId === card.cardId}
                  hasSavedKey={info.hasExactKey}
                  displayModel={info.displayModel}
                  testResult={testResultsByCard[card.cardId] || null}
                  focusedIndex={focusedIndex}
                  reducedMotion={reducedMotion}
                  wrapRef={(el) => {
                    cardWrapRefs.current[index] = el
                  }}
                  onHoverChange={setHoveredIndex}
                  onFocusIndex={setFocusedIndex}
                  onDraw={(id) => drawCardToMat(id, true)}
                  onDragStart={(id) => {
                    setDraggingCardId(id)
                    playSound('card.draw')
                  }}
                  onDragMove={handleDragMove}
                  onDragEnd={handleDragEnd}
                />
              )
            })}
          </div>
        </div>

        {/* Row 3: Drawn Card Inspection & 3D Flip Config Stage (slides in cleanly on draw!) */}
        {drawnSpec && (
          <div
            ref={drawnStageRef}
            className={`deck-drawn-stage cindy-view-enter ${dropHoverTarget === 'mat' ? 'is-drop-hover' : ''}`}
          >
            <DrawnCardEditor
              card={drawnSpec}
              flipped={cardFlipped}
              models={activeModels}
              model={model}
              customModel={customModel}
              apiKey={apiKey}
              apiBase={apiBase}
              savedApiBase={drawnInfo?.savedBase ?? null}
              apiKeyMasked={drawnInfo?.activeMatch ? config?.api_key_masked || '' : ''}
              hasSavedKey={Boolean(
                drawnInfo?.hasExactKey ||
                  (drawnInfo?.hasAnyWireKey && !drawnSpec.usesSharedOpenAiSlot)
              )}
              showApiKey={showApiKey}
              temperature={temperature}
              maxTokens={maxTokens}
              isMaster={activeMasterCardId === drawnSpec.cardId}
              canAssignFallback={drawnSpec.wireProvider !== (config?.provider || provider)}
              testing={testMutation.isPending}
              saving={updateMutation.isPending}
              savingProfile={saveProfileMutation.isPending}
              testResult={testResultsByCard[drawnSpec.cardId] || null}
              keyOk={keyOk}
              onToggleFlip={() => {
                playSound('card.flip')
                setCardFlipped((prev) => !prev)
              }}
              onDiscard={() => {
                playSound('card.discard')
                setDrawnCardId(null)
              }}
              onSelectModel={(modelId) => {
                setModel(modelId)
                setCustomModel('')
              }}
              onChangeCustomModel={(val) => {
                const match = activeModels.find((m) => m.id === val)
                if (match) {
                  setModel(match.id)
                  setCustomModel('')
                } else {
                  setCustomModel(val)
                }
              }}
              onChangeApiKey={setApiKey}
              onToggleShowApiKey={() => setShowApiKey((prev) => !prev)}
              onChangeApiBase={setApiBase}
              onChangeTemperature={setTemperature}
              onChangeMaxTokens={setMaxTokens}
              onTest={() => {
                setFormError('')
                testMutation.mutate(drawnSpec.cardId)
              }}
              onSaveMaster={() => handleSave('active')}
              onSaveProfile={() => handleSave('profile')}
              onAssignFallback={() => {
                playSound('card.snap')
                setEnableFallback(true)
                setFallbackProvider(drawnSpec.wireProvider)
                setFallbackModel(effectiveModel)
                setFallbackEditorOpen(true)
                notify(t('已设为备用候选：{0} / {1}，保存主模型配置后生效', t(drawnSpec.name), effectiveModel), 'info')
              }}
            />
          </div>
        )}

        {/* Row 4: Collapsible 5-Stage Role Routing Bar (compact by default so cards shine above the fold) */}
        <div className="deck-stages-wrap">
          <div className="deck-stages-head">
            <h2>
              <Icon name="layers" size={15} />
              <span>{t('研究角色分阶段路由')}</span>
              <span className="tag-accent">
                {overriddenStagesCount > 0
                  ? t('已分派 {0}/5 阶段', overriddenStagesCount)
                  : t('全部跟随主模型')}
              </span>
            </h2>
            <button
              type="button"
              className="choice-text-button"
              onClick={() => {
                playSound('ui.toggle')
                setStagesOpen((prev) => !prev)
              }}
            >
              <span>{stagesOpen || overriddenStagesCount > 0 ? t('收起阶段路由') : t('展开按阶段分配')}</span>
              <Icon name="chevron" size={13} />
            </button>
          </div>

          {(stagesOpen || overriddenStagesCount > 0) && (
            <div className="deck-stages-rail cindy-view-enter" role="group" aria-label={t('按阶段分配模型')}>
              {RESEARCH_STAGES.map((stage) => {
                const currentStageModel = stageModels[stage.id] || ''
                const isOverridden = Boolean(currentStageModel && currentStageModel !== effectiveModel)
                return (
                  <div
                    key={stage.id}
                    className={`deck-stage-slot ${isOverridden ? 'is-overridden' : ''}`}
                  >
                    <div className="deck-stage-slot-top">
                      <strong>{t(stage.label)}</strong>
                      <span>{Math.round(stage.minContext / 1000)}k+</span>
                    </div>
                    <select
                      aria-label={t('{0} 阶段模型', t(stage.label))}
                      value={currentStageModel}
                      onChange={(event) => {
                        playSound('card.snap')
                        const nextVal = event.target.value
                        setStageModels((prev) => ({ ...prev, [stage.id]: nextVal }))
                        setRoutingJsonDirty(false)
                      }}
                    >
                      <option value="">{t('跟随主模型')}</option>
                      {currentStageModel &&
                        !stageChoiceModels.some((m) => m.id === currentStageModel) && (
                          <option value={currentStageModel}>{currentStageModel}</option>
                        )}
                      {stageChoiceModels.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.id}
                        </option>
                      ))}
                    </select>
                    <small>{t(stage.roleSubtitle)}</small>
                  </div>
                )
              })}

              <div className="deck-stage-slot is-readonly" aria-label={t('向量与重排模型（服务端只读）')}>
                <div className="deck-stage-slot-top">
                  <strong>{t('嵌入 / 重排')}</strong>
                  <span>RAG</span>
                </div>
                <small className="deck-stage-readonly-val" style={{ fontFamily: 'var(--mono)' }}>
                  {t('服务端托管')}
                </small>
                <small>{t('由部署环境固定版本管理，保障索引一致性。')}</small>
              </div>
            </div>
          )}

          {nativeRoutes.length > 0 && (
            <p className="deck-field-hint" style={{ margin: 0 }}>
              {t('已保留 {0} 条专用模型路由（Search-R1 / Self-RAG），可在下方高级 JSON 中查看。', nativeRoutes.length)}
            </p>
          )}
        </div>
      </section>

      {/* Saved Profiles Deck Quick Switcher */}
      {!!savedProfiles.data?.profiles.length && (
        <section className="deck-aux-drawer" aria-label={t('已保存的模型')}>
          <div className="account-list-heading" style={{ marginBottom: 10 }}>
            <strong style={{ fontSize: 14 }}>{t('已存入牌组的可选配置')}</strong>
            <span className="tag">{savedProfiles.data.profiles.length}</span>
          </div>
          {savedProfiles.data.profiles.map((profile) => {
            const matchedCardId = inferCardId(profile.provider, profile.api_base)
            const matchedCard = getCardSpec(matchedCardId)
            return (
              <div key={profile.provider} className="collaboration-row">
                <div>
                  <strong>
                    {matchedCard.suit} {t(matchedCard.name)} · {profile.model}
                  </strong>
                  <small>{profile.api_base || matchedCard.defaultApiBase}</small>
                </div>
                <div className="account-actions">
                  <button
                    type="button"
                    className="btn-ghost"
                    onClick={() => drawCardToMat(matchedCardId, true)}
                  >
                    {t('抽牌编辑')}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={activateProfileMutation.isPending}
                    onClick={() => activateProfileMutation.mutate(profile.provider)}
                  >
                    {t('应用此配置')}
                  </button>
                </div>
              </div>
            )
          })}
        </section>
      )}

      {/* Power-User Escape Hatch: 2-way Synced RoutingPolicy JSON */}
      <details className="deck-aux-drawer">
        <summary>
          <span>{t('高级路由 JSON（Prompt Cache / 原生专用模型 / 报价）')}</span>
          <span className="tag">{routingJsonDirty ? t('手动编辑中') : t('与阶段槽位同步')}</span>
        </summary>
        <p className="field-hint" style={{ margin: '10px 0' }}>
          {t('默认已由上方 5 个研究阶段槽位自动编译有效 RoutingPolicy。如需配置 prompt_cache、price_source 或 Search-R1/Self-RAG 固定版本，可在此直接编辑 JSON。')}
        </p>
        <textarea
          className="input-field"
          style={{ fontFamily: 'var(--mono)', fontSize: 12 }}
          rows={9}
          value={routingText}
          maxLength={65536}
          spellCheck={false}
          aria-label={t('路由配置')}
          onChange={(event) => {
            setRoutingText(event.target.value)
            setRoutingJsonDirty(true)
          }}
        />
      </details>

      {formError && (
        <p role="alert" className="auth-alert">
          {formError}
        </p>
      )}

      <div className="account-actions" style={{ justifyContent: 'space-between' }}>
        <button
          type="button"
          className="btn-danger"
          disabled={resetMutation.isPending}
          onClick={() => setConfirmReset(true)}
        >
          {t('重置为默认')}
        </button>
        <div className="account-actions">
          {onClose && (
            <button type="button" className="btn-secondary" onClick={onClose}>
              {t('取消')}
            </button>
          )}
          <button
            type="button"
            className="btn-secondary"
            onClick={() => handleSave('profile')}
            disabled={busy || !keyOk || !effectiveModel}
          >
            {saveProfileMutation.isPending ? t('保存中') : t('保存为可选配置')}
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => handleSave('active')}
            disabled={busy || !keyOk || !effectiveModel}
          >
            {updateMutation.isPending ? (
              <>
                <TraceLoader />
                {t('保存中')}
              </>
            ) : (
              t('保存配置')
            )}
          </button>
        </div>
      </div>

      <ConfirmDialog
        open={confirmReset}
        title={t('重置模型配置？')}
        message={t('将清除你当前保存的个人模型设置并恢复为未配置状态。')}
        confirmLabel={t('确认重置')}
        danger
        busy={resetMutation.isPending}
        onConfirm={() => {
          setConfirmReset(false)
          resetMutation.mutate()
        }}
        onCancel={() => setConfirmReset(false)}
      />
    </div>
  )
}

export default LLMConfigPanel
