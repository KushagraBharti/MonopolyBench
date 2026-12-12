import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { useGameStore } from '@/state/store'
import { CopyButton } from '@/components/ui/CopyButton'
import { NeoBadge } from '@/components/ui/NeoPrimitive'
import { cn } from '@/components/ui/cn'
import { getPlayerColor } from '@/domain/monopoly/colors'
import { describeDecision, type AttemptView } from '@/domain/activity'
import { hasFinalAction, isDecisionResolved } from '@/domain/decisionOutcome'
import { fetchDecisionList, type DecisionPage, type DecisionSummary } from '@/net/decisions'
import { useDecisionBundle } from './useDecisionBundle'

// Stable key order avoids noisy diffs between equivalent JSON objects.
function formatJson(value: unknown): string | null {
  if (value == null) return null
  if (typeof value === 'string') return value
  return JSON.stringify(value, (_key, item) =>
    item && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a.localeCompare(b)))
      : item, 2)
}

type DiffLine = { type: 'add' | 'remove' | 'context'; text: string }

function diffLines(leftText: string, rightText: string): DiffLine[] | null {
  const left = leftText.split('\n')
  const right = rightText.split('\n')
  if (left.length * right.length > 200_000) return null
  const width = right.length + 1
  const lengths = new Uint32Array((left.length + 1) * width)
  for (let i = left.length - 1; i >= 0; i--) {
    for (let j = right.length - 1; j >= 0; j--) {
      const cell = i * width + j
      lengths[cell] = left[i] === right[j] ? lengths[cell + width + 1] + 1 : Math.max(lengths[cell + width], lengths[cell + 1])
    }
  }
  const lines: DiffLine[] = []
  let i = 0, j = 0
  while (i < left.length || j < right.length) {
    const cell = i * width + j
    if (left[i] === right[j]) {
      lines.push({ type: 'context', text: left[i++] })
      j++
    } else if (j === right.length || (i < left.length && lengths[cell + width] >= lengths[cell + 1])) {
      lines.push({ type: 'remove', text: left[i++] })
    } else {
      lines.push({ type: 'add', text: right[j++] })
    }
  }
  return lines
}

const ArtifactSection = memo(function ArtifactSection({ title, data }: { title: string; data: unknown }) {
  const value = formatJson(data)
  return <section className="min-w-0 border border-black/15 bg-white rounded-[2px]">
    <header className="flex items-center justify-between gap-2 px-2.5 py-1.5 border-b border-black/10 bg-neo-bg/60">
      <span className="text-[10px] font-black uppercase tracking-wide text-gray-700">{title}</span>
      <CopyButton value={value} label={title} />
    </header>
    <pre className="max-h-[42vh] overflow-auto p-2.5 text-[11px] font-mono whitespace-pre-wrap break-words text-gray-700 leading-relaxed brutal-scroll">
      {value ?? <span className="text-gray-500 italic">Artifact unavailable.</span>}
    </pre>
  </section>
})

const DiffSection = memo(function DiffSection({ title, a, b }: { title: string; a: unknown; b: unknown }) {
  const left = formatJson(a), right = formatJson(b)
  const lines = left !== null && right !== null ? diffLines(left, right) : null
  return <section className="border border-black/15 bg-white rounded-[2px]">
    <div className="px-2 py-1 border-b border-black/10 bg-neo-bg/60 text-[10px] font-black uppercase">{title}</div>
    {left === null && right === null ? <p className="p-2 text-[11px] text-gray-500">Artifact unavailable.</p>
      : !lines ? <>
        {left !== null && right !== null && <p className="p-2 text-[11px] text-gray-600">Large diff. Showing both records in full.</p>}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2 p-2 text-[11px] font-mono">
          {[left, right].map((text, index) => <pre key={index} className="overflow-auto border border-black/10 p-2 bg-gray-50 whitespace-pre-wrap">{text ?? 'Missing'}</pre>)}
        </div>
      </> : <div className="p-2 text-[11px] font-mono whitespace-pre-wrap max-h-60 overflow-auto brutal-scroll">
        {lines.map(({ type, text }, index) => <div key={index} className={cn('flex gap-2',
          type === 'add' ? 'text-green-800' : type === 'remove' ? 'text-red-800' : 'text-gray-600'
        )}>
          <span className="w-4 shrink-0">{type === 'add' ? '+' : type === 'remove' ? '-' : ' '}</span>
          <span className="flex-1 break-words">{text}</span>
        </div>)}
      </div>}
  </section>
})

