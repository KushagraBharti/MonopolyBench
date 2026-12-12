import { readJson } from './http'

export type { CloudJob, CloudCampaign, CloudLive, CloudConfig, CampaignCell, CampaignPreparation, CampaignReadiness, CampaignPlannedCell, GamePrepareRequest, GamePreparation, CloudExport, CloudStatus, CloudDashboard } from '@contracts/cloud'

export const CLOUD_API = (import.meta.env.VITE_API_BASE || '/api').replace(/\/$/, '')
export async function cloudRequest<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(CLOUD_API + path, {
    credentials: 'include',
    signal,
    ...(body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  if (response.status === 401 && window.location.pathname !== '/login') window.location.assign('/login')
  return readJson<T>(response)
}
