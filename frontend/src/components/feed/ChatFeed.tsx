import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useGameStore } from '@/state/store'
import { buildActivity, type ActivityItem } from '@/domain/activity'
import { getPlayerColor, getPlayerIndex } from '@/domain/monopoly/colors'
import { formatCardTitle } from '@/domain/monopoly/cardData'
import { formatSpaceLabel } from '@/domain/monopoly/formatters'
import { SPACE_INDEX_BY_KEY } from '@/domain/monopoly/constants'
import { ThoughtsPanel } from '@/components/panels/ThoughtsPanel'
import { cn } from '@/components/ui/cn'

type PlayerNames = Map<string, Readonly<{ name: string; model_display_name?: string }>>

function Message({ id, player, players, text, decisionId }: {
  id: string
  player: string
  players: PlayerNames
  text: string
  decisionId?: string
}) {
  const inspect = useGameStore(state => state.setInspectorFocus)
  if (!text.trim()) return null
  const seat = players.get(player)
  return <div className="flex flex-col items-start gap-1.5">
    <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-bold uppercase">
      <span className="px-2 py-0.5 border-[1.5px] border-black/60 rounded-[2px]" style={{ backgroundColor: getPlayerColor(player) }}>
        {seat?.name ?? player}
      </span>
      {seat?.model_display_name && <span className="text-gray-600 font-mono text-[9px] normal-case" title="Configured participant. Inspect the decision to see which model answered.">{seat.model_display_name}</span>}
      <button type="button" onClick={() => inspect({ decisionId, eventId: id })}
        className="min-h-7 text-[11px] font-bold uppercase text-neo-blue hover:underline px-1">Inspect</button>
    </div>
    <div className="max-w-[92%] border-[1.5px] border-black/30 p-2.5 text-[12px] rounded-[3px] bg-white whitespace-pre-wrap break-words leading-relaxed">
      {text}
    </div>
  </div>
}

function Note({ text, tone = 'plain', lines }: { text: string; tone?: 'plain' | 'key' | 'warn'; lines?: string[] }) {
  const border = tone === 'key' ? 'border-neo-green' : tone === 'warn' ? 'border-neo-pink' : 'border-black/25'
  if (lines?.length) return <details className={cn('border-[1.5px] rounded-[3px]', border)}>
    <summary className="cursor-pointer px-3 py-1.5 text-[11px] font-medium text-gray-800">{text}</summary>
    <div className="border-t border-black/10 px-3 py-2 text-[11px] text-gray-600 space-y-0.5">
      {lines.map((line, index) => <p key={index}>{line}</p>)}
    </div>
  </details>
  return <div className={cn('mx-auto w-fit px-3 py-1 text-[10px] font-bold uppercase border-[1.5px] rounded-[2px] bg-neo-bg/60', border)}>{text}</div>
}

function FeedRow({ item, players }: { item: ActivityItem; players: PlayerNames }) {
  switch (item.kind) {
    case 'decision':
      return <>
        {item.response && !item.response.valid && <Note tone="warn" text={`${players.get(item.playerId ?? '')?.name ?? item.playerId} invalid action (${item.response.error ?? 'invalid action'})`} />}
        {item.messages.map(message => <Message key={message.eventId} id={message.eventId} player={item.playerId ?? ''} players={players} text={message.text} decisionId={item.decisionId} />)}
      </>
    case 'chat':
      return <Message id={item.id} player={item.playerId} players={players} text={item.text} />
    case 'roll':
      return <Note text={`${item.d1} + ${item.d2} · ${item.text}`} lines={item.details} />
    case 'group':
      return <Note text={item.summary} lines={item.lines.length > 1 ? item.lines : undefined} />
    case 'action':
      return <Note text={item.text} tone={item.tone} lines={item.details} />
    case 'note':
      return <Note text={item.text} />
    case 'unknown':
      return <Note text={item.label} />
  }
}

export function ChatFeed() {
  const events = useGameStore(state => state.events)
  const participants = useGameStore(state => state.runStatus.players)
  const snapshotPlayers = useGameStore(state => state.snapshot?.players)
  const container = useRef<HTMLDivElement>(null)
  const [showThoughts, setShowThoughts] = useState(false)
  const [autoScroll, setAutoScroll] = useState(true)

  const players = useMemo<PlayerNames>(() => {
    const configured = new Map((participants ?? []).map(p => [p.player_id, p]))
    const seats = snapshotPlayers?.length ? snapshotPlayers : participants ?? []
    return new Map(seats.slice().sort((a, b) => getPlayerIndex(a.player_id) - getPlayerIndex(b.player_id))
      .map(p => [p.player_id, configured.get(p.player_id) ?? p]))
  }, [participants, snapshotPlayers])

  const turns = useMemo(() => buildActivity(events, {
    player: id => players.get(id)?.name ?? (id || 'Unknown player'),
    space: formatSpaceLabel,
    spaceKey: key => {
      const index = SPACE_INDEX_BY_KEY[key.toUpperCase()]
      return index === undefined ? key.replace(/_/g, ' ') : formatSpaceLabel(index)
    },
    card: formatCardTitle,
  }, events[0]?.run_id), [events, players])

  useLayoutEffect(() => {
    if (autoScroll && container.current) container.current.scrollTop = container.current.scrollHeight
  }, [autoScroll, events, showThoughts])

  return <div className="relative flex flex-col h-full bg-white font-sans">
    <div className="flex items-center justify-between gap-2 px-3 py-2 border-b border-black/10">
      <span className="text-[10px] font-bold uppercase tracking-wider text-gray-600">Game Feed</span>
      <label className="flex items-center gap-1.5 text-[10px] font-bold uppercase text-gray-600 cursor-pointer select-none">
        <input type="checkbox" checked={showThoughts} onChange={event => setShowThoughts(event.target.checked)} className="accent-black w-3.5 h-3.5" />
        Private thoughts
      </label>
    </div>
    {!autoScroll && <button type="button" onClick={() => setAutoScroll(true)}
      className="absolute bottom-2 right-3 z-30 brutal-btn bg-neo-yellow text-[10px] min-h-8 py-1 px-3 shadow-neo-sm rounded-[2px]">
      Resume live
    </button>}
    <div ref={container} className="flex-1 overflow-y-auto px-3 py-2 brutal-scroll space-y-5 pb-12"
      onScroll={event => {
        const { scrollTop, scrollHeight, clientHeight } = event.currentTarget
        setAutoScroll(scrollHeight - scrollTop - clientHeight < 2)
      }}>
      {!turns.length && <p className="pt-12 text-center text-[10px] font-bold uppercase tracking-wide text-gray-500">Waiting for messages</p>}
      {turns.map(turn => <section key={turn.id} className="space-y-2">
        <h3 className="flex items-center gap-2 text-[10px] font-bold uppercase text-gray-600">
          <span className="bg-neo-bg px-1.5 py-0.5 rounded-[2px] border border-black/10 tabular-nums">
            {turn.setup ? 'Setup' : `Turn ${turn.turnIndex}${turn.continued ? ' · continued' : ''}`}
          </span>
          {turn.playerId && (players.get(turn.playerId)?.name ?? turn.playerId)}
          <span className="h-px flex-1 bg-black/10" />
        </h3>
        {turn.items.map(item => <FeedRow key={item.id} item={item} players={players} />)}
        {turn.ended && <Note text={`Turn ${turn.turnIndex} ended`} />}
      </section>)}
      {showThoughts && players.size > 0 && <ThoughtsPanel players={players} turns={turns} />}
    </div>
  </div>
}
