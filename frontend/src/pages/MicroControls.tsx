import { cn } from '@/components/ui/cn'
import { readOnlyCloud } from '@/net/ws'
import { NeoBadge } from '@/components/ui/NeoPrimitive'
import type { MicroLeaderboard, MicroResult } from '@/net/contracts'
import { formatLabel, reasoningOptions, type ModelSetup } from './microSetup'
import './micro.css'

const links = [
  ['/', readOnlyCloud ? 'Workspace' : 'Live'],
  ['/micro', 'Dashboard'],
  ['/micro/detail', 'Detail'],
]

export function MicroHeader({ detail = false }: { detail?: boolean }) {
  const active = detail ? '/micro/detail' : '/micro'
  return (
    <header className={cn('flex flex-wrap items-center justify-between gap-2 px-4 py-3',
      detail ? 'border-b-2 border-black bg-neo-bg' : 'neo-card rounded-lg')}>
      <div className="font-black uppercase leading-tight">
        Monopoly<span className="ml-0.5 text-neo-pink">Bench</span>
        <div className="mt-1 text-[10px] tracking-widest text-gray-600">Micro decision suite</div>
      </div>
      <nav aria-label="Micro tools" className="flex flex-wrap gap-2">
        {links.map(([href, label]) => (
          <a key={href} href={href} aria-current={active === href ? 'page' : undefined}
            className="bench-link min-h-9 px-3 aria-[current=page]:bg-black aria-[current=page]:text-white aria-[current=page]:shadow-none">
            {label}
          </a>
        ))}
      </nav>
    </header>
  )
}

type ModelFieldsProps = {
  value: ModelSetup
  onChange: (value: ModelSetup) => void
  disabled: boolean
  suite?: { id: string; options: string[]; select: (id: string) => void }
}

export function ModelFields({ value, onChange, disabled, suite }: ModelFieldsProps) {
  return (
    <fieldset className={cn('micro-fields grid min-w-0 grid-cols-2 gap-3', suite && 'md:grid-cols-4')} disabled={disabled}>
      <legend className="sr-only">Model setup</legend>
      <label className={cn('col-span-2', suite && 'md:col-span-4')}>
        Model ID
        <input className="font-mono" value={value.modelId} spellCheck={false} autoCapitalize="none"
          onChange={event => onChange({ ...value, modelId: event.target.value })} />
      </label>
      <label className={suite ? 'col-span-2' : ''}>
        Display name
        <input value={value.displayName} onChange={event => onChange({ ...value, displayName: event.target.value })} />
      </label>
      {suite && <label>
        Suite
        <select value={suite.id} onChange={event => suite.select(event.target.value)}>
          {suite.options.map(id => <option key={id}>{id}</option>)}
        </select>
      </label>}
      <label>
        Reasoning
        <select value={value.reasoningEffort}
          onChange={event => onChange({ ...value, reasoningEffort: event.target.value as ModelSetup['reasoningEffort'] })}>
          {reasoningOptions.map(effort => <option key={effort}>{effort}</option>)}
        </select>
      </label>
    </fieldset>
  )
}

export function ScoreBadge({ label, action }: { label: string; action?: string }) {
  const variant = label === 'preferred' ? 'success' : label === 'acceptable' ? 'info'
    : label === 'invalid' ? 'error' : 'warning'
  return <NeoBadge variant={variant}>{action && `${formatLabel(action)} · `}{label}</NeoBadge>
}

export function AttemptStatus({ outcome }: { outcome: MicroResult['outcome'] }) {
  return <div className="flex flex-wrap items-center gap-2">
    <NeoBadge variant={outcome.retry_used ? 'warning' : 'neutral'}>
      {outcome.retry_used ? 'Retry used' : 'No retry'}
    </NeoBadge>
    {outcome.fallback_used && <NeoBadge variant="error">
      Fallback{outcome.fallback_reason && ` · ${outcome.fallback_reason}`}
    </NeoBadge>}
  </div>
}

// Preserve all six decimal places in the rates reported by the runner.
const percentage = new Intl.NumberFormat('en-US', { style: 'percent', maximumFractionDigits: 4 })
const rate = (value: number) => value == null ? 'Not reported' : percentage.format(value)

export function Leaderboard({ rows }: MicroLeaderboard) {
  if (!rows.length) return <p className="mt-4 text-sm">No completed scenarios to score.</p>
  return <div className="mt-3 space-y-3 text-xs">
    <p className="text-gray-600">Rates use completed scenarios. The mean includes 0 ms for missing latencies.</p>
    {rows.map(row => (
      <section key={row.model} className="border-t-2 border-black pt-2">
        <h3 className="font-mono font-bold">{row.model}</h3>
        <dl className="my-2 grid grid-cols-[repeat(auto-fit,minmax(7rem,1fr))] gap-px bg-black/15">
          {[
            ['Completed', row.scenario_count],
            ['Mean score', row.average_score],
            ['Mean latency', row.average_latency_ms == null ? 'Not reported' : `${row.average_latency_ms} ms`],
            ['Retry', rate(row.retry_rate)],
            ['Invalid', rate(row.invalid_rate)],
            ['Fallback', rate(row.fallback_rate)],
          ].map(([label, value]) => <div key={label} className="bg-neo-bg p-2">
            <dt className="font-semibold text-gray-600">{label}</dt>
            <dd className="font-mono text-sm font-bold">{value ?? 'Not reported'}</dd>
          </div>)}
        </dl>
        <dl className="space-y-1">
          {Object.entries(row.category_scores).map(([category, score]) =>
            <div key={category} className="flex justify-between gap-2">
              <dt>{formatLabel(category)}</dt><dd className="font-mono">{score}</dd>
            </div>)}
        </dl>
      </section>
    ))}
  </div>
}
