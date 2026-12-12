import { useId, useState, type FormEvent } from 'react'
import { cloudRequest, type GamePrepareRequest } from '@/net/jobs'
import type { GameReview, GameLinks } from '@contracts/cloud'
import { BudgetField, BudgetNote, SeatTokens, Shell, Token } from './CloudShell'
import { budgetLabel, parseBudget } from '@/domain/spend'
import { EFFORTS, capitalize, modelInfo, ROSTER, settingsLine, type Effort } from './cloudUi'
import { usePreparation } from './usePreparation'

type Mode = 'single' | 'smoke'
const MAX_SINGLE_TURNS = 10000

interface Form { seats: string[]; effort: Effort; fullGame: boolean; turns: number; budget: string; count: number }

function formProblem(mode: Mode, form: Form) {
  const turns = form.turns
  if (mode === 'smoke') {
    if (!Number.isInteger(turns) || turns < 5 || turns > 10) return 'Choose a turn limit from 5 to 10.'
    if (!Number.isInteger(form.count) || form.count < 1 || form.count > 20) return 'Choose from 1 to 20 test games.'
  } else if (!form.fullGame && (!Number.isInteger(turns) || turns < 1 || turns > MAX_SINGLE_TURNS)) {
    return `Choose a turn limit from 1 to ${MAX_SINGLE_TURNS}, or play the full game.`
  }
  return parseBudget(form.budget).problem
}