function AttemptSelect({ label, attempts, value, onChange }: {
  label: string
  attempts: AttemptView[]
  value: AttemptView
  onChange: (index: number) => void
}) {
  return <label className="text-[10px] font-bold uppercase flex flex-wrap items-center gap-1">
    {label}
    <select className="border border-black/20 rounded-[2px] px-1.5 py-1 text-[11px] font-mono bg-white"
      value={value.index} onChange={event => onChange(Number(event.target.value))}>
      {attempts.map(attempt => <option key={attempt.index} value={attempt.index}>{attempt.label}</option>)}
    </select>
  </label>
}

function identity(attempt: AttemptView) {
  return [attempt.label, attempt.requestedModel && `requested ${attempt.requestedModel}`,
    attempt.returnedModel && `returned ${attempt.returnedModel}`,
    attempt.withoutPrivateThought && 'without private thoughts'].filter(Boolean).join(' · ')
}

function parsedCall(attempt?: AttemptView) {
  return attempt?.record.parsed_tool_calls ?? attempt?.record.parsed_tool_call
}

function errors(attempt?: AttemptView) {
  return attempt?.errors.length ? attempt.errors.join('\n') : null
}

function DecisionPanel({ runId, jobId, decisionId, revision }: {
  runId: string
  jobId?: string
  decisionId: string
  revision: number
}) {
  const { bundle, loading, error, refresh } = useDecisionBundle(runId, decisionId, jobId, revision)
  const view = useMemo(() => bundle && describeDecision(bundle, null), [bundle])
  const [selected, setSelected] = useState<number>()
  const [compare, setCompare] = useState(false)
  const [left, setLeft] = useState<number>()
  const [right, setRight] = useState<number>()
  if (error) return <p className="p-3 text-xs text-red-800" role="alert">{error}
    <button type="button" className="ml-2 underline" onClick={refresh}>Try again</button>
  </p>
  if (!bundle || !view) return <p className="p-3 text-xs text-gray-600" role="status">Loading decision…</p>

  const { attempts, retried, defaultActionApplied } = view
  const latest = attempts.at(-1)
  const attempt = attempts.find(a => a.index === selected) ?? latest
  const a = attempts.find(a => a.index === left) ?? attempts[0]
  const b = attempts.find(a => a.index === right) ?? latest
  const comparing = compare && attempts.length > 1 && a && b
  const final = hasFinalAction(bundle)
  return <div className="flex flex-col min-h-0 min-w-0 gap-2 overflow-y-auto lg:overflow-hidden brutal-scroll">
    <header className="border border-black/15 bg-white rounded-[2px]">
      <div className="flex flex-wrap items-center justify-between gap-2 p-2 border-b border-black/10 bg-neo-bg/60">
        <div className="flex flex-wrap items-center gap-1">
          <span className="text-[10px] font-black uppercase break-all">LLM I/O #{decisionId}</span>
          {bundle.summary?.decision_type && <NeoBadge>{bundle.summary.decision_type}</NeoBadge>}
          {retried && <NeoBadge variant="warning">Retry</NeoBadge>}
          {defaultActionApplied && <NeoBadge variant="error" title={view.outcome}>Default action applied</NeoBadge>}
          {!final && <NeoBadge variant="warning">Provisional</NeoBadge>}
          {loading ? <span role="status" className="text-xs">Updating…</span> : !final &&
            <button type="button" className="px-1 text-xs underline" onClick={refresh}>Refresh</button>}
        </div>
        {attempts.length > 1 && attempt && <div className="flex items-center gap-2">
          {!comparing && <AttemptSelect label="Attempt" value={attempt} attempts={attempts} onChange={setSelected} />}
          <button type="button" aria-pressed={Boolean(comparing)} onClick={() => setCompare(!compare)}
            className={cn('brutal-btn text-[10px] min-h-7 px-2 py-1', comparing && 'bg-black text-white')}>Compare</button>
        </div>}
      </div>
      {!comparing && attempt && <dl className="px-2 py-1.5 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5 text-[10px]">
        <dt className="font-bold uppercase text-gray-600">Attempt</dt>
        <dd className="font-mono">{attempt.label}</dd>
        <dt className="font-bold uppercase text-gray-600">Requested model</dt>
        <dd className="font-mono break-all">{attempt.requestedModel ?? 'Not recorded'}</dd>
        <dt className="font-bold uppercase text-gray-600">Returned model</dt>
        <dd className="font-mono break-all">{attempt.returnedModel ?? 'Not reported by the provider'}</dd>
        {defaultActionApplied && <>
          <dt className="font-bold uppercase text-gray-600">Applied action</dt>
          <dd>{view.outcome}</dd>
        </>}
      </dl>}
    </header>
    {comparing ? <div className="space-y-2 lg:flex-1 lg:min-h-0 lg:overflow-y-auto brutal-scroll">
      <div className="flex flex-wrap items-center gap-3 p-2 bg-neo-bg/60">
        <AttemptSelect label="Attempt A" value={a} attempts={attempts} onChange={setLeft} />
        <AttemptSelect label="Attempt B" value={b} attempts={attempts} onChange={setRight} />
        <div className="text-[10px] font-mono text-gray-600 break-words">{identity(a)} vs {identity(b)}</div>
      </div>
      <DiffSection title="Input Payload Diff" a={a.record.user_payload} b={b.record.user_payload} />
      <DiffSection title="Raw Response Diff" a={a.record.response} b={b.record.response} />
      <DiffSection title="Parsed Tool Call Diff" a={parsedCall(a)} b={parsedCall(b)} />
      <DiffSection title="Validation Errors Diff" a={errors(a)} b={errors(b)} />
    </div> : <div key={attempt?.index} className="grid grid-cols-1 lg:flex-1 lg:min-h-0 lg:grid-cols-2 gap-2">
      <div className="space-y-2 lg:min-h-0 lg:overflow-y-auto brutal-scroll">
        <ArtifactSection title="System Prompt" data={attempt?.record.system_prompt} />
        <ArtifactSection title="Input Payload" data={attempt?.record.user_payload} />
        <ArtifactSection title="Tools Schema" data={attempt?.record.tools} />
      </div>
      <div className="space-y-2 lg:min-h-0 lg:overflow-y-auto brutal-scroll">
        <ArtifactSection title="Raw Response" data={attempt?.record.response} />
        <ArtifactSection title="Parsed Tool Call" data={parsedCall(attempt)} />
        <ArtifactSection title="Validation Errors" data={errors(attempt)} />
        <ArtifactSection title="Tool Action" data={attempt?.record.tool_action} />
        {(final || bundle.final_action != null) &&
          <ArtifactSection title={final ? 'Final Action' : 'Provisional Action'} data={bundle.final_action} />}
      </div>
    </div>}
  </div>
}

