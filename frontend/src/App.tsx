import { LiveBenchPage } from '@/pages/LiveBenchPage'
import { GamesPage, LoginPage, GamePage, TestsPage } from '@/pages/CloudPages'
import { DashboardPage } from '@/pages/cloud/DashboardPage'
import { readOnlyCloud } from '@/net/ws'

const missingPage = <main className="p-6">
  <h1 className="text-xl font-black">Page not found</h1>
  <a className="bench-link mt-4" href="/">Return to MonopolyBench</a>
</main>

// Resolve before mounting so direct visits don't stall on a Suspense fallback.
export async function resolvePage() {
  const path = window.location.pathname.replace(/\/+$/, '') || '/'
  try {
    decodeURI(path)
  } catch {
    return missingPage
  }
  if (import.meta.env.VITE_MB_MODE === 'cloud') {
    if (path === '/login') return <LoginPage />
    if (path === '/' || path === '/dashboard') {
      // Old bookmarks filtered games on the root page; keep them working under Games.
      const legacy = new URLSearchParams(window.location.search)
      if (path === '/' && (legacy.has('status') || legacy.has('archived'))) {
        window.location.replace(`/games${window.location.search}`)
        return null
      }
      return <DashboardPage />
    }
    if (path === '/games' || (path === '/live' && readOnlyCloud)) return <GamesPage />
    if (path === '/games/new' || path === '/tests/new') {
      const { NewGamePage } = await import('@/pages/cloud/NewGamePage')
      return <NewGamePage mode={path === '/tests/new' ? 'smoke' : 'single'} />
    }
    if (/^\/games\/[^/]+$/.test(path)) return <GamePage />
    if (path === '/tests') return <TestsPage />
    if (path === '/exports') {
      const { ExportsPage } = await import('@/pages/cloud/ExportsPage')
      return <ExportsPage />
    }
    if (path === '/campaigns/new') {
      const { CreateCampaignPage } = await import('@/pages/cloud/CreateCampaignPage')
      return <CreateCampaignPage />
    }
    if (path === '/campaigns' || /^\/campaigns\/[^/]+$/.test(path)) {
      const { CampaignsRoute } = await import('@/pages/cloud/CampaignPages')
      return <CampaignsRoute />
    }
  }
  if (path.startsWith('/runs/') && (path.endsWith('/replay') || path.endsWith('/review'))) {
    const { ReplayReviewPage } = await import('@/pages/ReplayReviewPage')
    return <ReplayReviewPage />
  }
  if (path === '/runs' || path.startsWith('/runs/')) {
    const { RunsPage } = await import('@/pages/RunsPage')
    return <RunsPage />
  }
  if (path.startsWith('/models/')) {
    const { ModelDetailPage } = await import('@/pages/ModelDetailPage')
    return <ModelDetailPage />
  }
  if (path === '/batches' || path.startsWith('/batches/')) {
    const { BatchDashboardPage } = await import('@/pages/BatchDashboardPage')
    return <BatchDashboardPage />
  }
  if (path === '/research' || path.startsWith('/research/')) {
    const { ResearchArtifactsPage } = await import('@/pages/ResearchArtifactsPage')
    return <ResearchArtifactsPage />
  }
  if (path.startsWith('/micro/detail')) {
    const { MicroSuitePage } = await import('@/pages/MicroSuitePage')
    return <MicroSuitePage />
  }
  if (path === '/micro') {
    const { MicroDashboardPage } = await import('@/pages/MicroDashboardPage')
    return <MicroDashboardPage />
  }
  // The standard cloud server has no global runner or /ws endpoint.
  if (import.meta.env.VITE_MB_MODE === 'cloud') {
    if (readOnlyCloud) return missingPage
    const { LiveBenchPage: LocalLive } = await import('@/pages/LiveBenchPage')
    return <LocalLive />
  }
  return <LiveBenchPage />
}
