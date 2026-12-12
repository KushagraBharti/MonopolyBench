import { memo, useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useGameStore, type InspectorTab } from '@/state/store';
import type { Event } from '@/net/contracts';
import { NeoBadge } from '@/components/ui/NeoPrimitive';
import { CopyButton } from '@/components/ui/CopyButton';
import { cn } from '@/components/ui/cn';
import { LlmIoPanel } from '@/components/panels/LlmIoPanel';
import { trapTab } from '@/components/ui/focusTrap';

const JsonPane = ({ title, data }: { title: string; data: unknown }) => {
  const value = JSON.stringify(data, null, 2);
  return <div className="flex flex-col gap-1 h-full min-h-0 min-w-0">
    <div className="flex items-center justify-between border-b border-black/15 bg-neo-bg px-2.5 py-1.5">
      <span className="text-[10px] uppercase font-black tracking-wider text-gray-700">{title}</span>
      <CopyButton value={value} label={title} />
    </div>
    <pre className="flex-1 overflow-auto bg-white p-2.5 font-mono text-[10px] text-gray-700 brutal-scroll leading-relaxed">{value}</pre>
  </div>;
};

const ToggleSwitch = ({ label, active, onClick }: { label: string; active: boolean; onClick: () => void }) => (
  <button
    onClick={onClick}
    aria-pressed={active}
    className={cn(
      "relative px-2 py-1 min-h-9 text-[11px] font-bold uppercase transition-all duration-100 border-[1.5px] rounded-[2px] select-none",
      active
        ? "bg-black text-white border-black shadow-none translate-y-[1px]"
        : "bg-white text-gray-700 border-black/40 hover:border-black/70 shadow-[2px_2px_0_0_rgba(0,0,0,0.15)] hover:shadow-[2px_2px_0_0_rgba(0,0,0,0.25)]"
    )}
  >
    {label}
  </button>
);

const StreamEvent = memo(function StreamEvent({ event, isFocused }: { event: Event; isFocused: boolean }) {
  const [open, setOpen] = useState(false);
  const isThought = event.type === 'LLM_PRIVATE_THOUGHT';
  return (
    <details onToggle={e => setOpen(e.currentTarget.open)} className={cn(
      'border-b border-gray-200 px-2.5 font-mono text-[11px] hover:bg-blue-50/50',
      isFocused ? 'bg-neo-yellow/30' : isThought && 'bg-gray-50'
    )}>
      <summary className="cursor-pointer py-2">
        <span className="text-gray-600 tabular-nums">Turn {event.turn_index} · #{event.seq} </span>
        <span className={cn('font-bold break-all', isThought ? 'text-gray-700 italic' : 'text-neo-blue')}>
          {event.type}
        </span>
        <span className="block truncate text-gray-600">
          {isThought ? event.payload.thought : JSON.stringify(event.payload).slice(0, 100)}
        </span>
      </summary>
      {open && <pre className="mb-2 whitespace-pre-wrap break-all bg-neo-bg p-2">{JSON.stringify(event, null, 2)}</pre>}
    </details>
  );
});

