type Row = Record<string, unknown>

export function record(value: unknown): Row {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Row : {}
}

export function records(value: unknown): Row[] {
  return Array.isArray(value) ? value.filter(v => v && typeof v === 'object' && !Array.isArray(v)) : []
}

const number = new Intl.NumberFormat('en-US', { maximumFractionDigits: 6 })
const percent = new Intl.NumberFormat('en-US', { style: 'percent', maximumFractionDigits: 2 })
const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 10 })

export function valueText(value: unknown) {
  if (typeof value === 'string' && value) return value
  return typeof value === 'number' && Number.isFinite(value) ? number.format(value) : '—'
}

export function rate(value: unknown) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  if (value > 0 && value < 0.0001) return '<0.01%'
  if (value < 1 && value > 0.9999) return '>99.99%'
  return percent.format(value)
}

export function dollars(value: unknown) {
  return typeof value === 'number' && Number.isFinite(value) ? usd.format(value) : '—'
}

// Old reports may contain a numeric subtotal even when some calls weren't billed.
export function costMetric(report: Row): [string, string] {
  const total = report.total_cost ?? report.total_actual_cost ?? record(report.totals).cost
  const partial = report.cost_coverage === 'partial_or_missing' || Number(report.missing_cost_attempt_count) > 0 ||
    (total == null && report.known_cost_subtotal != null)
  return partial ? ['Partial cost (USD)', dollars(report.known_cost_subtotal ?? total)] : ['Cost (USD)', dollars(total)]
}

// Legacy usage reports tracked missing attempts before token_coverage existed.
export function tokenMetric(report: Row): [string, unknown] {
  const total = record(report.totals).total_tokens
  const partial = report.token_coverage === 'partial_or_missing' || Number(report.missing_token_attempt_count) > 0 ||
    Number(report.missing_usage_attempt_count) > 0 || (total == null && report.known_token_subtotal != null)
  return partial ? ['Partial tokens', report.known_token_subtotal ?? total] : ['Reported tokens', total]
}

// Historical joined_result_count can cover the source batch, including other suites.
export function scenarioResults(report: Row, join: Row) {
  const rows = records(join.scenario_rows ?? report.scenarios)
  const count = rows.length && rows.every(row => typeof row.result_count === 'number')
    ? rows.reduce((n, row) => n + Number(row.result_count), 0) : undefined
  return { rows, count }
}

export function replayPass(report: Row, type?: 'state' | 'artifact') {
  const key = type ? type + '_' : ''
  const statuses = record(report[key + 'status_counts'])
  const count = report.run_count
  const passed = statuses.passed ?? (Object.keys(statuses).length ? 0 : undefined)
  const fraction = rate(report[key + 'pass_rate'])
  if (count === 0) return '—'
  if (count == null || passed == null) return fraction
  const counts = valueText(passed) + ' / ' + valueText(count)
  return fraction === '—' ? counts : counts + ' (' + fraction + ')'
}
