import { cn } from '@/components/ui/cn'
import { readOnlyCloud } from '@/net/ws'
import { reasoningOptions, type ModelSetup } from './microSetup'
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
