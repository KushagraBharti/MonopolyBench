import type { Event } from '@/net/contracts'
import { formatTradeBundle } from '../activity.ts'
import { formatCardTitle } from './cardData.ts'
import { getSpaceName, getSpaceNameByKey, SPACE_INDEX_BY_KEY } from './constants.ts'

export type EventSeverity = 'neutral' | 'info' | 'success' | 'warning' | 'danger'
export type EventBadge = { text: string; tone: EventSeverity }
export type EventCardPart = string | { playerId: string } | { amount: number; showSign: boolean } | { spaceIndex: number }

function card(icon: string, title: string, severity: EventSeverity, parts: EventCardPart[], badges: EventBadge[] = [], isMinor = false) {
  return { icon, title, severity, parts, badges, isMinor }
}

const badge = (text: string, tone: EventSeverity): EventBadge => ({ text, tone })
const player = (playerId: string) => ({ playerId })
const money = (amount: number, showSign = false) => ({ amount, showSign })
const space = (spaceIndex: number) => ({ spaceIndex })
const property = (key: string) => {
  const index = SPACE_INDEX_BY_KEY[key.toUpperCase()]
  return index === undefined ? key : space(index)
}

export const formatSpaceLabel = (index: number) => `#${index} ${getSpaceName(index)}`

/** The developer log renders one card per event, including its original JSON.
 * The reader-facing feed groups related events with buildActivity instead. */
