/**
 * Playing-Card Model Deck catalog, zero-dependency spring/fan physics,
 * and deterministic bidirectional compiler for `app/model_routing.py`.
 */

export type WireProvider = 'qwen' | 'deepseek' | 'openai' | 'ollama' | 'anthropic' | 'agnes'

export type DeckCardId =
  | 'qwen'
  | 'deepseek'
  | 'openai'
  | 'anthropic'
  | 'gemini'
  | 'openrouter'
  | 'ollama'
  | 'agnes'
  | 'custom_openai'

export type StageId = 'planner' | 'analyst' | 'reflection' | 'report' | 'render'

export interface CardModelOption {
  id: string
  name: string
  description: string
  tier?: 'fast' | 'balanced' | 'flagship'
  contextTokens?: number
}

export interface DeckCardSpec {
  cardId: DeckCardId
  wireProvider: WireProvider
  suit: '♦' | '♠' | '♣' | '♥' | '★'
  rank: string
  tone: 'amber' | 'cobalt' | 'emerald' | 'terracotta' | 'sapphire' | 'violet' | 'sage' | 'rose' | 'slate'
  name: string
  tagline: string
  protocolBadge: 'OAI' | 'ANTH' | 'LOCAL' | 'PROXY'
  defaultApiBase: string
  requiresKey: boolean
  recommended?: boolean
  usesSharedOpenAiSlot?: boolean
  hostMatchers?: string[]
  fallbackModels: CardModelOption[]
}

