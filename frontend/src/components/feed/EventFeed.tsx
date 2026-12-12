import { memo, useLayoutEffect, useRef, useState } from 'react';
import { formatMoney } from '@/domain/activity';
import type { Event } from '@/net/contracts';
import { useGameStore } from '@/state/store';
import { NeoBadge } from '@/components/ui/NeoPrimitive';
import { cn } from '@/components/ui/cn';
import { getPlayerColor } from '@/domain/monopoly/colors';
import {
  formatEventCard,
  formatSpaceLabel,
  type EventCardPart,
  type EventSeverity,
} from '@/domain/monopoly/formatters';

const severityBorders: Record<EventSeverity, string> = {
  neutral: 'border-black/20',
  info: 'border-neo-blue/60',
  success: 'border-neo-green/60',
  warning: 'border-neo-yellow/70',
  danger: 'border-neo-pink/60',
};

const severityAccents: Record<EventSeverity, string> = {
  neutral: 'bg-gray-100',
  info: 'bg-neo-blue/10',
  success: 'bg-neo-green/8',
  warning: 'bg-neo-yellow/10',
  danger: 'bg-neo-pink/8',
};

const PlayerName = ({ id }: { id: string }) => {
  const name = useGameStore((state) => state.runStatus.players?.find((player) => player.player_id === id)?.name);
  return (
    <span
      className="max-w-full font-bold px-1.5 py-px border border-black/60 text-[10px] items-center inline-flex rounded-[2px]"
      style={{ backgroundColor: getPlayerColor(id) }}
      title={id}
    >
      {name ?? id}
    </span>
  );
};

const MoneyAmount = ({ amount, showSign }: { amount: number; showSign?: boolean }) => {
  const isNegative = amount < 0;
  return (
    <span className={cn('font-mono font-bold text-[11px]', isNegative ? 'text-red-800' : 'text-green-800')}>
      {formatMoney(amount, showSign)}
    </span>
  );
};

const SpaceLabel = ({ index }: { index: number }) => (
  <span className="font-mono text-[10px] border border-black/40 px-1 py-px bg-neo-bg rounded-[2px]">
    {formatSpaceLabel(index)}
  </span>
);

const renderPart = (part: EventCardPart, index: number) => {
  if (typeof part === 'string') return <span key={index} className="font-medium break-words">{part}</span>;
  if ('playerId' in part) return <PlayerName key={index} id={part.playerId} />;
  if ('amount' in part) return <MoneyAmount key={index} amount={part.amount} showSign={part.showSign} />;
  return <SpaceLabel key={index} index={part.spaceIndex} />;
};

const ChevronIcon = ({ expanded }: { expanded: boolean }) => (
  <svg
    className={cn("w-4 h-4 transition-transform duration-200", expanded && "rotate-180")}
    viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3"
  >
    <path d="M6 9l6 6 6-6" />
  </svg>
);

