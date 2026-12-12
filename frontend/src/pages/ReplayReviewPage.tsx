import { memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { ReplayView } from '@contracts/replay'
import type { ReviewQueueItem, ReviewSummary, StateSnapshot } from '@/net/contracts'
import { Board } from '@/components/board/Board'
import { useDecisionBundle } from '@/components/panels/useDecisionBundle'
import { LoadState } from '@/components/ui/LoadState'
import { NeoBadge } from '@/components/ui/NeoPrimitive'
import { cn } from '@/components/ui/cn'
import { getPlayerColor } from '@/domain/monopoly/colors'
import { checkpoint, filterSteps, locate, modes, neighbors, selectedDecision, type Mode, type Selection } from '@/domain/replay'
import { addReviewQueueItem, fetchDiff, fetchReplayView, fetchRunSnapshot, saveReviewLabel } from '@/net/artifacts'
import { useResource } from '@/net/useResource'
import { readOnlyCloud } from '@/net/ws'

const tabs = ['Timeline', 'Findings', 'Review', 'Decision', 'Diff'] as const
type Tab = typeof tabs[number]
const button = 'brutal-btn min-h-9 px-3 py-1 text-[11px]'
const toggle = 'min-h-9 border border-black/25 rounded-[2px] text-[10px] font-black uppercase aria-pressed:bg-black aria-pressed:text-white hover:border-black'
const row = 'flex w-full items-center justify-between gap-2 rounded-[2px] border border-black/20 p-2.5 text-left hover:border-black aria-pressed:border-black aria-pressed:bg-neo-yellow/30'
const field = 'w-full border border-black/30 rounded-[2px] bg-white p-2 font-mono text-xs font-normal normal-case'
const heading = 'text-[10px] font-black uppercase tracking-wide'
const reviewerKey = 'monopolybench.reviewer_id'

function storedReviewer() {
  try { return localStorage.getItem(reviewerKey) || 'local_reviewer' }
  catch { return 'local_reviewer' }
}

export function ReplayReviewPage() {
  const id = decodeURIComponent(window.location.pathname.split('/')[2])
  const replay = useResource(id, fetchReplayView)
  return replay.data ? <Replay view={replay.data} /> : (
    <main className="mx-auto max-w-xl p-4">
      <a href="/runs" className="bench-link">All runs</a>
      <LoadState {...replay} label="replay" />
    </main>
  )
}

function Replay({ view }: { view: ReplayView }) {
  const { run_id: id, steps, snapshots, report } = view
  const [{ selection, tab }, navigate] = useState<{ selection: Selection; tab: Tab }>({
    selection: { step: steps[0], snapshot: !steps.length ? snapshots[0] : undefined },
    tab: /\/review\/?$/.test(location.pathname) ? 'Review' : 'Timeline',
  })
  const select = useCallback((selection: Selection, tab?: Tab) => {
    navigate(current => ({ selection, tab: tab ?? current.tab }))
  }, [])
  const [mode, setMode] = useState<Mode>('All')
  const panel = useRef<HTMLDivElement>(null)
  const [queue, setQueue] = useState(view.queue)
  const [summary, setSummary] = useState(view.summary)
  const [reviewer, setReviewer] = useState(storedReviewer)
  const [labeled, setLabeled] = useState(() => new Set(view.labeled_items))
  const [adding, setAdding] = useState(false)
  const pendingQueue = useRef<{ decision: string; id: string } | null>(null)
  const [queueError, setQueueError] = useState('')
  const { step, item, finding } = selection
  const decision = selectedDecision(selection)
  const actor = step?.payload?.player_id ?? step?.actor?.player_id
  const player = item?.player_id ?? finding?.player_id ?? (typeof actor === 'string' ? actor : null)
  const name = selection.snapshot ?? checkpoint(snapshots, step)
  const read = useCallback((key: string, signal: AbortSignal) => fetchRunSnapshot(id, key, signal), [id])
  const snapshot = useResource(name ?? null, read)
  const board = snapshot.data ?? snapshot.previous?.data
  const boardName = snapshot.previous?.key ?? name
  const checkpointOnly = selection.snapshot || (board && board.turn_index !== step?.turn_index)
  const rows = useMemo(() => filterSteps(view, mode), [view, mode])
  const { prev, next, at } = neighbors(rows, step)
  const status = String(report.status ?? 'unverified')
  const space = step?.payload?.space_index ?? step?.payload?.to

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.altKey || e.metaKey || e.ctrlKey || e.shiftKey || e.defaultPrevented) return
      if (e.target instanceof Element && e.target.closest('textarea, input, select, [contenteditable], pre')) return
      const target = e.key === 'ArrowLeft' ? prev : e.key === 'ArrowRight' ? next : undefined
      if (target) {
        e.preventDefault()
        select({ step: target })
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [prev, next, select])

  useEffect(() => {
    if (panel.current) panel.current.scrollTop = 0
  }, [tab, item, mode])

  async function enqueue() {
    if (!decision || adding) return
    setAdding(true)
    setQueueError('')
    try {
      if (pendingQueue.current?.decision !== decision) pendingQueue.current = { decision, id: 'review-' + crypto.randomUUID() }
      const { queue_item } = await addReviewQueueItem(id, {
        queue_item_id: pendingQueue.current.id,
        decision_id: decision, turn_index: step?.turn_index, player_id: player,
        model_id: finding?.model_id, reviewer_id: reviewer, suggested_labels: ['user_selected_decision'],
      })
      pendingQueue.current = null
      setQueue(current => [queue_item, ...current])
      navigate(current => current.selection === selection && current.tab === 'Decision'
        ? { selection: { ...selection, item: queue_item }, tab: 'Review' }
        : current)
    } catch (err) {
      setQueueError(err instanceof Error ? err.message : 'Could not queue this decision.')
    } finally {
      setAdding(false)
    }
  }

  const replayLabel = (
    <div className="max-w-[90%] -rotate-6 text-center">
      <div className="font-mono text-xs font-bold uppercase tracking-widest">Turn {board?.turn_index ?? '–'}</div>
      <h1 className="my-1 text-[clamp(1.8rem,4.5vw,4.5rem)] leading-none font-black uppercase">Replay</h1>
      <div role="status" className="inline-block border-2 border-black bg-neo-yellow px-3 py-1 text-[11px] font-black uppercase shadow-neo-sm">
        {snapshot.loading ? 'Loading checkpoint…' : selection.snapshot ? 'Manual checkpoint'
          : checkpointOnly ? 'Earlier checkpoint' : step ? 'Step #' + step.step_index : 'No event'}
      </div>
    </div>
  )
  return (
    <main className="grid min-h-dvh min-w-0 bg-neo-bg text-xs lg:h-dvh lg:grid-cols-[clamp(14rem,19vw,20rem)_1fr_clamp(23rem,31vw,32rem)] lg:grid-rows-[auto_minmax(0,1fr)]">
      <header className="min-w-0 border-b-2 border-black bg-white p-3 lg:border-r-2 lg:p-4">
        <div className="flex items-center justify-between gap-2">
          <a href="/" className="text-base font-black uppercase">Monopoly<span className="text-neo-pink">Bench</span></a>
          <NeoBadge variant={status === 'passed' ? 'success' : status === 'failed' ? 'error' : 'neutral'}>{status}</NeoBadge>
        </div>
        <a href={'/runs/' + encodeURIComponent(id)} className="mt-1 block truncate font-mono text-[11px] text-gray-600 underline" title={id}>{id}</a>
        <div className="mt-3 grid grid-cols-3 gap-1 text-center">
          <Metric label="Steps" value={steps.length} /><Metric label="Flags" value={view.flagged_steps.length} /><Metric label="Labels" value={summary.label_count} />
        </div>
      </header>

      <section aria-busy={snapshot.loading} className="flex min-w-0 items-center justify-center p-1 sm:p-3 lg:col-start-2 lg:row-span-2 lg:row-start-1">
        {board ? (
          <Board
            className={cn('aspect-square w-full max-w-[min(100%,calc(100dvh-2rem))] p-2 sm:p-3',
              snapshot.loading && 'pointer-events-none opacity-70')}
            label={'Saved board ' + boardName} centerContent={replayLabel}
            spaces={board.board} players={board.players}
            activePlayerId={snapshot.loading ? null : board.active_player_id} phase={board.phase}
            highlightState={{ eventHighlight: typeof space === 'number' && !checkpointOnly && !snapshot.loading ? [space] : null }}
          />
        ) : (
          <div className="grid aspect-square w-full max-w-[min(100%,calc(100dvh-2rem))] place-items-center">
            {name ? <LoadState {...snapshot} label="checkpoint" /> : <p>No saved checkpoint for this event.</p>}
          </div>
        )}
      </section>

      <section className="min-w-0 border-black bg-white lg:col-start-1 lg:row-start-2 lg:overflow-y-auto lg:border-r-2 brutal-scroll">
        <div className="space-y-2 p-3 lg:p-4">
          <div className="flex items-center justify-between">
            <h2 className={heading}>Step through</h2>
            <span className="font-mono text-[11px]">{rows.length.toLocaleString('en-US')} events</span>
          </div>
          <div className="grid grid-cols-4 gap-1 lg:grid-cols-2">
            {modes.map(m => <button key={m} className={toggle} aria-pressed={m === mode} onClick={() => setMode(m)}>{m}</button>)}
          </div>
          <div className="grid grid-cols-2 gap-2 pb-1">
            <button className={button} disabled={!prev} aria-keyshortcuts="ArrowLeft" onClick={() => select({ step: prev })}>Prev</button>
            <button className={cn(button, 'brutal-btn-primary')} disabled={!next} aria-keyshortcuts="ArrowRight" onClick={() => select({ step: next })}>Next</button>
          </div>
          {steps.length > 0 && (
            <form className="flex items-center gap-2" onSubmit={e => {
              e.preventDefault()
              const input = e.currentTarget.elements.namedItem('step') as HTMLInputElement
              const target = steps.find(s => s.step_index === input.valueAsNumber)
              if (target) {
                setMode('All')
                select({ step: target }, 'Timeline')
              } else {
                input.setCustomValidity('There is no recorded event at that step.')
                input.reportValidity()
              }
            }}>
              <label className={cn(heading, 'shrink-0')} htmlFor="step">Step #</label>
              <input key={step?.step_index} className={cn(field, 'min-w-0')} type="number" id="step" name="step"
                min={steps[0].step_index} max={steps.at(-1)?.step_index} required defaultValue={step?.step_index}
                onInput={e => e.currentTarget.setCustomValidity('')} />
              <button className={cn(toggle, 'px-3')}>Jump</button>
            </form>
          )}
          <label className={cn(heading, 'block')}>
            {selection.snapshot ? 'Manual checkpoint' : step?.checkpoint ? 'Linked checkpoint' : 'Turn checkpoint'}
            <select className={cn(field, 'mt-1')} value={name ?? ''} disabled={!snapshots.length}
              onChange={e => select({ ...selection, snapshot: e.target.value || undefined })}>
              {!name && <option value="">No checkpoint</option>}
              <SnapshotOptions names={snapshots} />
            </select>
          </label>
          {selection.snapshot && step && <button className="underline" onClick={() => select({ ...selection, snapshot: undefined })}>Follow selected step</button>}
        </div>
        <div aria-busy={snapshot.loading} className={snapshot.loading ? 'opacity-50' : undefined}>
          <Seats snapshot={board} />
        </div>
      </section>

      <section className="flex min-h-0 min-w-0 flex-col border-t-2 border-black bg-white lg:col-start-3 lg:row-span-2 lg:row-start-1 lg:border-t-0 lg:border-l-2">
        <header className="border-b-2 border-black bg-neo-bg p-3">
          <div className="mb-2 flex items-center justify-between gap-2" aria-live="polite">
            <b className="break-words">{step?.event_type.replaceAll('_', ' ') ?? 'No replay step'}</b>
            <span className="shrink-0 font-mono">#{step?.step_index ?? '–'}</span>
          </div>
          <div className="grid grid-cols-[1.1fr_1.1fr_1fr_1.1fr_.7fr] gap-1">
            {tabs.map(t => <button key={t} className={cn(toggle, 'bg-white')} aria-pressed={tab === t} onClick={() => select(selection, t)}>{t}</button>)}
          </div>
          {queueError && <p role="alert" className="mt-2">{queueError}</p>}
        </header>
        <div ref={panel} className="min-h-0 flex-1 p-3 [overflow-wrap:anywhere] lg:overflow-y-auto brutal-scroll">
          {tab === 'Timeline' && (
            <Page key={mode} rows={rows} anchor={Math.min(at, rows.length - 1)} empty="No events match this filter.">
              {s => <button className={row} aria-pressed={s === step} onClick={() => select({ step: s })}>
                <span><b>{s.event_type.replaceAll('_', ' ')}</b><span className="block font-mono text-[11px] text-gray-600">Turn {s.turn_index ?? '–'} · {s.actor?.player_id ?? 'engine'}</span></span>
                <span className="font-mono">#{s.step_index}</span>
              </button>}
            </Page>
          )}
          {tab === 'Findings' && (
            <Page rows={[...view.failures, ...view.trace]} empty="No trace or failure findings.">
              {f => <button className={row} aria-pressed={f === finding} onClick={() => select(locate({ ...view, queue }, f))}>
                <span><b className="uppercase">{f.finding_type?.replaceAll('_', ' ') ?? 'Finding'}</b>
                  <span className="my-1 block">{f.summary}</span>
                  <span className="font-mono text-[11px]">Turn {f.turn_index ?? '–'} · Seq {f.event_seq ?? f.event_seq_start ?? '–'}</span>
                </span>
                <NeoBadge variant={['high', 'critical', 'error'].includes(f.severity ?? '') ? 'error' : 'neutral'}>
                  {view.failures.includes(f) ? 'Failure' : 'Trace'}
                </NeoBadge>
              </button>}
            </Page>
          )}
          <div hidden={tab !== 'Review'}>
            {readOnlyCloud ? <p className="mb-3 font-bold">Read-only archive</p> : (
              <LabelForm key={item?.queue_item_id ?? 'run'} id={id} reviewer={reviewer} setReviewer={setReviewer}
                item={item} onSaved={result => {
                  setSummary(current => result.label_count >= current.label_count ? result : current)
                  if (item) setLabeled(current => new Set(current).add(item.queue_item_id))
                }} />
            )}
            {tab === 'Review' && <>
              <h2 className={cn(heading, 'my-2')}>Queue ({queue.length}) · {summary.gold_label_count ?? 0} gold labels</h2>
              <Page rows={queue} empty="No queued reviews." anchor={item ? queue.indexOf(item) : 0}>
                {q => <button className={row} aria-pressed={q === item} onClick={() => select(locate(view, q))}>
                  <span><b className="uppercase">{q.reason_for_review?.replaceAll('_', ' ') ?? q.queue_item_id}</b>
                    <span className="block font-mono text-[11px]">Turn {q.turn_index ?? '–'} · {q.player_id ?? '–'} · {labeled.has(q.queue_item_id) ? 'labeled' : q.status ?? 'unreviewed'}</span>
                  </span>
                  <span className="font-mono text-[11px]">{q.queue_item_id}</span>
                </button>}
              </Page>
            </>}
          </div>
          {tab === 'Decision' && <div className="space-y-3">
            {decision && !readOnlyCloud && <button className={cn(button, 'w-full')} onClick={enqueue} disabled={adding}>
              {adding ? 'Adding…' : 'Queue selected decision'}
            </button>}
            <p className="font-bold">{snapshot.data?.players.find(p => p.player_id === player)?.name ?? player ?? 'System'}</p>
            {step && <Json title="Selected event" data={step} />}
            {decision ? <Decision id={id} decision={decision} /> : <p>No decision linked to this event.</p>}
          </div>}
          {tab === 'Diff' && <Diff view={view} />}
        </div>
      </section>
    </main>
  )
}

