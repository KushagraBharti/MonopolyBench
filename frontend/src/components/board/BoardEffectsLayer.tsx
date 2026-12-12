/* eslint-disable react-hooks/set-state-in-effect */
import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useGameStore } from '@/state/store';
import { CardModal } from './CardModal';
import { PropertyToast } from './PropertyToast';
import { getCSSPosition } from './utils';
import { getCardDetails } from '@/domain/monopoly/cardData';
import { SPACE_INDEX_BY_KEY, normalizeSpaceKey } from '@/domain/monopoly/constants';
import type { Event, Space } from '@/net/contracts';
import './effects.css';

type Point = { x: number; y: number };
type Notice =
    | { type: 'CARD'; id: string; card: Extract<Event, { type: 'CARD_DRAWN' }>['payload']; origin: Point }
    | { type: 'PROPERTY'; id: string; space: Space; method: 'BOUGHT' | 'WON' | 'TRADED'; price?: number | null; start: Point; target: Point }
    | { type: 'JAIL'; id: string; reason: string };
type Cash = { id: string; amount: number; reason: string; origin: Point };

const DURATION = { CARD: 2300, PROPERTY: 950, JAIL: 1800 };

function boardPoint(): Point {
    const rect = document.querySelector('[data-board-root] > div')?.getBoundingClientRect();
    if (!rect) return { x: window.innerWidth / 2, y: window.innerHeight / 2 };
    return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
}

function playerAnchor(id: string, start: Point): Point {
    const rect = document.querySelector(`[data-player-card-id="${CSS.escape(id)}"]`)?.getBoundingClientRect();
    return rect
        ? { x: rect.left + rect.width / 2, y: rect.top + rect.height * 0.45 }
        : { x: start.x + 140, y: start.y - 80 };
}

function CashToast({ item, dismiss }: { item: Cash; dismiss: (id: string) => void }) {
    useEffect(() => {
        const timer = window.setTimeout(() => dismiss(item.id), 1600);
        return () => window.clearTimeout(timer);
    }, [item.id, dismiss]);
    return (
        <div className="mb-cash absolute z-[60] pointer-events-none flex flex-col items-center" style={{ left: `clamp(38px, ${item.origin.x}%, 100% - 38px)`, top: `max(55px, ${item.origin.y}%)` }}>
            <span className={`font-black text-[13px] ${item.amount > 0 ? 'text-neo-green' : 'text-neo-red'}`}>
                {item.amount > 0 ? '+' : ''}{item.amount}
            </span>
            <span className="bg-black/85 text-white text-[7px] px-1.5 py-px rounded-[2px] uppercase font-bold mt-0.5">
                {item.reason}
            </span>
        </div>
    );
}

