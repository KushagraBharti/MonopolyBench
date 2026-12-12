import { useEffect, useState } from 'react'

/** One read per selection. Never show a previous result under a new heading. */
export function useResource<T>(key: string | null, load: (key: string, signal: AbortSignal) => Promise<T>) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<{ key: string; load: typeof load; attempt: number; data?: T; error?: string }>()
  useEffect(() => {
    if (key == null) return
    const controller = new AbortController()
    const { signal } = controller
    load(key, signal).then(
      data => { if (!signal.aborted) setResult({ key, load, attempt, data }) },
      err => {
        if (!signal.aborted) setResult({ key, load, attempt, error: err instanceof Error ? err.message : 'Request failed' })
      },
    )
    return () => controller.abort()
  }, [key, load, attempt])
  const current = result?.key === key && result?.load === load && result.attempt === attempt ? result : undefined
  return {
    data: current?.data, error: current?.error, loading: key != null && !current,
    previous: key != null && !current && result?.load === load && result.data ? { key: result.key, data: result.data } : undefined,
    retry: () => setAttempt(n => n + 1),
  }
}