const SnapshotOptions = memo(({ names }: { names: string[] }) => (
  <>{names.map(name => <option key={name}>{name}</option>)}</>
))

function Seats({ snapshot }: { snapshot?: StateSnapshot }) {
  return (
    <div className="grid grid-cols-2 gap-2 px-3 pb-3 lg:grid-cols-1 lg:px-4">
      {snapshot?.players.map(p => (
        <section key={p.player_id} className="min-w-0 rounded-[2px] border border-black/20 p-2.5">
          <div className="flex items-center gap-2">
            <span className="size-3 shrink-0 rounded-[2px] border border-black" style={{ background: getPlayerColor(p.player_id) }} />
            <b className="truncate uppercase" title={p.name}>{p.name}</b>
          </div>
          <div className="mt-1 flex flex-wrap justify-between gap-1 font-mono text-[11px]">
            <b>${p.cash.toLocaleString('en-US')}</b><span>Pos {p.position}</span>
            <span>{p.bankrupt ? 'Out' : p.in_jail ? 'In jail' : 'Active'}</span>
          </div>
        </section>
      ))}
    </div>
  )
}

function Page<T>({ rows, anchor = 0, empty, children }: {
  rows: T[]; anchor?: number; empty: string; children: (value: T) => ReactNode
}) {
  const size = 30
  const [jump, setJump] = useState<{ anchor: number; start: number }>()
  const list = useRef<HTMLDivElement>(null)
  const start = jump?.anchor === anchor ? jump.start : Math.floor(Math.max(0, anchor) / size) * size
  useEffect(() => {
    const parent = list.current?.parentElement
    if (parent && parent.scrollHeight > parent.clientHeight) {
      parent.scrollTop = 0
    }
  }, [start])
  useEffect(() => {
    const parent = list.current?.parentElement
    const active = list.current?.querySelector('[aria-pressed="true"]')
    if (!parent || !active || parent.scrollHeight <= parent.clientHeight) return
    const { top, bottom } = active.getBoundingClientRect()
    const box = parent.getBoundingClientRect()
    if (top < box.top + 48) parent.scrollBy(0, top - box.top - 48)
    if (bottom > box.bottom) parent.scrollBy(0, bottom - box.bottom + 6)
  }, [anchor])
  if (!rows.length) return <p className="text-gray-600">{empty}</p>
  return (
    <div ref={list} className="space-y-1.5">
      {rows.length > size && (
        <div className="sticky -top-3 z-10 flex items-center justify-between bg-white py-1">
          <button className={toggle + ' px-2 disabled:opacity-50'} disabled={!start} onClick={() => setJump({ anchor, start: start - size })}>Earlier</button>
          <span className="font-mono text-[11px]">{start + 1}–{Math.min(start + size, rows.length)} of {rows.length}</span>
          <button className={toggle + ' px-2 disabled:opacity-50'} disabled={start + size >= rows.length} onClick={() => setJump({ anchor, start: start + size })}>Later</button>
        </div>
      )}
      {rows.slice(start, start + size).map((entry, i) => <div key={start + i}>{children(entry)}</div>)}
    </div>
  )
}

