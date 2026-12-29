import { expect, it } from 'vitest'
import {
  buildRecommendedHand,
  compileRouting,
  getCardSpec,
  mergeCardModels,
} from '../src/components/cardDeckCatalog'

it('allows opting into Agnes 3.0 Pro for analysis with its full context window', () => {
  const card = getCardSpec('agnes')
  const choices = mergeCardModels(card)
  const pro = choices.find(model => model.name === 'Agnes 3.0 Pro')
  expect(pro?.id).toBe('agnes-3.0-pro')
  expect(choices[0].id).toBe('agnes-3.0-flash')
  const preset = buildRecommendedHand(card, choices, choices[0].id)
  expect(preset.stageModels.analyst).toBe('agnes-2.5-pro')

  const routing = compileRouting(
    { analyst: pro?.id }, card.wireProvider, choices[0].id, undefined, choices
  )
  expect(routing.candidates).toContainEqual(expect.objectContaining({
    provider: 'agnes',
    model: 'agnes-3.0-pro',
    stages: ['analyst'],
    quality_tier: 4,
    context_tokens: 1000000,
  }))
})
