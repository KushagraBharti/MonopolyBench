import type { MicroScenario } from '@/net/contracts'

export const CATEGORY_ORDER: MicroScenario['category'][] = [
  'BUY_OR_AUCTION',
  'AUCTION',
  'TRADE_PROPOSE',
  'TRADE_RESPONSE',
  'BUILD_OR_MORTGAGE',
  'LIQUIDATION',
  'JAIL',
  'POST_TURN_STRATEGY',
]

export const reasoningOptions = ['low', 'medium', 'high'] as const
export const MICRO_PROMPT_CONDITION = 'live_game'

export const formatLabel = (value: string): string =>
  value
    .replace(/_/g, ' ')
    .toLowerCase()
    .replace(/\b\w/g, (char) => char.toUpperCase())

export type ModelSetup = {
  modelId: string
  displayName: string
  reasoningEffort: typeof reasoningOptions[number]
}

export const initialModel: ModelSetup = {
  modelId: 'openai/gpt-5.4-mini',
  displayName: 'Micro Agent',
  reasoningEffort: 'low',
}
