import type { Event, StateSnapshot } from '@/net/contracts'

import type { LocalMessage, LocalRunStatus } from '@contracts/local'

export type ConnectionStatus = 'connecting' | 'connected' | 'disconnected'

type WsHandlers = {
  onRunStatus: (data: LocalRunStatus) => void
  onSnapshot: (payload: StateSnapshot) => void
  onEvent: (payload: Event) => void
  onStatusChange: (status: ConnectionStatus, error?: string) => void
}

const DEV_PORTS = new Set(['5173', '4173'])
const envBase = import.meta.env?.VITE_API_BASE
// The cloud archive has GET endpoints for local runs and scenarios only.
export const readOnlyCloud = import.meta.env?.VITE_MB_MODE === 'cloud' && (!envBase || /^\/api\/?$/.test(envBase))

export const getApiBaseUrl = (): string => {
  if (envBase) {
    return envBase.replace(/\/$/, '')
  }
  if (import.meta.env.VITE_MB_MODE === 'cloud') return `${window.location.origin}/api`
  const protocol = window.location.protocol === 'https:' ? 'https' : 'http'
  const hostname = window.location.hostname || '127.0.0.1'
  const isViteDevPort = /^51\d{2}$/.test(window.location.port)
  const port = DEV_PORTS.has(window.location.port) || isViteDevPort || !window.location.port ? '8000' : window.location.port
  return `${protocol}://${hostname}:${port}`
}

/** Subscribe until unmount. A stale socket must never mark its replacement offline. */
export function subscribeLive({ onRunStatus, onSnapshot, onEvent, onStatusChange }: WsHandlers) {
  const url = new URL(import.meta.env.VITE_WS_URL || getApiBaseUrl().replace(/^http/, 'ws') + '/ws', window.location.href)
  url.searchParams.set('status', '1')
  let socket: WebSocket
  let timer: number | undefined
  let failures = 0

  function connect() {
    onStatusChange('connecting')
    socket = new WebSocket(url)
    let live = false
    let openedAt = 0

    function offline(error?: string) {
      live = false
      onStatusChange('disconnected', error)
    }

    socket.onopen = () => {
      openedAt = Date.now()
      live = true
      onStatusChange('connected')
    }
    socket.onmessage = event => {
      let message: LocalMessage
      try {
        message = JSON.parse(event.data)
      } catch {
        return offline('Malformed message')
      }
      if (!message?.payload) return offline('Malformed message')
      switch (message.type) {
        case 'STATUS': onRunStatus(message.payload); break
        case 'SNAPSHOT': onSnapshot(message.payload); break
        case 'EVENT': onEvent(message.payload); break
        case 'ERROR': return offline(message.payload.message)
        default: return
      }
      if (!live) {
        live = true
        onStatusChange('connected')
      }
    }
    socket.onerror = () => offline('WebSocket error')
    socket.onclose = () => {
      offline()
      if (openedAt && Date.now() - openedAt > 10000) failures = 0
      timer = window.setTimeout(connect, Math.min(500 * 2 ** failures++, 5000))
    }
  }

  connect()
  return () => {
    window.clearTimeout(timer)
    socket.onopen = socket.onclose = socket.onmessage = socket.onerror = null
    socket.close()
  }
}