export const DECK_CARDS: readonly DeckCardSpec[] = [
  {
    cardId: 'qwen',
    wireProvider: 'qwen',
    suit: '♦',
    rank: 'Q',
    tone: 'amber',
    name: '通义千问 (Qwen)',
    tagline: '阿里云大模型 · 中文与工具调用稳定',
    protocolBadge: 'OAI',
    defaultApiBase: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    requiresKey: true,
    recommended: true,
    fallbackModels: [
      { id: 'qwen-plus', name: 'Qwen Plus', description: '推荐，性价比高', tier: 'balanced', contextTokens: 131072 },
      { id: 'qwen-turbo', name: 'Qwen Turbo', description: '速度快，成本低', tier: 'fast', contextTokens: 131072 },
      { id: 'qwen-max', name: 'Qwen Max', description: '最强综合能力', tier: 'flagship', contextTokens: 131072 },
      { id: 'qwen-long', name: 'Qwen Long', description: '超长上下文', tier: 'balanced', contextTokens: 1000000 },
    ],
  },
  {
    cardId: 'deepseek',
    wireProvider: 'deepseek',
    suit: '♠',
    rank: 'D',
    tone: 'cobalt',
    name: 'DeepSeek',
    tagline: '高性价比推理与结构化分析',
    protocolBadge: 'OAI',
    defaultApiBase: 'https://api.deepseek.com/v1',
    requiresKey: true,
    recommended: true,
    fallbackModels: [
      { id: 'deepseek-chat', name: 'DeepSeek Chat', description: '通用研究与对话', tier: 'balanced', contextTokens: 128000 },
      { id: 'deepseek-reasoner', name: 'DeepSeek Reasoner', description: '深度链式推理', tier: 'flagship', contextTokens: 128000 },
      { id: 'deepseek-flash', name: 'DeepSeek Flash', description: '高速规划与结构化分析', tier: 'fast', contextTokens: 128000 },
      { id: 'deepseek-v4-pro', name: 'DeepSeek Pro', description: '复杂研究分析', tier: 'flagship', contextTokens: 128000 },
    ],
  },
  {
    cardId: 'openai',
    wireProvider: 'openai',
    suit: '♣',
    rank: 'A',
    tone: 'emerald',
    name: 'OpenAI',
    tagline: 'GPT 系列 · 旗舰规划与综合写作',
    protocolBadge: 'OAI',
    defaultApiBase: 'https://api.openai.com/v1',
    requiresKey: true,
    hostMatchers: ['api.openai.com'],
    fallbackModels: [
      { id: 'gpt-4o', name: 'GPT-4o', description: '旗舰全能模型', tier: 'flagship', contextTokens: 128000 },
      { id: 'gpt-4o-mini', name: 'GPT-4o Mini', description: '轻量快速低成本', tier: 'fast', contextTokens: 128000 },
      { id: 'gpt-4.1', name: 'GPT-4.1', description: '长上下文精准指令遵循', tier: 'flagship', contextTokens: 1000000 },
      { id: 'gpt-4.1-mini', name: 'GPT-4.1 Mini', description: '高效平衡档位', tier: 'fast', contextTokens: 1000000 },
      { id: 'o1', name: 'o1', description: '深度推理', tier: 'flagship', contextTokens: 200000 },
    ],
  },
  {
    cardId: 'anthropic',
    wireProvider: 'anthropic',
    suit: '♥',
    rank: 'K',
    tone: 'terracotta',
    name: 'Anthropic',
    tagline: 'Claude 原生 Messages API · 长文精读',
    protocolBadge: 'ANTH',
    defaultApiBase: 'https://api.anthropic.com',
    requiresKey: true,
    fallbackModels: [
      { id: 'claude-sonnet-4-5', name: 'Claude Sonnet 4.5', description: '旗舰研究与写作主力', tier: 'flagship', contextTokens: 200000 },
      { id: 'claude-opus-4-1', name: 'Claude Opus 4.1', description: '深度复杂综合分析', tier: 'flagship', contextTokens: 200000 },
      { id: 'claude-haiku-4-5', name: 'Claude Haiku 4.5', description: '极速规划与轻任务', tier: 'fast', contextTokens: 200000 },
      { id: 'claude-3-7-sonnet-latest', name: 'Claude 3.7 Sonnet', description: '稳定均衡版', tier: 'balanced', contextTokens: 200000 },
    ],
  },
  {
    cardId: 'gemini',
    wireProvider: 'openai',
    suit: '♦',
    rank: 'G',
    tone: 'sapphire',
    name: 'Google Gemini',
    tagline: 'OpenAI 兼容接口 · 百万上下文文献综合',
    protocolBadge: 'OAI',
    defaultApiBase: 'https://generativelanguage.googleapis.com/v1beta/openai',
    requiresKey: true,
    usesSharedOpenAiSlot: true,
    hostMatchers: ['generativelanguage.googleapis.com'],
    fallbackModels: [
      { id: 'gemini-2.5-pro', name: 'Gemini 2.5 Pro', description: '百万上下文旗舰推理', tier: 'flagship', contextTokens: 1000000 },
      { id: 'gemini-2.5-flash', name: 'Gemini 2.5 Flash', description: '高吞吐快速取证', tier: 'fast', contextTokens: 1000000 },
      { id: 'gemini-2.5-flash-lite', name: 'Gemini 2.5 Flash Lite', description: '极低成本轻量档', tier: 'fast', contextTokens: 1000000 },
    ],
  },
  {
    cardId: 'openrouter',
    wireProvider: 'openai',
    suit: '♠',
    rank: 'R',
    tone: 'violet',
    name: 'OpenRouter',
    tagline: '单密钥聚合路由全球主流旗舰模型',
    protocolBadge: 'PROXY',
    defaultApiBase: 'https://openrouter.ai/api/v1',
    requiresKey: true,
    usesSharedOpenAiSlot: true,
    hostMatchers: ['openrouter.ai'],
    fallbackModels: [
      { id: 'anthropic/claude-sonnet-4.5', name: 'Claude Sonnet 4.5', description: '通过 OpenRouter 调度', tier: 'flagship', contextTokens: 200000 },
      { id: 'google/gemini-2.5-pro', name: 'Gemini 2.5 Pro', description: '长上下文多文献分析', tier: 'flagship', contextTokens: 1000000 },
      { id: 'openai/gpt-4.1', name: 'GPT-4.1', description: '精准指令与工具调用', tier: 'flagship', contextTokens: 1000000 },
      { id: 'deepseek/deepseek-r1', name: 'DeepSeek R1', description: '开源深度推理', tier: 'balanced', contextTokens: 128000 },
    ],
  },
  {
    cardId: 'ollama',
    wireProvider: 'ollama',
    suit: '♣',
    rank: 'L',
    tone: 'sage',
    name: 'Ollama / 本机',
    tagline: '本地离线隐私模型 · 无需外部密钥',
    protocolBadge: 'LOCAL',
    defaultApiBase: 'http://localhost:11434/v1',
    requiresKey: false,
    fallbackModels: [
      { id: 'qwen2.5:14b', name: 'Qwen 2.5 14B', description: '本机中文综合主力', tier: 'balanced', contextTokens: 128000 },
      { id: 'llama3.3:70b', name: 'Llama 3.3 70B', description: '本机高阶分析', tier: 'flagship', contextTokens: 128000 },
      { id: 'deepseek-r1:14b', name: 'DeepSeek R1 14B', description: '本机推理模型', tier: 'balanced', contextTokens: 128000 },
      { id: 'gemma3:12b', name: 'Gemma 3 12B', description: '轻量快速本机档', tier: 'fast', contextTokens: 128000 },
    ],
  },
  {
    cardId: 'agnes',
    wireProvider: 'agnes',
    suit: '♥',
    rank: 'N',
    tone: 'rose',
    name: 'Agnes',
    tagline: '文本与代码任务 · 中国站高速接口',
    protocolBadge: 'OAI',
    defaultApiBase: 'https://api.agnes-ai.cn/v1',
    requiresKey: true,
    fallbackModels: [
      { id: 'agnes-3.0-flash', name: 'Agnes 3.0 Flash', description: '文本、代码与工具调用', tier: 'fast', contextTokens: 128000 },
      { id: 'agnes-2.5-flash', name: 'Agnes 2.5 Flash', description: '通用文本与代码任务', tier: 'balanced', contextTokens: 128000 },
      { id: 'agnes-2.5-pro', name: 'Agnes 2.5 Pro', description: '复杂分析与推理', tier: 'flagship', contextTokens: 128000 },
      { id: 'agnes-3.0-pro', name: 'Agnes 3.0 Pro', description: '旗舰推理，支持百万 token 上下文', tier: 'flagship', contextTokens: 1000000 },
    ],
  },
  {
    cardId: 'custom_openai',
    wireProvider: 'openai',
    suit: '★',
    rank: 'W',
    tone: 'slate',
    name: '自定义兼容网关',
    tagline: 'vLLM / LiteLLM / 企业私有 OpenAI 代理',
    protocolBadge: 'PROXY',
    defaultApiBase: '',
    requiresKey: true,
    usesSharedOpenAiSlot: true,
    fallbackModels: [
      { id: 'gpt-4o', name: 'gpt-4o (示例)', description: '按你的网关实际模型 ID 填写', tier: 'balanced', contextTokens: 128000 },
    ],
  },
] as const

