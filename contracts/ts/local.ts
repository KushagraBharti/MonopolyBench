import type { Event } from "./events";
import type { StateSnapshot } from "./state";

export interface RunStatusPlayer {
  player_id: string;
  name: string;
  model_display_name: string;
  openrouter_model_id: string;
  reasoning?: { effort?: string };
  provider?: Record<string, unknown>;
}

export interface LocalRunStatus {
  running: boolean;
  paused: boolean;
  run_id: string | null;
  turn_index: number | null;
  connected_clients: number;
  players: RunStatusPlayer[];
  stopped?: boolean;
  error?: string;
}

export type LocalMessage =
  | { type: "HELLO"; payload: { schema_version: "v1"; server_time_ms: number; run_id: string | null } }
  | { type: "SNAPSHOT"; payload: StateSnapshot }
  | { type: "EVENT"; payload: Event }
  | { type: "STATUS"; payload: LocalRunStatus & { schema_version: "v1" } }
  | { type: "ERROR"; payload: { schema_version: "v1"; message: string; details?: unknown } };
