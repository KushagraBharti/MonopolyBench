/** Empty is the only way to opt out. A pasted $ or hexadecimal input must not change the limit. */
export function parseBudget(text: string): { value: number | null; problem: string } {
  if (!text.trim()) return { value: null, problem: '' }
  const amount = text.trim().replace(/^\$\s*/, '')
  const value = Number(amount)
  if (!/^\+?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(amount) || !Number.isFinite(value) || value <= 0) {
    return { value: null, problem: 'Enter a dollar amount above $0, or leave it empty for no pause.' }
  }
  return { value, problem: '' }
}

/** Show the exact pause threshold, including fractions of a cent. */
export function budgetLabel(value: number) {
  const cents = value.toFixed(2)
  return `$${Number(cents) === value ? cents : value}`
}