export interface StageSlotMeta {
  id: StageId
  label: string
  roleSubtitle: string
  minContext: number
  requiresStream: boolean
  demanding: boolean
}

export const RESEARCH_STAGES: readonly StageSlotMeta[] = [
  { id: 'planner', label: '研究规划', roleSubtitle: 'Planner · 拆解步骤与检索路线', minContext: 56000, requiresStream: false, demanding: false },
  { id: 'analyst', label: '深读分析', roleSubtitle: 'Analyst · 原文阅读与证据归纳', minContext: 46000, requiresStream: false, demanding: true },
  { id: 'reflection', label: '来源核对', roleSubtitle: 'Verifier · 事实核查与缺口判定', minContext: 24000, requiresStream: false, demanding: true },
  { id: 'report', label: '撰写综合', roleSubtitle: 'Synthesizer · 长文结构与流式写作', minContext: 70000, requiresStream: true, demanding: true },
  { id: 'render', label: '图表交付', roleSubtitle: 'Renderer · 版式图表与格式渲染', minContext: 24000, requiresStream: false, demanding: false },
] as const

export function getCardSpec(cardId: DeckCardId): DeckCardSpec {
  return DECK_CARDS.find((card) => card.cardId === cardId) || DECK_CARDS[0]
}

export function inferCardId(provider: string, apiBase: string | null | undefined): DeckCardId {
  if (provider === 'openai') {
    const raw = (apiBase || '').trim()
    if (raw) {
      try {
        const host = new URL(raw).hostname.toLowerCase()
        if (host.includes('generativelanguage.googleapis.com')) return 'gemini'
        if (host.includes('openrouter.ai')) return 'openrouter'
        if (host && host !== 'api.openai.com') return 'custom_openai'
      } catch {
        return 'custom_openai'
      }
    }
    return 'openai'
  }
  const direct = DECK_CARDS.find((card) => card.cardId === provider)
  return direct ? direct.cardId : 'qwen'
}

