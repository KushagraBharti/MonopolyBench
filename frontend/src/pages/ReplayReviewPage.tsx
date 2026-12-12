import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { ReplayView } from '@contracts/replay'
import type { ReviewLabel, ReviewQueueItem, ReviewSummary, StateSnapshot } from '@/net/contracts'
import { Board } from '@/components/board/Board'
import { useDecisionBundle } from '@/components/panels/useDecisionBundle'
import { LoadState } from '@/components/ui/LoadState'
import { NeoBadge } from '@/components/ui/NeoPrimitive'
import { cn } from '@/components/ui/cn'
import { getPlayerColor } from '@/domain/monopoly/colors'
import { getSpaceName, getSpaceNameByKey } from '@/domain/monopoly/constants'
import { ReplayTransport } from './ReplayTransport'
import './replay.css'
import { describeDecision, formatMoney, formatTradeBundle, humanize } from '@/domain/activity'
import { checkpoint, filterSteps, locate, modes, neighbors, requestFor, reviewOrder, selectedDecision, type Step, type Mode, type Selection } from '@/domain/replay'
import { addReviewQueueItem, fetchDiff, fetchReplayView, fetchReviewLabels, fetchRunSnapshot, saveReviewLabel } from '@/net/artifacts'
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

/** Reuse the same ID after a lost response, even if the reviewer edited
 * and restored the form. A confirmed submission ends that retry. */
function useReviewReceipt(prefix: string) {
  const pending = useRef(new Map<string, string>())
  return (body: object) => {
    const key = JSON.stringify(body)
    const id = pending.current.get(key) ?? prefix + crypto.randomUUID()
    pending.current.set(key, id)
    return { id, confirm: () => pending.current.delete(key) }
  }
}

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

function eventDetail(step: Step) {
  const p = step.payload ?? {}
  if (typeof p.d1 === 'number' && typeof p.d2 === 'number') return p.d1 + ' + ' + p.d2
  if (p.offer && p.request) return [p.offer, p.request].map(b => formatTradeBundle(b, getSpaceNameByKey)).join(' ⇄ ')
  const space = p.space_index ?? p.to
  const place = typeof space === 'number' ? getSpaceName(space)
    : typeof p.property_space === 'string' ? getSpaceNameByKey(p.property_space) : null
  const amount = p.winning_bid ?? p.bid_amount ?? p.amount ?? p.price
  const money = typeof p.delta === 'number' ? formatMoney(p.delta, true) : typeof amount === 'number' ? formatMoney(amount) : null
  const parties = p.from_player_id && p.to_player_id ? String(p.from_player_id) + ' → ' + String(p.to_player_id) : null
  const reason = p.decision_type ?? p.reason
  return [place, money, parties, typeof reason === 'string' && humanize(reason)].filter(Boolean).join(' · ')
}

function checkpointReader(id: string, recordedId: string) {
  // Consecutive steps often revisit the same immutable checkpoint.
  const recent = new Map<string, StateSnapshot>()
  return async (key: string, signal: AbortSignal) => {
    const saved = recent.get(key)
    if (saved) return saved
    const data = await fetchRunSnapshot(id, key, signal, recordedId)
    if (!signal.aborted) {
      if (recent.size === 24) recent.delete(recent.keys().next().value!)
      recent.set(key, data)
    }
    return data
  }
}

