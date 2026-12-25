/**
 * Lightweight, transparent pre-flight cost estimator (¥ CNY / $ USD)
 * derived from model family & scope tier token budget.
 */

export interface CostEstimate {
  cnyRange: string
  usdRange: string
  badgeZh: string
  badgeEn: string
  isFreeLocal: boolean
}

interface UnitPrice {
  /** Blended CNY per 1M tokens (weighted ~75% input / 25% output) */
  cnyPer1M: number
  usdPer1M: number
  tierZh: string
  tierEn: string
  local?: boolean
}

const MODEL_PRICES: Array<{ match: RegExp; price: UnitPrice }> = [
  { match: /ollama|local|llama3|qwen2\.5:.*b|mistral:/i, price: { cnyPer1M: 0, usdPer1M: 0, tierZh: '本地免费', tierEn: 'Free Local', local: true } },
  { match: /deepseek-chat|deepseek-v3/i, price: { cnyPer1M: 3.2, usdPer1M: 0.45, tierZh: '高性价比', tierEn: 'Value' } },
  { match: /deepseek-reasoner|deepseek-r1/i, price: { cnyPer1M: 7.5, usdPer1M: 1.05, tierZh: '深度推理', tierEn: 'Reasoning' } },
  { match: /qwen-turbo|qwen-flash/i, price: { cnyPer1M: 1.2, usdPer1M: 0.17, tierZh: '极速低价', tierEn: 'Ultra Fast' } },
  { match: /qwen-plus|qwen3/i, price: { cnyPer1M: 3.6, usdPer1M: 0.50, tierZh: '均衡推荐', tierEn: 'Balanced' } },
  { match: /qwen-max/i, price: { cnyPer1M: 16.0, usdPer1M: 2.20, tierZh: '旗舰精度', tierEn: 'Flagship' } },
  { match: /gemini-2\.5-flash|gemini-2\.0-flash|gemini-.*flash/i, price: { cnyPer1M: 2.8, usdPer1M: 0.39, tierZh: '高速均衡', tierEn: 'Fast' } },
  { match: /gemini-2\.5-pro|gemini-.*pro/i, price: { cnyPer1M: 24.0, usdPer1M: 3.30, tierZh: '长文旗舰', tierEn: 'Long Context' } },
  { match: /gpt-4o-mini|gpt-4\.1-mini|gpt-4\.1-nano/i, price: { cnyPer1M: 3.8, usdPer1M: 0.52, tierZh: '轻量高速', tierEn: 'Mini' } },
  { match: /gpt-4\.1|gpt-4o/i, price: { cnyPer1M: 28.0, usdPer1M: 3.90, tierZh: '旗舰综合', tierEn: 'Flagship' } },
  { match: /claude-.*haiku/i, price: { cnyPer1M: 12.0, usdPer1M: 1.65, tierZh: '敏捷精准', tierEn: 'Fast' } },
  { match: /claude-.*sonnet|claude-3\.7|claude-sonnet/i, price: { cnyPer1M: 42.0, usdPer1M: 5.80, tierZh: '深度写作', tierEn: 'Editorial' } },
  { match: /claude-.*opus/i, price: { cnyPer1M: 145.0, usdPer1M: 20.0, tierZh: '顶配精研', tierEn: 'Ultra' } },
]

function resolveUnitPrice(provider?: string | null, model?: string | null): UnitPrice {
  const combined = `${provider || ''} ${model || ''}`.trim()
  for (const row of MODEL_PRICES) {
    if (row.match.test(combined)) return row.price
  }
  if ((provider || '').toLowerCase().includes('ollama')) {
    return { cnyPer1M: 0, usdPer1M: 0, tierZh: '本地免费', tierEn: 'Free Local', local: true }
  }
  return { cnyPer1M: 8.5, usdPer1M: 1.2, tierZh: '标准计费', tierEn: 'Standard' }
}

function fmtMoney(val: number): string {
  if (val < 0.05) return '0.05'
  if (val < 1) return val.toFixed(2)
  if (val < 10) return val.toFixed(1)
  return String(Math.round(val))
}

export function estimateResearchCost(
  provider: string | null | undefined,
  model: string | null | undefined,
  budgetTokens: number
): CostEstimate {
  const unit = resolveUnitPrice(provider, model)
  if (unit.local || unit.cnyPer1M <= 0) {
    return {
      cnyRange: '¥0 · 本地免费',
      usdRange: '$0 · Local',
      badgeZh: unit.tierZh,
      badgeEn: unit.tierEn,
      isFreeLocal: true,
    }
  }
  // Typical realized spend is 35%–78% of the hard budget ceiling.
  const lowM = (budgetTokens * 0.35) / 1_000_000
  const highM = (budgetTokens * 0.78) / 1_000_000
  const lowCny = lowM * unit.cnyPer1M
  const highCny = highM * unit.cnyPer1M
  const lowUsd = lowM * unit.usdPer1M
  const highUsd = highM * unit.usdPer1M
  return {
    cnyRange: `约 ¥${fmtMoney(lowCny)}–${fmtMoney(highCny)}`,
    usdRange: `~$${fmtMoney(lowUsd)}–$${fmtMoney(highUsd)}`,
    badgeZh: unit.tierZh,
    badgeEn: unit.tierEn,
    isFreeLocal: false,
  }
}

export function getModelPriceBadge(provider?: string | null, model?: string | null, en = false): string {
  const unit = resolveUnitPrice(provider, model)
  return en ? unit.tierEn : unit.tierZh
}
