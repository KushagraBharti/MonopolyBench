import { useRef, useState } from 'react'
import type { Step } from '@/domain/replay'
import { humanize } from '@/domain/activity'

type Props = {
  rows: Step[]
  index: number
  speed: number
  playing: boolean
  onSpeed: (speed: number) => void
  onPlay: () => void
  onPause: () => void
  onSeek: (step: Step) => void
  previous?: Step
  next?: Step
}

function position(step: Step) {
  return `Turn ${step.turn_index ?? '?'}, step ${step.step_index}, ${humanize(step.event_type)}`
}

/** Preview on the track, fetch one checkpoint on release. Keyboard seeks commit immediately. */
export function ReplayTransport({rows, index, speed, playing, onSpeed, onPlay, onPause, onSeek, previous, next}: Props) {
  const dragging = useRef(false)
  const [preview, setPreview] = useState<number>()
  const cursor = rows[preview ?? index]
  const end = !next && cursor != null
  return (
    <div className="replay-transport" role="group" aria-label="Replay playback">
      <div className="replay-track">
        <span className="truncate" aria-hidden="true">
          {cursor ? position(cursor) : rows.length ? 'Outside current filter' : 'No matching events'}
        </span>
        <span className="shrink-0 tabular-nums">{cursor ? (preview ?? index) + 1 : '-'} / {rows.length}</span>
      </div>
      <input type="range" min={0} max={Math.max(0, rows.length - 1)} value={preview ?? Math.max(0, index)}
        disabled={rows.length < 2} aria-label="Replay position" aria-valuetext={cursor ? position(cursor) : 'No selection'}
        onPointerDown={e => {
          if (!e.isPrimary || e.button !== 0) return
          onPause()
          dragging.current = true
          e.currentTarget.setPointerCapture(e.pointerId)
        }}
        onChange={e => {
          const value = e.currentTarget.valueAsNumber
          if (dragging.current) setPreview(value)
          else if (rows[value]) onSeek(rows[value])
        }}
        onLostPointerCapture={e => {
          if (!dragging.current) return
          dragging.current = false
          setPreview(undefined)
          const row = rows[e.currentTarget.valueAsNumber]
          if (row) onSeek(row)
        }}
        onPointerCancel={() => { dragging.current = false; setPreview(undefined) }}
      />
      <div className="replay-buttons">
        <button disabled={!previous} aria-keyshortcuts="ArrowLeft" onClick={() => previous && onSeek(previous)}>Prev</button>
        <button className="replay-play" disabled={rows.length < 2} onClick={playing ? onPause : onPlay}>
          {playing ? 'Pause' : end ? 'Restart' : 'Play'}
        </button>
        <button disabled={!next} aria-keyshortcuts="ArrowRight" onClick={() => next && onSeek(next)}>Next</button>
        <select aria-label="Playback speed" title="Events per second, waiting for each checkpoint" value={speed} onChange={e => onSpeed(Number(e.target.value))}>
          {[0.5, 1, 2, 4, 8, 16].map(n => <option key={n} value={n}>{n}×</option>)}
        </select>
      </div>
    </div>
  )
}