const EventItem = memo(function EventItem({ event }: { event: Event }) {
  const [expanded, setExpanded] = useState(false);
  const card = formatEventCard(event);

  return (
    <div className={cn(
      'bg-white border-[1.5px] rounded-[3px] hover:shadow-neo-sm',
      severityBorders[card.severity],
      card.isMinor && !expanded && 'bg-gray-50'
    )}>
      <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}
        className="group w-full cursor-pointer p-2 text-left focus-visible:outline-2 focus-visible:outline-neo-blue">
        <span className="flex items-start gap-2">
          <span aria-hidden="true" className={cn(
            'flex shrink-0 items-center justify-center w-5 h-5 border-[1.5px] border-black/40 rounded-[2px] font-mono text-[10px] leading-none',
            severityAccents[card.severity]
          )}>
            {card.icon}
          </span>
          <span className="flex-1 min-w-0 flex flex-col gap-0.5">
            <span className="flex flex-wrap items-baseline gap-x-1.5">
              <span className="font-bold text-[10px] uppercase tracking-wide leading-none text-gray-800">{card.title}</span>
              <span className="ml-auto font-mono text-[10px] text-gray-600 tabular-nums">Turn {event.turn_index} · #{event.seq}</span>
            </span>
            <span className="text-xs leading-snug flex flex-wrap gap-x-1 gap-y-0.5 items-center">
              {card.parts.map(renderPart)}
            </span>
          </span>
          <span className="shrink-0 text-gray-500 group-hover:text-black pt-0.5" aria-hidden="true">
            <ChevronIcon expanded={expanded} />
          </span>
        </span>
        {!!card.badges.length && <span className="mt-1.5 pt-1.5 border-t border-dashed border-gray-100 flex flex-wrap gap-1">
          {card.badges.map(badge => <NeoBadge key={badge.text} variant={badge.tone === 'danger' ? 'error' : badge.tone} className="text-[9px]">
            {badge.text}
          </NeoBadge>)}
        </span>}
      </button>
      {expanded && <pre className="mx-2 mb-2 p-2 text-[11px] font-mono bg-neo-bg/80 border border-black/15 rounded-[2px] text-gray-600 whitespace-pre-wrap break-all leading-relaxed">
        {JSON.stringify(event, null, 2)}
      </pre>}
    </div>
  );
});

export const EventFeed = () => {
  const events = useGameStore((state) => state.events);
  const containerRef = useRef<HTMLDivElement>(null);
  const [autoScroll, setAutoScroll] = useState(true);

  // Native scroll anchoring preserves older rows, except at scrollTop 0.
  // Keep an opened row in sight when a burst arrives above it.
  const pinnedTop = useRef<{ row: HTMLElement; offset: number } | null>(null);
  useLayoutEffect(() => {
    const list = containerRef.current;
    if (!list) return;
    if (autoScroll) list.scrollTop = 0;
    else if (pinnedTop.current && list.contains(pinnedTop.current.row)) {
      list.scrollTop = pinnedTop.current.row.offsetTop - pinnedTop.current.offset;
    }
    if (list.scrollTop || autoScroll) pinnedTop.current = null;
  }, [events, autoScroll]);

  const handleScroll = (e: React.UIEvent<HTMLDivElement>) => {
    const { scrollTop } = e.currentTarget;
    pinnedTop.current = null;
    setAutoScroll(scrollTop < 1);
  };

  return (
    <div className="relative flex flex-col h-full bg-white font-sans">
      {/* Resume Banner */}
      {!autoScroll && (
        <div className="absolute bottom-2 right-3 z-30">
          <button
            type="button"
            onClick={() => setAutoScroll(true)}
            className="brutal-btn bg-neo-yellow text-[10px] min-h-8 py-1 px-3 shadow-neo-sm rounded-[2px]"
          >
            RESUME LIVE
          </button>
        </div>
      )}

      <div
        ref={containerRef}
        className="relative flex-1 overflow-y-auto px-2 py-2 brutal-scroll space-y-1.5 pb-14"
        onScroll={handleScroll}
        onClickCapture={e => {
          const list = e.currentTarget;
          const first = list.firstElementChild;
          if (list.scrollTop || !(first instanceof HTMLElement) || !(e.target instanceof Element)) return;
          const button = e.target.closest('button');
          if (!button) return;
          const closingLast = button.ariaExpanded === 'true' && list.querySelectorAll('[aria-expanded=true]').length === 1;
          pinnedTop.current = closingLast ? null : { row: first, offset: first.offsetTop };
          setAutoScroll(closingLast);
        }}
      >
        {events.length === 0 && (
          <div className="flex flex-col items-center justify-center pt-20 text-gray-600">
            <span className="text-[10px] font-bold uppercase tracking-wide">Waiting for events</span>
          </div>
        )}

        {events.map(event => (
          <EventItem key={event.event_id} event={event} />
        ))}
      </div>
    </div>
  );
};