export function mergeCardModels(
  card: DeckCardSpec,
  backendProviders?: Array<{ id: string; models: Array<{ id: string; name: string; description: string }> }>
): CardModelOption[] {
  if (card.usesSharedOpenAiSlot) {
    return card.fallbackModels
  }
  const backend = backendProviders?.find((p) => p.id === card.wireProvider)
  if (backend && backend.models.length > 0) {
    const merged: CardModelOption[] = backend.models.map((item) => {
      const hint = card.fallbackModels.find((f) => f.id === item.id)
      return {
        id: item.id,
        name: item.name,
        description: item.description,
        tier: hint?.tier ?? inferModelTier(item.id),
        contextTokens: hint?.contextTokens ?? 128000,
      }
    })
    for (const extra of card.fallbackModels) {
      if (!merged.some((item) => item.id === extra.id)) merged.push(extra)
    }
    return merged
  }
  return card.fallbackModels
}

export function inferModelTier(modelId: string): 'fast' | 'balanced' | 'flagship' {
  const lower = modelId.toLowerCase()
  if (/turbo|mini|flash|haiku|lite|small|7b|8b|12b/.test(lower)) return 'fast'
  if (/max|pro|opus|sonnet|reasoner|r1|o1|o3|gpt-4\.1$|gpt-4o$|70b/.test(lower)) return 'flagship'
  return 'balanced'
}

export type HandPresetKind = 'balanced' | 'speed' | 'unified'

export function buildRecommendedHand(
  card: DeckCardSpec,
  models: CardModelOption[],
  fallbackPrimary: string
): { primaryModel: string; stageModels: Partial<Record<StageId, string>> } {
  const fast = models.find((m) => m.tier === 'fast')?.id || models[0]?.id || fallbackPrimary
  const balanced = models.find((m) => m.tier === 'balanced')?.id || models[0]?.id || fallbackPrimary
  const flagship = models.find((m) => m.tier === 'flagship')?.id || balanced || fallbackPrimary

  if (card.cardId === 'custom_openai' || models.length <= 1) {
    return { primaryModel: fallbackPrimary || models[0]?.id || '', stageModels: {} }
  }

  return {
    primaryModel: balanced || flagship,
    stageModels: {
      planner: fast,
      analyst: flagship,
      reflection: balanced || flagship,
      report: flagship,
      render: fast,
    },
  }
}

export function buildSpeedHand(
  models: CardModelOption[],
  fallbackPrimary: string
): { primaryModel: string; stageModels: Partial<Record<StageId, string>> } {
  const fast = models.find((m) => m.tier === 'fast')?.id || models[0]?.id || fallbackPrimary
  return {
    primaryModel: fast,
    stageModels: {},
  }
}

interface RawCandidate {
  route_id?: unknown
  provider?: unknown
  model?: unknown
  stages?: unknown
  capabilities?: unknown
  quality_tier?: unknown
  data_classes?: unknown
  context_tokens?: unknown
  input_usd_per_million?: unknown
  output_usd_per_million?: unknown
  cache_read_usd_per_million?: unknown
  cache_write_usd_per_million?: unknown
  cache_write_usd_per_million_by_ttl?: unknown
  price_source?: unknown
  prompt_cache?: unknown
  native_protocol?: unknown
}

export interface DecompiledRouting {
  stageModels: Partial<Record<StageId, string>>
  nativeRoutes: Array<{ route_id: string; method: string; model: string }>
  preservedNonVisualCount: number
}

