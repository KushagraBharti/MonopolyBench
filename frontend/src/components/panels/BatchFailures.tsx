import type { MicroLeaderboard } from '@/net/contracts'

export function BatchFailures({ leaderboard }: { leaderboard: MicroLeaderboard | null }) {
  const failures = Object.entries(leaderboard?.failed_by_model ?? {}).filter(([, count]) => count > 0)
  if (!failures.length) return null
  return <div role="status" className="mt-3 rounded-[4px] border border-black bg-neo-yellow/20 p-3 text-sm break-words">
    <p>Scores include completed scenarios only.</p>
    {failures.map(([model, count]) => <p key={model}>{count} failed for {model}.</p>)}
  </div>
}
