import { useEffect, useRef, useState } from 'react'
import type { StateSnapshot } from '@/net/contracts'
import { Board } from './Board'

type Props = {
  snapshot: StateSnapshot
  active: boolean
  playerModels: Record<string, string>
}

/** Keep the card's size and link in place. Render the same board as the live
 * view only near the viewport, always from the latest poll's snapshot. */
export function BoardThumbnail({ snapshot, active, playerModels }: Props) {
  const frame = useRef<HTMLDivElement>(null)
  const [nearby, setNearby] = useState(typeof IntersectionObserver === 'undefined')
  useEffect(() => {
    if (!frame.current || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver(([entry]) => setNearby(entry.isIntersecting), {
      rootMargin: '600px 0px',
    })
    observer.observe(frame.current)
    return () => observer.disconnect()
  }, [])

  return <div className="cloud-thumbnail" ref={frame}>
    {nearby && <Board spaces={snapshot.board} players={snapshot.players}
      activePlayerId={active ? snapshot.active_player_id : null}
      phase={snapshot.phase} playerModels={playerModels} />}
  </div>
}
