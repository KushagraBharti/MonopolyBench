import assert from 'node:assert/strict'
import { test } from 'node:test'
import { portfolioMetrics } from '../src/domain/monopoly/portfolio.ts'

const player = { player_id: 'p1', cash: 100 }
const deed = (overrides = {}) => ({ index: 6, kind: 'PROPERTY', name: 'Oriental Avenue', group: 'LIGHT_BLUE', price: 100, owner_id: 'p1', mortgaged: false, houses: 0, hotel: false, ...overrides })

test('book net worth counts only owned deeds, improvements and mortgage principal', () => {
  const board = [
    deed({ houses: 2 }),
    deed({ index: 39, group: 'DARK_BLUE', price: 400, hotel: true }),
    deed({ index: 5, kind: 'RAILROAD', group: 'RAILROAD', price: 200, mortgaged: true }),
    deed({ index: 12, kind: 'UTILITY', group: 'UTILITY', price: 150, mortgaged: true }),
    deed({ index: 3, owner_id: 'p2' }), deed({ index: 1, owner_id: null }), deed({ index: 4, kind: 'TAX', price: 500 }),
  ]
  const result = portfolioMetrics(player, board)
  assert.deepEqual(result.holdings.map(space => space.index), [5, 6, 12, 39])
  assert.equal(portfolioMetrics({ player_id: 'p2', cash: 0 }, board).deeds, 1)
  assert.equal(result.deedsValue, 850)
  assert.equal(result.buildingValue, 1100)
  assert.equal(result.mortgageDebt, 175)
  assert.equal(result.netWorth, 1875)
  assert.deepEqual([result.deeds, result.houses, result.hotels, result.mortgaged], [4, 2, 1, 2])
})

test('zero and negative cash remain meaningful while missing prices, groups or players stay unknown', () => {
  assert.equal(portfolioMetrics({ ...player, cash: 0 }, []).netWorth, 0)
  assert.equal(portfolioMetrics({ ...player, cash: -20 }, []).netWorth, -20)
  assert.equal(portfolioMetrics(null, []).netWorth, null)
  assert.equal(portfolioMetrics(player, [deed({ price: null })]).netWorth, null)
  assert.equal(portfolioMetrics(player, [deed({ houses: 1, group: 'FUTURE_GROUP' })]).netWorth, null)
})

test('server estimates take priority including zero; invalid estimates fall back to labelled book value', () => {
  const zero = portfolioMetrics(player, [deed()], 0)
  const missing = portfolioMetrics(player, [deed()], NaN)
  assert.deepEqual([zero.netWorth, zero.worthSource], [0, 'server'])
  assert.deepEqual([missing.netWorth, missing.worthSource], [200, 'book'])
})
