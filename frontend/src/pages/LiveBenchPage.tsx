import { useEffect, useMemo, useRef, useState } from 'react';
import { getApiBaseUrl, getWsUrl, WsClient } from '@/net/ws';
import { useGameStore, type RunStatusPlayer } from '@/state/store';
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
  const apiBase = useMemo(() => getApiBaseUrl(), []);
  const highlightTimerRef = useRef<number | null>(null);
  const [rightTab, setRightTab] = useState<'Events' | 'Feed'>('Events');
  const inspectorOpen = useGameStore(state => state.inspectorOpen);
  const setInspectorOpen = useGameStore(state => state.setInspectorOpen);

  const runState = useMemo(() => {
    if (runStatus.running && runStatus.paused) return 'PAUSED';
    if (runStatus.running) return 'RUNNING';
    if (snapshot?.phase === 'GAME_OVER' && runStatus.runId) return 'ENDED';
    if (runStatus.runId) return 'STOPPED';
    return 'IDLE';
  }, [runStatus.running, runStatus.paused, runStatus.runId, snapshot?.phase]);

  useEffect(() => {
    const client = new WsClient(getWsUrl(), {
      onHello: (payload) => setRunStatus({ runId: payload.run_id }),
      onSnapshot: setSnapshot,
      onEvent: pushEvent,
      onError: (payload) => setStatus('disconnected', payload.message),
      onStatusChange: setStatus,
    });
    client.connect();
    return () => client.close();
  }, [pushEvent, setRunStatus, setSnapshot, setStatus]);

  useEffect(() => {
    let active = true;
    let timer: number;
    const fetchStatus = async () => {
      const previous = useGameStore.getState().runStatus;
      try {
        const res = await fetch(`${apiBase}/run/status`);
        if (!res.ok) return;
        const data = (await res.json()) as {
          running: boolean;
          paused?: boolean;
          run_id: string | null;
          turn_index: number | null;
          connected_clients: number;
          players?: RunStatusPlayer[];
        };
        // A control action or new connection can supersede an in-flight poll.
        const current = useGameStore.getState().runStatus;
        if (!active || current.running !== previous.running || current.paused !== previous.paused ||
            (current.runId !== previous.runId && current.runId !== data.run_id)) return;
        setRunStatus({
          running: data.running,
          paused: data.paused ?? false,
          runId: data.run_id,
          turnIndex: data.turn_index ?? null,
          connectedClients: data.connected_clients,
          players: data.players ?? [],
        });
      } catch {
        // Keep the last known status through transient connection loss.
      } finally {
        if (active) timer = window.setTimeout(fetchStatus, 2500);
      }
    };
    fetchStatus();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [apiBase, setRunStatus]);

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

  const button = 'inline-flex min-h-8 items-center justify-center rounded-[2px] border-[1.5px] border-black bg-white px-2 text-[10px] font-bold uppercase shadow-neo-sm hover:-translate-y-px hover:shadow-neo transition-all duration-100';
  const badge = runState === 'RUNNING' ? 'info' : runState === 'PAUSED' ? 'warning' : runState === 'ENDED' ? 'success' : 'neutral';

  return <>
    <div inert={inspectorOpen || undefined} className="grid grid-cols-1 min-h-screen bg-neo-bg font-sans text-black lg:h-screen lg:grid-cols-[22rem_minmax(0,1fr)_21rem] lg:grid-rows-[auto_minmax(0,1fr)] lg:overflow-hidden 2xl:grid-cols-[24rem_minmax(0,1fr)_23rem]">
      <header className="border-b-2 border-black bg-white lg:col-start-1 lg:row-start-1 lg:border-r-2 lg:border-b lg:border-b-black/10">
        <div className="space-y-2.5 px-3 py-2.5 border-b-2 border-black bg-neo-bg/60">
          <div className="flex items-center justify-between">
            <h1 className="text-base font-black uppercase leading-none">Monopoly<span className="text-neo-pink ml-0.5">Bench</span></h1>
            <div className="flex items-center gap-1.5">
              <span role="status" title={connection.lastError ?? connection.status} className={cn(
                'size-2 rounded-full', connection.status === 'connected' ? 'bg-green-600' : 'bg-neo-pink animate-pulse'
              )}><span className="sr-only">Live updates {connection.status}</span></span>
              <NeoBadge variant={badge}>{runState}</NeoBadge>
            </div>
          </div>
          <nav aria-label="Benchmark tools" className="flex flex-wrap gap-2">
            <a href="/micro/detail" className={button}>Micro Suite</a>
            <a href="/batches" className={button}>Batches</a>
            <a href="/runs" className={button}>Runs</a>
            {runStatus.runId && <a href={`/runs/${encodeURIComponent(runStatus.runId)}/replay`} className={button}>Replay</a>}
          </nav>
        </div>
        <div className="p-2"><GameControls /></div>
      </header>

      <main className="relative flex min-w-0 items-center justify-center overflow-hidden p-2 sm:p-4 lg:col-start-2 lg:row-start-1 lg:row-span-2">
        <div className="bench-backdrop" />
        <Board
          spaces={snapshot?.board ?? []}
          players={snapshot?.run_id === 'idle' ? [] : snapshot?.players ?? []}
          activePlayerId={snapshot?.active_player_id ?? null}
          phase={snapshot?.phase}
          highlightState={highlights}
          label={`Monopoly board at turn ${snapshot?.turn_index ?? 0}`}
          className="z-10 aspect-square w-full max-w-[min(100%,calc(100vh-2rem))] p-1 sm:p-3"
        />
        <BoardEffectsLayer key={logResetId} />
      </main>

      <aside aria-label="Players" className="space-y-2 p-2 min-h-0 border-t-2 border-black bg-white/60 brutal-scroll lg:col-start-1 lg:row-start-2 lg:border-t-0 lg:border-r-2 lg:overflow-y-auto">
        <PlayerStackPanel />
        {snapshot?.auction && <AuctionPanel auction={snapshot.auction} players={snapshot.players} />}
        {snapshot?.trade && <TradeInspectorPanel trade={snapshot.trade} players={snapshot.players} />}
      </aside>

      <aside aria-label="Activity" className="flex flex-col h-[75vh] min-h-[22rem] border-t-2 border-black bg-white lg:col-start-3 lg:row-start-1 lg:row-span-2 lg:h-full lg:min-h-0 lg:border-l-2 lg:border-t-0">
        <div className="px-3 py-2.5 border-b-2 border-black flex items-center gap-2 bg-neo-bg/60">
          {(['Events', 'Feed'] as const).map(tab => (
            <button key={tab} type="button" aria-pressed={rightTab === tab} onClick={() => setRightTab(tab)}
              className={cn(button, rightTab === tab && 'bg-black text-white shadow-none hover:shadow-none hover:translate-y-0')}>
              {tab}
            </button>
          ))}
          <button className={button} type="button" aria-haspopup="dialog" title="Open Inspector" onClick={() => setInspectorOpen(true)}>Inspector</button>
          <span className="ml-auto text-[10px] font-bold uppercase text-gray-600">Turn</span>
          <span className="text-lg font-mono font-black tabular-nums">{snapshot?.turn_index ?? 0}</span>
        </div>
        <div className="flex-1 min-h-0 relative">
          {rightTab === 'Events' ? <EventFeed /> : <ChatFeed key={logResetId} />}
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
