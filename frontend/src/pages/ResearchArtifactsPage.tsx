import { useState } from 'react'
import { LoadState } from '@/components/ui/LoadState'
import { dollars, rate, records, scenarioResults, valueText } from '@/domain/archive'
import {
  apiGet, type CampaignDetail, type CampaignListItem, type MicroResearchReportDetail,
  type MicroResearchReportListItem, type ResearchArtifactEntry,
} from '@/net/artifacts'
import { useResource } from '@/net/useResource'
import { readOnlyCloud } from '@/net/ws'
import { ArchiveLink, ArchivePage, ArchiveTable, ArtifactInspector, Filter, Metrics } from './Archive'

const reportsPath = '/micro/research-reports'

export function ResearchArtifactsPage() {
  const [, , kind, id] = location.pathname.split('/')
  if (id && (kind === 'campaigns' || kind === 'micro')) {
    if (kind === 'campaigns' && readOnlyCloud) return <ArchivePage title="Campaign research"><CloudCampaigns /></ArchivePage>
    return <Report campaign={kind === 'campaigns'} id={decodeURIComponent(id)} />
  }
  return <ResearchIndex />
}

function CloudCampaigns() {
  return <p className="text-sm">Saved campaign reports are available on the local server. <a className="underline" href="/campaigns">View live campaigns</a></p>
}

function ResearchIndex() {
  // The cloud campaigns route belongs to the live operator console.
  const campaigns = useResource(readOnlyCloud ? null : '/campaigns', apiGet<{ campaigns: CampaignListItem[] }>)
  const reports = useResource(reportsPath, apiGet<{ reports: MicroResearchReportListItem[] }>)
  return <ArchivePage title="Research">
    {readOnlyCloud && <CloudCampaigns />}
    <LoadState {...campaigns} label="campaigns" />
    {campaigns.data && <ArchiveTable title="Long campaigns" columns={['Campaign', 'Status', 'Runs', 'Done']}
      empty="No saved campaigns found." rows={campaigns.data.campaigns.map(item => [
        <ArchiveLink path="/research/campaigns" id={item.campaign_id} directory={item.campaign_dir} />,
        valueText(item.execution_status).replaceAll('_', ' '), valueText(item.run_count), valueText(item.completed_run_count),
      ])} />}
    <LoadState {...reports} label="micro reports" />
    {reports.data && <ArchiveTable title="Micro reports" columns={['Report', 'Suite', 'Scenarios', 'Reported results', 'Labels']}
      empty="No saved micro reports found." rows={reports.data.reports.map(item => [
        <ArchiveLink path="/research/micro" id={item.report_id} directory={item.report_dir} />,
        valueText(item.suite_id ?? item.suite_family), valueText(item.scenario_count),
        valueText(item.joined_result_count), valueText(item.human_label_count),
      ])} />}
  </ArchivePage>
}

function Report({ campaign, id }: { campaign: boolean; id: string }) {
  const path = (campaign ? '/campaigns' : reportsPath) + '/' + encodeURIComponent(id)
  const request = useResource(path, apiGet<CampaignDetail | MicroResearchReportDetail>)
  const files = useResource(path + '/artifacts', apiGet<{ artifacts: ResearchArtifactEntry[] }>)
  const data = request.data
  // The detail response already holds the main JSON files under their original keys,
  // except for these two shortened campaign fields.
  const embedded = data && 'manifest' in data
    ? { ...data, campaign_manifest: data.manifest, campaign_config: data.config } : data
  return <ArchivePage title={campaign ? 'Campaign research' : 'Micro research'} id={id}
    actions={files.data && !request.loading && <a href="#artifacts" className="bench-link min-h-10 lg:hidden">View files</a>}>
    <LoadState {...request} label="report" />
    <div className="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
      {data && ('manifest' in data ? <Campaign detail={data} /> : <MicroReport detail={data} />)}
      <LoadState {...files} label="artifact list" />
      {files.data && !request.loading && <ArtifactInspector path={path} entries={files.data.artifacts} embedded={embedded} openFirst />}
    </div>
  </ArchivePage>
}

function Campaign({ detail }: { detail: CampaignDetail }) {
  const { manifest, leaderboard } = detail
  return <div className="min-w-0 space-y-4">
    <Metrics items={[
      ['Runs', manifest.run_count], ['Completed', manifest.completed_run_count], ['Failed', manifest.failed_run_count],
      ['Skipped', manifest.skipped_run_count], ['Budget (USD)', dollars(manifest.cost_budget)],
      ['Runnable', manifest.runnable_with_long_runner_count ?? manifest.runnable_with_current_batch_runner_count],
    ]} />
    {typeof manifest.execution_status === 'string' && <p className="text-sm">Status <b>{manifest.execution_status.replaceAll('_', ' ')}</b></p>}
    <ArchiveTable title="Leaderboard" bounded columns={['Actor', 'Games', 'Win rate', 'Avg net (game $)', 'Avg rank']}
      empty={manifest.planning_only ? 'This plan has no game results.' : 'No leaderboard recorded.'} rows={records(leaderboard.rows).map(row => [
        valueText(row.actor_id), valueText(row.game_count), rate(row.win_rate),
        valueText(row.average_final_net_worth), valueText(row.average_final_rank),
      ])} />
  </div>
}

function MicroReport({ detail }: { detail: MicroResearchReportDetail }) {
  const { micro_report: report, result_join: join, label_summary: labels } = detail
  const { rows, count } = scenarioResults(report, join)
  const reported = report.joined_result_count ?? join.joined_result_count
  const staticOnly = !Array.isArray(join.scenario_rows) && !rows.some(row => 'result_count' in row)
  const [query, setQuery] = useState('')
  const search = query.trim().toLowerCase()
  const visible = rows.filter(row => valueText(row.scenario_id).toLowerCase().includes(search))
  return <div className="min-w-0 space-y-4">
    <Metrics items={[
      ['Suite', report.suite_id ?? report.suite_family], ['Scenarios', report.scenario_count], ['Categories', report.category_count],
      [count == null ? 'Reported results' : 'Scenario results', count ?? reported], ['Labels', labels.label_count ?? report.human_label_count],
      ['Review tasks', report.human_review_task_count],
    ]} />
    {count != null && reported != null && reported !== count &&
      <p className="border-l-4 border-neo-yellow bg-white p-2 text-xs">The report lists {valueText(reported)} results. The scenarios below account for {valueText(count)}.</p>}
    <ArchiveTable title="Scenarios" bounded total={rows.length} tools={<Filter label="Filter by scenario" value={query} change={setQuery} />}
      empty={search ? 'No matching scenarios.' : 'No scenarios recorded.'}
      columns={staticOnly ? ['Scenario', 'Category', 'Difficulty'] : ['Scenario', 'Results', 'Models', 'Avg score', 'Fallback rate']}
      rows={visible.map(row => staticOnly
        ? [valueText(row.scenario_id), valueText(row.category), valueText(row.difficulty)]
        : [valueText(row.scenario_id), valueText(row.result_count), valueText(row.model_count), valueText(row.average_score), rate(row.fallback_rate)])} />
  </div>
}
