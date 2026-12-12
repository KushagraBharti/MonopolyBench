import { useState } from 'react'
import { LoadState } from '@/components/ui/LoadState'
import { NeoBadge } from '@/components/ui/NeoPrimitive'
import { costMetric, dollars, rate, record, records, replayPass, tokenMetric, valueText } from '@/domain/archive'
import { apiGet, fetchBatch, fetchModelCard, type BatchDashboard, type BatchList } from '@/net/artifacts'
import { useResource } from '@/net/useResource'
import { ArchiveLink, ArchivePage, ArchiveTable, ArtifactInspector, FileChoice, Metrics, ReportText } from './Archive'

export function BatchDashboardPage() {
  const id = location.pathname.split('/')[2]
  return id ? <Batch id={decodeURIComponent(id)} /> : <BatchIndex />
}

function BatchIndex() {
  const batches = useResource('/batches', apiGet<BatchList>)
  return <ArchivePage title="Saved batches">
    <LoadState {...batches} label="batches" />
    {batches.data && <ArchiveTable title="Saved batches" columns={['Batch', 'Runs', 'Manifest']}
      empty="No saved batches found." rows={batches.data.batches.map(batch => [
        <ArchiveLink path="/batches" id={batch.batch_id} directory={batch.batch_dir} />,
        valueText(batch.run_count),
        <NeoBadge variant={batch.manifest_exists ? 'success' : 'neutral'}>{batch.manifest_exists ? 'Available' : 'Missing'}</NeoBadge>,
      ])} />}
  </ArchivePage>
}

function Batch({ id }: { id: string }) {
  const path = '/batches/' + encodeURIComponent(id)
  const request = useResource(path, fetchBatch)
  const batch = request.data
  return <ArchivePage title="Batch" id={id}
    actions={batch && <a className="bench-link min-h-10 lg:hidden" href="#files">View files</a>}>
    <LoadState {...request} label="batch" />
    {batch && <div className="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
      <div className="min-w-0 space-y-4">
        {(batch.config.batch_type ?? batch.manifest.batch_type) === 'mixed'
          ? <Components batch={batch} />
          : <BatchResults batch={batch} />}
      </div>
      <div id="files" tabIndex={-1} className="min-w-0 space-y-4">
        {batch.model_cards.length > 0 && <ModelCards path={path} cards={batch.model_cards} />}
        <ArtifactInspector path={path} entries={batch.artifacts} embedded={{
          batch_config: batch.config, batch_manifest: batch.manifest, leaderboard: batch.leaderboard,
          replay_report: batch.replay_report, trace_summary: batch.trace_summary, failure_summary: batch.failure_summary,
        }} />
      </div>
    </div>}
  </ArchivePage>
}

function Components({ batch }: { batch: BatchDashboard }) {
  return <ArchiveTable title="Component batches" columns={['Batch', 'Type']} empty="No component batches recorded."
    rows={records(batch.config.components).map(component => {
      const id = String(component.run_index_jsonl ?? '').split(/[\\/]/).at(-2)
      return [
        id && id !== '.' && id !== '..' ? <ArchiveLink path="/batches" id={id} /> : valueText(component.run_index_jsonl),
        valueText(component.component_type).replaceAll('_', ' '),
      ]
    })} />
}

function BatchResults({ batch }: { batch: BatchDashboard }) {
  const { config, manifest, leaderboard, token_report: tokens, replay_report: replay } = batch
  const type = config.batch_type ?? manifest.batch_type
  const micro = type === 'micro_suite'
  const totals = record(tokens?.totals)
  const rows = records(leaderboard.rankings)
  return <>
    <Metrics items={[
      ['Runs', manifest.run_count], costMetric(batch.cost_report ?? {}),
      ['Type', micro ? 'Micro suite' : type === 'full_game' ? 'Full game' : type],
      tokenMetric(tokens ?? {}),
      ['Prompt tokens', totals.prompt_tokens], ['Completion tokens', totals.completion_tokens],
    ]} />
    {replay && <Metrics items={[
      ['Replay passed', replayPass(replay)], ['State passed', replayPass(replay, 'state')],
      ['Artifacts passed', replayPass(replay, 'artifact')],
    ]} />}
    <ArchiveTable title="Leaderboard" empty="No leaderboard available."
      columns={micro ? ['Model', 'Scenarios', 'Done', 'Finish rate', 'Avg score'] : ['Model', 'Games', 'Seats', 'Seat win rate', 'Avg net (game $)', 'Cost (USD)']}
      rows={rows.map(row => micro ? [
        valueText(row.model_id), valueText(row.scenario_count), valueText(row.completed_count),
        rate(row.completion_rate), valueText(row.average_score),
      ] : [
        valueText(row.model_id), valueText(row.seat_count == null ? null : row.game_count),
        valueText(row.seat_count ?? row.game_count), rate(row.win_rate),
        valueText(row.average_final_net_worth), dollars(row.total_cost),
      ])} />
    {micro && rows.length > 0 && <p className="text-xs text-gray-700">Finish rate counts all scenarios. Average score uses recorded scores only.</p>}
    {!micro && <div className="grid gap-4 md:grid-cols-2">
      <Findings title="Failures" summary={batch.failure_summary} />
      <Findings title="Trace" summary={batch.trace_summary} />
    </div>}
    {!micro && !replay && <p className="text-sm">No replay report available.</p>}
  </>
}