export const Inspector = ({ jobId }: { jobId?: string }) => {
  const [showThoughts, setShowThoughts] = useState(false);

  const snapshot = useGameStore((state) => state.snapshot);
  const previousSnapshot = useGameStore((state) => state.previousSnapshot);
  const events = useGameStore((state) => state.events);
  const connection = useGameStore((state) => state.connection);
  const runStatus = useGameStore((state) => state.runStatus);
  const inspectorTab = useGameStore((state) => state.inspectorTab);
  const inspectorFocus = useGameStore((state) => state.inspectorFocus);
  const setInspectorOpen = useGameStore((state) => state.setInspectorOpen);
  const setInspectorTab = useGameStore((state) => state.setInspectorTab);
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const close = useCallback(() => setInspectorOpen(false), [setInspectorOpen]);

  useLayoutEffect(() => {
    const opener = document.activeElement;
    closeRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        // Capture Escape first so an underlying drawer does not also close.
        event.preventDefault();
        event.stopPropagation();
        close();
      } else {
        trapTab(event, dialogRef.current);
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => {
      window.removeEventListener('keydown', onKey, true);
      requestAnimationFrame(() => {
        if (!useGameStore.getState().inspectorOpen && opener instanceof HTMLElement && opener.isConnected) opener.focus();
      });
    };
  }, [close]);

  const lastEvent = events[0];
  const streamEvents = useMemo(() => {
    const filtered = showThoughts ? events : events.filter((e) => e.type !== 'LLM_PRIVATE_THOUGHT');
    return filtered.slice(0, 100);
  }, [events, showThoughts]);

  const runId = runStatus.runId ?? 'none';
  const focusLabel = inspectorFocus?.decisionId ? `Decision ${inspectorFocus.decisionId}` :
    inspectorFocus?.eventId ? `Event ${inspectorFocus.eventId}` : null;
  const matchesFocus = (event: typeof events[number]) =>
    event.event_id === inspectorFocus?.eventId ||
    (inspectorFocus?.decisionId && 'decision_id' in event.payload && event.payload.decision_id === inspectorFocus.decisionId);

  return (
    <div className="fixed inset-0 z-[100] flex items-end sm:items-center justify-center bg-black/40 backdrop-blur-[3px] p-2 md:p-4">
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby="inspector-title" tabIndex={-1} className="w-full max-w-[98vw] md:max-w-[92vw] h-[92dvh] md:h-[94dvh] flex flex-col bg-neo-bg border-2 border-black/90 shadow-[10px_10px_0px_0px_rgba(0,0,0,0.85)] rounded-[3px] relative overflow-hidden">

        {/* Header Bar */}
        <div className="h-11 bg-black text-white flex justify-between items-center px-4 select-none shrink-0">
          <div className="flex items-center gap-3">
            <h2 id="inspector-title" className="text-[14px] font-black uppercase tracking-normal">System Inspector</h2>
            <div className="hidden md:block h-5 w-px bg-white/20" />
            <div className="hidden md:flex font-mono text-[10px] text-gray-300 gap-3">
              <span>RUN: {snapshot?.run_id?.slice(0, 8) ?? 'N/A'}</span>
              <span>TURN: {snapshot?.turn_index ?? 0}</span>
              <span>SCHEMA: {snapshot?.schema_version ?? '1.0'}</span>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {focusLabel && (
                <NeoBadge variant="info" title={focusLabel} className="hidden md:inline-block max-w-[28vw] truncate text-[9px] py-0 px-2">
                {focusLabel}
              </NeoBadge>
            )}
            {runStatus.players && runStatus.players.length > 0 && runStatus.players.length !== 4 && (
              <NeoBadge variant="warning" className="text-[9px] py-0 px-2">
                PLAYERS {runStatus.players.length}/4
              </NeoBadge>
            )}
            <button
              ref={closeRef}
              type="button"
              aria-label="Close inspector"
              onClick={close}
              className="w-7 h-7 flex items-center justify-center bg-neo-red/90 text-white text-[11px] font-bold hover:bg-red-400 transition-colors rounded-[2px]"
            >
              X
            </button>
          </div>
        </div>

        {/* Toolbar */}
        <div className="bg-white border-b border-black/15 px-3 py-2 flex flex-wrap gap-3 items-center shrink-0">
          <div className="flex flex-wrap items-center gap-1.5 mr-auto pb-1 md:pb-0">
            {(['snapshot', 'last', 'stream', 'raw', 'llm_io'] as InspectorTab[]).map((tab) => (
              <ToggleSwitch
                key={tab}
                label={tab === 'llm_io' ? 'LLM I/O' : tab}
                active={inspectorTab === tab}
                onClick={() => setInspectorTab(tab)}
              />
            ))}
          </div>

          {inspectorTab === 'stream' && (
            <label className="flex items-center gap-1.5 cursor-pointer font-bold text-[10px] uppercase bg-neo-bg px-2 py-1 border border-black/20 rounded-[2px] active:translate-y-[1px] select-none">
              <input
                type="checkbox"
                checked={showThoughts}
                onChange={(e) => setShowThoughts(e.target.checked)}
                className="accent-black w-3.5 h-3.5"
              />
              Show Thoughts
            </label>
          )}
        </div>

        {/* Content Area */}
        <div className="flex-1 overflow-hidden p-3 bg-neo-bg relative">
          <div className="h-full bg-white border border-black/15 rounded-[2px] overflow-hidden flex flex-col relative z-10">
            {inspectorTab === 'snapshot' && (
              <div className="flex-1 grid grid-cols-1 md:grid-cols-2 divide-y md:divide-y-0 md:divide-x divide-black/10 overflow-hidden">
                <JsonPane title="Live State" data={snapshot ?? {}} />
                <JsonPane title="Previous State" data={previousSnapshot ?? {}} />
              </div>
            )}

            {inspectorTab === 'last' && (
              <div className="flex-1 overflow-hidden">
                <JsonPane title="Latest Event Payload" data={lastEvent ?? {}} />
              </div>
            )}

            {inspectorTab === 'stream' && (
              <div className="flex-1 flex flex-col min-h-0 bg-white">
                <div className="bg-black/90 text-white px-2.5 py-1 text-[9px] uppercase font-bold flex justify-between rounded-t-[2px]">
                  <span>Event Log (Last 100)</span>
                  <span className="text-gray-400 tabular-nums">{streamEvents.length} items</span>
                </div>
                <div className="flex-1 overflow-y-auto brutal-scroll p-0">
                  {streamEvents.length === 0 && (
                    <div className="p-8 text-center text-gray-400 font-mono text-[10px]">No events to display.</div>
                  )}
                  {streamEvents.map(event => (
                    <StreamEvent key={event.event_id} event={event} isFocused={!!matchesFocus(event)} />
                  ))}
                </div>
              </div>
            )}

            {inspectorTab === 'raw' && (
              <div className="flex-1 grid grid-cols-1 md:grid-cols-2 divide-y md:divide-y-0 md:divide-x divide-black/10 overflow-hidden">
                <JsonPane title="Websocket Connection" data={connection} />
                <JsonPane title="Runner Status" data={runStatus} />
              </div>
            )}

            {inspectorTab === 'llm_io' && (
              <div className="flex-1 min-h-0">
                <LlmIoPanel key={`llm-io-${runId}`} jobId={jobId} />
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
