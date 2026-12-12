import { useEffect, useRef, useState } from 'react';
import { getApiBaseUrl, subscribeLive } from '@/net/ws';
import { useGameStore } from '@/state/store';
import type { LocalRunStatus } from '@contracts/local';
import { Board } from '@/components/board/Board';
import { BoardEffectsLayer } from '@/components/board/BoardEffectsLayer';
import { PlayerStackPanel } from '@/components/panels/PlayerStackPanel';
import { EventFeed } from '@/components/feed/EventFeed';
import { ChatFeed } from '@/components/feed/ChatFeed';
import { GameControls } from '@/components/panels/GameControls';
import { Inspector } from '@/components/panels/Inspector';
import { AuctionPanel } from '@/components/panels/AuctionPanel';
import { TradeInspectorPanel } from '@/components/panels/TradeInspectorPanel';
import { NeoBadge } from '@/components/ui/NeoPrimitive';
import { cn } from '@/components/ui/cn';
import { GO_INDEX, JAIL_INDEX } from '@/domain/monopoly/constants';
import type { Event } from '@/net/contracts';

export const LiveBenchPage = () => {
  const setStatus = useGameStore((state) => state.setStatus);
  const setSnapshot = useGameStore((state) => state.setSnapshot);
  const pushEvent = useGameStore((state) => state.pushEvent);
  const setRunStatus = useGameStore((state) => state.setRunStatus);
  const setEventHighlight = useGameStore((state) => state.setEventHighlight);
  const highlights = useGameStore((state) => state.ui);
  const snapshot = useGameStore((state) => state.snapshot);
  const connection = useGameStore((state) => state.connection);
  const runStatus = useGameStore((state) => state.runStatus);
  const logResetId = useGameStore((state) => state.logResetId);
  const latestEvent = useGameStore((state) => state.events[0]);
  const highlightTimerRef = useRef<number | null>(null);
  const [rightTab, setRightTab] = useState<'Events' | 'Feed'>('Events');
  const inspectorOpen = useGameStore(state => state.inspectorOpen);
  const setInspectorOpen = useGameStore(state => state.setInspectorOpen);

  const active = snapshot?.phase !== 'GAME_OVER'
    ? snapshot?.players.find(player => player.player_id === snapshot.active_player_id)
    : undefined;
  const runState = runStatus.error ? 'FAILED'
    : runStatus.running ? runStatus.paused ? 'PAUSED' : 'RUNNING'
    : !runStatus.runId ? 'IDLE'
    : runStatus.stopped || snapshot?.run_id !== runStatus.runId || snapshot.phase !== 'GAME_OVER' ? 'STOPPED'
    : 'ENDED';

  useEffect(() => {
    let fallback: AbortController | null = null;
    let timer: number;
    function update(data: LocalRunStatus) {
      setRunStatus({
        running: data.running, paused: data.paused ?? false, runId: data.run_id,
        turnIndex: data.turn_index, connectedClients: data.connected_clients,
        players: data.players ?? [], stopped: data.stopped, error: data.error,
      });
    }
    function stopPolling() {
      window.clearTimeout(timer);
      fallback?.abort();
      fallback = null;
    }
    // Older servers ignore the query. Poll only until a live status arrives,
    // and again if the socket disconnects while a game is running.
    function startPolling() {
      if (fallback) return;
      fallback = new AbortController();
      const { signal } = fallback;
      async function poll() {
        const previous = useGameStore.getState().runStatus;
        try {
          if (document.hidden) return;
          const res = await fetch(`${getApiBaseUrl()}/run/status`, { signal });
          if (!res.ok) return;
          const data = await res.json();
          if (!signal.aborted && previous === useGameStore.getState().runStatus) update(data);
        } catch {
          // Keep the last confirmed status while reconnecting.
        } finally {
          if (!signal.aborted) timer = window.setTimeout(poll, 2500);
        }
      }
      timer = window.setTimeout(poll, 800);
    }
    startPolling();
    const unsubscribe = subscribeLive({
      onSnapshot: setSnapshot,
      onEvent: pushEvent,
      onRunStatus: status => { stopPolling(); update(status); },
      onStatusChange(status, error) {
        setStatus(status, error);
        if (status === 'disconnected') startPolling();
      },
    });
    return () => { unsubscribe(); stopPolling(); };
  }, [pushEvent, setRunStatus, setSnapshot, setStatus]);

  useEffect(() => {
    if (!latestEvent) return;
    const highlightIndices = getHighlightIndices(latestEvent);
    if (!highlightIndices.length) return;
    setEventHighlight(highlightIndices);
    if (highlightTimerRef.current) {
      window.clearTimeout(highlightTimerRef.current);
    }
    highlightTimerRef.current = window.setTimeout(() => {
      setEventHighlight(null);
    }, 1400);
  }, [latestEvent, setEventHighlight]);

  useEffect(() => () => {
    if (highlightTimerRef.current) window.clearTimeout(highlightTimerRef.current);
  }, []);

  const badge = runState === 'FAILED' ? 'error' : runState === 'RUNNING' ? 'info' : runState === 'PAUSED' ? 'warning' : runState === 'ENDED' ? 'success' : 'neutral';

  return <>
    <div inert={inspectorOpen || undefined} className="grid grid-cols-1 min-h-screen bg-neo-bg font-sans text-black [overflow-wrap:anywhere] lg:h-dvh lg:grid-cols-[18rem_minmax(0,1fr)_18rem] xl:grid-cols-[22rem_minmax(0,1fr)_21rem] lg:grid-rows-[auto_minmax(0,1fr)] lg:overflow-hidden 2xl:grid-cols-[24rem_minmax(0,1fr)_23rem]">
      <header className="border-b-2 border-black bg-white lg:col-start-1 lg:row-start-1 lg:border-r-2 lg:border-b lg:border-b-black/10">
        <div className="space-y-2.5 px-3 py-2.5 border-b-2 border-black bg-neo-bg/60">
          <div className="flex flex-wrap items-center justify-between gap-1">
            <h1 className="text-base font-black uppercase leading-none">Monopoly<span className="text-neo-pink ml-0.5">Bench</span></h1>
            <div className="flex items-center gap-1.5">
              <span role="status" title={connection.lastError ?? connection.status} className={cn(
                'size-2 rounded-full', connection.status === 'connected' ? 'bg-green-600' : 'bg-neo-pink animate-pulse'
              )}><span className="sr-only">Live updates {connection.status}</span></span>
              <NeoBadge variant={badge}>{runState}</NeoBadge>
            </div>
          </div>
          <nav aria-label="Benchmark tools" className="flex flex-wrap gap-2">
            <a href="/micro/detail" className="bench-link">Micro Suite</a>
            <a href="/batches" className="bench-link">Batches</a>
            <a href="/runs" className="bench-link">Runs</a>
            {runStatus.runId && <a href={`/runs/${encodeURIComponent(runStatus.runId)}/replay`} className="bench-link">Replay</a>}
          </nav>
        </div>
        <div className="p-2">
          <GameControls />
          {connection.status === 'disconnected' && <p role="status" className="mt-2 text-xs font-bold text-red-800">
            Updates disconnected. Showing the last received state.
          </p>}
          {snapshot && snapshot.run_id !== 'idle' && <div className="mt-2 flex flex-wrap items-baseline gap-x-2 gap-y-1 border-t border-black/15 pt-2 text-xs font-bold">
            <span className="font-mono tabular-nums">Turn {snapshot.turn_index}</span>
            {active && <span className="text-neo-blue">{active.name || active.player_id}</span>}
            <span className="ml-auto text-[10px] uppercase tracking-wide text-gray-600">{snapshot.phase.replaceAll('_', ' ')}</span>
          </div>}
          {runStatus.error && <p role="alert" className="mt-2 text-xs font-bold text-red-800">{runStatus.error}</p>}
        </div>
      </header>

      <main className="relative flex min-w-0 items-center justify-center overflow-hidden p-2 sm:p-4 lg:col-start-2 lg:row-start-1 lg:row-span-2">
        <div className="bench-backdrop" />
        <Board
          key={snapshot?.run_id}
          inspectable={!!snapshot}
          spaces={snapshot?.board ?? []}
          players={snapshot?.run_id === 'idle' ? [] : snapshot?.players ?? []}
          activePlayerId={snapshot?.active_player_id ?? null}
          phase={snapshot?.phase}
          highlightState={highlights}
          overlay={<BoardEffectsLayer key={logResetId} />}
          label={`Monopoly board at turn ${snapshot?.turn_index ?? 0}`}
          className="z-10 aspect-square w-full max-w-[min(100%,calc(100dvh-2rem))] p-1 sm:p-3"
        />
      </main>

      <aside aria-label="Players" className="space-y-2 p-2 min-h-0 border-t-2 border-black bg-white/60 brutal-scroll lg:col-start-1 lg:row-start-2 lg:border-t-0 lg:border-r-2 lg:overflow-y-auto">
        <PlayerStackPanel />
        {snapshot?.auction && <AuctionPanel auction={snapshot.auction} players={snapshot.players} />}
        {snapshot?.trade && <TradeInspectorPanel trade={snapshot.trade} players={snapshot.players} />}
      </aside>

      <aside aria-label="Activity" className="flex flex-col h-[75vh] min-h-[22rem] border-t-2 border-black bg-white lg:col-start-3 lg:row-start-1 lg:row-span-2 lg:h-full lg:min-h-0 lg:border-l-2 lg:border-t-0">
        <div className="px-3 py-2.5 border-b-2 border-black flex flex-wrap items-center gap-2 bg-neo-bg/60">
          {(['Events', 'Feed'] as const).map(tab => (
            <button key={tab} type="button" className="bench-link" aria-pressed={rightTab === tab} onClick={() => setRightTab(tab)}>
              {tab}
            </button>
          ))}
          <button className="bench-link" type="button" aria-haspopup="dialog" title="Open Inspector" onClick={() => setInspectorOpen(true)}>Inspector</button>
          <span className="ml-auto text-[10px] font-bold uppercase text-gray-600">Turn</span>
          <span className="text-lg font-mono font-black tabular-nums">{snapshot?.turn_index ?? 0}</span>
        </div>
        <div className="flex-1 min-h-0 relative">
          {rightTab === 'Events' ? <EventFeed key={logResetId} /> : <ChatFeed key={logResetId} />}
        </div>
      </aside>
    </div>
    {inspectorOpen && <Inspector />}
  </>;
}


const getHighlightIndices = (event: Event): number[] => {
  switch (event.type) {
    case 'PLAYER_MOVED': {
      const indices = [event.payload.to];
      if (event.payload.passed_go) {
        indices.push(GO_INDEX);
      }
      return indices;
    }
    case 'PROPERTY_PURCHASED':
    case 'PROPERTY_TRANSFERRED':
    case 'RENT_PAID':
      return [event.payload.space_index];
    case 'SENT_TO_JAIL':
      return [JAIL_INDEX];
    default:
      return [];
  }
};