// The parent keys this layer by log generation. A new run drops the queue,
// timers and deduplication window together, even if event IDs repeat.
export function BoardEffectsLayer() {
    const events = useGameStore(state => state.events);
    const snapshot = useGameStore(state => state.snapshot);
    const running = useGameStore(state => state.runStatus.running);
    const [queue, setQueue] = useState<Notice[]>([]);
    const [cashToasts, setCashToasts] = useState<Cash[]>([]);
    const seen = useRef<Set<string> | null>(null);
    const lastCash = useRef(new Map<string, number>());

    useEffect(() => {
        if (!snapshot || !events.length) return;
        const previous = seen.current ?? new Set<string>();
        // Retain at most the currently visible IDs, rather than a full game's history.
        seen.current = new Set(events.map(event => event.event_id));
        if (!previous.size && !running && !events.some(event => event.type === 'GAME_STARTED')) return;

        const notices: Notice[] = [];
        const cash: Cash[] = [];
        for (const event of events.slice().reverse()) {
            const { event_id: id, ts_ms: time } = event;
            if (event.run_id !== snapshot.run_id || previous.has(id)) continue;
            previous.add(id);
            const property = (index: number, player: string, method: 'BOUGHT' | 'WON' | 'TRADED', price?: number | null) => {
                const space = snapshot.board.find(tile => tile.index === index);
                if (!space) return;
                const start = boardPoint();
                notices.push({ type: 'PROPERTY', id, space, method, price, start, target: playerAnchor(player, start) });
            };
            const payment = (player: string, amount: number, reason: string) => {
                const owner = snapshot.players.find(entry => entry.player_id === player);
                if (!owner) return;
                cash.push({ id: `${id}-${player}`, amount, reason, origin: getCSSPosition(owner.position) });
                lastCash.current.set(player, time);
            };

            switch (event.type) {
                case 'CARD_DRAWN':
                    notices.push({ type: 'CARD', id, card: event.payload, origin: boardPoint() });
                    break;
                case 'SENT_TO_JAIL':
                    notices.push({ type: 'JAIL', id, reason: event.payload.reason });
                    break;
                case 'PROPERTY_PURCHASED': {
                    const { space_index, player_id, price } = event.payload;
                    property(space_index, player_id, 'BOUGHT', price);
                    break;
                }
                case 'PROPERTY_TRANSFERRED': {
                    const { space_index, to_player_id } = event.payload;
                    if (to_player_id) property(space_index, to_player_id, 'TRADED');
                    break;
                }
                case 'AUCTION_ENDED': {
                    const { winner_player_id, property_space, winning_bid } = event.payload;
                    if (!winner_player_id) break;
                    const key = normalizeSpaceKey(property_space);
                    const index = SPACE_INDEX_BY_KEY[key] ?? snapshot.board.find(tile => normalizeSpaceKey(tile.name) === key)?.index;
                    if (index != null) property(index, winner_player_id, 'WON', winning_bid);
                    break;
                }
                case 'RENT_PAID': {
                    const { amount, from_player_id, to_player_id } = event.payload;
                    payment(from_player_id, -amount, 'Rent Paid');
                    payment(to_player_id, amount, 'Rent Received');
                    break;
                }
                case 'CASH_CHANGED': {
                    const { player_id, delta, reason } = event.payload;
                    if (/rent|buy/i.test(reason)) break;
                    if (Math.abs(delta) < 20 && time - (lastCash.current.get(player_id) ?? 0) < 800) break;
                    payment(player_id, delta, reason);
                    break;
                }
            }
        }
        if (notices.length) setQueue(current => [...current, ...notices]);
        if (cash.length) setCashToasts(current => [...current, ...cash]);
    }, [events, snapshot, running]);

    const active = queue[0];
    const dismiss = useCallback(() => setQueue(items => items[0] === active ? items.slice(1) : items), [active]);
    const dismissCash = useCallback((id: string) => setCashToasts(items => items.filter(item => item.id !== id)), []);
    useEffect(() => {
        if (!active) return;
        // Completion does not depend on a CSS animation firing in reduced-motion mode.
        const timer = window.setTimeout(dismiss, DURATION[active.type]);
        return () => window.clearTimeout(timer);
    }, [active, dismiss]);

    return (
        <>
          {active && createPortal(<div className="fixed inset-0 pointer-events-none z-50">
            {active?.type === 'CARD' && (
                <CardModal
                    key={active.id}
                    deck={active.card.deck_type}
                    card={getCardDetails(active.card.deck_type, active.card.card_id)}
                    origin={active.origin}
                    onClose={dismiss}
                />
            )}
            {active?.type === 'PROPERTY' && (
                <PropertyToast key={active.id} space={active.space} method={active.method} price={active.price} start={active.start} target={active.target} />
            )}
            {active?.type === 'JAIL' && (
                <div key={active.id} className="mb-jail-notice fixed top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 bg-black/95 text-white border-2 border-neo-red rounded-[3px] p-4 shadow-[6px_6px_0_0_rgba(0,0,0,0.6)] z-[70]">
                    <div className="text-[16px] font-black uppercase text-neo-red tracking-normal text-center">Sent to Jail</div>
                    <div className="text-center font-mono text-[10px] mt-1.5 text-white/70">{active.reason || 'Jail'}</div>
                </div>
            )}
          </div>, document.body)}
          {cashToasts.map(item => <CashToast key={item.id} item={item} dismiss={dismissCash} />)}
        </>
    );
}