const VALID_STAGES = new Set<StageId>(['planner', 'analyst', 'reflection', 'report', 'render'])

export function decompileRouting(
  routing: Record<string, unknown> | undefined,
  activeProvider: string
): DecompiledRouting {
  const stageModels: Partial<Record<StageId, string>> = {}
  const nativeRoutes: Array<{ route_id: string; method: string; model: string }> = []
  let preservedNonVisualCount = 0

  if (!routing || !routing.enabled || !Array.isArray(routing.candidates)) {
    return { stageModels, nativeRoutes, preservedNonVisualCount }
  }

  for (const entry of routing.candidates as RawCandidate[]) {
    if (!entry || typeof entry !== 'object') continue
    if (entry.native_protocol && typeof entry.native_protocol === 'object') {
      const method = String((entry.native_protocol as Record<string, unknown>).method || 'native')
      nativeRoutes.push({
        route_id: String(entry.route_id || 'native-route'),
        method,
        model: String(entry.model || ''),
      })
      continue
    }
    if (String(entry.provider || '') !== activeProvider) {
      preservedNonVisualCount += 1
      continue
    }
    const model = typeof entry.model === 'string' ? entry.model : ''
    const stages = Array.isArray(entry.stages) ? entry.stages : []
    for (const s of stages) {
      if (typeof s === 'string' && VALID_STAGES.has(s as StageId) && !stageModels[s as StageId] && model) {
        stageModels[s as StageId] = model
      }
    }
  }
  return { stageModels, nativeRoutes, preservedNonVisualCount }
}

function slug(input: string): string {
  return input.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 42) || 'model'
}

/**
 * Deterministically compiles visual stage slot assignments into a strictly valid
 * `app/model_routing.py` `RoutingPolicy` object (`extra='forbid'`), preserving any
 * power-user metadata (`native_protocol`, `prompt_cache`, pricing, data_classes).
 */