function DecisionList({ page, selected, onSelect }: {
  page: DecisionPage
  selected?: string | null
  onSelect: (decisionId: string) => void
}) {
  const participants = useGameStore(state => state.runStatus.players)
  const [search, setSearch] = useState('')
  const selectedRow = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    selectedRow.current?.scrollIntoView({ block: 'nearest' })
  }, [selected])

  const names = new Map(participants?.map(player => [player.player_id, player.name]))
  const playerName = (id: string) => names.get(id) ?? id
  const groups = new Map<number | null, DecisionSummary[]>()
  const query = search.trim().toLowerCase()
  let matched = 0
  for (const row of page.decisions) {
    const label = [row.decision_id, row.decision_type, playerName(row.player_id ?? ''), row.turn_index]
    if (query && !label.join(' ').toLowerCase().includes(query)) continue
    matched++
    const turn = row.turn_index ?? null
    if (!groups.has(turn)) groups.set(turn, [])
    groups.get(turn)!.push(row)
  }

  return <>
    <label className="block p-2 border-b border-black/10 bg-neo-bg/60 text-[10px] font-black uppercase tracking-wide">
      Decisions <span role="status" className="float-right font-mono">{matched} of {page.decisions.length} on page</span>
      <input type="search" value={search} aria-label="Search decisions" onChange={event => setSearch(event.target.value)}
        placeholder="Search this page" className="mt-1 min-h-9 w-full border border-black/40 rounded-[2px] px-2 py-1 text-[11px] font-mono font-normal bg-white" />
    </label>
    <div className="flex-1 overflow-y-auto p-2 space-y-2 brutal-scroll">
      {groups.size === 0 && <p className="text-xs text-gray-600">{query ? 'No matching decisions.' : 'No decisions here yet.'}</p>}
      {[...groups.entries()].sort(([a], [b]) => (a ?? Infinity) - (b ?? Infinity)).map(([turn, entries]) =>
        <div key={turn ?? 'unknown'} className="space-y-1">
          <div className="text-[10px] font-bold uppercase text-gray-600">{turn === null ? 'Unknown turn' : `Turn ${turn}`}</div>
          {entries.map(entry => {
            const current = entry.decision_id === selected
            const player = entry.player_id ?? 'unknown'
            return <button type="button" key={entry.decision_id} ref={current ? selectedRow : undefined} aria-pressed={current}
              onClick={() => onSelect(entry.decision_id)}
              className={cn('w-full border rounded-[2px] p-2 text-left hover:border-black/60',
                current ? 'bg-neo-yellow/20 border-yellow-600' : 'bg-white border-black/15')}>
              <span className="flex items-center gap-2">
                <span className="size-2.5 shrink-0 rounded-sm border border-black" style={{ backgroundColor: getPlayerColor(player) }} />
                <span className="text-[10px] font-bold uppercase [overflow-wrap:anywhere]">{playerName(player)}</span>
                <span className="text-[10px] font-mono text-gray-600">#{entry.decision_id.slice(-6)}</span>
              </span>
              <span className="block text-[10px] uppercase font-black mt-1 break-all">{entry.decision_type ?? 'Unknown'}</span>
              {entry.retry_used && <NeoBadge variant="warning">Retry</NeoBadge>}
              {isDecisionResolved(entry) && entry.fallback_used && <NeoBadge variant="error">Default action</NeoBadge>}
            </button>
          })}
        </div>
      )}
    </div>
  </>
}

