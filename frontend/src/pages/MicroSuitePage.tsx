import { useDeferredValue, useMemo, useRef, useState } from 'react'
import { MicroHeader, ModelFields } from './MicroControls'
import { CATEGORY_ORDER, formatLabel, initialModel, MICRO_PROMPT_CONDITION } from './microSetup'
import { LoadState } from '@/components/ui/LoadState'
import { getApiBaseUrl, readOnlyCloud } from '@/net/ws'
import { useResource } from '@/net/useResource'
import { Board } from '@/components/board/Board'
import { PlayerCard } from '@/components/panels/PlayerCard'
import { NeoBadge, NeoButton, NeoCard } from '@/components/ui/NeoPrimitive'
import { cn } from '@/components/ui/cn'
import type { MicroLeaderboard, MicroResult, MicroRunReview, MicroScenario } from '@/net/contracts'
import { BatchFailures } from '@/components/panels/BatchFailures'
import {
  fetchMicroReview,
  fetchMicroScenario,
  fetchMicroScenarios,
  legalActionArgKeys,
  runMicroBatch,
  runMicroScenario,
} from '@/net/micro'

type ScenarioCategory = 'ALL' | MicroScenario['category']

const filters: ScenarioCategory[] = ['ALL', ...CATEGORY_ORDER]

const scenarioHighlightIndices = (
  scenario: MicroScenario | null,
  selectedActionName: string | null
): number[] => {
  if (!scenario) return []
  const actions = scenario.decision_point.legal_actions
  if (selectedActionName) {
    const matching = actions.find((action) => action.action === selectedActionName)
    return matching?.ui_hints?.highlight_space_indices ?? []
  }
  return Array.from(
    new Set(actions.flatMap((action) => action.ui_hints?.highlight_space_indices ?? []))
  )
}

