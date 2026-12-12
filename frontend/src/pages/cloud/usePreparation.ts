import { useRef, useState } from 'react'
import type { GameStartRequest } from '@contracts/cloud'
import { cloudRequest } from '@/net/jobs'
import { errorText } from './cloudUi'

type Draw<T> = { settings: string; review: T; idempotencyKey: string }

/** Going back and reviewing unchanged settings must reuse both the draw and the submission key. */
export function usePreparation<T extends { preparation_id: string }>(path: string) {
  const [current, setCurrent] = useState<Draw<T> | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const last = useRef<Draw<T> | null>(null)
  const locked = useRef(false)
  const heading = useRef<HTMLHeadingElement>(null)

  function show(draw: Draw<T> | null) {
    setError('')
    setCurrent(draw)
    requestAnimationFrame(() => heading.current?.focus())
  }

  async function prepare(request: object, complete: (review: T) => boolean) {
    if (locked.current) return
    const settings = JSON.stringify(request)
    if (last.current?.settings === settings) return show(last.current)
    locked.current = true
    setBusy(true)
    setError('')
    try {
      const review = await cloudRequest<T>(path + '?summary=true', request)
      if (!review?.preparation_id || !complete(review)) {
        throw new Error('The server returned an incomplete review. Check your settings and try again.')
      }
      last.current = { settings, review, idempotencyKey: crypto.randomUUID() }
      show(last.current)
    } catch (e) {
      setError(errorText(e))
    } finally {
      locked.current = false
      setBusy(false)
    }
  }

  async function submit(send: (body: GameStartRequest) => Promise<void>) {
    if (!current || locked.current) return
    locked.current = true
    setBusy(true)
    setError('')
    try {
      // Stay locked through navigation. A failed response may be retried with the original key.
      await send({ preparation_id: current.review.preparation_id, idempotency_key: current.idempotencyKey })
    } catch (e) {
      setError(errorText(e))
      locked.current = false
      setBusy(false)
    }
  }

  return { heading, busy, error, setError, prepare, submit, back: () => show(null), preparation: current?.review }
}
