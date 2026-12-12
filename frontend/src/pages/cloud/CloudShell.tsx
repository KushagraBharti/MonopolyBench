import { useId, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { LabLogo } from '@/components/LabLogo'
import { getSeatColor } from '@/domain/monopoly/colors'
import { parseBudget } from '@/domain/spend'
import { cloudRequest } from '@/net/jobs'
import type { CampaignTile } from '@contracts/cloud'
import { cellStatus, errorText, modelInfo, retryEligibleGames, type Tone } from './cloudUi'
import '../cloud.css'

export type Section = 'dashboard' | 'games' | 'campaigns' | 'tests' | 'exports'
const NAV: { href: string; label: string; section: Section }[] = [
  { href: '/', label: 'Dashboard', section: 'dashboard' },
  { href: '/games', label: 'Games', section: 'games' },
  { href: '/campaigns', label: 'Campaigns', section: 'campaigns' },
  { href: '/tests', label: 'Tests', section: 'tests' },
  { href: '/exports', label: 'Exports', section: 'exports' },
]

function sectionFor(path: string): Section | null {
  if (path === '/' || path === '/dashboard') return 'dashboard'
  for (const item of NAV.slice(1)) if (path === item.href || path.startsWith(item.href + '/')) return item.section
  return null
}

/** Workspace frame. `section` overrides the path match, e.g. a model test opened under /games/{id}. */
export function Shell({ children, section }: { children: ReactNode; section?: Section | null }) {
  const { pathname } = window.location
  const current = section ?? sectionFor(pathname)
  const [menuOpen, setMenuOpen] = useState(false)
  const toggle = useRef<HTMLButtonElement>(null)
  const [loggingOut, setLoggingOut] = useState(false)
  const [logoutError, setLogoutError] = useState('')

  async function logout() {
    setLoggingOut(true)
    setLogoutError('')
    try {
      await cloudRequest('/auth/logout', {})
      window.location.assign('/login')
    } catch (e) {
      setLogoutError(errorText(e))
      setLoggingOut(false)
    }
  }

  return <div className="cloud-shell">
    <a className="cb-skip" href="#cloud-main">Skip to content</a>
    <aside onKeyDown={event => {
      if (event.key === 'Escape' && menuOpen) {
        setMenuOpen(false)
        toggle.current?.focus()
      }
    }}>
      <div className="cb-side-top">
        <a className="cloud-brand" href="/"><span className="cb-brand-mark" aria-hidden="true" />MonopolyBench</a>
        <button ref={toggle} type="button" className="cb-btn cb-btn-ghost cb-menu-toggle" aria-expanded={menuOpen} aria-controls="cloud-menu" onClick={() => setMenuOpen(open => !open)}>{menuOpen ? 'Close menu' : 'Menu'}</button>
      </div>
      <div className="cb-side-menu" id="cloud-menu" data-open={menuOpen || undefined}>
        <nav aria-label="Main">
          {NAV.map(item => <a key={item.href} href={item.href} aria-current={item.section === current ? (pathname === item.href || (item.section === 'dashboard' && pathname === '/dashboard') ? 'page' : 'true') : undefined}>{item.label}</a>)}
        </nav>
        <button className="cb-btn cb-btn-ghost cb-logout" disabled={loggingOut} onClick={logout}>{loggingOut ? 'Logging out…' : 'Log out'}</button>
        {logoutError && <p className="cb-error" role="alert">Couldn’t log out. {logoutError}</p>}
      </div>
    </aside>
    <main id="cloud-main" tabIndex={-1}>{children}</main>
  </div>
}

/** An older server ignores view=cards. Reload its matching UI before showing data. */
export function WorkspaceChanged() {
  return <Shell><p role="alert">The workspace version changed.</p>
    <button type="button" className="cb-btn cb-btn-primary" onClick={() => window.location.reload()}>Reload this page</button>
  </Shell>
}

export function StatusPill({ label, tone }: { label: string; tone: Tone }) {
  return <span className="cb-pill" data-tone={tone}>{label}</span>
}

export function Token({ model, seat }: { model: string; seat?: number }) {
  const info = modelInfo(model)
  // Logo comes from the model id; the ring color comes from the seat, so repeated models stay distinct.
  const style = seat ? { '--cb-seat': getSeatColor(seat - 1) } as CSSProperties : undefined
  return <span className="cb-token" data-seat={seat || undefined} style={style} title={seat ? `Seat ${seat}: ${info.name}` : info.name} aria-hidden="true"><LabLogo model={model} decorative /></span>
}

/** Models in seat order. Seat 1 moves first. */
export function SeatTokens({ models, labelled = false }: { models: string[]; labelled?: boolean }) {
  const names = models.map((m, i) => `seat ${i + 1} ${modelInfo(m).name}`).join(', ')
  return <ol className="cb-seats" data-labelled={labelled || undefined} aria-label={`Seating: ${names}`}>
    {models.map((model, i) => <li key={i}><Token model={model} seat={i + 1} />{labelled ? <span>{modelInfo(model).name}</span> : null}</li>)}
  </ol>
}

/** One tile per game, like the property squares along a board edge. */
export function GameTiles({ cells }: { cells: CampaignTile[] }) {
  const ordered = [...cells].sort((a, b) => a.execution_rank - b.execution_rank)
  return <ol className="cb-tiles" aria-hidden="true">
    {ordered.map(cell => <li key={cell.cell_index} data-tone={cellStatus(cell)[1]} />)}
  </ol>
}

export function Notice({ tone = 'warn', title, children, role }: { tone?: Tone; title: string; children?: ReactNode; role?: 'alert' | 'status' }) {
  return <section className="cb-notice" data-tone={tone} role={role}>
    <h2>{title}</h2>
    {children}
  </section>
}

/** Keep the retry receipt visible when a refreshed status clears the hold. */
export function AccountHold({ active, onDone }: { active: boolean; onDone: () => void }) {
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  async function retry() {
    setBusy(true)
    setMessage('')
    setError('')
    try {
      setMessage(await retryEligibleGames())
      onDone()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return <>
    {active ? <Notice tone="bad" title="Model requests are paused" role="alert">
      <p>OpenRouter stopped accepting requests. Check your key and credits, then retry eligible games. Games held by you, their campaign or another safety check stay paused.</p>
      <button className="cb-btn cb-btn-secondary" disabled={busy} onClick={retry}>{busy ? 'Retrying…' : 'Retry eligible games'}</button>
    </Notice> : null}
    {message && <p role="status">{message}</p>}
    {error && <p className="cb-error" role="alert">{error}</p>}
  </>
}

/** Runs the paid model connection check (preflight). Always asks first. */
export function CheckConnections({ onDone, label = 'Check model connections' }: { onDone?: (passed: boolean) => void; label?: string }) {
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState('')
  const lock = useRef(false)
  async function run() {
    if (lock.current) return
    if (!window.confirm('This sends short model requests through OpenRouter. Retries can add charges. Your OpenRouter balance or connected provider accounts pay for these requests. The check can take a few minutes. Continue?')) return
    lock.current = true; setBusy(true); setResult('')
    try {
      const report = await cloudRequest<{ passed?: boolean }>('/preflight/run', {})
      setResult(report?.passed ? 'All model connections passed.' : 'Some model connections failed. Check the OpenRouter key and credits, then try again.')
      onDone?.(Boolean(report?.passed))
    } catch (e) {
      setResult(errorText(e))
      onDone?.(false)
    } finally {
      lock.current = false; setBusy(false)
    }
  }
  return <div className="cb-check">
    <button className="cb-btn cb-btn-secondary" disabled={busy} onClick={() => void run()}>{busy ? 'Checking model connections…' : label}</button>
    <p role="status" aria-live="polite">{result}</p>
  </div>
}

export function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return <dl className="cb-facts">{rows.map(([term, value]) => <div key={term}><dt>{term}</dt><dd>{value}</dd></div>)}</dl>
}

/** Optional pause threshold on recorded spend. Explains that it is not a hard cap. */
export function BudgetField({ value, onChange, scope = 'game' }: { value: string; onChange: (text: string) => void; scope?: 'game' | 'campaign' }) {
  const id = useId()
  const { problem } = parseBudget(value)
  return <div className="cb-field">
    <label htmlFor={`${id}-budget`}>Pause at recorded spend <span className="cb-optional">(optional)</span></label>
    <p className="cb-hint" id={`${id}-budget-hint`}>{scope === 'campaign' ? 'Share this threshold across the whole campaign.' : 'Apply this threshold to each game.'} Further requests pause when recorded spend reaches this US dollar amount. An unreported charge also pauses execution and can prevent resuming permanently if it cannot be reconciled. Leave empty for no spend pause.</p>
    <div className="cb-money"><span aria-hidden="true">$</span><input id={`${id}-budget`} className="cb-input cb-input-short" inputMode="decimal" autoComplete="off" placeholder="None" value={value} aria-invalid={Boolean(problem) || undefined} aria-errormessage={problem ? `${id}-budget-error` : undefined} aria-describedby={`${id}-budget-hint ${id}-budget-note`} onChange={e => onChange(e.target.value)} /></div>
    {problem ? <p id={`${id}-budget-error`} className="cb-error" role="alert">{problem}</p> : null}
    <BudgetNote id={`${id}-budget-note`} />
  </div>
}

export function BudgetNote({ id }: { id?: string }) {
  return <details className="cb-disclosure cb-disclosure-small" id={id}>
    <summary>How the spend pause works</summary>
    <ul className="cb-reasons cb-hint">
      <li>This is not a guaranteed hard cap. Model requests already in flight can finish and push spend past the amount.</li>
      <li>Recorded spend counts the provider and OpenRouter charges reported for each call. It isn’t your free quota or your final invoice.</li>
      <li>If a call’s cost isn’t reported, the game pauses. Resume stays blocked until the charge can be reconciled; if that never happens, this capped run cannot continue.</li>
      <li>The threshold is saved with the run settings. Resume cannot bypass a reached threshold.</li>
      <li>Games use your existing provider funding. This app makes no purchases.</li>
    </ul>
  </details>
}