function LabelForm({ id, item, reviewer, setReviewer, onSaved }: {
  id: string; item?: ReviewQueueItem; reviewer: string
  setReviewer: (id: string) => void; onSaved: (summary: ReviewSummary) => void
}) {
  const [labels, setLabels] = useState(item?.suggested_labels?.join(', ') ?? '')
  const [notes, setNotes] = useState('')
  const receipt = useRef<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState('')
  const selected = [...new Set(labels.split(',').map(v => v.trim()).filter(Boolean))]
  async function save() {
    if (saving || !selected.length) return
    setSaving(true)
    setMessage('')
    try {
      receipt.current ??= 'review_label_' + crypto.randomUUID()
      const { summary } = await saveReviewLabel(id, {
        label_id: receipt.current,
        reviewer_id: reviewer.trim(), queue_item_id: item?.queue_item_id,
        selected_labels: selected, notes, evidence_references: item ? [{ queue_item_id: item.queue_item_id }] : [],
      })
      receipt.current = null
      onSaved(summary)
      try { localStorage.setItem(reviewerKey, reviewer.trim()) } catch { /* Storage is optional. */ }
      setNotes('')
      setLabels('')
      setMessage('Review label saved.')
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Could not save. Check the run before retrying.')
    } finally {
      setSaving(false)
    }
  }
  return (
    <details open={Boolean(item)} className="rounded-[2px] border border-black bg-neo-bg p-3">
      <summary className="cursor-pointer font-black uppercase">{item ? 'Label ' + item.queue_item_id + ' · Turn ' + (item.turn_index ?? '–') : 'Label the whole run'}</summary>
      <form className="mt-3 space-y-2" onChange={() => { receipt.current = null; setMessage('') }}
        onSubmit={e => { e.preventDefault(); void save() }}>
        <fieldset disabled={saving} className="space-y-2">
          <label className={cn(heading, 'block')}>Reviewer<input className={field} value={reviewer} required onChange={e => setReviewer(e.target.value)} /></label>
          <label className={cn(heading, 'block')}>Labels, separated by commas<input className={field} value={labels} required onChange={e => setLabels(e.target.value)} /></label>
          <label className={cn(heading, 'block')}>Review notes<textarea className={field} rows={2} value={notes} onChange={e => setNotes(e.target.value)} /></label>
          <button className={cn(button, 'brutal-btn-primary')} disabled={!selected.length || !reviewer.trim()}>{saving ? 'Saving…' : 'Save label'}</button>
        </fieldset>
        {message && <p role="status" className="font-bold">{message}</p>}
      </form>
    </details>
  )
}