/** Single games default to full length. Model tests cap each game at 10 turns. */
export function NewGamePage({ mode = 'single' }: { mode?: Mode }) {
  const smoke = mode === 'smoke'
  const home = smoke ? '/tests' : '/games'
  const endpoint = smoke ? '/smoke' : '/games'
  const [form, setForm] = useState<Form>({ seats: ROSTER, effort: 'medium', fullGame: true, turns: smoke ? 5 : 200, budget: '', count: 1 })
  const { preparation, heading, error, setError, busy, prepare, submit, back } = usePreparation<GameReview>(endpoint + '/prepare')
  const ids = useId()
  const configs = preparation?.configs ?? []
  const budget = configs[0]?.cost_budget
  const noun = form.count === 1 ? 'test game' : 'test games'

  function update(next: Partial<Form>) {
    setForm({ ...form, ...next })
    setError('')
  }

  function review(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const problem = formProblem(mode, form)
    if (problem) {
      setError(problem)
      e.currentTarget.querySelector<HTMLInputElement>('input:invalid, input[aria-invalid="true"]')?.focus()
      return
    }
    const request: GamePrepareRequest = {
      models: form.seats,
      effort: form.effort,
      max_turns: smoke || !form.fullGame ? form.turns : null,
      cost_budget: parseBudget(form.budget).value,
      ...(smoke ? { count: form.count } : {}),
    }
    void prepare(request, p => Array.isArray(p.configs) && p.configs.length === form.count
      && p.configs.every(c => c.run_id && c.max_turns === request.max_turns && (c.cost_budget ?? null) === request.cost_budget
        && Array.isArray(c.players) && c.players.length === form.seats.length
        && c.players.every(player => player.openrouter_model_id && player.reasoning?.effort)))
  }

  function start() {
    void submit(async body => {
      const jobs = await cloudRequest<GameLinks>(endpoint + '?summary=true', body)
      if (!Array.isArray(jobs) || jobs.length !== configs.length || jobs.some(job => !job?.job_id)) {
        throw new Error(`The server did not confirm the launch. Check ${smoke ? 'Tests' : 'Games'} before trying again.`)
      }
      window.location.assign(jobs.length === 1 ? `/games/${encodeURIComponent(jobs[0].job_id)}` : home)
    })
  }

  const step = preparation ? <div className="cb-review">
    <p>{configs.length === 1 ? 'The game starts' : `All ${configs.length} test games start`} only when you press Start.</p>
    {configs.map((config, i) => <article className="cb-test-row" key={config.run_id}>
      <strong>{mode === 'single' ? 'Your game' : `Test game ${i + 1}`}</strong>
      <SeatTokens models={config.players.map(p => p.openrouter_model_id)} labelled />
      <small>{settingsLine(config)}</small>
      <small className="cb-meta">Seed <code>{config.seed}</code> · Run <code>{config.run_id}</code></small>
    </article>)}
    {preparation.demo === true ? <section className="cb-section">
      <h2>Demo mode</h2>
      <p>Local mock models will play. No provider charges apply.</p>
    </section> : <section className="cb-section">
      <h2>Billing</h2>
      <p>{mode === 'single' ? 'The game is' : 'Test games are'} paid from your existing provider funding: your OpenRouter balance, or your own provider accounts for any keys connected to OpenRouter. This app makes no purchases. Cost depends on the models, how long the game runs and how much they reason.</p>
      {budget != null ? <p>{mode === 'single' ? 'The game pauses' : 'Each test game pauses'} once its recorded spend reaches {budgetLabel(budget)}. In-flight requests can exceed this threshold.</p> : <p>No spend pause is set.</p>}
      <BudgetNote />
    </section>}
    <p className="cb-hint">{mode === 'single' ? 'A single game is not a balanced research campaign: seats don’t rotate and it isn’t paired with other boards. Its moves, prompts and replay files are still saved like any other game.' : 'Test games are excluded from research. Their files are still saved.'}</p>
    {error ? <p className="cb-error" role="alert">{error}</p> : null}
    <div className="cb-actions">
      <button className="cb-btn cb-btn-primary" disabled={busy} onClick={start}>{busy ? 'Starting…' : mode === 'single' ? 'Start game' : `Start ${configs.length} ${noun}`}</button>
      <button className="cb-btn cb-btn-ghost" disabled={busy} onClick={back}>Back to settings</button>
    </div>
  </div> : <form onSubmit={review} noValidate><fieldset className="cb-form" disabled={busy}>
    <fieldset className="cb-field">
      <legend>Players</legend>
      <p className="cb-hint">Seat 1 moves first. You can pick the same model more than once.</p>
      <div className="cb-seat-picks">
        {form.seats.map((model, i) => <label className="cb-seat-pick" key={i}>
          <span>Seat {i + 1}</span>
          <span className="cb-seat-select"><Token model={model} /><select className="cb-input" value={model} onChange={e => update({ seats: form.seats.map((m, n) => n === i ? e.target.value : m) })}>{ROSTER.map(m => <option key={m} value={m}>{modelInfo(m).name}</option>)}</select></span>
        </label>)}
      </div>
    </fieldset>

    <fieldset className="cb-field">
      <legend>Reasoning effort</legend>
      <p className="cb-hint">Used by every seat. Research campaigns use medium.</p>
      <div className="cb-choices">
        {EFFORTS.map(effort => <label key={effort} className="cb-choice"><input type="radio" name={`${ids}-effort`} checked={form.effort === effort} onChange={() => update({ effort })} /><span>{capitalize(effort)}</span></label>)}
      </div>
    </fieldset>

    {mode === 'single' ? <fieldset className="cb-field">
      <legend>Turn limit</legend>
      <p className="cb-hint">A full game plays until one player is left.</p>
      <div className="cb-choices">
        <label className="cb-choice"><input type="radio" name={`${ids}-turns`} checked={form.fullGame} onChange={() => update({ fullGame: true })} /><span>Full game</span></label>
        <label className="cb-choice"><input type="radio" name={`${ids}-turns`} checked={!form.fullGame} onChange={() => update({ fullGame: false })} /><span>Stop after a number of turns</span></label>
      </div>
      {!form.fullGame ? <div className="cb-inline-field">
        <label htmlFor={`${ids}-turn-count`}>Turns</label>
        <input id={`${ids}-turn-count`} className="cb-input cb-input-short" required type="number" inputMode="numeric" min={1} max={MAX_SINGLE_TURNS} value={Number.isFinite(form.turns) ? form.turns : ''} onChange={e => update({ turns: e.target.valueAsNumber })} />
        <span className="cb-hint">1 to {MAX_SINGLE_TURNS.toLocaleString()}.</span>
      </div> : null}
    </fieldset> : <div className="cb-field-row">
      <label className="cb-field">Turn limit<input className="cb-input cb-input-short" required type="number" inputMode="numeric" min={5} max={10} value={Number.isFinite(form.turns) ? form.turns : ''} onChange={e => update({ turns: e.target.valueAsNumber })} /><small className="cb-hint">5 to 10</small></label>
      <label className="cb-field">Games<input className="cb-input cb-input-short" required type="number" inputMode="numeric" min={1} max={20} value={Number.isFinite(form.count) ? form.count : ''} onChange={e => update({ count: e.target.valueAsNumber })} /><small className="cb-hint">1 to 20</small></label>
    </div>}

    <BudgetField value={form.budget} onChange={budget => update({ budget })} />

    {error ? <p className="cb-error" role="alert">{error}</p> : null}
    <div className="cb-actions">
      <button className="cb-btn cb-btn-primary" disabled={busy}>{busy ? 'Preparing review…' : mode === 'single' ? 'Review game' : 'Review test games'}</button>
      <button type="button" className="cb-btn cb-btn-ghost" disabled={busy} onClick={() => window.location.assign(home)}>Cancel</button>
    </div>
    <p className="cb-hint">Reviewing draws the board. Nothing is played or charged until you start.</p>
  </fieldset></form>

  return <Shell>
    <div className="cb-page cb-wizard">
      <a className="cb-back" href={home}>{smoke ? 'Tests' : 'Games'}</a>
      <h1 ref={heading} tabIndex={-1}>{preparation ? 'Review and start' : smoke ? 'New model test' : 'New game'}</h1>
      {!preparation && <p className="cb-lede">{smoke
        ? 'Short games of 5 to 10 turns, to check that every model responds. Tests are excluded from research and are separate from campaigns.'
        : <>Pick any four models and settings, review, then start. For a balanced study where every model plays every seat, <a href="/campaigns/new">create a campaign</a> instead.</>}</p>}
      {step}
    </div>
  </Shell>
}
