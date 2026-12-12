import { useEffect, useMemo, useState } from 'react'
import { fetchDecisionBundle, type DecisionBundle } from '@/net/decisions'

/** Keep a provisional record visible while refreshing only that same decision. */
export function useDecisionBundle(runId: string, decisionId: string, jobId?: string, revision?: string | number) {
  const identity = useMemo(() => ({ runId, decisionId, jobId }), [runId, decisionId, jobId])
  const [reload, setReload] = useState(0)
  const [result, setResult] = useState<{
    identity: typeof identity
    revision?: string | number
    reload: number
    bundle?: DecisionBundle
    error?: string
  }>()
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    const request = { identity, revision, reload }
    fetchDecisionBundle(identity.runId, identity.decisionId, identity.jobId, signal).then(
      bundle => { if (!signal.aborted) setResult({ ...request, bundle }) },
      error => {
        if (!signal.aborted) setResult({ ...request, error: error instanceof Error ? error.message : 'Could not load this decision.' })
      },
    )
    return () => controller.abort()
  }, [identity, revision, reload])
  const shown = result?.identity === identity ? result : undefined
  const loading = !shown || shown.revision !== revision || shown.reload !== reload
  return { bundle: shown?.bundle, loading, error: loading ? undefined : shown?.error, refresh: () => setReload(n => n + 1) }
}
