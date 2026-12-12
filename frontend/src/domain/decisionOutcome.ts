/** Attempt artifacts can be provisional. Only the canonical summary proves resolution. */
export function isDecisionResolved(summary: { phase?: string | null } | null | undefined): boolean {
  return summary?.phase === 'decision_resolved'
}

export function hasFinalAction(bundle: { summary: { phase?: string | null } | null; final_action?: unknown }): boolean {
  return isDecisionResolved(bundle.summary) && bundle.final_action != null
}
