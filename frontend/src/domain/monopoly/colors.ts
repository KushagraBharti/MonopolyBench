import type { Space } from '@/net/contracts';
import { normalizeGroupKey, type GroupKey } from '@/domain/monopoly/constants';

const GROUP_COLORS: Record<GroupKey, string> = {
  BROWN: '#8B4513',
  LIGHT_BLUE: '#87CEEB',
  PINK: '#DB7093',
  ORANGE: '#FF8C00',
  RED: '#DC143C',
  YELLOW: '#FFD700',
  GREEN: '#228B22',
  DARK_BLUE: '#00008B',
  RAILROAD: '#1a1a1a',
  UTILITY: '#708090',
};

const PLAYER_COLOR_LIST = [
  '#ef4444',
  '#3b82f6',
  '#22c55e',
  '#eab308',
  '#a855f7',
  '#ec4899',
  '#f97316',
  '#64748b',
];

function hashedIndex(playerId: string) {
  let hash = 0;
  for (let i = 0; i < playerId.length; i += 1) {
    hash = playerId.charCodeAt(i) + ((hash << 5) - hash);
  }
  return Math.abs(hash) % PLAYER_COLOR_LIST.length;
}

/** Seat color by 0-based seat position. Matches getPlayerColor for p1..p4 seat ids. */
export const getSeatColor = (seatIndex: number): string =>
  PLAYER_COLOR_LIST[((seatIndex % PLAYER_COLOR_LIST.length) + PLAYER_COLOR_LIST.length) % PLAYER_COLOR_LIST.length];

export const getPlayerIndex = (playerId: string): number => {
  if (/^p\d+$/.test(playerId)) return Math.max(0, Number(playerId.slice(1)) - 1);
  if (/^player_\d+$/.test(playerId)) return Number(playerId.slice(7));
  return hashedIndex(playerId);
};

// Preserve the original palette for the eight named seats and stable colors for custom IDs.
export const getPlayerColor = (id: string): string =>
  PLAYER_COLOR_LIST[/^(p[1-8]|player_[0-7])$/.test(id) ? getPlayerIndex(id) : hashedIndex(id)];

export const getGroupColor = (group: string | null | undefined): string => {
  const key = normalizeGroupKey(group);
  return key ? GROUP_COLORS[key] : 'transparent';
};

export const getDeedColor = (space: Pick<Space, 'kind' | 'group'>): string =>
  space.kind === 'RAILROAD' ? GROUP_COLORS.RAILROAD : space.kind === 'UTILITY' ? '#8a96a3' : getGroupColor(space.group);

const PLAYER_TOKEN_IMAGES = [
  'redplayer.webp',
  'blueplayer.webp',
  'greenplayer.webp',
  'goldplayer.webp',
] as const

export const getPlayerTokenSrc = (playerId: string): string => {
  const index = getPlayerIndex(playerId)
  const fileName = PLAYER_TOKEN_IMAGES[index % PLAYER_TOKEN_IMAGES.length]
  const baseUrl = import.meta.env.BASE_URL ?? '/'
  return `${baseUrl}${fileName}`
}

export const getPlayerInitials = (id: string) => id.replace(/^(player_|p)/, '').slice(0, 2).toUpperCase();
