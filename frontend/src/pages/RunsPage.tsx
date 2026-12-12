import { useState } from 'react'
import { LoadState } from '@/components/ui/LoadState'
import { NeoBadge } from '@/components/ui/NeoPrimitive'
import { costMetric, record, records, tokenMetric, valueText } from '@/domain/archive'
import { apiGet, type RunDetail, type RunList, type RunListItem } from '@/net/artifacts'
import { useResource } from '@/net/useResource'
import { ArchiveLink, ArchivePage, ArchiveTable, Filter, Metrics, ReportText } from './Archive'

export function RunsPage() {
  const id = location.pathname.split('/')[2]
  return id ? <Run id={decodeURIComponent(id)} /> : <RunIndex />
}

function ReplayStatus({ run }: { run: RunListItem }) {
  const status = run.replay_status
  if (status === 'passed' || status === 'failed') {
    return <NeoBadge variant={status === 'passed' ? 'success' : 'error'}>{status}</NeoBadge>
  }
  if (status) return <NeoBadge variant="warning" className="normal-case">
    {status === 'state_passed_artifact_failed' ? 'State passed, artifacts failed' : status.replaceAll('_', ' ')}
  </NeoBadge>
  if (run.state_replay_report_exists && run.artifact_replay_report_exists) return <>Reports only</>
  return <>{run.replay_report_exists ? 'Legacy report' : 'Unverified'}</>
}

function RunIndex() {
  const runs = useResource('/runs', apiGet<RunList>)
  const [query, setQuery] = useState('')
  const [paths, setPaths] = useState(false)
  const search = query.trim().toLowerCase()
  const rows = runs.data?.runs.filter(run => !search || run.run_id.toLowerCase().includes(search) ||
    String(run.seed ?? '').includes(search)) ?? []
  return <ArchivePage title="Saved runs">
    <LoadState {...runs} label="runs" />
    {runs.data && <ArchiveTable title="Saved runs" total={runs.data.runs.length}
      empty={search ? 'No matching runs. Check the seed or clear the filter.' : 'No saved runs found.'}
      tools={<>
        <label className="flex min-h-9 items-center gap-2 text-xs font-bold">
          <input type="checkbox" checked={paths} onChange={e => setPaths(e.target.checked)} /> Show paths
        </label>
        <Filter label="Filter by run or seed" value={query} change={setQuery} />
      </>}
      columns={['Run', 'Seed', 'Turns', 'Winner', 'Replay']}
      rows={rows.map(run => [
        <ArchiveLink path="/runs" id={run.run_id} directory={paths ? run.run_dir : undefined} />,
        run.seed == null ? valueText(null) : String(run.seed), valueText(run.turn_count),
        valueText(run.winner_player_id), <ReplayStatus run={run} />,
      ])} />}
  </ArchivePage>
}

function Run({ id }: { id: string }) {
  const path = '/runs/' + encodeURIComponent(id)
  const run = useResource(path + '?compact=true', apiGet<RunDetail>)
  return <ArchivePage title="Saved run" id={id} actions={<div className="flex gap-2">
    <a className="bench-link min-h-10 bg-neo-yellow px-4" href={path + '/replay'}>Replay</a>
    <a className="bench-link min-h-10 px-4" href={path + '/review'}>Review</a>
  </div>}>
    <LoadState {...run} label="run" />
    {run.data && <RunSummary detail={run.data} />}
  </ArchivePage>
}

function RunSummary({ detail }: { detail: RunDetail }) {
  const { scorecard, usage, replay_report, trace_summary, failure_summary, summary } = detail
  const run = record(scorecard.run)
  const winner = run.winner_player_id ?? summary?.winner_player_id
  const reason = run.game_end_reason ?? summary?.reason
  const replay = replay_report.status
  const missingUsage = usage.missing_usage_attempt_count
  return <>
    <Metrics items={[
      ['Winner', winner],
      ['Turns', summary?.turn_count], ['Events', run.total_event_count],
      ['Replay', replay === 'state_passed_artifact_failed' ? 'State only' : replay ?? 'Unverified'],
      tokenMetric(usage), costMetric(usage),
    ]} />
    <div className="flex flex-wrap gap-x-5 gap-y-1 text-sm">
      {detail.run_config.seed != null && <span>Seed <b className="font-mono">{String(detail.run_config.seed)}</b></span>}
      {typeof reason === 'string' && <span>End reason <b>{reason.toLowerCase().replaceAll('_', ' ')}</b></span>}
      {replay === 'state_passed_artifact_failed' &&
        <a href="#evidence" className="bg-neo-yellow px-1 font-bold underline">Artifact replay failed</a>}
      {typeof missingUsage === 'number' && missingUsage > 0 && <span className="text-gray-700">
        Missing usage on <b className="font-mono">{valueText(missingUsage)}
          {typeof usage.attempt_count === 'number' && ' of ' + valueText(usage.attempt_count)}</b> attempts
      </span>}
    </div>
    <ArchiveTable title="Players" columns={['Model', 'Player', 'Rank', 'Net worth (game $)', 'Fallbacks']}
      empty="No player scorecard available." rows={records(scorecard.players).map(player => {
        const model = player.openrouter_model_id
        return [
          typeof model === 'string' && model ? <ArchiveLink path="/models" id={model} /> : valueText(player.name),
          player.player_id != null && player.player_id === winner
            ? <span className="bg-neo-yellow px-1 font-bold">{valueText(winner)} won</span> : valueText(player.player_id),
          valueText(player.final_rank),
          valueText(player.final_net_worth_estimate), valueText(player.fallbacks_used),
        ]
      })} />
    <section id="evidence" tabIndex={-1} className="neo-card min-w-0 overflow-hidden">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b-2 border-black bg-neo-bg/70 px-3 py-2 text-xs">
        <h2 className="mr-auto font-black uppercase">Trace, failures and replay</h2>
        {typeof trace_summary.total_findings === 'number' && <span>Trace findings <b>{valueText(trace_summary.total_findings)}</b></span>}
        {typeof failure_summary.total_findings === 'number' && <span>Failure findings <b>{valueText(failure_summary.total_findings)}</b></span>}
      </div>
      <ReportText title="Trace, failures and replay" text={JSON.stringify({ traceSummary: trace_summary,
        failureSummary: failure_summary, replayReport: replay_report }, null, 2)} />
    </section>
  </>
}
