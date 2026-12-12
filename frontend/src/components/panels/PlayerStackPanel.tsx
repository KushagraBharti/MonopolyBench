import { useGameStore } from '@/state/store'
import { getPlayerIndex } from '@/domain/monopoly/colors'
import { PlayerCard } from '@/components/panels/PlayerCard'

export function PlayerStackPanel() {
  const snapshot = useGameStore(state => state.snapshot)
  const participants = useGameStore(state => state.runStatus.players)
  const events = useGameStore(state => state.events)
  const deedHighlight = useGameStore(state => state.ui.deedHighlight)
  const setDeedHighlight = useGameStore(state => state.setDeedHighlight)

  const players = snapshot?.players.length && snapshot.run_id !== 'idle' ? snapshot.players : participants ?? []
  if (!players.length) return <p className="p-3 text-xs text-gray-600">Waiting for players…</p>

  const latest = new Map<string, string>()
  for (const event of events) {
    if (event.type === 'LLM_PRIVATE_THOUGHT' && !latest.has(event.payload.player_id)) {
      latest.set(event.payload.player_id, event.payload.thought)
    }
  }

  return <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-2">
    {players.slice().sort((a, b) => getPlayerIndex(a.player_id) - getPlayerIndex(b.player_id)).map(player => {
      const configured = participants?.find(p => p.player_id === player.player_id)
      return <PlayerCard key={player.player_id} player={player} snapshot={snapshot}
        modelId={configured?.openrouter_model_id ?? configured?.model_display_name}
        deedHighlight={deedHighlight} setDeedHighlight={setDeedHighlight}
        latestThought={latest.get(player.player_id)} />
    })}
  </div>
}
