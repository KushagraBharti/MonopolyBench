import { useState, type ReactNode } from 'react'
import { LoadState } from '@/components/ui/LoadState'
import { valueText } from '@/domain/archive'
import { fetchArtifactText, type ResearchArtifactEntry } from '@/net/artifacts'
import { useResource } from '@/net/useResource'

type PageProps = { title: string; id?: string; actions?: ReactNode; children: ReactNode }

export function ArchivePage({ title, id, actions, children }: PageProps) {
  return (
    <div className="mx-auto max-w-screen-2xl p-3 text-black sm:p-5 lg:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b-2 border-black pb-3">
        <a href="/" className="text-lg font-black uppercase">
          Monopoly<span className="text-neo-pink">Bench</span>
        </a>
        <nav aria-label="Saved artifacts" className="flex flex-wrap gap-2">
          {['Runs', 'Batches', 'Research'].map(name => {
            const href = '/' + name.toLowerCase()
            return <a key={name} href={href} aria-current={location.pathname === href ? 'page' : undefined}
              className="bench-link min-h-9 aria-[current=page]:bg-black aria-[current=page]:text-white motion-reduce:transition-none">
              {name}
            </a>
          })}
        </nav>
      </header>
      <main className="mt-4 space-y-4">
        <div className={id || actions ? 'flex flex-wrap items-center justify-between gap-2' : 'sr-only'}>
          <div className="min-w-0">
            <h1 className="text-xl font-black uppercase sm:text-2xl">{title}</h1>
            {id && <div className="font-mono text-xs text-gray-700 wrap-anywhere">{id}</div>}
          </div>
          {actions}
        </div>
        {children}
      </main>
    </div>
  )
}

export function ArchiveLink({ path, id, directory }: { path: string; id: string; directory?: string }) {
  return <>
    <a className="inline-block py-1 font-bold underline underline-offset-2 hover:text-neo-blue" href={path + '/' + encodeURIComponent(id)}>{id}</a>
    {directory && <div className="text-[11px] text-gray-600">{directory}</div>}
  </>
}

export function Metrics({ items }: { items: [string, unknown][] }) {
  return <dl className="neo-card @container flex flex-wrap gap-px overflow-hidden bg-black/15">
    {items.map(([label, value]) => (
      <div key={label} className="min-w-0 grow basis-[45%] bg-white px-2.5 py-2 @md:basis-[30%] @4xl:basis-0 @4xl:px-4">
        <dt className="text-[10px] font-black uppercase text-gray-600">{label}</dt>
        <dd className="mt-0.5 font-mono text-sm font-bold wrap-anywhere sm:text-base">{valueText(value)}</dd>
      </div>
    ))}
  </dl>
}

type TableProps = {
  title: string
  columns: string[]
  rows: ReactNode[][]
  empty: string
  tools?: ReactNode
  bounded?: boolean
}

// On a phone the identifier spans the row and each value keeps its column label.
export function ArchiveTable({ title, columns, rows, empty, tools, bounded }: TableProps) {
  return (
    <section className="neo-card @container min-w-0 overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b-2 border-black bg-neo-bg/70 px-3 py-2">
        <h2 aria-live="polite" className="mr-auto text-xs font-black uppercase">{title} <span className="ml-1 font-mono text-gray-600">{rows.length}</span></h2>
        {tools}
      </div>
      {rows.length === 0 ? <p className="p-4 text-sm text-gray-600">{empty}</p> : (
        <div className={bounded ? 'brutal-scroll max-h-[60vh] overflow-y-auto' : undefined}
          tabIndex={bounded ? 0 : undefined} role={bounded ? 'region' : undefined} aria-label={bounded ? title : undefined}>
          <table className="block w-full text-left text-xs @lg:table" aria-label={title}>
            <thead className="sticky top-0 hidden bg-black text-right text-[10px] font-bold uppercase text-white @lg:table-header-group">
              <tr>{columns.map(name => <th key={name} scope="col" className="px-3 py-2 first:text-left">{name}</th>)}</tr>
            </thead>
            <tbody className="block @lg:table-row-group">
              {rows.map((row, i) => (
                <tr key={i} style={{ gridTemplateColumns: 'repeat(' + (columns.length - 1) + ', 1fr)' }}
                  className="grid gap-y-1 border-b border-black/15 px-2 py-2 font-mono last:border-b-0 hover:bg-neo-yellow/10 @lg:table-row">
                  {row.map((cell, j) => (
                    <td key={columns[j]} className="px-1 wrap-anywhere first:col-span-full @lg:px-3 @lg:py-2.5 @lg:text-right @lg:first:text-left">
                      {j > 0 && <div className="font-sans text-[10px] font-bold uppercase text-gray-600 @lg:hidden">{columns[j]}</div>}
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

export function Filter({ label, value, change }: { label: string; value: string; change: (v: string) => void }) {
  return <input type="search" aria-label={label} placeholder={label} value={value} onChange={e => change(e.target.value)}
    className="min-h-9 w-full rounded-[2px] border border-black bg-white px-2 text-base @lg:w-64 @lg:text-sm" />
}

export function ReportText({ title, text }: { title: string; text: string }) {
  return <pre tabIndex={0} aria-label={title} className="brutal-scroll max-h-[60vh] overflow-auto p-3 font-mono text-xs whitespace-pre-wrap wrap-anywhere">
    {text}
  </pre>
}

type ChoiceProps = { label: string; value: string; change: (value: string) => void; children: ReactNode }

export function FileChoice({ label, value, change, children }: ChoiceProps) {
  return <label className="flex flex-col gap-2 bg-neo-bg/70 px-3 py-2 text-xs font-black uppercase sm:flex-row sm:items-center">
    {label}
    <select value={value} onChange={e => change(e.target.value)}
      className="min-h-10 min-w-0 flex-1 rounded-[2px] border border-black bg-white px-2 font-mono text-sm font-normal sm:text-xs">
      {children}
    </select>
  </label>
}

type InspectorProps = {
  path: string
  entries: ResearchArtifactEntry[]
  embedded?: Record<string, unknown>
  openFirst?: boolean
}

export function ArtifactInspector({ path, entries, embedded, openFirst }: InspectorProps) {
  const [selected, setSelected] = useState(() => openFirst ? entries.find(item => item.exists)?.name ?? '' : '')
  const content = embedded?.[selected]
  return <section id="artifacts" className="neo-card min-w-0 overflow-hidden self-start">
    <FileChoice label="Artifact" value={selected} change={setSelected}>
      {(!openFirst || !selected) && <option value="">Choose a file</option>}
      {entries.map(item => <option key={item.name} value={item.name} disabled={!item.exists}>
        {item.name} · {item.kind}{item.exists ? '' : ' (missing)'}
      </option>)}
    </FileChoice>
    {selected && <div key={selected} className="min-h-[min(16rem,60vh)] border-t-2 border-black">
      {content != null ? <ReportText title={selected} text={JSON.stringify(content, null, 2)} />
        : <RemoteArtifact path={path} name={selected} />}
    </div>}
  </section>
}

function RemoteArtifact({ path, name }: { path: string; name: string }) {
  const remote = useResource(path + '/artifacts/' + encodeURIComponent(name), fetchArtifactText)
  if (remote.data == null) return <LoadState {...remote} label={name} />
  return <ReportText title={name} text={remote.data} />
}
