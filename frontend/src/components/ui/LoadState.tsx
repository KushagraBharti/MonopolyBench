export function LoadState({ error, retry, loading, label }: {
  error?: string; retry: () => void; loading: boolean; label: string
}) {
  if (loading) return <p role="status" className="p-3 text-xs font-bold">Loading {label}…</p>
  if (!error) return null
  return (
    <div role="alert" className="border-l-4 border-neo-pink bg-white p-3 text-xs break-words">
      <p className="font-bold">{error}</p>
      <button className="brutal-btn mt-2 px-3 py-1" onClick={retry}>Retry</button>
    </div>
  )
}
