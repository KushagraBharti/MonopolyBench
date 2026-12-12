import { useRef, useState, type ReactNode } from 'react'
import { LoadState } from '@/components/ui/LoadState'
import { valueText } from '@/domain/archive'
import { fetchArtifactText, type ResearchArtifactEntry } from '@/net/artifacts'
import { useResource } from '@/net/useResource'
import './archive.css'

type PageProps = { title: string; id?: string; actions?: ReactNode; children: ReactNode }

export function ArchivePage({ title, id, actions, children }: PageProps) {
  return (
    <div className="archive-page mx-auto max-w-screen-2xl p-3 text-neo-black sm:p-5 lg:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b-2 border-black pb-3">
        <a href="/" className="text-lg font-black uppercase">
          Monopoly<span className="text-[#bb005e]">Bench</span>
        </a>
        <nav aria-label="Saved artifacts" className="flex flex-wrap gap-2">
          {['Runs', 'Batches', 'Research'].map(name => {
            const href = '/' + name.toLowerCase()
            const active = location.pathname === href ? 'page' : location.pathname.startsWith(href + '/') ? 'location' : undefined
            return <a key={name} href={href} aria-current={active}
              className="bench-link min-h-10 px-3 text-[11px]">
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
    <a className="inline-block max-w-full py-1 font-bold underline underline-offset-2 wrap-anywhere hover:text-neo-blue" href={path + '/' + encodeURIComponent(id)}>{id}</a>
    {directory && <div className="text-[11px] text-gray-600">{directory}</div>}
  </>
}

function display(value: ReactNode) {
  return value === valueText(null) ? <span className="font-sans text-xs font-normal text-gray-600">Unknown</span> : value
}

export function Metrics({ items }: { items: [string, unknown][] }) {
  return <dl className="neo-card @container flex flex-wrap gap-px overflow-hidden bg-black/15">
    {items.map(([label, value]) => (
      <div key={label} className="min-w-0 grow basis-[45%] bg-white px-2.5 py-2 @md:basis-[30%] @4xl:basis-0 @4xl:px-4">
        <dt className="text-[10px] font-black uppercase text-gray-600">{label}</dt>
        <dd className="mt-0.5 font-mono text-sm font-bold wrap-anywhere sm:text-base">{display(valueText(value))}</dd>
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
  total?: number
  bounded?: boolean
}

// On a phone the identifier spans the row and each value keeps its column label.
export function ArchiveTable({ title, columns, rows, empty, tools, total, bounded }: TableProps) {
  return (
    <section className="neo-card @container min-w-0 overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b-2 border-black bg-neo-bg/70 px-3 py-2">
        <h2 aria-live="polite" aria-atomic="true" className="mr-auto text-xs font-black uppercase">{title}{' '}
          <span className="ml-1 font-mono normal-case text-gray-600">{rows.length}{total != null && rows.length !== total && ' of ' + total}</span>
        </h2>
        {tools}
      </div>
      {rows.length === 0 ? <p className="p-4 text-sm text-gray-600">{empty}</p> : (
        <div className={bounded ? 'brutal-scroll max-h-[60dvh] overflow-auto scroll-pt-12' : 'overflow-x-auto'}
          tabIndex={bounded ? 0 : undefined} role={bounded ? 'region' : undefined} aria-label={bounded ? title : undefined}>
          <table className="archive-table block w-full text-left text-xs @xl:table" data-columns={columns.length} aria-label={title}>
            <thead className="sticky top-0 hidden bg-neo-black text-right text-[11px] font-bold uppercase text-white @xl:table-header-group">
              <tr>{columns.map(name => <th key={name} scope="col" className="px-2 py-2 first:text-left @3xl:px-3">{name}</th>)}</tr>
            </thead>
            <tbody className="block @xl:table-row-group">
              {rows.map((row, i) => (
                <tr key={i} className="grid grid-cols-2 gap-y-1.5 border-b border-black/15 px-2 py-2 font-mono last:border-b-0 hover:bg-neo-yellow/10 focus-within:bg-neo-yellow/10 @xl:table-row">
                  {row.map((cell, j) => (
                    <td key={columns[j]} className="min-w-0 px-1 wrap-break-word first:col-span-full first:wrap-anywhere first:font-bold @xl:px-2 @xl:py-2.5 @xl:text-right @xl:first:text-left @3xl:px-3">
                      {j > 0 && <div className="font-sans text-[10px] font-bold uppercase text-gray-600 @xl:hidden">{columns[j]}</div>}
                      {display(cell)}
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
  const input = useRef<HTMLInputElement>(null)
  return <div className="relative w-full @lg:w-64">
    <input ref={input} type="search" aria-label={label} placeholder={label} value={value} onChange={e => change(e.target.value)}
      className="min-h-10 w-full rounded-[2px] border border-black bg-white pr-16 pl-2 text-base placeholder:text-gray-600 @lg:text-sm" />
    {value && <button className="absolute inset-y-1 right-1 px-2 text-xs font-bold underline" type="button"
      onClick={() => { change(''); input.current?.focus() }}>Clear</button>}
  </div>
}

export function ReportText({ title, text }: { title: string; text: string }) {
  if (!text) return <p className="p-3 text-sm text-gray-600">Empty file.</p>
  return <pre tabIndex={0} aria-label={title} className="brutal-scroll max-h-[60dvh] overflow-auto p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap wrap-anywhere">
    {text}
  </pre>
}

type ChoiceProps = { label: string; value: string; change: (value: string) => void; disabled?: boolean; children: ReactNode }

export function FileChoice({ label, value, change, children, disabled }: ChoiceProps) {
  return <label className="flex flex-col gap-2 bg-neo-bg/70 px-3 py-2 text-xs font-black uppercase sm:flex-row sm:items-center">
    {label}
    <select value={value} disabled={disabled} onChange={e => change(e.target.value)}
      className="min-h-10 min-w-0 flex-1 rounded-[2px] border border-black bg-white px-2 font-mono text-base font-normal sm:text-xs">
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
  const first = entries.find(item => item.exists)
  const [selected, setSelected] = useState(openFirst ? first?.name ?? '' : '')
  const content = embedded?.[selected]
  return <section id="artifacts" tabIndex={-1} aria-label="Artifacts" className="neo-card min-w-0 overflow-hidden self-start">
    <FileChoice label="Artifact" value={selected} change={setSelected} disabled={!first}>
      {(!openFirst || !selected) && <option value="">{first ? 'Choose a file' : 'No files available'}</option>}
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