type PanelProps = { jobId?: string; revision?: number }

function DecisionBrowser({ runId, jobId, revision = 0 }: PanelProps & { runId: string }) {
  const [cursor, setCursor] = useState(0)
  const [result, setResult] = useState<{ cursor: number; page?: DecisionPage; error?: string }>()
  const [reload, setReload] = useState(0)
  const selected = useGameStore(state => state.llmIoSelectedDecisionId)
  const linked = useGameStore(state => state.inspectorFocus?.decisionId)
  const select = useGameStore(state => state.setLlmIoSelectedDecisionId)
  const current = result?.cursor === cursor ? result : null
  const page = current?.page
  const decisionId = linked ?? (page ? selected : null)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    fetchDecisionList(runId, cursor, jobId, signal).then(page => {
      if (signal.aborted) return
      useGameStore.getState().selectDecisionPage(page.decisions)
      setResult({ cursor, page })
    }).catch(error => {
      if (signal.aborted) return
      setResult(previous => ({ cursor, page: previous?.cursor === cursor ? previous.page : undefined,
        error: error instanceof Error ? error.message : 'Could not load decisions.' }))
    })
    return () => controller.abort()
  }, [runId, jobId, cursor, revision, reload])

  const goTo = (offset: number) => {
    select(null)
    setCursor(offset)
  }
  const button = 'border border-black/50 rounded-[2px] px-2 min-h-7 text-[11px] font-bold disabled:opacity-40'
  return <div className="grid grid-cols-1 grid-rows-[minmax(9rem,35%)_minmax(0,1fr)] lg:grid-rows-1 lg:grid-cols-[15rem_minmax(0,1fr)] gap-2 h-full min-h-0">
    <div className="flex flex-col min-h-0 min-w-0 border border-black/15 bg-white rounded-[2px]">
      {!current && <p className="p-2 text-xs text-gray-600" role="status">Loading decisions…</p>}
      {current?.error && <p className="p-2 text-xs text-red-800 break-words" role="alert">
        {current.error} <button type="button" className="underline" onClick={() => setReload(n => n + 1)}>Try again</button>
      </p>}
      {page && <DecisionList page={page} selected={decisionId} onSelect={select} />}
      {(cursor > 0 || page?.next_cursor != null) && <nav className="flex gap-1 p-1 border-t border-black/15 justify-between" aria-label="Decision pages">
        <button type="button" className={button} aria-label="Previous decisions" disabled={!cursor}
          onClick={() => goTo(Math.max(0, cursor - (jobId ? 50 : 300)))}>Previous</button>
        <button type="button" className={button} aria-label="Next decisions" disabled={page?.next_cursor == null}
          onClick={() => goTo(page?.next_cursor ?? cursor)}>Next</button>
      </nav>}
    </div>
    {decisionId ? <DecisionPanel key={decisionId} runId={runId} jobId={jobId} decisionId={decisionId} revision={revision} />
      : page && <p className="m-auto text-sm text-gray-600">Select a decision to inspect.</p>}
  </div>
}

export function LlmIoPanel({ jobId, revision }: PanelProps) {
  const runId = useGameStore(state => state.runStatus.runId)
  if (!runId) return <p className="p-3 text-sm text-gray-600">Start a run to inspect decisions.</p>
  return <DecisionBrowser key={runId} jobId={jobId} runId={runId} revision={revision} />
}
