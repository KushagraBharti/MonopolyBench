import { useState } from 'react'
import type { ActivityTurn } from '@/domain/activity'
import { cn } from '@/components/ui/cn'

type Props = {
  players: ReadonlyMap<string, { name: string }>
  turns: ActivityTurn[]
}

export function ThoughtsPanel({ players, turns }: Props) {
  const [selected, setSelected] = useState('')
  const active = players.has(selected) ? selected : players.keys().next().value
  if (!active) return null
  const groups = turns.flatMap(turn => turn.items.flatMap(item =>
    item.kind === 'decision' && item.playerId === active && item.thoughts.length
      ? [{ id: item.id, turn: turn.turnIndex, decision: item.decisionId, thoughts: item.thoughts }]
      : []
  ))

  return <div className="rounded-[3px] border border-black/10 bg-white p-2 space-y-2">
    <div className="flex flex-wrap gap-1">
      {Array.from(players, ([id, player]) => <button key={id} type="button"
        onClick={() => setSelected(id)} aria-pressed={active === id}
        className={cn('min-h-8 px-1.5 py-1 text-[10px] font-bold uppercase border rounded-[2px]',
          active === id ? 'bg-black text-white border-black' : 'bg-white text-gray-600 border-gray-300 hover:border-black')}>
        {player.name}
      </button>)}
    </div>
    <h3 className="text-[10px] text-gray-600 uppercase tracking-wide">{players.get(active)?.name} private thoughts</h3>
    <div className="flex flex-col gap-1.5 max-h-[280px] overflow-y-auto pr-1 brutal-scroll">
      {!groups.length && <p className="text-[11px] text-gray-500 italic">No private thoughts yet.</p>}
      {groups.map(group => <details key={group.id} className="border border-black/10 rounded-[2px] bg-neo-bg/40" open>
        <summary className="px-2 py-1 cursor-pointer text-[11px] font-mono text-gray-600 hover:text-black">
          Turn {group.turn}{group.decision && ` · ${group.decision}`}
        </summary>
        <div className="px-2 py-1 text-xs text-gray-700 space-y-1 border-t border-black/10">
          {group.thoughts.map(entry => <p key={entry.eventId} className="whitespace-pre-wrap break-words leading-snug">{entry.text}</p>)}
        </div>
      </details>)}
    </div>
  </div>
}
