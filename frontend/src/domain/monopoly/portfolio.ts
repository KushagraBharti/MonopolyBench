import type { Player, Space } from '@/net/contracts'
import board from '../../../../contracts/data/board.json' with { type: 'json' }

const HOUSE_COSTS: Record<string, number> = board.house_cost_by_group
export function isDeed(space: Space) {
  return space.kind === 'PROPERTY' || space.kind === 'RAILROAD' || space.kind === 'UTILITY'
}

export function buildingLabel(space: Space) {
  if (space.hotel) return 'Hotel'
  return space.houses ? `${space.houses} house${space.houses === 1 ? '' : 's'}` : ''
}

/** Display accounting only. Never determines an outcome, legal action or available cash. */
export function portfolioMetrics(player: Player | null, spaces: Space[], serverEstimate?: number) {
  const holdings = player ? spaces.filter(space => space.owner_id === player.player_id && isDeed(space)).sort((a, b) => a.index - b.index) : []
  let deedsValue = 0, buildingValue = 0, mortgageDebt = 0
  let houses = 0, hotels = 0, mortgaged = 0
  let complete = Boolean(player)
  for (const space of holdings) {
    if (!Number.isFinite(space.price)) complete = false
    const price = space.price ?? 0
    deedsValue += price
    if (space.mortgaged) {
      mortgaged++
      mortgageDebt += Math.floor(price / 2)
    }
    houses += space.houses
    if (space.hotel) hotels++
    const cost = space.group ? HOUSE_COSTS[space.group] : undefined
    if ((space.houses || space.hotel) && cost === undefined) complete = false
    // A hotel includes the four houses exchanged for it plus the hotel purchase.
    buildingValue += (space.houses + (space.hotel ? 5 : 0)) * (cost ?? 0)
  }
  const serverProvided = typeof serverEstimate === 'number' && Number.isFinite(serverEstimate)
  return {
    holdings, deeds: holdings.length, houses, hotels, mortgaged,
    deedsValue, buildingValue, mortgageDebt,
    netWorth: serverProvided ? serverEstimate : complete && player ? player.cash + deedsValue + buildingValue - mortgageDebt : null,
    worthSource: serverProvided ? 'server' as const : 'book' as const,
  }
}