function Decision({ id, decision }: { id: string; decision: string }) {
  const { bundle, error, refresh, loading } = useDecisionBundle(id, decision)
  return bundle ? <Json title="Decision bundle" data={bundle} />
    : <LoadState error={error} retry={refresh} loading={loading} label="decision" />
}

function Diff({ view }: { view: ReplayView }) {
  const result = useResource(view.run_id, fetchDiff)
  if (!result.data) return <LoadState {...result} label="replay reports" />
  const { state, artifacts, diff, hashes } = result.data
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-3 gap-1 text-center">
        <Metric label="Aggregate" value={view.report.status} />
        <Metric label="State" value={state?.status ?? view.report.state_status} />
        <Metric label="Artifact" value={artifacts?.status ?? view.report.artifact_status} />
      </div>
      <Json title="Replay diff" data={diff} />
      <Json title="State replay report" data={state} />
      <Json title="Artifact replay report" data={artifacts} />
      <Json title="Aggregate replay report" data={view.report} />
      <Json title="Event hashes" data={hashes} />
    </div>
  )
}

function Json({ title, data }: { title: string; data: unknown }) {
  return (
    <section>
      <h2 className={cn(heading, 'mb-1')}>{title}</h2>
      <pre tabIndex={0} className="max-h-64 overflow-auto rounded-[2px] bg-neo-black p-3 font-mono text-[11px] whitespace-pre-wrap text-white brutal-scroll">
        {JSON.stringify(data, null, 2) ?? 'Missing artifact'}
      </pre>
    </section>
  )
}

function Metric({ label, value }: { label: string; value: unknown }) {
  return <div className="rounded-[2px] border border-black/20 p-1">
    <div className={heading}>{label}</div>
    <b className="font-mono text-sm">{typeof value === 'number' ? value.toLocaleString('en-US') : String(value ?? 'missing')}</b>
  </div>
}
