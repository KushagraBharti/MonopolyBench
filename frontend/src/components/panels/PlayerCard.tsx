import type { Player, StateSnapshot } from '@/net/contracts'
import { formatMoney } from '@/domain/activity'
import { getPlayerColor, getPlayerInitials } from '@/domain/monopoly/colors'
import { portfolioMetrics } from '@/domain/monopoly/portfolio'
import { NeoCard } from '@/components/ui/NeoPrimitive'
import { cn } from '@/components/ui/cn'
import { PropertyChip } from '@/components/panels/PropertyChip'

type PlayerCardProps = {
  player: Player | Pick<Player, 'name' | 'player_id'>
  snapshot: StateSnapshot | null
  modelId?: string
  latestThought?: string | null
  deedHighlight: number | null
  setDeedHighlight: (index: number | null) => void
}

export function PlayerCard({ player, snapshot, modelId, latestThought, deedHighlight, setDeedHighlight }: PlayerCardProps) {
  const id = player.player_id
  const state = 'cash' in player ? player : null
  const active = snapshot?.phase !== 'GAME_OVER' && snapshot?.active_player_id === id && !state?.bankrupt
  const { holdings, netWorth, worthSource } = portfolioMetrics(state, snapshot?.board ?? [], snapshot?.derived?.net_worth_estimate_by_player?.[id])
  const name = player.name || getPlayerInitials(id)

  return <NeoCard data-player-card-id={id} className={cn(
    'min-w-0 [overflow-wrap:anywhere] p-2.5 row-span-3 grid grid-rows-subgrid gap-2',
    active && 'bg-yellow-50 border-yellow-500',
    state?.bankrupt && 'bg-gray-100',
  )}>
    <header>
      <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-bold uppercase">
        <span className="size-3 shrink-0 rounded-[2px] border border-black" style={{ background: getPlayerColor(id) }} />
        <span title={name} className={cn('font-black text-[12px]', state?.bankrupt && 'line-through')}>{name}</span>
        {active && <span className="ml-auto text-neo-blue">Active</span>}
        {state?.in_jail && <span className="text-orange-800">Jail</span>}
        {state?.bankrupt && <span className="ml-auto text-red-800">Out</span>}
      </div>
      {modelId && <div title={modelId} className="mt-0.5 font-mono text-[10px] text-gray-600">{modelId}</div>}
    </header>
    <dl className="grid grid-cols-[4fr_5fr] gap-x-1 [&>div]:flex [&>div]:flex-col [&>div]:justify-between bg-neo-bg/80 rounded-[2px] px-1.5 py-1">
      <div>
        <dt className="text-[10px] font-bold uppercase text-gray-600">Cash</dt>
        <dd className="text-[12px] font-mono font-bold tabular-nums">{state ? formatMoney(state.cash) : '—'}</dd>
      </div>
      <div className="text-right" title={worthSource === 'server' ? 'Server estimate of net worth' : 'Cash plus deeds and buildings, less mortgage principal'}>
        <dt className="text-[10px] font-bold uppercase text-gray-600">{worthSource === 'server' ? 'Est. net' : 'Book value'}</dt>
        <dd className="text-[12px] font-mono font-bold tabular-nums">{netWorth === null ? '—' : formatMoney(netWorth)}</dd>
      </div>
    </dl>
    <div className="flex min-w-0 flex-col gap-2">
      {state && <div>
        <div className="text-[10px] font-bold uppercase text-gray-600">Properties ({holdings.length})</div>
        <div className="flex flex-wrap gap-1">
          {holdings.map(space => <PropertyChip key={space.index} space={space}
            isSelected={deedHighlight === space.index}
            onSelect={() => setDeedHighlight(deedHighlight === space.index ? null : space.index)} />)}
        </div>
      </div>}
      {latestThought && <div className="mt-auto border-t border-black/10 pt-1.5">
        <div className="text-[10px] font-bold uppercase text-gray-600">Private thought</div>
        <p className="text-[11px] text-gray-700 leading-snug break-words whitespace-pre-wrap line-clamp-3">{latestThought}</p>
      </div>}
    </div>
  </NeoCard>
}