export function formatEventCard(event: Event) {
  const type = event.type
  switch (type) {
    case 'GAME_STARTED':
      return card('>>', 'Game Started', 'info', ['The game is on.'])
    case 'GAME_ENDED':
      return card('!!', 'Game Over', 'success', ['Winner:', player(event.payload.winner_player_id)], [badge(event.payload.reason, 'warning')])
    case 'TURN_STARTED':
      return card('>>', 'Turn Started', 'info', ['New turn begins.'])
    case 'TURN_ENDED':
      return card('--', 'Turn Ended', 'neutral', ['Turn closed out.'], [], true)
    case 'DICE_ROLLED': {
      const { d1, d2, is_double, reason } = event.payload
      const badges: EventBadge[] = []
      if (is_double) badges.push(badge('DOUBLE', 'warning'))
      if (reason) badges.push(badge(reason.replace(/_/g, ' '), 'info'))
      return card('D6', 'Dice Rolled', 'neutral', [`Rolled ${d1} + ${d2} = ${d1 + d2}`], badges)
    }
    case 'PLAYER_MOVED': {
      const { from, to, passed_go } = event.payload
      return card('->', 'Player Moved', 'info', ['Moved', space(from), 'to', space(to)], passed_go ? [badge('PASSED GO', 'success')] : [])
    }
    case 'PROPERTY_PURCHASED': {
      const p = event.payload
      return card('$$', 'Property Purchased', 'success', [player(p.player_id), 'bought', space(p.space_index), 'for', money(p.price)])
    }
    case 'RENT_PAID': {
      const p = event.payload
      return card('-$', 'Rent Paid', 'danger', [player(p.from_player_id), 'paid', money(p.amount), 'to', player(p.to_player_id), 'for', space(p.space_index)], [badge('RENT', 'danger')])
    }
    case 'CASH_CHANGED': {
      const { player_id, delta, reason } = event.payload
      return card(delta >= 0 ? '+$' : '-$', 'Cash Change', delta >= 0 ? 'success' : 'danger',
        [player(player_id), money(delta, true), `(${reason})`], [], true)
    }
    case 'SENT_TO_JAIL':
      return card('J!', 'Sent To Jail', 'warning', [player(event.payload.player_id), 'sent to jail', `(${event.payload.reason})`], [badge('JAIL', 'warning')])
    case 'CARD_DRAWN': {
      const deck = event.payload.deck_type === 'CHANCE' ? 'Chance' : 'Community Chest'
      return card('[]', 'Card Drawn', 'info', [player(event.actor.player_id ?? 'unknown'), 'drew', deck, 'card:', formatCardTitle(event.payload.card_id)], [badge(deck.toUpperCase(), 'info')])
    }
    case 'HOUSE_BUILT':
    case 'HOTEL_BUILT':
    case 'HOUSE_SOLD':
    case 'HOTEL_SOLD': {
      const { count, player_id, space_index } = event.payload
      const built = type.endsWith('BUILT')
      const hotel = type.startsWith('HOTEL')
      const building = hotel ? 'Hotel' : 'House'
      const icon = hotel ? (built ? 'H*' : 'H!') : (built ? 'H+' : 'H-')
      const tone = built ? 'success' : 'warning'
      return card(icon, `${building} ${built ? 'Built' : 'Sold'}`, tone, [
        player(player_id), built ? 'built' : 'sold', `${count} ${building.toLowerCase()}${count === 1 ? '' : 's'}`,
        built ? 'on' : 'from', space(space_index),
      ], [badge(built ? 'BUILD' : 'SELL', tone)])
    }
    case 'AUCTION_STARTED':
      return card('A+', 'Auction Started', 'info', ['Auction for', property(event.payload.property_space), 'started by', player(event.payload.initiator_player_id)], [badge('AUCTION', 'info')])
    case 'AUCTION_BID_PLACED': {
      const p = event.payload
      return card('A$', 'Auction Bid', 'info', [player(p.bidder_player_id), 'bid', money(p.bid_amount), 'on', property(p.property_space)], [badge('BID', 'info')])
    }
    case 'AUCTION_PLAYER_DROPPED':
      return card('A-', 'Auction Drop Out', 'warning', [player(event.payload.player_id), 'dropped out of', property(event.payload.property_space)], [badge('AUCTION', 'warning')])
    case 'AUCTION_ENDED': {
      const { property_space, winner_player_id, winning_bid, reason } = event.payload
      const parts: EventCardPart[] = ['Auction ended for', property(property_space)]
      // MAX_ACTIONS can still award the property to the leader.
      if (winner_player_id && typeof winning_bid === 'number') {
        parts.push('won by', player(winner_player_id), 'for', money(winning_bid))
        return card('A*', 'Auction Ended', 'success', parts, [badge(reason, 'success')])
      }
      parts.push(reason === 'NO_BIDS' ? '(no bids)' : '(no sale)')
      return card('A*', 'Auction Ended', 'neutral', parts, [badge(reason, 'neutral')])
    }
    case 'TRADE_PROPOSED':
    case 'TRADE_COUNTERED':
    case 'TRADE_ACCEPTED': {
      const p = event.payload
      const terms = [`Offer: ${formatTradeBundle(p.offer, getSpaceNameByKey)}`, `Request: ${formatTradeBundle(p.request, getSpaceNameByKey)}`]
      const exchange = [badge(`${p.exchange_index}/${p.max_exchanges}`, 'info')]
      if (type === 'TRADE_PROPOSED') {
        return card('T+', 'Trade Proposed', 'info', [player(p.initiator_player_id), 'proposed trade with', player(p.counterparty_player_id), ...terms], exchange)
      }
      const actor = event.actor.player_id ? player(event.actor.player_id) : 'Unknown player'
      if (type === 'TRADE_COUNTERED') return card('T~', 'Trade Countered', 'info', [actor, 'countered the trade', ...terms], exchange)
      return card('T=', 'Trade Accepted', 'success', [actor, 'accepted the trade', ...terms], [badge('ACCEPTED', 'success')])
    }
    case 'TRADE_REJECTED':
      return card('T-', 'Trade Rejected', 'warning', [event.actor.player_id ? player(event.actor.player_id) : 'Unknown player', 'rejected the trade'], [badge('REJECTED', 'warning')])
    case 'TRADE_EXPIRED':
      return card('T!', 'Trade Expired', 'neutral', ['Trade expired between', player(event.payload.initiator_player_id), 'and', player(event.payload.counterparty_player_id)], [badge(event.payload.reason ?? 'EXPIRED', 'neutral')])
    case 'PROPERTY_TRANSFERRED': {
      const p = event.payload
      return card('T>', 'Property Transferred', 'info', [
        'Property', space(p.space_index), 'moved from', p.from_player_id ? player(p.from_player_id) : 'Bank',
        'to', p.to_player_id ? player(p.to_player_id) : 'Bank',
      ], [badge(p.mortgaged ? 'MORTGAGED' : 'UNMORTGAGED', 'info')])
    }
    case 'PROPERTY_MORTGAGED':
    case 'PROPERTY_UNMORTGAGED': {
      const p = event.payload
      const mortgaged = type === 'PROPERTY_MORTGAGED'
      const tone = mortgaged ? 'warning' : 'success'
      return card(mortgaged ? 'M$' : 'U$', mortgaged ? 'Property Mortgaged' : 'Property Unmortgaged', tone, [
        player(p.player_id), mortgaged ? 'mortgaged' : 'unmortgaged', space(p.space_index), 'for', money(p.amount),
      ], [badge(mortgaged ? 'MORTGAGE' : 'UNMORTGAGE', tone)])
    }
    case 'LLM_DECISION_REQUESTED':
      return card('...', 'LLM Decision', 'info', [player(event.payload.player_id), `thinking (${event.payload.decision_type})`], [badge('LLM', 'info')], true)
    case 'LLM_DECISION_RESPONSE': {
      const { valid, error, player_id, action_name } = event.payload
      const badges: EventBadge[] = []
      if (!valid) badges.push(badge('INVALID', 'danger'))
      if (error?.startsWith('fallback:')) badges.push(badge('FALLBACK', 'warning'))
      return card(valid ? 'OK' : '!!', 'LLM Response', valid ? 'info' : 'danger', [
        player(player_id), `${valid ? 'chose' : 'attempted'} ${action_name}`,
      ], badges)
    }
    case 'LLM_PUBLIC_MESSAGE':
      return card('""', 'LLM Message', 'neutral', [player(event.payload.player_id), `says "${event.payload.message}"`])
    case 'LLM_PRIVATE_THOUGHT':
      return card('..', 'LLM Thought', 'neutral', [player(event.payload.player_id), 'logged a private thought.'], [badge('PRIVATE', 'warning')], true)
    default:
      return card('??', String(type).replace(/_/g, ' '), 'neutral', [`Unknown event: ${type}`], [], true)
  }
}
