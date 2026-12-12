import { LiveBenchPage } from '@/pages/LiveBenchPage'
import { GamesPage, LoginPage, GamePage, TestsPage } from '@/pages/CloudPages'
import { CampaignsRoute } from '@/pages/cloud/CampaignPages'
import { CreateCampaignPage } from '@/pages/cloud/CreateCampaignPage'
import { NewGamePage } from '@/pages/cloud/NewGamePage'
import { DashboardPage } from '@/pages/cloud/DashboardPage'
import { ExportsPage } from '@/pages/cloud/ExportsPage'

// Resolve before mounting so direct visits don't stall on a Suspense fallback.
export async function resolvePage() {
  if (import.meta.env.VITE_MB_MODE === 'cloud') {
    const path = window.location.pathname.replace(/(.)\/+$/, '$1')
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
    if (path === '/games') return <GamesPage />
    if (path === '/games/new') return <NewGamePage />
    if (path.startsWith('/games/')) return <GamePage />
    if (path === '/tests') return <TestsPage />
    if (path === '/tests/new') return <NewGamePage mode="smoke" />
    if (path === '/exports') return <ExportsPage />
    if (path === '/campaigns/new') return <CreateCampaignPage />
    if (path === '/campaigns' || path.startsWith('/campaigns/')) return <CampaignsRoute />
  }
  const path = window.location.pathname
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
  if (path === '/micro' || path === '/micro/') {
    const { MicroDashboardPage } = await import('@/pages/MicroDashboardPage')
    return <MicroDashboardPage />
  }
  // Vite drops the unused branch at build time. Local home loads in one
  // request, while cloud only loads the live bench for legacy URLs.
  if (import.meta.env.VITE_MB_MODE === 'cloud') {
    const { LiveBenchPage: LocalLive } = await import('@/pages/LiveBenchPage')
    return <LocalLive />
  }
  return <LiveBenchPage />
}
