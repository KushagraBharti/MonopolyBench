import { useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { NeoBadge, NeoButton } from '@/components/ui/NeoPrimitive'
import { cn } from '@/components/ui/cn'
import type { MicroLeaderboard, MicroResult, MicroScenario, MicroScenarioCard } from '@/net/contracts'
import { BatchFailures } from '@/components/panels/BatchFailures'
import { LoadState } from '@/components/ui/LoadState'
import { getApiBaseUrl, readOnlyCloud } from '@/net/ws'
import { useResource } from '@/net/useResource'
import {
  fetchMicroRun,
  fetchMicroCatalog,
  runMicroBatchStream,
  runMicroScenarioStream,
} from '@/net/micro'

type ScenarioCategory = MicroScenario['category']
type RunState = 'idle' | 'running' | 'cancelled'
type ScenarioResponse = {
  status: 'running' | 'complete' | 'error'
  reasoning: string
  output: string
  scoreLabel?: string
}

const emptyResponse: ScenarioResponse = { status: 'running', reasoning: '', output: '' }

function applyDelta(previous: ScenarioResponse, delta: { type: string; text?: string }): ScenarioResponse {
  const { type, text } = delta
  if (!text) return previous
  if (type === 'reasoning_delta') return { ...previous, reasoning: previous.reasoning + text }
  if (type === 'tool_name_delta') return { ...previous, output: previous.output + (previous.output ? '\n' : '') + `tool: ${text}` }
  if (type === 'content_delta' || type === 'tool_arguments_delta' || type === 'raw_delta') {
    return { ...previous, output: previous.output + text }
  }
  return previous
}

const CATEGORY_ORDER: ScenarioCategory[] = [
  'BUY_OR_AUCTION',
  'AUCTION',
  'TRADE_PROPOSE',
  'TRADE_RESPONSE',
  'BUILD_OR_MORTGAGE',
  'LIQUIDATION',
  'JAIL',
  'POST_TURN_STRATEGY',
]

const reasoningOptions = ['low', 'medium', 'high'] as const
const MICRO_PROMPT_CONDITION = 'live_game'

const formatLabel = (value: string): string =>
  value
    .replace(/_/g, ' ')
    .toLowerCase()
    .replace(/\b\w/g, (char) => char.toUpperCase())

const PageLink = ({ href, label, active }: { href: string; label: string; active: boolean }) => (
  <a
    href={href}
    className={cn(
      'inline-flex min-h-8 items-center rounded-[2px] border-[1.5px] border-black px-3 py-1 text-[10px] font-black uppercase transition-all duration-100',
      active ? 'bg-black text-white shadow-none' : 'bg-white text-black shadow-neo-sm hover:-translate-y-px hover:shadow-neo'
    )}
  >
    {label}
  </a>
)

const categoryTone = (category: ScenarioCategory): string => {
  const tones: Record<ScenarioCategory, string> = {
    BUY_OR_AUCTION: 'bg-neo-yellow/25',
    AUCTION: 'bg-neo-orange/20',
    TRADE_PROPOSE: 'bg-neo-cyan/25',
    TRADE_RESPONSE: 'bg-neo-blue/10',
    BUILD_OR_MORTGAGE: 'bg-neo-green/20',
    LIQUIDATION: 'bg-neo-pink/10',
    JAIL: 'bg-neo-purple/10',
    POST_TURN_STRATEGY: 'bg-white',
  }
  return tones[category]
}

function ScenarioText({ scenario, checked = false }: { scenario: MicroScenarioCard; checked?: boolean }) {
  return <span className="min-w-0 flex-1">
    <span className="block text-[11px] font-black uppercase leading-tight">{scenario.title}</span>
    <span className={cn('mt-1 block text-[10px] leading-snug', checked ? 'text-white/70' : 'text-gray-600')}>{scenario.description}</span>
    <span className={cn('mt-1 block font-mono text-[9px]', checked ? 'text-white/55' : 'text-gray-600')}>
      {scenario.difficulty} / {scenario.scoring_mode}
      {scenario.research_metadata && <span className="mt-1 block">{scenario.research_metadata.target_capability.replace(/_/g, ' ')}</span>}
    </span>
  </span>
}

const ScenarioCheckbox = ({
  checked,
  disabled,
  label,
  onChange,
}: {
  checked: boolean
  disabled?: boolean
  label: string
  onChange: () => void
}) => (
  <button
    type="button"
    disabled={disabled}
    onClick={onChange}
    aria-pressed={checked}
    aria-label={label}
    className={cn(
      'grid size-8 shrink-0 place-items-center rounded-[3px] border-2 border-black text-[14px] font-black leading-none transition-all duration-100',
      checked ? 'bg-black text-white' : 'bg-white',
      disabled ? 'cursor-not-allowed opacity-45' : 'hover:-translate-y-px hover:shadow-neo-sm'
    )}
  >
    {checked ? '✓' : ''}
  </button>
)

const FieldLabel = ({ children }: { children: ReactNode }) => (
  <span className="text-[9px] font-black uppercase tracking-[0.18em] text-gray-500">{children}</span>
)

const FieldShell = ({ children }: { children: ReactNode }) => (
  <label className="block min-w-0">{children}</label>
)

const inputClass =
  'mt-1 h-10 w-full min-w-0 rounded-[3px] border-2 border-black bg-white px-3 text-[12px] font-semibold shadow-neo-sm outline-none transition-shadow focus:shadow-neo'

const CollapsibleOutput = ({
  title,
  value,
  expanded,
  onToggle,
}: {
  title: string
  value: string
  expanded: boolean
  onToggle: () => void
}) => (
  <div className="rounded-[8px] border border-black/15 bg-white">
    <button
      type="button"
      onClick={onToggle}
      className="flex w-full items-center justify-between gap-3 border-b border-black/10 px-3 py-2 text-left"
    >
      <span className="text-[10px] font-black uppercase tracking-[0.18em] text-gray-500">{title}</span>
      <span className="text-base font-black leading-none">{expanded ? '↑' : '↓'}</span>
    </button>
    {expanded ? (
      <pre className="max-h-56 overflow-y-auto whitespace-pre-wrap break-words p-3 font-mono text-[11px] leading-relaxed text-gray-700 brutal-scroll">
        {value || 'No text captured yet.'}
      </pre>
    ) : null}
  </div>
)

export const MicroDashboardPage = () => {
  const catalog = useResource(getApiBaseUrl(), fetchMicroCatalog)
  const { loading, data } = catalog
  const suiteIds = data?.suite_ids ?? []
  const [chosenSuite, setSuiteId] = useState('micro-v1')
  const suiteId = suiteIds.includes(chosenSuite) ? chosenSuite : suiteIds[0] ?? 'micro-v1'
  const scenarios = useMemo(() => {
    const cards = data?.scenarios ?? []
    if (!data?.preflight) return cards
    const members = new Set(data.preflight.suites[suiteId])
    return cards.filter(card => members.has(card.scenario_id))
  }, [data, suiteId])
  const blocked = data?.preflight?.blocked
  const eligible = useMemo(() => scenarios.filter(item => !blocked?.[item.scenario_id]), [scenarios, blocked])
  const blockedCount = scenarios.length - eligible.length
  const [expandedCategories, setExpandedCategories] = useState<Set<ScenarioCategory>>(new Set(readOnlyCloud ? CATEGORY_ORDER : CATEGORY_ORDER.slice(0, 3)))
  const [selectedScenarioIds, setSelectedScenarioIds] = useState<Set<string>>(new Set())
  const [modelId, setModelId] = useState('openai/gpt-5.4-mini')
  const [displayName, setDisplayName] = useState('Micro Agent')
  const [reasoningEffort, setReasoningEffort] = useState<(typeof reasoningOptions)[number]>('low')
  const [configExpanded, setConfigExpanded] = useState(true)
  const [reasoningExpanded, setReasoningExpanded] = useState(true)
  const [outputExpanded, setOutputExpanded] = useState(true)
  const [responses, setResponses] = useState<Record<string, ScenarioResponse>>({})
  const [expandedScenarioResponses, setExpandedScenarioResponses] = useState<Record<string, boolean>>({})
  const [batchTotal, setBatchTotal] = useState(0)
  const [streamStatus, setStreamStatus] = useState<string | null>(null)
  const [runState, setRunState] = useState<RunState>('idle')
  const [error, setError] = useState<string | null>(null)
  const [leaderboard, setLeaderboard] = useState<MicroLeaderboard | null>(null)
  const [batchId, setBatchId] = useState<string | null>(null)
  const [latestRun, setLatestRun] = useState<MicroResult | null>(null)
  const streamAbortRef = useRef<AbortController | null>(null)

  useEffect(() => () => streamAbortRef.current?.abort(), [])

  const scenariosByCategory = useMemo(() => {
    const grouped = new Map<ScenarioCategory, MicroScenarioCard[]>()
    for (const scenario of scenarios) {
      const items = grouped.get(scenario.category) ?? []
      items.push(scenario)
      grouped.set(scenario.category, items)
    }
    return grouped
  }, [scenarios])

  const selectedScenarios = useMemo(
    () => eligible.filter((scenario) => selectedScenarioIds.has(scenario.scenario_id)),
    [eligible, selectedScenarioIds]
  )
  const targetCount = selectedScenarios.length || (blockedCount ? 0 : scenarios.length)

  const targetLabel =
    loading
      ? 'Loading suite'
      : selectedScenarios.length === 0
      ? blockedCount ? 'Choose scenarios' : `Full suite (${scenarios.length})`
      : selectedScenarios.length === 1
        ? selectedScenarios[0]?.title ?? 'Selected scenario'
        : `${selectedScenarios.length} selected scenarios`

  const selectedCategoryLabels = CATEGORY_ORDER.filter((category) =>
    (scenariosByCategory.get(category) ?? []).some((scenario) => selectedScenarioIds.has(scenario.scenario_id))
  )

  const isRunning = runState === 'running'

  const setCategorySelected = (category: ScenarioCategory, checked: boolean) => {
    const categoryScenarios = scenariosByCategory.get(category) ?? []
    setSelectedScenarioIds((current) => {
      const next = new Set(current)
      for (const scenario of categoryScenarios) {
        if (checked && !blocked?.[scenario.scenario_id]) {
          next.add(scenario.scenario_id)
        } else {
          next.delete(scenario.scenario_id)
        }
      }
      return next
    })
  }

  const toggleCategoryOpen = (category: ScenarioCategory) => {
    setExpandedCategories((current) => {
      const next = new Set(current)
      if (next.has(category)) {
        next.delete(category)
      } else {
        next.add(category)
      }
      return next
    })
  }

  const toggleScenario = (scenarioId: string) => {
    setSelectedScenarioIds((current) => {
      const next = new Set(current)
      if (next.has(scenarioId)) {
        next.delete(scenarioId)
      } else {
        next.add(scenarioId)
      }
      return next
    })
  }

  const clearOutput = () => {
    setLatestRun(null)
    setLeaderboard(null)
    setBatchId(null)
    setError(null)
    setResponses({})
    setExpandedScenarioResponses({})
    setBatchTotal(0)
    setStreamStatus(null)
    setRunState('idle')
  }

  const handleRun = async () => {
    if (streamAbortRef.current || !targetCount || readOnlyCloud) return
    clearOutput()
    const model = modelId.trim()
    if (!model) { setError('Model ID is required.'); return }
    const controller = new AbortController()
    const { signal } = controller
    streamAbortRef.current = controller
    setRunState('running')

    // A card only exists once the server reports the task. The same record
    // feeds both the card and the aggregate output, including partial streams.
    const update = (id: string, change: (previous: ScenarioResponse) => ScenarioResponse) => {
      if (signal.aborted) return
      setResponses(current => ({ ...current, [id]: change(current[id] ?? emptyResponse) }))
    }
    try {
      if (selectedScenarios.length === 1) {
        const id = selectedScenarios[0].scenario_id
        const { run_id, result } = await runMicroScenarioStream({
          scenario_id: id,
          openrouter_model_id: model,
          name: displayName,
          prompt_condition: MICRO_PROMPT_CONDITION,
          reasoning: { effort: reasoningEffort },
        }, {
          signal,
          onStatus: event => { if (!signal.aborted) setStreamStatus(event.state) },
          onDelta: event => update(id, previous => applyDelta(previous, event)),
        })
        if (signal.aborted) return
        // Older streams may return only the run ID.
        const resolved = result ?? (await fetchMicroRun(run_id, signal)).result
        if (signal.aborted) return
        if (!resolved || resolved.run_id !== run_id || resolved.scenario_id !== id) {
          throw new Error('Missing or mismatched scenario result.')
        }
        setLatestRun(resolved)
        setStreamStatus('complete')
        update(id, previous => ({
          ...previous,
          status: 'complete',
          output: previous.output || JSON.stringify(resolved.outcome.action, null, 2),
          scoreLabel: resolved.score.label,
        }))
        return
      }

      const batch = await runMicroBatchStream({
        suite_id: suiteId,
        openrouter_model_ids: [model],
        prompt_condition: MICRO_PROMPT_CONDITION,
        reasoning: { effort: reasoningEffort },
        scenario_ids: selectedScenarios.length ? selectedScenarios.map(item => item.scenario_id) : null,
      }, {
        signal,
        onStatus: event => {
          if (signal.aborted) return
          setStreamStatus(event.wave_index ? `wave ${event.wave_index}` : event.state)
          if (event.task_count != null) setBatchTotal(event.task_count)
          if (event.batch_id) setBatchId(event.batch_id)
        },
        onScenarioStarted: event => update(event.scenario_id, previous => previous),
        onDelta: event => update(event.scenario_id, previous => applyDelta(previous, event)),
        onScenarioResult: event => update(event.scenario_id, previous => ({
          ...previous,
          status: 'complete',
          output: JSON.stringify(event.action, null, 2),
          scoreLabel: event.score.label,
        })),
        onScenarioError: event => {
          if (event.scenario_id) update(event.scenario_id, previous => ({
            ...previous, status: 'error', output: event.message || 'Scenario failed.',
          }))
        },
      })
      if (signal.aborted) return
      setBatchId(batch.batch_id)
      setStreamStatus('complete')
      setLeaderboard(batch.leaderboard)
    } catch (err) {
      if (!signal.aborted) {
        setStreamStatus(null)
        setError(err instanceof Error ? err.message : 'Micro run failed.')
      }
    } finally {
      if (streamAbortRef.current === controller) {
        streamAbortRef.current = null
        setRunState('idle')
      }
    }
  }

  const handleCancel = () => {
    streamAbortRef.current?.abort()
    streamAbortRef.current = null
    setStreamStatus(null)
    setRunState('cancelled')
  }

  const handleClear = () => {
    setSelectedScenarioIds(new Set())
    clearOutput()
  }

  const responseEntries = Object.entries(responses)
  const batchCompleted = responseEntries.filter(([, response]) => response.status !== 'running').length
  const failed = responseEntries.filter(([, response]) => response.status === 'error')
  const responseText = (field: 'reasoning' | 'output') => responseEntries
    .filter(([, response]) => response[field])
    .map(([id, response]) => batchTotal ? `### ${id}\n${response[field]}` : response[field])
    .join('\n\n')

  const toggleScenarioResponse = (scenarioId: string) => {
    setExpandedScenarioResponses((current) => ({
      ...current,
      [scenarioId]: !current[scenarioId],
    }))
  }

  return (
    <div className="h-screen overflow-y-auto bg-[#f6f4ef] text-black brutal-scroll">
      <div className="bench-backdrop fixed opacity-70" />
      <div className="relative mx-auto flex min-h-screen w-full max-w-[96rem] flex-col px-3 py-3 sm:px-5 lg:px-7">
        <header className="flex flex-col gap-3 rounded-[8px] border-2 border-black bg-white/95 px-4 py-3 shadow-neo md:flex-row md:items-center md:justify-between">
          <div>
            <div className="text-xl font-black uppercase tracking-normal">
              Monopoly<span className="ml-0.5 text-neo-pink">Bench</span>
            </div>
            <div className="mt-1 text-[10px] font-black uppercase tracking-[0.24em] text-gray-500">
              Micro Decision Console
            </div>
          </div>
          <nav className="flex flex-wrap items-center gap-2">
            <PageLink href="/" label={readOnlyCloud ? 'Workspace' : 'Live'} active={false} />
            <PageLink href="/micro" label="Micro" active />
            <PageLink href="/micro/detail" label="Detail" active={false} />
          </nav>
        </header>

        <main className="flex flex-1 flex-col gap-5 py-5">
          {catalog.error && <LoadState {...catalog} label="catalog" />}
          {readOnlyCloud ? <section className="neo-card p-4">
            <h1 className="text-xl font-black uppercase">{loading ? 'Loading catalog…' : `${scenarios.length} scenarios`}</h1>
            <p className="mt-1 text-sm">This catalog is read-only in the cloud. Choose a scenario to inspect its board and legal actions.</p>
          </section> : <section className="mx-auto w-full max-w-[70rem] rounded-[8px] border-2 border-black bg-white/96 p-4 shadow-neo-lg sm:p-5 lg:p-6">
            <div className="flex flex-col gap-5 xl:flex-row xl:items-start">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <div className="text-[10px] font-black uppercase tracking-[0.25em] text-gray-500">Run Config</div>
                    <h1 className="mt-1 text-2xl font-black uppercase leading-tight tracking-normal sm:text-3xl">
                      {targetLabel}
                    </h1>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <NeoBadge variant="warning">{modelId}</NeoBadge>
                    <NeoBadge variant="info">live_game</NeoBadge>
                    <NeoBadge variant="neutral">{reasoningEffort}</NeoBadge>
                    {batchTotal ? <NeoBadge variant="info">{batchCompleted}/{batchTotal}</NeoBadge> : null}
                    {streamStatus ? <NeoBadge variant="warning">{streamStatus}</NeoBadge> : null}
                    <button
                      type="button"
                      onClick={() => setConfigExpanded((current) => !current)}
                      className="grid size-9 place-items-center rounded-[3px] border-2 border-black bg-white text-xl font-black leading-none shadow-neo-sm transition-all duration-100 hover:-translate-y-px hover:shadow-neo"
                      aria-expanded={configExpanded}
                      aria-label="Toggle run configuration"
                    >
                      {configExpanded ? '↑' : '↓'}
                    </button>
                  </div>
                </div>

                {configExpanded ? (
                  <>
                    <div className="mt-5 grid gap-3 md:grid-cols-2 xl:grid-cols-4">
                      <FieldShell>
                        <FieldLabel>Suite</FieldLabel>
                        <select value={suiteId} disabled={isRunning} onChange={event => {
                          handleClear()
                          setSuiteId(event.target.value)
                        }} className={inputClass}>
                          {suiteIds.map((item) => (
                            <option key={item} value={item}>
                              {item}
                            </option>
                          ))}
                        </select>
                      </FieldShell>

                      <FieldShell>
                        <FieldLabel>Reasoning</FieldLabel>
                        <select
                          value={reasoningEffort}
                          disabled={isRunning}
                          onChange={(event) => setReasoningEffort(event.target.value as (typeof reasoningOptions)[number])}
                          className={inputClass}
                        >
                          {reasoningOptions.map((item) => (
                            <option key={item} value={item}>
                              {item}
                            </option>
                          ))}
                        </select>
                      </FieldShell>
                    </div>

                    <div className="mt-3 grid gap-3 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
                      <FieldShell>
                        <FieldLabel>Model ID</FieldLabel>
                        <input
                          value={modelId}
                          disabled={isRunning}
                          onChange={(event) => setModelId(event.target.value)}
                          className={cn(inputClass, 'font-mono')}
                        />
                      </FieldShell>
                      <FieldShell>
                        <FieldLabel>Display Name</FieldLabel>
                        <input value={displayName} disabled={isRunning} onChange={(event) => setDisplayName(event.target.value)} className={inputClass} />
                      </FieldShell>
                    </div>

                    <div className="mt-3 rounded-[6px] border border-black/10 bg-neo-bg/70 px-3 py-2 text-[11px] font-semibold text-gray-600">
                      Prompt mode is fixed to live_game, matching the normal Monopoly LLM prompt path.
                    </div>
                  </>
                ) : null}
              </div>

              <aside className="grid gap-3 xl:w-[18rem]">
                <div className="rounded-[8px] border-2 border-black bg-neo-bg p-3">
                  <div className="grid grid-cols-3 gap-2 text-center">
                    <div>
                      <div className="text-2xl font-black tabular-nums">{loading ? '...' : scenarios.length}</div>
                      <div className="text-[9px] font-black uppercase tracking-[0.14em] text-gray-500">Suite</div>
                    </div>
                    <div>
                      <div className="text-2xl font-black tabular-nums">{loading ? '...' : targetCount}</div>
                      <div className="text-[9px] font-black uppercase tracking-[0.14em] text-gray-500">Target</div>
                    </div>
                    <div>
                      <div className="text-2xl font-black tabular-nums">{selectedCategoryLabels.length || (targetCount ? scenariosByCategory.size : 0)}</div>
                      <div className="text-[9px] font-black uppercase tracking-[0.14em] text-gray-500">Groups</div>
                    </div>
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2">
                  {blockedCount > 0 && (
                    <div className="col-span-2 flex flex-wrap items-center justify-between gap-2 text-xs font-bold">
                      <span>{blockedCount} quarantined</span>
                      <button type="button" className="min-h-9 underline underline-offset-2" disabled={isRunning || !eligible.length}
                        onClick={() => setSelectedScenarioIds(new Set(eligible.map(item => item.scenario_id)))}>
                        Select {eligible.length} eligible
                      </button>
                    </div>
                  )}
                  <NeoButton type="button" className="justify-center text-[11px]" disabled={isRunning || !targetCount} onClick={() => void handleRun()}>
                    {isRunning ? 'Running' : 'Start'}
                  </NeoButton>
                  <NeoButton type="button" variant="ghost" className="justify-center text-[11px]" disabled={!isRunning} onClick={handleCancel}>
                    Cancel
                  </NeoButton>
                  <NeoButton type="button" variant="secondary" className="col-span-2 justify-center text-[11px]" disabled={isRunning} onClick={handleClear}>
                    Clear
                  </NeoButton>
                </div>

                <a
                  href={selectedScenarios.length === 1 ? `/micro/detail?scenario=${encodeURIComponent(selectedScenarios[0].scenario_id)}` : '/micro/detail'}
                  className="rounded-[3px] border-2 border-black bg-white px-3 py-2 text-center text-[11px] font-black uppercase shadow-neo-sm transition-all duration-100 hover:-translate-y-px hover:shadow-neo"
                >
                  Open Detail Inspector
                </a>
              </aside>
            </div>
            {error ? (
              <p role="alert" className="mt-4 max-h-40 overflow-auto rounded-[4px] border-2 border-neo-red bg-neo-pink/10 p-3 text-sm break-words">{error}</p>
            ) : null}
            <BatchFailures leaderboard={leaderboard} />
            {failed.length ? <details className="mt-3 text-sm">
              <summary>{failed.length} failed scenarios</summary>
              {failed.map(([id, response]) => <p key={id}><strong>{id}</strong> {response.output}</p>)}
            </details> : null}
          </section>}

          <section className="grid gap-4 xl:grid-cols-3">
            {CATEGORY_ORDER.map((category) => {
              const categoryScenarios = scenariosByCategory.get(category) ?? []
              const selectedCount = categoryScenarios.filter((scenario) => selectedScenarioIds.has(scenario.scenario_id)).length
              const available = categoryScenarios.filter(item => !blocked?.[item.scenario_id]).length
              const allSelected = available > 0 && selectedCount === available
              const isExpanded = expandedCategories.has(category)
              return (
                <article key={category} className="min-h-[18rem] rounded-[8px] border-2 border-black bg-white/96 p-3 shadow-neo">
                  <div className={cn('rounded-[8px] border-2 border-black p-3', categoryTone(category))}>
                    <div className="flex min-w-0 items-center gap-3">
                      {!readOnlyCloud && <ScenarioCheckbox
                        checked={allSelected}
                        disabled={isRunning || !available}
                        label={`Toggle ${available} eligible ${formatLabel(category)} scenarios`}
                        onChange={() => setCategorySelected(category, !allSelected)}
                      />}
                      <button
                        type="button"
                        aria-expanded={isExpanded}
                        onClick={() => toggleCategoryOpen(category)}
                        className="flex min-h-8 min-w-0 flex-1 items-center justify-between gap-2 text-left"
                      >
                        <span className="truncate text-sm font-black uppercase tracking-normal">{formatLabel(category)}</span>
                        <span className="text-xl font-black leading-none">{isExpanded ? '↑' : '↓'}</span>
                      </button>
                    </div>
                    <div className="mt-2 flex items-center justify-between gap-3 text-[10px] font-black uppercase tracking-[0.16em] text-gray-500">
                      <span>{loading ? 'Loading' : available < categoryScenarios.length ? `${available} of ${categoryScenarios.length} eligible` : `${available} scenarios`}</span>
                      {!readOnlyCloud && <span>{selectedCount} selected</span>}
                    </div>
                  </div>

                  {isExpanded ? (
                    <div className="mt-3 max-h-[18rem] space-y-2 overflow-y-auto pr-1 brutal-scroll">
                      {categoryScenarios.map((scenario) => {
                        const checked = selectedScenarioIds.has(scenario.scenario_id)
                        const reasons = blocked?.[scenario.scenario_id]
                        const response = responses[scenario.scenario_id]
                        const expandedResponse = Boolean(expandedScenarioResponses[scenario.scenario_id])
                        const responseStatus = response?.status === 'running' && !isRunning ? 'interrupted' : response?.status
                        return (
                          <div
                            key={scenario.scenario_id}
                            className={cn(
                              'w-full rounded-[6px] border border-black/15 px-3 py-2 text-left transition-all duration-100',
                              checked ? 'bg-black text-white shadow-neo-sm' : 'bg-white hover:-translate-y-px hover:shadow-neo-sm'
                            )}
                          >
                            {readOnlyCloud || reasons
                              ? <a className="block" href={`/micro/detail?scenario=${encodeURIComponent(scenario.scenario_id)}`}>
                                  <ScenarioText scenario={scenario} />
                                  {reasons && <span className="mt-2 block text-xs font-bold text-red-800">Quarantined · {reasons.join(' ')}</span>}
                                </a>
                              : <button type="button" disabled={isRunning} aria-pressed={checked} aria-label={`Toggle ${scenario.title}`}
                                  onClick={() => toggleScenario(scenario.scenario_id)} className="flex w-full items-start gap-2 text-left">
                                  <span aria-hidden="true" className={cn(
                                    'mt-0.5 grid size-8 shrink-0 place-items-center rounded-[2px] border-[1.5px] bg-white text-[12px] font-black text-black',
                                    checked ? 'border-white' : 'border-black'
                                  )}>{checked ? '✓' : ''}</span>
                                  <ScenarioText scenario={scenario} checked={checked} />
                                </button>}
                            {checked || response ? (
                              <div className={cn("mt-3 border-t pt-2", checked ? "border-white/15" : "border-black/15")}>
                                <div className="flex flex-wrap items-center gap-2">
                                  <button
                                    type="button"
                                    aria-expanded={expandedResponse}
                                    onClick={() => toggleScenarioResponse(scenario.scenario_id)}
                                    className={cn(
                                      'rounded-[3px] border px-2 py-1 text-[9px] font-black uppercase transition-all duration-100',
                                      expandedResponse
                                        ? 'border-white bg-white text-black'
                                        : 'border-white/35 bg-black text-white hover:border-white'
                                    )}
                                  >
                                    {expandedResponse ? 'Hide Response' : 'Show Response'}
                                  </button>
                                  {responseStatus ? (
                                    <NeoBadge variant={responseStatus === 'complete' ? 'success' : 'warning'}>
                                      {responseStatus}
                                    </NeoBadge>
                                  ) : null}
                                  {response?.scoreLabel ? <NeoBadge variant="success">{response.scoreLabel}</NeoBadge> : null}
                                </div>
                                {expandedResponse ? (
                                  <div className="mt-2 grid gap-2">
                                    <div className="rounded-[6px] border border-white/15 bg-white p-2">
                                      <div className="text-[9px] font-black uppercase tracking-[0.16em] text-gray-500">Reasoning</div>
                                      <pre className="mt-1 max-h-40 overflow-y-auto whitespace-pre-wrap break-words font-mono text-[10px] leading-relaxed text-gray-800 brutal-scroll">
                                        {response?.reasoning || (isRunning ? 'Waiting for reasoning…' : 'No reasoning recorded.')}
                                      </pre>
                                    </div>
                                    <div className="rounded-[6px] border border-white/15 bg-white p-2">
                                      <div className="text-[9px] font-black uppercase tracking-[0.16em] text-gray-500">Output</div>
                                      <pre className="mt-1 max-h-40 overflow-y-auto whitespace-pre-wrap break-words font-mono text-[10px] leading-relaxed text-gray-800 brutal-scroll">
                                        {response?.output || (isRunning ? 'Waiting for output…' : 'No output recorded.')}
                                      </pre>
                                    </div>
                                  </div>
                                ) : null}
                              </div>
                            ) : null}
                          </div>
                        )
                      })}
                      {loading ? (
                        <div className="rounded-[8px] border border-dashed border-black/20 bg-neo-bg p-3 text-[11px] text-gray-500">
                          Loading scenarios...
                        </div>
                      ) : !categoryScenarios.length ? (
                        <div className="rounded-[8px] border border-dashed border-black/20 bg-neo-bg p-3 text-[11px] text-gray-500">
                          No scenarios loaded for this category.
                        </div>
                      ) : null}
                    </div>
                  ) : (
                    <div className="mt-3 flex min-h-[12rem] flex-col justify-between rounded-[8px] border border-dashed border-black/20 bg-neo-bg/70 p-3">
                      <div className="text-[12px] font-semibold text-gray-600">
                        {loading ? 'Loading scenarios...' : selectedCount ? `${selectedCount} selected in this category.` : 'Collapsed'}
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {categoryScenarios.slice(0, 5).map((scenario) => (
                          <NeoBadge key={scenario.scenario_id} variant="neutral" className="bg-white">
                            {scenario.difficulty}
                          </NeoBadge>
                        ))}
                      </div>
                    </div>
                  )}
                </article>
              )
            })}
          </section>

          {!readOnlyCloud && <section className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_22rem]">
            <div className="rounded-[8px] border-2 border-black bg-white/96 p-4 shadow-neo">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="text-[10px] font-black uppercase tracking-[0.22em] text-gray-500">Latest Output</div>
                  <div className="mt-1 text-xl font-black uppercase">
                    {latestRun ? 'Single Run' : leaderboard ? 'Batch Leaderboard' : isRunning ? 'Streaming Run' : runState === 'cancelled' ? 'Cancelled Locally' : error ? 'Run failed' : 'Ready'}
                  </div>
                </div>
                {batchId ? <NeoBadge variant="info">{batchId}</NeoBadge> : latestRun ? <NeoBadge variant="success">{latestRun.score.label}</NeoBadge> : null}
              </div>

              {latestRun || isRunning || (!leaderboard && responseEntries.length) ? (
                <div className="mt-4 grid gap-3 md:grid-cols-3">
                  <div className="rounded-[8px] border border-black/10 bg-neo-bg/70 p-3">
                    <div className="text-[9px] font-black uppercase tracking-[0.18em] text-gray-500">Action</div>
                    <div className="mt-1 font-mono text-sm">{latestRun?.outcome.action.action ?? 'n/a'}</div>
                  </div>
                  <div className="rounded-[8px] border border-black/10 bg-white p-3">
                    <div className="text-[9px] font-black uppercase tracking-[0.18em] text-gray-500">Score</div>
                    <div className="mt-1 text-2xl font-black">{latestRun?.score.total ?? 'n/a'}</div>
                  </div>
                  <div className="rounded-[8px] border border-black/10 bg-white p-3">
                    <div className="text-[9px] font-black uppercase tracking-[0.18em] text-gray-500">Latency</div>
                    <div className="mt-1 text-2xl font-black">{latestRun?.outcome.latency_ms == null ? 'n/a' : `${latestRun.outcome.latency_ms} ms`}</div>
                  </div>
                  <div className="rounded-[8px] border border-black/10 bg-white p-3 text-[11px] leading-relaxed text-gray-600 md:col-span-3">
                    {latestRun?.outcome.action.public_message || 'No public message.'}
                  </div>
                  {latestRun?.outcome.action.private_thought ? (
                    <details className="text-sm md:col-span-3">
                      <summary>Private thought</summary>
                      <p className="whitespace-pre-wrap">{latestRun.outcome.action.private_thought}</p>
                    </details>
                  ) : null}
                  <div className="grid gap-3 md:col-span-3">
                    <CollapsibleOutput
                      title="Reasoning"
                      value={reasoningExpanded ? responseText('reasoning') : ''}
                      expanded={reasoningExpanded}
                      onToggle={() => setReasoningExpanded((current) => !current)}
                    />
                    <CollapsibleOutput
                      title="Output"
                      value={outputExpanded ? responseText('output') : ''}
                      expanded={outputExpanded}
                      onToggle={() => setOutputExpanded((current) => !current)}
                    />
                  </div>
                </div>
              ) : leaderboard?.rows.length ? (
                <div className="mt-4 overflow-x-auto brutal-scroll">
                  <table className="w-full min-w-[42rem] border-collapse text-left text-[11px]">
                    <thead>
                      <tr className="border-b-2 border-black">
                        {['Model', 'Cases', 'Avg', 'Retry', 'Invalid', 'Latency'].map((item) => (
                          <th key={item} className="px-2 py-2 font-black uppercase text-gray-500">
                            {item}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {leaderboard.rows.map((row) => (
                        <tr key={row.model} className="border-b border-black/10">
                          <td className="px-2 py-2 font-mono">{row.model}</td>
                          <td className="px-2 py-2">{row.scenario_count}</td>
                          <td className="px-2 py-2 font-black">{row.average_score}</td>
                          <td className="px-2 py-2">{row.retry_rate}</td>
                          <td className="px-2 py-2">{row.invalid_rate}</td>
                          <td className="px-2 py-2">{row.average_latency_ms} ms</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : leaderboard ? <p className="mt-4 text-sm">No completed scenarios to score.</p> : (
                <div className="mt-4 rounded-[8px] border border-dashed border-black/20 bg-neo-bg/70 p-4 text-sm text-gray-600">
                  {blockedCount ? 'Choose eligible scenarios to run. Open a quarantined scenario to inspect its board.' :
                    'Choose scenarios or start the full suite with no selection.'}
                </div>
              )}
            </div>

            <aside className="rounded-[8px] border-2 border-black bg-white/96 p-4 shadow-neo">
              <div className="text-[10px] font-black uppercase tracking-[0.22em] text-gray-500">Selected Categories</div>
              <div className="mt-3 flex flex-wrap gap-2">
                {selectedCategoryLabels.length ? (
                  selectedCategoryLabels.map((category) => (
                    <NeoBadge key={category} variant="info">
                      {formatLabel(category)}
                    </NeoBadge>
                  ))
                ) : (
                  <NeoBadge variant="neutral">{targetCount ? 'Full Suite' : 'None'}</NeoBadge>
                )}
              </div>
            </aside>
          </section>}
        </main>
      </div>
    </div>
  )
}