export function compileRouting(
  stageModels: Partial<Record<StageId, string>>,
  activeProvider: WireProvider,
  primaryModel: string,
  existingRouting: Record<string, unknown> | undefined,
  availableModels: CardModelOption[]
): Record<string, unknown> {
  const existing = existingRouting && typeof existingRouting === 'object' ? existingRouting : {}
  const existingCandidates = Array.isArray(existing.candidates) ? (existing.candidates as RawCandidate[]) : []

  const preservedSpecial = existingCandidates.filter(
    (item) => item && typeof item === 'object' && (Boolean(item.native_protocol) || String(item.provider || '') !== activeProvider)
  )

  const hasCustomStage = RESEARCH_STAGES.some((stage) => {
    const assigned = stageModels[stage.id]?.trim()
    return Boolean(assigned && assigned !== primaryModel)
  })

  if (!hasCustomStage && preservedSpecial.length === 0) {
    return {}
  }

  const byModel = new Map<string, StageId[]>()
  for (const stage of RESEARCH_STAGES) {
    const assigned = stageModels[stage.id]?.trim() || primaryModel
    if (!assigned) continue
    const list = byModel.get(assigned) || []
    list.push(stage.id)
    byModel.set(assigned, list)
  }

  const compiledCandidates: Array<Record<string, unknown>> = []
  const usedIds = new Set<string>()
  for (const item of preservedSpecial) {
    if (typeof item.route_id === 'string') usedIds.add(item.route_id)
    compiledCandidates.push({ ...item })
  }

  for (const [modelId, stages] of byModel.entries()) {
    const previous = existingCandidates.find(
      (item) => item && !item.native_protocol && String(item.provider || '') === activeProvider && String(item.model || '') === modelId
    )
    let routeId = typeof previous?.route_id === 'string' && !usedIds.has(previous.route_id)
      ? previous.route_id
      : `deck-${activeProvider}-${slug(modelId)}`
    let suffix = 2
    while (usedIds.has(routeId)) {
      routeId = `deck-${activeProvider}-${slug(modelId)}-${suffix++}`
    }
    usedIds.add(routeId)

    const meta = availableModels.find((m) => m.id === modelId)
    const tierKind = meta?.tier ?? inferModelTier(modelId)
    const hasDemanding = stages.some((id) => id === 'analyst' || id === 'reflection' || id === 'report')
    const baseTier = tierKind === 'flagship' ? 4 : tierKind === 'balanced' ? 3 : 2
    const qualityTier = hasDemanding ? Math.max(3, baseTier) : Math.max(2, baseTier)
    const contextTokens = Math.max(128000, meta?.contextTokens || 128000)

    const candidate: Record<string, unknown> = {
      route_id: routeId,
      provider: activeProvider,
      model: modelId,
      stages,
      capabilities: ['json', 'stream', 'text'],
      quality_tier: typeof previous?.quality_tier === 'number' ? Math.max(qualityTier, previous.quality_tier) : qualityTier,
      data_classes: Array.isArray(previous?.data_classes) && previous.data_classes.length
        ? previous.data_classes
        : ['public', 'private'],
      context_tokens: typeof previous?.context_tokens === 'number'
        ? Math.max(contextTokens, previous.context_tokens)
        : contextTokens,
    }
    if (previous?.price_source) {
      candidate.price_source = previous.price_source
      if (previous.input_usd_per_million !== undefined) candidate.input_usd_per_million = previous.input_usd_per_million
      if (previous.output_usd_per_million !== undefined) candidate.output_usd_per_million = previous.output_usd_per_million
      if (previous.cache_read_usd_per_million !== undefined) candidate.cache_read_usd_per_million = previous.cache_read_usd_per_million
      if (previous.cache_write_usd_per_million !== undefined) candidate.cache_write_usd_per_million = previous.cache_write_usd_per_million
      if (previous.cache_write_usd_per_million_by_ttl !== undefined) candidate.cache_write_usd_per_million_by_ttl = previous.cache_write_usd_per_million_by_ttl
    }
    if (previous?.prompt_cache) {
      candidate.prompt_cache = previous.prompt_cache
    }
    compiledCandidates.push(candidate)
  }

  return {
    enabled: compiledCandidates.length > 0,
    candidates: compiledCandidates,
    allow_private_fallback: Boolean(existing.allow_private_fallback ?? false),
    endpoint_data_classes: Array.isArray(existing.endpoint_data_classes) && existing.endpoint_data_classes.length
      ? existing.endpoint_data_classes
      : ['public', 'private'],
    fallback_data_classes: Array.isArray(existing.fallback_data_classes) && existing.fallback_data_classes.length
      ? existing.fallback_data_classes
      : ['public', 'private'],
    max_capability_upgrades: typeof existing.max_capability_upgrades === 'number'
      ? Math.max(0, Math.min(2, Math.round(existing.max_capability_upgrades)))
      : 1,
  }
}

export function testErrorRecoveryHint(category: string, provider: WireProvider): string | null {
  switch (category) {
    case 'auth_failed':
      return '请核对 API Key 是否有效、未过期，并确认账号有对应模型权限。'
    case 'api_key_required':
      return '此服务商尚无已保存密钥，请先输入 API Key 后重试。'
    case 'api_key_required_when_api_base_changes':
      return '修改 API Base 地址后需重新填写 API Key（安全策略禁止跨地址复用旧密钥）。'
    case 'timeout':
    case 'network_error':
      return provider === 'ollama'
        ? '请确认本机 Ollama 服务已启动（默认 http://localhost:11434/v1）。'
        : '请检查网络连通性、代理设置或 API Base 地址是否正确。'
    case 'redirect_blocked':
      return '目标地址发生 30x 跳转已被拦截，请填写最终直连的 HTTPS API Base 地址。'
    case 'bad_request':
      return '接口拒绝了当前模型名称，请从推荐模型芯片选择或核对自定义 Model ID。'
    case 'rate_limited':
      return '上游触发限流或余额不足，请稍后重试或配置备用服务商卡片。'
    default:
      return null
  }
}

/* ============================================================================
 * Zero-Dependency Playing-Card Fan Arc Geometry & Spring Physics
 * ============================================================================ */

