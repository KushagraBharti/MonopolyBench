import { useState } from 'react'
import { LoadState } from '@/components/ui/LoadState'
import { costMetric, rate, records, valueText } from '@/domain/archive'
import { apiGet, type ModelDetail } from '@/net/artifacts'
import { useResource } from '@/net/useResource'
import { ArchiveLink, ArchivePage, ArchiveTable, Filter, Metrics } from './Archive'

export function ModelDetailPage() {
  const id = decodeURIComponent(location.pathname.slice('/models/'.length).replace(/\/+$/, ''))
  const request = useResource('/models/' + encodeURIComponent(id) + '?compact=true', apiGet<ModelDetail>)
  const model = request.data
  const [query, setQuery] = useState('')
  const search = query.trim().toLowerCase()
  const seats = model?.runs.flatMap(run => records(run.players).map(player => ({
    runId: String(run.run_id ?? ''), player,
  }))) ?? []
  return <ArchivePage title="Model" id={model?.model_id ?? id}>
    <LoadState {...request} label="model" />
    {model && <>
      {/* Legacy servers called the occupied seat count game_count. */}
      <Metrics items={[
        ['Games', model.seat_count == null ? model.runs.length : model.game_count],
        ['Wins / seats', valueText(model.win_count) + ' / ' + valueText(model.seat_count ?? model.game_count)],
        ['Seat win rate', rate(model.win_rate)], ['Avg net worth (game $)', model.average_final_net_worth],
        ['Reported tokens', model.total_tokens], costMetric({ ...model }),
      ]} />
      {model.seat_count != null && model.seat_count > model.game_count &&
        <p className="text-sm">This model occupied multiple seats in some games. Each seat counts toward its win rate.</p>}
      <ArchiveTable title="Seats by run" total={seats.length} columns={['Run', 'Player', 'Rank', 'Net worth (game $)', 'Fallbacks']}
        tools={<Filter label="Filter by run" value={query} change={setQuery} />}
        empty={search ? 'No matching runs.' : 'No runs found for this model.'}
        rows={seats.filter(({ runId }) => runId.toLowerCase().includes(search)).map(({ runId, player }) => [
          runId ? <ArchiveLink path="/runs" id={runId} /> : valueText(null),
          valueText(player.player_id), valueText(player.final_rank),
          valueText(player.final_net_worth_estimate), valueText(player.fallbacks_used),
        ])} />
    </>}
  </ArchivePage>
}
