import { useState } from 'react';
import { getApiBaseUrl } from '@/net/ws';
import { readJson } from '@/net/http';
import { useGameStore } from '@/state/store';
import { cn } from '@/components/ui/cn';

type Control = 'start' | 'stop' | 'pause' | 'resume';

export const GameControls = () => {
  const [pending, setPending] = useState<Control | null>(null);
  const [error, setError] = useState('');
  const [maxTurns, setMaxTurns] = useState('50');
  const turns = Number(maxTurns);
  const validTurns = Number.isSafeInteger(turns) && turns > 0;
  const { running: isRunning, paused: isPaused, runId } = useGameStore((state) => state.runStatus);
  const isLoading = pending !== null;

  const control = async (action: Control) => {
    if (isLoading || (action === 'start' && !validTurns)) return;
    const before = useGameStore.getState().runStatus;
    setPending(action);
    setError('');
    try {
      const response = await fetch(`${getApiBaseUrl()}/run/${action}`, {
        method: 'POST',
        ...(action === 'start' && {
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ max_turns: turns }),
        }),
      });
      // HTTP errors are resolved fetches. Keep the board and controls intact
      // until the server confirms the requested state change.
      const result = await readJson<{ run_id?: string; ok?: boolean }>(response);
      const state = useGameStore.getState();
      if (action === 'start') {
        if (!result.run_id) throw new Error('The server did not confirm the new run.');
        // A fast game can already have finished by the time its HTTP reply arrives.
        if (state.runStatus === before) {
          state.setRunStatus({ runId: result.run_id, running: true, paused: false, stopped: false, error: undefined });
        }
      } else if (!result.ok) {
        throw new Error(`The server did not confirm ${action}.`);
      } else if (state.runStatus.runId === runId) {
        if (action === 'stop' && !state.runStatus.error && (state.runStatus.running || state.runStatus.stopped)) {
          state.resetLogs();
          state.setRunStatus({ running: false, paused: false, stopped: true });
        } else if (state.runStatus === before && action !== 'stop') {
          state.setRunStatus({ paused: action === 'pause' });
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to ${action} run.`);
    } finally {
      setPending(null);
    }
  };

  return (
    <div className="flex flex-col gap-1.5">
      <label className="flex items-center justify-between gap-2 text-[10px] font-black uppercase tracking-widest text-gray-600">
        <span>Max Turns</span>
        <input
          type="number"
          min={1}
          step={1}
          value={maxTurns}
          disabled={isLoading || isRunning}
          aria-invalid={!validTurns}
          onChange={(event) => setMaxTurns(event.target.value)}
          className="h-9 w-24 rounded-[2px] border-[1.5px] border-black bg-white px-2 text-right text-xs font-black text-black shadow-neo-sm disabled:bg-gray-100 disabled:text-gray-600"
        />
      </label>
      {!validTurns && <p role="alert" className="text-xs text-red-800">Enter a whole number of turns greater than zero.</p>}
      <div className="flex items-center gap-1.5">
        <button
          onClick={() => void control('start')}
          disabled={isLoading || isRunning || !validTurns}
          className={cn(
            "brutal-btn min-h-9 flex-1 text-[10px] px-2 py-1.5 rounded-[2px]",
            isRunning
              ? "bg-gray-100 text-gray-600 border-gray-300 shadow-none cursor-default"
              : "bg-neo-black text-white hover:bg-neutral-800"
          )}
        >
          {pending === 'start' ? 'STARTING…' : isRunning ? isPaused ? 'PAUSED' : 'LIVE' : 'START'}
        </button>

        <button
          onClick={() => void control(isPaused ? 'resume' : 'pause')}
          disabled={isLoading || !isRunning}
          className={cn(
            'brutal-btn min-h-9 flex-1 text-[10px] px-2 py-1.5 rounded-[2px] disabled:opacity-40 disabled:cursor-not-allowed',
            isPaused ? 'bg-neo-green text-black hover:bg-green-300' : 'bg-neo-yellow text-black hover:bg-yellow-300'
          )}
        >
          {pending === 'pause' ? 'PAUSING…' : pending === 'resume' ? 'RESUMING…' : isPaused ? 'RESUME' : 'PAUSE'}
        </button>

        <button
          onClick={() => void control('stop')}
          disabled={isLoading || !isRunning}
          className="brutal-btn min-h-9 text-[10px] px-2 py-1.5 rounded-[2px] bg-white hover:bg-red-50 disabled:opacity-40 disabled:cursor-not-allowed text-red-800 border-neo-red/60 hover:border-neo-red"
        >
          {pending === 'stop' ? 'STOPPING…' : 'STOP'}
        </button>
      </div>
      {error ? <p role="alert" className="text-xs break-words text-red-800">{error}</p> : null}
    </div>
  );
};