function Replay({ view }: { view: ReplayView }) {
  const { run_id: id, steps, snapshots, report } = view
  const [{ selection, tab, missingItem }, navigate] = useState<{ selection: Selection; tab: Tab; missingItem?: string }>(() => {
    const key = new URLSearchParams(location.search).get('review')
    const row = view.queue.find(q => q.queue_item_id === key)
    return {
      selection: row ? locate(view, row) : { step: steps[0], snapshot: !steps.length ? snapshots[0] : undefined },
      tab: key || /\/review\/?$/.test(location.pathname) ? 'Review' : 'Timeline',
      missingItem: key && !row ? key : undefined,
    }
  })
  const [speed, setSpeed] = useState(2)
  const [playing, setPlaying] = useState(false)
  const select = useCallback((selection: Selection, tab?: Tab) => {
    setPlaying(false)
    navigate(current => ({ selection, tab: tab ?? current.tab }))
  }, [])
  const [mode, setMode] = useState<Mode>('All')
  const [expanded, setExpanded] = useState(false)
  const panel = useRef<HTMLDivElement>(null)
  const [queue, setQueue] = useState(() => reviewOrder(view.queue))
  const [summary, setSummary] = useState(view.summary)
  const [reviewer, setReviewer] = useState(storedReviewer)
  const prior = useResource(view.summary.label_count > 0 ? id : null, fetchReviewLabels)
  const [saved, setSaved] = useState<ReviewLabel[]>([])
  const labels = useMemo(() => {
    const reviews = [...(prior.data ?? []), ...saved]
    return [...new Map(reviews.map(review => [review.label_id, review])).values()].reverse()
  }, [prior.data, saved])
  const labeled = useMemo(() => new Set([...(view.labeled_items ?? []), ...labels.map(l => l.queue_item_id)]), [view, labels])
  const unlinked = useMemo(() => {
    if (!labels.length) return []
    const ids = new Set(queue.map(q => q.queue_item_id))
    return labels.filter(l => l.queue_item_id && !ids.has(l.queue_item_id))
  }, [labels, queue])
  const [adding, setAdding] = useState(false)
  const queueReceipt = useReviewReceipt('review-')
  const [queueError, setQueueError] = useState('')
  const { step, item, finding } = selection
  const request = requestFor(view, step)
  const decision = selectedDecision(selection, request)
  const queued = decision && queue.find(q => q.origin === 'manual' && q.decision_id === decision)
  const actor = request?.payload?.player_id ?? step?.payload?.player_id ?? step?.actor?.player_id
  const player = typeof actor === 'string' ? actor : item?.player_id ?? finding?.player_id
  const name = selection.snapshot ?? step?.checkpoint ?? request?.checkpoint ?? checkpoint(snapshots, step)
  const recordedId = id === 'run' && typeof report.run_id === 'string' ? report.run_id : id
  const read = useMemo(() => checkpointReader(id, recordedId), [id, recordedId])
  const snapshot = useResource(name ?? null, read)
  const board = snapshot.data ?? snapshot.previous?.data
  const boardName = snapshot.previous?.key ?? name
  const boardTiming = snapshot.loading ? 'Loading checkpoint…' : selection.snapshot ? 'Manual checkpoint'
    : board?.phase === 'GAME_OVER' ? 'Final board' : board && board.turn_index !== step?.turn_index ? 'Earlier checkpoint'
    : board?.phase === 'START_TURN' ? 'Start of turn'
    : board?.phase === 'AWAITING_DECISION' ? (request?.checkpoint || step?.checkpoint ? 'Before decision' : 'First saved decision')
    : 'Saved checkpoint'
  const rows = useMemo(() => filterSteps(view, mode), [view, mode])
  const { prev, next, at } = neighbors(rows, step)
  const advancing = playing && Boolean(next) && !snapshot.error
  useEffect(() => {
    if (!advancing || snapshot.loading || !next) return
    const timer = window.setTimeout(() => navigate({ selection: { step: next }, tab: 'Timeline' }), 1000 / speed)
    return () => clearTimeout(timer)
  }, [advancing, next, snapshot.loading, speed])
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

  useLayoutEffect(() => {
    if (panel.current && tab !== 'Timeline') panel.current.scrollTop = 0
    if (tab === 'Review' && item && panel.current) {
      panel.current.focus({ preventScroll: true })
      const section = panel.current.parentElement
      if (section) {
        const top = section.getBoundingClientRect().top
        if (top < 0 || top > window.innerHeight / 2) section.scrollIntoView({ block: 'start' })
      }
    }
  }, [tab, item, mode])

  useEffect(() => {
    if (missingItem) return
    const url = new URL(location.href)
    if (item) url.searchParams.set('review', item.queue_item_id)
    else url.searchParams.delete('review')
    if (url.href !== location.href) history.replaceState(null, '', url)
  }, [item, missingItem])

  async function enqueue() {
    if (!decision || adding) return
    setAdding(true)
    setQueueError('')
    try {
      const body = {
        decision_id: decision, event_seq: step?.event_seq, turn_index: request?.turn_index ?? step?.turn_index, player_id: player,
        model_id: finding?.model_id, reviewer_id: reviewer.trim() || 'local_reviewer', suggested_labels: ['user_selected_decision'],
        finding_ids: finding?.finding_id && view.trace.includes(finding) ? [finding.finding_id] : [],
        failure_ids: finding?.finding_id && view.failures.includes(finding) ? [finding.finding_id] : [],
      }
      const receipt = queueReceipt(body)
      const { queue_item } = await addReviewQueueItem(id, { ...body, queue_item_id: receipt.id })
      receipt.confirm()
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

  const winner = step?.payload?.winner_player_id
  const actorId = winner ?? step?.payload?.player_id ?? step?.actor?.player_id
  const actorName = board?.players.find(p => p.player_id === actorId)?.name
  const detail = step && eventDetail(step)
  const replayLabel = (
    <div className="replay-center">
      <h1>Replay · Turn {step?.turn_index ?? '–'}</h1>
      <div className="replay-event">
        <p className="truncate" title={actorName}>{winner ? 'Winner · ' : ''}{actorName ?? (typeof actorId === 'string' ? actorId : 'Engine')}</p>
        <strong>{step ? humanize(step.event_type) : 'No replay step'}</strong>
        <div className="line-clamp-2" title={detail}>{detail}</div>
        {step && <button onClick={() => {
          select(selection, 'Decision')
          panel.current?.focus({ preventScroll: true })
          if (matchMedia('(max-width: 1023px)').matches) panel.current?.parentElement?.scrollIntoView()
        }}>{decision ? 'Inspect decision' : 'View event'} ↗</button>}
      </div>
      <div className="replay-timing">{boardTiming} · T{board?.turn_index}</div>
    </div>
  )
  return (
    <main className="grid min-h-dvh min-w-0 bg-neo-bg text-xs lg:h-dvh lg:grid-cols-[clamp(14rem,19vw,20rem)_1fr_clamp(23rem,31vw,32rem)] lg:grid-rows-[auto_minmax(0,1fr)]">
      <header className="min-w-0 border-b-2 border-black bg-white p-3 lg:border-r-2 lg:p-4">
        <div className="flex items-center justify-between gap-2">
          <a href="/" className="text-base font-black uppercase">Monopoly<span className="text-neo-pink">Bench</span></a>
          <a className="ml-auto py-1 font-bold underline lg:sr-only focus:not-sr-only" href={tab === 'Review' ? '#review-queue' : '#replay-panel'}>
            {tab === 'Review' ? 'Queue' : 'Details'} ↓
          </a>
          <NeoBadge variant={status === 'passed' ? 'success' : status === 'failed' ? 'error' : 'neutral'}>{status}</NeoBadge>
        </div>
        <a href={'/runs/' + encodeURIComponent(id)} className="mt-1 block truncate font-mono text-[11px] text-gray-600 underline" title={recordedId}>{recordedId}</a>
        <div className="mt-3 grid grid-cols-3 gap-1 text-center">
          <Metric label="Steps" value={steps.length} /><Metric label="Flags" value={view.flagged_steps.length} /><Metric label="Labels" value={summary.label_count} />
        </div>
      </header>

      <section aria-busy={snapshot.loading} onFocus={e => { if (e.target.closest('[data-square]')) setPlaying(false) }}
        className="replay-stage flex min-w-0 flex-col items-center justify-center p-1 sm:p-3 lg:col-start-2 lg:row-span-2 lg:row-start-1">
        {board ? (
          <Board inspectable
            className={cn('replay-board aspect-square p-2 sm:p-3',
              snapshot.loading && 'pointer-events-none opacity-70')}
            label={'Saved board ' + boardName} centerContent={replayLabel}
            spaces={board.board} players={board.players}
            activePlayerId={snapshot.loading ? null : board.active_player_id} phase={board.phase}
            highlightState={{ eventHighlight: typeof space === 'number' && !selection.snapshot && !snapshot.loading
              && board.turn_index === step?.turn_index ? [space] : null }}
          />
        ) : (
          <div className="grid replay-board aspect-square place-items-center">
            {name ? <LoadState {...snapshot} retry={() => { setPlaying(false); snapshot.retry() }} label="checkpoint" /> : <p>No saved checkpoint for this event.</p>}
          </div>
        )}
        <ReplayTransport key={mode} rows={rows} index={rows[at] === step ? at : -1}
          previous={prev} next={next} playing={advancing} speed={speed}
          onPause={() => setPlaying(false)} onSpeed={setSpeed}
          onPlay={() => {
            if (snapshot.error && next && rows[at] === step) snapshot.retry()
            navigate({ selection: { step: next && rows[at] === step ? step : next ?? rows[0] }, tab: 'Timeline' })
            setPlaying(true)
          }}
          onSeek={step => select({ step })} />
      </section>

      <section onFocus={() => setPlaying(false)} onPointerDown={() => setPlaying(false)} className="min-w-0 border-black bg-white max-lg:border-t-2 lg:col-start-1 lg:row-start-2 lg:overflow-y-auto lg:border-r-2 brutal-scroll">
        <div className="flex flex-col gap-2 p-3 lg:p-4">
          <div className={cn('flex items-center justify-between', !expanded && 'max-lg:hidden')}>
            <h2 className={heading}>Step through</h2>
            <span className="font-mono text-[11px]">{rows.length.toLocaleString('en-US')} events</span>
          </div>
          <div className={cn('grid grid-cols-4 gap-1 lg:grid-cols-2', !expanded && 'max-lg:hidden')}>
            {modes.map(m => <button key={m} className={toggle} aria-pressed={m === mode} onClick={() => { setPlaying(false); setMode(m) }}>{m}</button>)}
          </div>
          <div className="order-first grid lg:hidden">
            <button className={cn(toggle, 'px-3')} aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
              {expanded ? 'Hide controls' : 'Filters & seats'}
            </button>
          </div>
          {steps.length > 0 && (
            <form className={cn('flex items-center gap-2', !expanded && 'max-lg:hidden')} onSubmit={e => {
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
          <label className={cn(heading, 'block', !expanded && 'max-lg:hidden')}>
            {selection.snapshot ? 'Manual checkpoint' : request?.checkpoint || step?.checkpoint ? 'Linked checkpoint' : 'Turn checkpoint'}
            <select className={cn(field, 'mt-1')} value={name ?? ''} disabled={!snapshots.length}
              onChange={e => select({ ...selection, snapshot: e.target.value || undefined })}>
              {!name && <option value="">No checkpoint</option>}
              <SnapshotOptions names={snapshots} />
            </select>
          </label>
          {selection.snapshot && step && <button className="underline" onClick={() => select({ ...selection, snapshot: undefined })}>Follow selected step</button>}
        </div>
        <div aria-busy={snapshot.loading} className={cn(snapshot.loading && 'opacity-50', !expanded && 'max-lg:hidden')}>
          <Seats snapshot={board} />
        </div>
      </section>

      <section onWheel={() => setPlaying(false)} onPointerDown={() => setPlaying(false)} onFocus={() => setPlaying(false)} className="flex min-h-dvh min-w-0 flex-col border-t-2 border-black bg-white lg:col-start-3 lg:row-span-2 lg:row-start-1 lg:min-h-0 lg:border-t-0 lg:border-l-2">
        <header className="border-b-2 border-black bg-neo-bg p-3">
          <div className="mb-2 flex items-center justify-between gap-2" aria-live={advancing ? 'off' : 'polite'}>
            <b className="break-words">{step?.event_type.replaceAll('_', ' ') ?? 'No replay step'}</b>
            <span className="shrink-0 font-mono">Turn {step?.turn_index ?? '–'} · #{step?.step_index ?? '–'}</span>
          </div>
          <div className="grid grid-cols-[1.1fr_1.1fr_1fr_1.1fr_.7fr] gap-1">
            {tabs.map(t => <button key={t} className={cn(toggle, 'bg-white')} aria-pressed={tab === t} onClick={() => select(selection, t)}>{t}</button>)}
          </div>
          {queueError && <p role="alert" className="mt-2">{queueError}</p>}
        </header>
        <div ref={panel} id="replay-panel" data-tab={tab} tabIndex={-1} className="min-h-0 flex-1 p-3 [overflow-wrap:anywhere] lg:overflow-y-auto brutal-scroll">
          {tab === 'Timeline' && (
            <Page key={mode} rows={rows} selection={selection} anchor={Math.min(at, rows.length - 1)} empty="No events match this filter.">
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
            {item && <section className="mb-3 space-y-1 border-l-4 border-neo-yellow pl-2">
              <h2 className={heading}>{item.reason_for_review?.replaceAll('_', ' ')}</h2>
              {finding?.summary && <p>{finding.summary}</p>}
              {step && <details><summary className="cursor-pointer font-bold">Event #{step.step_index} · {step.event_type.replaceAll('_', ' ')}</summary>
                <Json title="Recorded payload" data={step.payload} />
              </details>}
              {decision && <button className="py-1 font-bold underline" onClick={() => select(selection, 'Decision')}>
                Inspect decision {decision.split('-dec-').at(-1)}
              </button>}
            </section>}
            <LoadState {...prior} label="review history" />
            {missingItem ? <p role="status" className="mb-2">Queue item <code>{missingItem}</code> is missing. Select an available item to review.</p>
              : <ReviewHistory labels={labels.filter(l => (l.queue_item_id ?? null) === (item?.queue_item_id ?? null))} />}
            {readOnlyCloud ? <p className="mb-3 font-bold">Read-only archive</p> : !missingItem && (
              <LabelForm id={id} reviewer={reviewer} setReviewer={setReviewer} hasHistory={labels.some(l => (l.queue_item_id ?? null) === (item?.queue_item_id ?? null))}
                item={item} onSaved={(result, label) => {
                  setSummary(current => result.label_count >= current.label_count ? result : current)
                  setSaved(current => [...current, label])
                }} />
            )}
            {tab === 'Review' && <>
              {unlinked.length > 0 && <details className="mt-3" open={Boolean(missingItem)}>
                <summary className="cursor-pointer font-bold">Reviews with missing queue items ({unlinked.length})</summary>
                <ReviewHistory labels={unlinked} showQueueIds />
              </details>}
              <h2 id="review-queue" tabIndex={-1} className={cn(heading, 'my-2')}>Queue ({queue.length}) · {summary.gold_label_count ?? 0} gold labels</h2>
              <Page rows={queue} selection={selection} empty="No queued reviews." anchor={item ? queue.indexOf(item) : 0}>
                {q => <button className={row} aria-pressed={q === item} onClick={() => select(locate(view, q))}>
                  <span><b className="uppercase">{q.origin === 'manual' && q.decision_id ? 'Decision ' + q.decision_id.split('-dec-').at(-1)
                    : q.reason_for_review?.replaceAll('_', ' ') ?? q.queue_item_id}</b>
                    <span className="block font-mono text-[11px]">Turn {q.turn_index ?? '–'} · {q.player_id ?? '–'} · {labeled.has(q.queue_item_id) ? 'labeled' : q.status ?? 'unreviewed'}</span>
                  </span>
                  <span className="min-w-0 max-w-[45%] truncate font-mono text-[11px]" title={q.queue_item_id}>{q.queue_item_id}</span>
                </button>}
              </Page>
            </>}
          </div>
          {tab === 'Decision' && <div className="space-y-3">
            {queued ? <button className={cn(button, 'w-full')} onClick={() => select(locate(view, queued), 'Review')}>
              View queued decision
            </button> : decision && !readOnlyCloud && <button className={cn(button, 'w-full')} onClick={enqueue} disabled={adding}>
              {adding ? 'Adding…' : 'Queue selected decision'}
            </button>}
            <p className="font-bold">{snapshot.data?.players.find(p => p.player_id === player)?.name ?? player ?? 'System'}</p>
            {step && <details><summary className="cursor-pointer font-bold">Selected event #{step.step_index}</summary><Json title="Event" data={step} /></details>}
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
        <section key={p.player_id} aria-current={snapshot.phase !== 'GAME_OVER' && snapshot.active_player_id === p.player_id} className="replay-seat min-w-0 rounded-[2px] border border-black/20 p-2.5">
          <div className="flex items-center gap-2">
            <span className="size-3 shrink-0 rounded-[2px] border border-black" style={{ background: getPlayerColor(p.player_id) }} />
            <b className="truncate uppercase" title={p.name}>{p.player_id} · {p.name}</b>
          </div>
          <div className="mt-1 flex flex-wrap justify-between gap-1 font-mono text-[11px]">
            <b>${p.cash.toLocaleString('en-US')}</b><span>Pos {p.position}</span>
            <span>{p.bankrupt ? 'Out' : p.in_jail ? 'In jail' : snapshot.phase !== 'GAME_OVER' && p.player_id === snapshot.active_player_id ? 'On turn' : 'Active'}</span>
          </div>
        </section>
      ))}
    </div>
  )
}

function Page<T>({ rows, selection, anchor = 0, empty, children }: {
  rows: T[]; selection?: Selection; anchor?: number; empty: string; children: (value: T) => ReactNode
}) {
  const size = 30
  const [jump, setJump] = useState<{ selection?: Selection; start: number }>()
  const list = useRef<HTMLDivElement>(null)
  const start = jump && jump.selection === selection ? jump.start : Math.floor(Math.max(0, anchor) / size) * size
  useLayoutEffect(() => {
    const parent = list.current?.parentElement
    if (parent && parent.scrollHeight > parent.clientHeight) {
      parent.scrollTop = 0
    }
  }, [start])
  useLayoutEffect(() => {
    const parent = list.current?.parentElement
    const active = list.current?.querySelector('[aria-pressed="true"]')
    if (!parent || !active || parent.scrollHeight <= parent.clientHeight) return
    const { top, bottom } = active.getBoundingClientRect()
    const box = parent.getBoundingClientRect()
    if (top < box.top + 48) parent.scrollBy(0, top - box.top - 48)
    if (bottom > box.bottom) parent.scrollBy(0, bottom - box.bottom + 6)
  }, [anchor, selection, start])
  if (!rows.length) return <p className="text-gray-600">{empty}</p>
  return (
    <div ref={list} className="space-y-1.5">
      {rows.length > size && (
        <div className="sticky -top-3 z-10 flex items-center justify-between bg-white py-1">
          <button className={toggle + ' px-2 disabled:opacity-50'} disabled={!start} onClick={() => setJump({ selection, start: start - size })}>Earlier</button>
          <span className="font-mono text-[11px]">{start + 1}–{Math.min(start + size, rows.length)} of {rows.length}</span>
          <button className={toggle + ' px-2 disabled:opacity-50'} disabled={start + size >= rows.length} onClick={() => setJump({ selection, start: start + size })}>Later</button>
        </div>
      )}
      {rows.slice(start, start + size).map((entry, i) => <div key={start + i}>{children(entry)}</div>)}
    </div>
  )
}

function ReviewHistory({ labels, showQueueIds = false }: { labels: ReviewLabel[]; showQueueIds?: boolean }) {
  if (!labels.length) return null
  return (
    <section className="mb-3 space-y-2">
      <h2 className={heading}>Saved reviews ({labels.length})</h2>
      {labels.map(label => (
        <article key={label.label_id} className="rounded-[2px] border border-black/20 bg-neo-yellow/20 p-2">
          {showQueueIds && <code className="block text-xs">{label.queue_item_id}</code>}
          <b>{label.selected_labels.join(', ')}</b>
          {label.notes && <p className="my-1 whitespace-pre-wrap">{label.notes}</p>}
          <span className="font-mono text-[10px]">{label.reviewer_id} · {label.reviewed_at}</span>
        </article>
      ))}
    </section>
  )
}

type Draft = { labels: string; notes: string; saving?: boolean; message?: string }

function LabelForm({ id, item, reviewer, setReviewer, onSaved, hasHistory }: {
  id: string; item?: ReviewQueueItem; reviewer: string; hasHistory: boolean
  setReviewer: (id: string) => void; onSaved: (summary: ReviewSummary, label: ReviewLabel) => void
}) {
  // A reviewer can visit another event or item to check evidence before submitting.
  const [drafts, setDrafts] = useState(() => new Map<string | undefined, Draft>())
  const labelReceipt = useReviewReceipt('review_label_')
  const key = item?.queue_item_id
  const draft = drafts.get(key) ?? { labels: item?.suggested_labels?.join(', ') ?? '', notes: '' }
  const { labels, notes, saving, message } = draft
  const selected = [...new Set(labels.split(',').map(v => v.trim()).filter(Boolean))]
  function update(next: Draft) {
    setDrafts(current => new Map(current).set(key, next))
  }
  async function save() {
    if (saving || !selected.length || !reviewer.trim()) return
    const author = reviewer.trim()
    update({ labels, notes, saving: true })
    try {
      const body = {
        reviewer_id: author, queue_item_id: key,
        selected_labels: selected, notes, evidence_references: item ? [{ queue_item_id: key }] : [],
      }
      const receipt = labelReceipt(body)
      const { summary, label } = await saveReviewLabel(id, { ...body, label_id: receipt.id })
      receipt.confirm()
      onSaved(summary, label)
      try { localStorage.setItem(reviewerKey, author) } catch { /* Storage is optional. */ }
      update({ labels: '', notes: '', message: 'Review label saved.' })
    } catch (err) {
      update({ labels, notes, message: err instanceof Error ? err.message : 'Could not save. Check the run before retrying.' })
    }
  }
  return (
    <details key={key ?? 'run'} open={Boolean(item)} className="rounded-[2px] border border-black bg-neo-bg p-3">
      <summary className="cursor-pointer font-black uppercase">{hasHistory ? 'Add another label' : item ? 'Label ' + key + ' · Turn ' + (item.turn_index ?? '–') : 'Label the whole run'}</summary>
      <form className="mt-3 space-y-2" onSubmit={e => { e.preventDefault(); void save() }}>
        <fieldset disabled={saving} className="space-y-2">
          <label className={cn(heading, 'block')}>Reviewer<input className={field} value={reviewer} required onChange={e => {
            setReviewer(e.target.value)
            update({ labels, notes })
          }} /></label>
          <label className={cn(heading, 'block')}>Labels, separated by commas<input className={field} value={labels} required onChange={e => update({ notes, labels: e.target.value })} /></label>
          <label className={cn(heading, 'block')}>Review notes<textarea className={field} rows={2} value={notes} onChange={e => update({ labels, notes: e.target.value })} /></label>
          <button className={cn(button, 'brutal-btn-primary')} disabled={!selected.length || !reviewer.trim()}>{saving ? 'Saving…' : 'Save label'}</button>
        </fieldset>
        {message && <p role="status" className="font-bold">{message}</p>}
      </form>
    </details>
  )
}

function Move({ title, action }: { title: string; action: unknown }) {
  if (action == null) return null
  const data = typeof action === 'object' ? action as Record<string, unknown> : {}
  const name = data.action ?? data.name
  const args = data.args ?? data.arguments ?? action
  const plan = typeof args === 'object' && Object.keys(args).length === 1 && 'build_plan' in args && args.build_plan
  return (
    <div className="min-w-0">
      <h3 className={heading}>{title}</h3>
      {typeof name === 'string' && <p className="font-mono font-bold">{name}</p>}
      {Array.isArray(plan) && plan.every(p => typeof p?.space_key === 'string' && typeof p.count === 'number' && typeof p.kind === 'string')
        ? <ol className="mt-1 list-inside list-decimal rounded-[2px] bg-black/5 p-2 font-mono text-[11px]">
          {plan.map((p, i) => <li key={i}>{getSpaceNameByKey(p.space_key)} · {p.kind} × {p.count}</li>)}
        </ol>
        : <pre tabIndex={0} className="mt-1 max-h-44 overflow-y-auto whitespace-pre-wrap rounded-[2px] bg-black/5 p-2 font-mono text-[11px] brutal-scroll">
          {JSON.stringify(args, null, 2)}
        </pre>}
    </div>
  )
}

function Decision({ id, decision }: { id: string; decision: string }) {
  const { bundle, error, refresh, loading } = useDecisionBundle(id, decision)
  if (!bundle) return <LoadState error={error} retry={refresh} loading={loading} label="decision" />
  const view = describeDecision(bundle, null)
  return <>
    <div className="space-y-2 border-l-4 border-neo-yellow pl-2">
      <p className="font-bold">{view.outcome}</p>
      {view.finalAction && <Move title="Applied action" action={bundle.final_action} />}
    </div>
    {view.attempts.map(({ record, label, index, errors }) => (
      <section key={index} className="space-y-1 rounded-[2px] border border-black/20 p-2">
        <b>{label}</b>
        {errors.map((error, i) => <p key={i} className="font-bold text-red-800">{error}</p>)}
        <Move title="Proposed action" action={record.tool_action ?? record.parsed_tool_calls ?? record.parsed_tool_call} />
      </section>
    ))}
    <Json title="Decision bundle" data={bundle} />
  </>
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