export const MicroSuitePage = () => {
  const catalog = useResource(getApiBaseUrl(), fetchMicroScenarios)
  const [selectedCategory, setSelectedCategory] = useState<ScenarioCategory>('ALL')
  const [search, setSearch] = useState('')
  const deferredSearch = useDeferredValue(search)
  const [chosenScenario, setChosenScenario] = useState(() => new URLSearchParams(window.location.search).get('scenario'))
  const [error, setError] = useState<string | null>(null)
  const [hovered, setHovered] = useState<{ id: string; action: string } | null>(null)
  const [highlight, setHighlight] = useState<{ id: string; index: number | null } | null>(null)
  const [lastRun, setRun] = useState<{ result: MicroResult; review?: MicroRunReview } | null>(null)
  const [eligibleOnly, setEligibleOnly] = useState(false)
  const [active, setActive] = useState<'single' | 'filtered' | 'suite' | null>(null)
  const [batch, setBatch] = useState<{ batch_id: string; leaderboard: MicroLeaderboard } | null>(null)
  const leaderboard = batch?.leaderboard ?? null
  const batchId = batch?.batch_id
  const checks = catalog.data?.preflight
  const blocked = checks?.blocked
  const [setup, setSetup] = useState(initialModel)
  const { modelId, displayName, reasoningEffort } = setup
  const [browsing, setBrowsing] = useState(false)
  const browseButton = useRef<HTMLButtonElement>(null)

  const filteredScenarios = useMemo(() => {
    const query = deferredSearch.trim().toLowerCase()
    const scenarios = catalog.data?.scenarios ?? []
    return scenarios.filter((item) => {
      if (eligibleOnly && blocked?.[item.scenario_id]) return false
      if (selectedCategory !== 'ALL' && item.category !== selectedCategory) return false
      if (!query) return true
      return (
        item.title.toLowerCase().includes(query) ||
        item.description.toLowerCase().includes(query) ||
        item.tags.some((tag) => tag.toLowerCase().includes(query)) ||
        item.research_metadata?.target_capability.toLowerCase().includes(query) ||
        item.research_metadata?.expected_failure_modes.some((mode) => mode.toLowerCase().includes(query))
      )
    })
  }, [deferredSearch, catalog.data, selectedCategory, eligibleOnly, blocked])

  const stale = chosenScenario !== null && catalog.data && !catalog.data.scenarios.some(item => item.scenario_id === chosenScenario)
  const selectedScenarioId = chosenScenario === null
    ? filteredScenarios[0]?.scenario_id ?? null
    : filteredScenarios.find(item => item.scenario_id === chosenScenario)?.scenario_id ?? null

  const chooseScenario = (id: string) => {
    const url = new URL(window.location.href)
    url.hash = ''
    url.searchParams.set('scenario', id)
    window.history.replaceState(window.history.state, '', url)
    setChosenScenario(id)
    if (browsing) {
      setBrowsing(false)
      browseButton.current?.focus()
    }
  }
  const detail = useResource(selectedScenarioId, fetchMicroScenario)
  const scenario = detail.data ?? null
  const scenarioLoading = detail.loading
  const selectedActionName = hovered?.id === selectedScenarioId ? hovered.action : scenario?.decision_point.legal_actions[0]?.action ?? null
  const deedHighlight = highlight?.id === selectedScenarioId ? highlight.index : null
  const setSelectedActionName = (action: string) => scenario && setHovered({ id: scenario.scenario_id, action })
  const setDeedHighlight = (index: number | null) => scenario && setHighlight({ id: scenario.scenario_id, index })
  const run = lastRun && lastRun.result.scenario_id === scenario?.scenario_id ? lastRun.result : null
  const savedReview = useResource(run && !lastRun?.review ? run.run_id : null, fetchMicroReview)
  const review = run ? lastRun?.review ?? savedReview.data : null

  const highlightIndices = useMemo(
    () => scenarioHighlightIndices(scenario, selectedActionName),
    [scenario, selectedActionName]
  )
  const snapshot = scenario?.decision_point.state ?? null
  const focalPlayerId = scenario?.focal_player_id ?? null
  const focalPlayerName =
    snapshot?.players.find((player) => player.player_id === focalPlayerId)?.name ?? focalPlayerId ?? 'Focal player'
  const effort = run?.model.reasoning?.effort
  const attemptErrors = review?.validation_errors ?? []

  const suiteId = scenario?.suite_id ?? 'micro-v1'
  const suite = checks?.suites[suiteId] ?? catalog.data?.scenarios.map(item => item.scenario_id) ?? []
  const unavailable = suite.filter(id => blocked?.[id]).length
  const reasons = scenario && blocked?.[scenario.scenario_id]
  const ready = !readOnlyCloud && !active && !stale && !!catalog.data && !detail.error && !scenarioLoading && search === deferredSearch
  const enabled = {
    single: ready && !!scenario && !reasons,
    filtered: ready && filteredScenarios.length > 0 && !filteredScenarios.some(item => blocked?.[item.scenario_id]),
    suite: ready && suite.length > 0 && !unavailable,
  }

  const launch = async (scope: keyof typeof enabled) => {
    if (!enabled[scope]) return
    const model = modelId.trim()
    if (!model) { setError('Model ID is required.'); return }
    const config = { reasoning: { effort: reasoningEffort }, prompt_condition: MICRO_PROMPT_CONDITION } as const
    setActive(scope)
    setError(null)
    try {
      if (scope === 'single') {
        if (!scenario) return
        setRun(null)
        setRun(await runMicroScenario({
          ...config, scenario_id: scenario.scenario_id, openrouter_model_id: model, name: displayName || null,
        }))
      } else {
        setBatch(null)
        setBatch(await runMicroBatch({
          ...config, suite_id: suiteId, openrouter_model_ids: [model],
          scenario_ids: scope === 'filtered' ? filteredScenarios.map(item => item.scenario_id) : null,
        }))
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Micro run failed.')
    } finally {
      setActive(null)
    }
  }
  return (
    <div className="micro-page min-h-screen bg-neo-bg text-black">
      <div className="bench-backdrop fixed opacity-80" />
      <div className="relative grid min-h-screen grid-cols-1 xl:grid-cols-[22rem_minmax(0,1fr)_22rem] 2xl:grid-cols-[24rem_minmax(0,1fr)_23rem]">
        <aside className="min-w-0 border-b-2 border-black bg-white flex flex-col xl:h-dvh xl:border-b-0 xl:border-r-2">
          <MicroHeader detail />

          <div className="flex-1 overflow-y-auto brutal-scroll p-3 space-y-3">
            {catalog.error && <LoadState {...catalog} label="catalog" />}
            {detail.error && <LoadState {...detail} label="scenario" />}
            {stale && <p role="alert" className="neo-card p-3 text-sm">This scenario is no longer in the catalog. Choose a scenario below.</p>}
            {readOnlyCloud ? <NeoCard className="p-3 text-sm">Read-only cloud catalog. Select a scenario to inspect its board and legal actions.</NeoCard> : <NeoCard className="p-3">
              <ModelFields value={setup} onChange={setSetup} disabled={!!active} />
              <div className="mt-3 space-y-2">
                <div className="rounded-[4px] bg-neo-bg px-3 py-2 text-xs font-bold" role="status">
                  {scenarioLoading ? 'Loading scenario…' : scenario?.title ?? 'Choose a scenario below.'}
                  {reasons && <p className="mt-1 text-red-800">Quarantined · {reasons.join(' ')}</p>}
                </div>
                <NeoButton type="button" className="w-full justify-center text-[11px]"
                  onClick={() => void launch('single')} disabled={!enabled.single}>
                  {active === 'single' ? 'Running scenario…' : 'Run Scenario'}
                </NeoButton>
                <div className="grid grid-cols-2 gap-2">
                  <NeoButton type="button" className="justify-center text-[10px]" variant="secondary"
                    onClick={() => void launch('filtered')} disabled={!enabled.filtered}>
                    {active === 'filtered' ? 'Running…' : `Run filtered · ${filteredScenarios.length}`}
                  </NeoButton>
                  <NeoButton type="button" className="justify-center text-[10px]" variant="secondary"
                    onClick={() => void launch('suite')} disabled={!enabled.suite}>
                    {active === 'suite' ? 'Running…' : `Run suite · ${suite.length}`}
                  </NeoButton>
                </div>
                {!!unavailable && <label className="flex min-h-9 cursor-pointer items-center gap-2 text-xs font-bold">
                  <input type="checkbox" checked={eligibleOnly} onChange={event => setEligibleOnly(event.target.checked)} />
                  Eligible only · {unavailable} quarantined in suite
                </label>}
                {(run || batch) && <div className="flex flex-wrap gap-2" role="status">
                  {run && <a href="#latest-run" className="bench-link flex-1">View result · {run.score.label}</a>}
                  {batch && <a href="#latest-batch" className="bench-link flex-1">View batch</a>}
                </div>}
                {error ? (
                  <p role="alert" className="max-h-40 overflow-auto rounded-[4px] border-2 border-neo-red bg-neo-pink/10 p-3 text-sm break-words">{error}</p>
                ) : null}
              </div>
            </NeoCard>}

            <div className="flex gap-2 xl:hidden">
              <button type="button" ref={browseButton} className="bench-link flex-1 min-h-10" aria-expanded={browsing}
                aria-controls="catalog" onClick={() => setBrowsing(!browsing)}>
                {browsing ? 'Hide catalog' : 'Browse scenarios'}
              </button>
              <a className="bench-link min-h-10" href="#board">Board</a>
              <a className="bench-link min-h-10" href="#actions">Actions</a>
            </div>
            <NeoCard id="catalog" className={cn('p-3 xl:block', !browsing && 'hidden')}>
              <div className="mb-2 flex items-center justify-between gap-2">
                <label htmlFor="micro-search" className="text-xs font-black uppercase tracking-wide">Catalog</label>
                <NeoBadge variant="info">{filteredScenarios.length}</NeoBadge>
              </div>
              <input
                id="micro-search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search scenarios"
                className="micro-search"
              />
              <div className="mt-3 flex flex-wrap gap-2">
                {filters.map((category) => (
                  <button
                    key={category}
                    type="button"
                    aria-pressed={selectedCategory === category}
                    onClick={() => setSelectedCategory(category)}
                    className={cn(
                      'min-h-9 px-2 py-1 text-[10px] font-black uppercase border-[1.5px] border-black rounded-[2px] transition-all duration-100',
                      selectedCategory === category
                        ? 'bg-black text-white shadow-none'
                        : 'bg-white text-black shadow-neo-sm hover:-translate-y-px hover:shadow-neo'
                    )}
                  >
                    {category === 'ALL' ? 'All' : formatLabel(category)}
                  </button>
                ))}
              </div>
              <div className="mt-3 max-h-[28rem] space-y-2 overflow-y-auto px-1 py-1 brutal-scroll">
                {filteredScenarios.map((item) => (
                  <button
                    key={item.scenario_id}
                    type="button"
                    aria-pressed={item.scenario_id === selectedScenarioId}
                    onClick={() => chooseScenario(item.scenario_id)}
                    className={cn(
                      'w-full text-left border-2 border-black rounded-[3px] px-3 py-2 transition-all duration-100',
                      item.scenario_id === selectedScenarioId
                        ? 'bg-neo-yellow/35 shadow-neo'
                        : 'bg-white shadow-neo-sm hover:-translate-y-px hover:shadow-neo'
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11px] font-black uppercase leading-tight">{item.title}</span>
                      <NeoBadge variant={item.category === 'JAIL' ? 'warning' : item.category.startsWith('TRADE') ? 'info' : 'neutral'}>
                        {formatLabel(item.category)}
                      </NeoBadge>
                    </div>
                    <div className="mt-1 text-xs leading-snug text-gray-700">{item.description}</div>
                    {blocked?.[item.scenario_id] && <div className="mt-1 text-xs font-bold text-red-800">Quarantined</div>}
                    {item.research_metadata ? (
                      <div className="mt-1 text-[11px] text-gray-600">
                        {item.research_metadata.target_capability.replace(/_/g, ' ')}
                      </div>
                    ) : null}
                  </button>
                ))}
                {!filteredScenarios.length && (
                  <div className="rounded-[3px] border border-black/15 bg-neo-bg px-3 py-3 text-[11px] text-gray-500">
                    {catalog.loading ? 'Loading catalog…' : 'No scenarios match the current filter.'}
                  </div>
                )}
              </div>
            </NeoCard>
          </div>
        </aside>

        <main id="board" className="min-w-0 p-3 xl:max-h-dvh xl:overflow-y-auto xl:p-4 brutal-scroll">
          <div className="mx-auto flex max-w-[72rem] flex-col gap-3">
            <Board
              label={scenario ? `Fixture board at turn ${scenario.decision_point.turn_index}` : 'Fixture board'}
              spaces={snapshot?.board ?? []}
              players={snapshot?.players ?? []}
              activePlayerId={snapshot?.active_player_id ?? null}
              phase={snapshot?.phase ?? null}
              highlightState={{
                deedHighlight,
                decisionHighlight: highlightIndices,
                eventHighlight: [],
              }}
              className="w-full max-w-[min(52rem,100%,calc(100dvh-7rem))] self-center aspect-square p-1 sm:p-3"
              centerContent={
                <div className="flex w-[53cqw] max-w-[30rem] flex-col items-center gap-[2.6cqw] text-center">
                  {scenario && <div className="border-2 border-black bg-neo-yellow px-[1.5cqw] py-[.5cqw] text-[clamp(10px,1.9cqw,15px)] font-black uppercase tracking-wide shadow-neo-sm">
                    {focalPlayerName} · Turn {scenario.decision_point.turn_index}
                  </div>}
                  <h1 className="-rotate-3 border-2 border-black bg-white px-[2.3cqw] py-[3cqw] text-[clamp(12px,3.4cqw,27px)] font-black uppercase leading-[1.08] text-balance shadow-neo">
                    {scenario?.title ?? (scenarioLoading || catalog.loading ? 'Loading scenario…' : 'Choose a scenario')}
                  </h1>
                  {run && <NeoBadge variant="success">{formatLabel(run.outcome.action.action)} · {run.score.label}</NeoBadge>}
                </div>
              }
            />

            <div className="grid grid-cols-[repeat(auto-fit,minmax(8.5rem,1fr))] gap-3">
              {snapshot?.players.map(player => {
                const focal = player.player_id === focalPlayerId
                return <PlayerCard key={player.player_id} player={player} snapshot={snapshot}
                  modelId={focal && !readOnlyCloud ? run?.model.openrouter_model_id ?? modelId : 'fixture player'}
                  latestThought={focal ? run?.outcome.action.private_thought : null}
                  deedHighlight={deedHighlight} setDeedHighlight={setDeedHighlight} />
              })}
            </div>
          </div>
        </main>

        <aside className="min-w-0 border-t-2 border-black bg-white p-3 xl:h-dvh xl:overflow-y-auto xl:border-l-2 xl:border-t-0 xl:p-4 space-y-3 brutal-scroll">
          <NeoCard className="p-3 bg-white">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-xs font-black uppercase tracking-wide">Scenario Brief</div>
              {scenario ? <NeoBadge variant="info">{scenario.decision_point.decision_type}</NeoBadge> : null}
            </div>
            <div className="mt-2 text-[12px] leading-relaxed text-gray-700">
              {scenario?.description ?? (scenarioLoading ? 'Loading scenario…' : 'Select a matching scenario from the catalog.')}
            </div>
            {scenario ? (
              <>
                <div className="mt-3 flex flex-wrap gap-1.5">
                  {scenario.tags.map((tag) => (
                    <NeoBadge key={tag} variant="neutral" className="bg-neo-bg">
                      {tag}
                    </NeoBadge>
                  ))}
                </div>
                {scenario.research_metadata && (
                  <details className="mt-3 border-t border-black/15 pt-2 text-xs">
                    <summary className="cursor-pointer py-1 font-bold">Research metadata</summary>
                    <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-2">
                      <dt>Capability</dt><dd>{formatLabel(scenario.research_metadata.target_capability)}</dd>
                      <dt>Priority</dt><dd>{scenario.research_metadata.review_priority}</dd>
                      <dt>Visibility</dt><dd className="font-mono">{scenario.research_metadata.visibility}</dd>
                    </dl>
                  </details>
                )}
              </>
            ) : null}
          </NeoCard>

          <NeoCard id="actions" className="scroll-mt-3 p-3">
            <div className="text-xs font-black uppercase tracking-wide">Legal Actions</div>
            <div className="mt-3 space-y-2">
              {(scenario?.decision_point.legal_actions ?? []).map((action) => {
                const argKeys = legalActionArgKeys(action)
                const isSelected = selectedActionName === action.action
                return (
                  <button
                    key={action.action}
                    type="button"
                    aria-pressed={isSelected}
                    onMouseEnter={() => setSelectedActionName(action.action)}
                    onFocus={() => setSelectedActionName(action.action)}
                    onClick={() => setSelectedActionName(action.action)}
                    className={cn(
                      'w-full rounded-[3px] border-2 border-black px-3 py-2 text-left transition-all duration-100',
                      isSelected ? 'bg-neo-cyan/25 shadow-neo' : 'bg-white shadow-neo-sm hover:-translate-y-px hover:shadow-neo'
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11px] font-black uppercase">{formatLabel(action.action)}</span>
                      <NeoBadge variant={argKeys.length ? 'info' : 'neutral'}>
                        {argKeys.length ? `${argKeys.length} args` : 'No args'}
                      </NeoBadge>
                    </div>
                    {argKeys.length > 0 && <div className="mt-1 flex flex-wrap gap-1">
                      {argKeys.map((key) => (
                        <span key={key} className="text-[10px] font-mono border border-black/15 bg-neo-bg px-1.5 py-px rounded-[2px]">
                          {formatLabel(key)}
                        </span>
                      ))}
                    </div>}
                  </button>
                )
              })}
            </div>
          </NeoCard>

          {!readOnlyCloud && <><NeoCard id="latest-run" className="scroll-mt-3 p-3">
            <div className="flex items-center justify-between gap-2">
              <div className="text-[10px] font-black uppercase tracking-[0.2em] text-gray-500">Latest Result</div>
              {typeof effort === 'string' ? (
                <NeoBadge variant="warning">{effort}</NeoBadge>
              ) : null}
            </div>
            {run ? (
              <div className="mt-3 space-y-3 text-[11px]">
                <div className="rounded-[3px] border border-black/10 bg-neo-bg/70 p-2.5 space-y-1">
                  <div className="flex justify-between gap-2">
                    <span className="shrink-0 font-bold text-gray-600">Run Id</span>
                    <span className="text-right font-mono text-[11px]">{run.run_id}</span>
                  </div>
                  <div className="flex justify-between gap-2">
                    <span className="shrink-0 font-bold text-gray-600">Model</span>
                    <span className="font-mono text-right">{run.model.openrouter_model_id}</span>
                  </div>
                  <div className="flex justify-between gap-2">
                    <span className="shrink-0 font-bold text-gray-600">Prompt</span>
                    <span className="font-mono text-right">{run.prompt_condition}</span>
                  </div>
                  <div className="flex justify-between gap-2">
                    <span className="shrink-0 font-bold text-gray-600">Action</span>
                    <span className="font-mono">{run.outcome.action.action ?? 'n/a'}</span>
                  </div>
                  <div className="flex justify-between gap-2">
                    <span className="shrink-0 font-bold text-gray-600">Latency</span>
                    <span className="font-mono">{run.outcome.latency_ms == null ? 'n/a' : `${run.outcome.latency_ms} ms`}</span>
                  </div>
                  <div className="flex justify-between gap-2">
                    <span className="shrink-0 font-bold text-gray-600">Score</span>
                    <span className="font-mono">
                      {run.score.total}{' '}
                      {run.score.label}
                    </span>
                  </div>
                </div>

                <div>
                  <NeoBadge variant={run.outcome.retry_used ? 'warning' : 'success'}>
                    {run.outcome.retry_used ? 'Retry Used' : 'First Pass'}
                  </NeoBadge>
                </div>

                <div>
                  <div className="text-[9px] font-black uppercase tracking-[0.2em] text-gray-500">Public Message</div>
                  <div className="mt-1 rounded-[3px] border border-black/10 bg-white p-2.5 leading-relaxed text-gray-700">
                    {run.outcome.action.public_message || <span className="text-gray-400 italic">No public message.</span>}
                  </div>
                </div>

                <div>
                  <div className="text-[9px] font-black uppercase tracking-[0.2em] text-gray-500">Private Thought</div>
                  <div className="mt-1 rounded-[3px] border border-black/10 bg-neo-bg/70 p-2.5 leading-relaxed text-gray-700">
                    {run.outcome.action.private_thought || <span className="text-gray-400 italic">No private thought.</span>}
                  </div>
                </div>

                {attemptErrors.length ? (
                  <div>
                    <div className="text-[9px] font-black uppercase tracking-[0.2em] text-gray-500">Validation Notes</div>
                    <div className="mt-1 space-y-1">
                      {attemptErrors.map((entry, index) => (
                        <div key={`${entry}-${index}`} className="rounded-[3px] border border-neo-pink/40 bg-neo-pink/8 px-2.5 py-2 text-[10px] text-gray-700">
                          {entry}
                        </div>
                      ))}
                    </div>
                  </div>
                ) : null}

                {run.score.breakdown.length ? (
                  <div>
                    <div className="text-[9px] font-black uppercase tracking-[0.2em] text-gray-500">Score Breakdown</div>
                    <div className="mt-1 space-y-1">
                      {run.score.breakdown.map((entry) => (
                        <div key={entry.criterion_id} className="rounded-[3px] border border-black/10 bg-white px-2.5 py-2">
                          <div className="flex justify-between gap-2 font-mono text-[10px]">
                            <span>{entry.criterion_id}</span>
                            <span>{entry.points}/{entry.max_points}</span>
                          </div>
                          <div className="mt-1 text-[10px] leading-snug text-gray-600">{entry.message}</div>
                        </div>
                      ))}
                    </div>
                  </div>
                ) : null}

                <LoadState {...savedReview} label="saved review" />
                {review ? (
                  <div>
                    <div className="text-[9px] font-black uppercase tracking-[0.2em] text-gray-500">Artifacts</div>
                    <div className="mt-1 rounded-[3px] border border-black/10 bg-neo-bg/70 p-2.5 space-y-1 font-mono text-[10px] text-gray-700">
                      <div>result: {review.result_path}</div>
                      <div>summary: {review.summary_path}</div>
                      <div>prompts: {review.prompt_count}</div>
                    </div>
                  </div>
                ) : null}
              </div>
            ) : (
              <div className="mt-3 rounded-[3px] border border-dashed border-black/20 bg-neo-bg/60 p-3 text-[11px] text-gray-500 leading-relaxed">
                Run the selected scenario to capture the chosen action, retry behavior, and prompt-attempt outcome.
              </div>
            )}
          </NeoCard>

          <NeoCard id="latest-batch" className="scroll-mt-3 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-xs font-black uppercase tracking-wide">Batch Leaderboard</div>
              {batchId ? <NeoBadge variant="info">{batchId}</NeoBadge> : null}
            </div>
            <BatchFailures leaderboard={leaderboard} />
            {leaderboard?.rows.length ? (
              <div className="mt-3 space-y-2">
                {leaderboard.rows.map((row) => (
                  <div key={row.model} className="rounded-[3px] border border-black/10 bg-neo-bg/70 p-2.5 text-[11px]">
                    <div className="flex justify-between gap-2 font-mono">
                      <span className="truncate">{row.model}</span>
                      <span>{row.average_score}</span>
                    </div>
                    <div className="mt-1 grid grid-cols-4 gap-1 text-[9px] uppercase text-gray-500">
                      <span>{row.scenario_count} cases</span>
                      <span>retry {row.retry_rate}</span>
                      <span>bad {row.invalid_rate}</span>
                    </div>
                    <div className="mt-2 flex flex-wrap gap-1">
                      {Object.entries(row.category_scores).map(([category, score]) => (
                        <NeoBadge key={category} variant="neutral" className="bg-white">
                          {formatLabel(category)} {score}
                        </NeoBadge>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            ) : leaderboard ? null : (
              <div className="mt-3 rounded-[3px] border border-dashed border-black/20 bg-neo-bg/60 p-3 text-[11px] text-gray-500 leading-relaxed">
                Run a category or suite batch to compare model scores by category.
              </div>
            )}
          </NeoCard></>}
        </aside>
      </div>
    </div>
  )
}