function Findings({ title, summary }: { title: string; summary: Record<string, unknown> | null | undefined }) {
  const counts = record(summary?.by_finding_type ?? summary?.by_type)
  const missing = Array.isArray(summary?.missing_run_ids) ? summary.missing_run_ids.length : 0
  const incomplete = Array.isArray(summary?.incomplete_run_ids) ? summary.incomplete_run_ids.length : 0
  const versions = [summary?.failure_taxonomy_version, summary?.trace_analyzer_version]
  const mixed = versions.includes('mixed')
  const unversioned = versions.some(v => v === 'unavailable' || v === 'unrecorded')
  return <section className="neo-card min-w-0 px-3 py-2">
    <h2 className="text-xs font-black uppercase">{title}</h2>
    {!!(missing || incomplete || mixed || unversioned) && <div className="mt-2 border-l-4 border-neo-yellow bg-neo-yellow/15 px-2 py-1.5 text-xs">
      {missing > 0 && <p>Missing reports <b>{missing}</b></p>}
      {incomplete > 0 && <p>Incomplete runs <b>{incomplete}</b></p>}
      {mixed && <p>Counts combine different analysis versions.</p>}
      {unversioned && <p>Analysis version unavailable.</p>}
    </div>}
    {Object.keys(counts).length ? <dl className="mt-2 divide-y divide-black/10 text-xs">
      {Object.entries(counts).map(([key, n]) => <div key={key} className="flex justify-between gap-2 py-1 font-mono">
        <dt className="wrap-anywhere">{key}</dt><dd className="font-bold">{valueText(n)}</dd>
      </div>)}
    </dl> : <p className="mt-1 text-xs text-gray-600">{!summary ? 'No summary available.'
      : missing || incomplete ? 'No counts in the available reports.' : 'No findings recorded.'}</p>}
  </section>
}

function ModelCards({ path, cards }: { path: string; cards: BatchDashboard['model_cards'] }) {
  const [selected, setSelected] = useState(cards[0].card_id)
  const [markdown, setMarkdown] = useState(false)
  return <section className="neo-card min-w-0 overflow-hidden">
    <FileChoice label="Model card" value={selected} change={setSelected}>
      {cards.map(({ card_id }) => <option key={card_id} value={card_id}>{card_id}</option>)}
    </FileChoice>
    <div className="flex gap-2 border-b-2 border-black bg-neo-bg/70 px-3 pb-3">
      <button className="bench-link min-h-10 px-3" aria-pressed={!markdown} onClick={() => setMarkdown(false)}>JSON</button>
      <button className="bench-link min-h-10 px-3" aria-pressed={markdown} onClick={() => setMarkdown(true)}>Markdown</button>
    </div>
    <div className="min-h-[min(10rem,40dvh)]">
      <ModelCard key={selected} path={path} selected={selected} markdown={markdown} />
    </div>
  </section>
}

function ModelCard({ path, selected, markdown }: { path: string; selected: string; markdown: boolean }) {
  const card = useResource(path + '/model_cards/' + encodeURIComponent(selected), fetchModelCard)
  if (!card.data) return <LoadState {...card} label={selected} />
  return markdown
    ? <ReportText key="md" title="Model card Markdown" text={card.data.markdown ?? 'No Markdown file available.'} />
    : <ReportText key="json" title="Model card JSON" text={JSON.stringify(card.data.json, null, 2)} />
}