export interface CardTransformTarget {
  x: number
  y: number
  rot: number
  scale: number
  zIndex: number
}

export interface CardSpringBody {
  x: number
  vx: number
  y: number
  vy: number
  rot: number
  vrot: number
  scale: number
  vscale: number
}

export function createSpringBody(initial: CardTransformTarget): CardSpringBody {
  return {
    x: initial.x,
    vx: 0,
    y: initial.y,
    vy: 0,
    rot: initial.rot,
    vrot: 0,
    scale: initial.scale,
    vscale: 0,
  }
}

export function computeCardTargets(
  count: number,
  containerWidth: number,
  hoveredIndex: number | null,
  drawnIndex: number | null,
  reducedMotion: boolean
): CardTransformTarget[] {
  const results: CardTransformTarget[] = []
  const cardWidth = containerWidth < 860 ? 132 : 156
  const maxSpread = Math.max(220, containerWidth - cardWidth - 44)
  const desiredSpread = Math.max(0, count - 1) * (containerWidth < 860 ? 74 : 104)
  const spreadWidth = Math.min(maxSpread, desiredSpread)
  const maxAngle = reducedMotion ? 0 : Math.min(18.5, 2.6 * Math.max(0, count - 1))
  const arcDrop = reducedMotion ? 0 : 24

  for (let i = 0; i < count; i++) {
    const u = count <= 1 ? 0 : (2 * i) / (count - 1) - 1
    const baseX = u * (spreadWidth / 2)
    const baseY = arcDrop * u * u
    const baseRot = u * maxAngle

    let x = baseX
    let y = baseY
    let rot = baseRot
    let scale = 1
    let zIndex = 10 + i

    if (drawnIndex === i) {
      y = baseY - 12
      scale = 0.96
      zIndex = 24
    }

    if (hoveredIndex !== null) {
      const dist = i - hoveredIndex
      if (dist === 0) {
        y = baseY - (reducedMotion ? 8 : 36)
        rot = 0
        scale = reducedMotion ? 1.02 : 1.09
        zIndex = 60
      } else {
        const dir = Math.sign(dist)
        const absDist = Math.abs(dist)
        if (!reducedMotion) {
          x += dir * (44 / Math.pow(absDist, 0.85))
          rot += dir * (3.4 / absDist)
          y += 5
          scale = drawnIndex === i ? 0.95 : 0.985
        }
        zIndex = 10 + i
      }
    }

    results.push({ x, y, rot, scale, zIndex })
  }

  return results
}

export function stepSpringBody(
  body: CardSpringBody,
  target: CardTransformTarget,
  stiffness: number,
  damping: number,
  dt: number
): boolean {
  const clampedDt = Math.min(0.032, Math.max(0.001, dt))

  const step = (pos: number, vel: number, goal: number): [number, number] => {
    const acc = -stiffness * (pos - goal) - damping * vel
    const nextVel = vel + acc * clampedDt
    const nextPos = pos + nextVel * clampedDt
    return [nextPos, nextVel]
  }

  ;[body.x, body.vx] = step(body.x, body.vx, target.x)
  ;[body.y, body.vy] = step(body.y, body.vy, target.y)
  ;[body.rot, body.vrot] = step(body.rot, body.vrot, target.rot)
  ;[body.scale, body.vscale] = step(body.scale, body.vscale, target.scale)

  const settled =
    Math.abs(body.x - target.x) < 0.08 &&
    Math.abs(body.vx) < 0.08 &&
    Math.abs(body.y - target.y) < 0.08 &&
    Math.abs(body.vy) < 0.08 &&
    Math.abs(body.rot - target.rot) < 0.05 &&
    Math.abs(body.vrot) < 0.05 &&
    Math.abs(body.scale - target.scale) < 0.002 &&
    Math.abs(body.vscale) < 0.002

  if (settled) {
    body.x = target.x
    body.y = target.y
    body.rot = target.rot
    body.scale = target.scale
    body.vx = body.vy = body.vrot = body.vscale = 0
  }

  return settled
}

export function computeDragTilt(vx: number): number {
  return Math.max(-14, Math.min(14, vx * 0.42))
}
