import type { Space } from '@/net/contracts';
import board from '../../../../contracts/data/board.json' with { type: 'json' };

export type GroupKey =
  | 'BROWN'
  | 'LIGHT_BLUE'
  | 'PINK'
  | 'ORANGE'
  | 'RED'
  | 'YELLOW'
  | 'GREEN'
  | 'DARK_BLUE'
  | 'RAILROAD'
  | 'UTILITY';

const GROUP_LABELS: Record<GroupKey, string> = {
  BROWN: 'Brown',
  LIGHT_BLUE: 'Light Blue',
  PINK: 'Pink',
  ORANGE: 'Orange',
  RED: 'Red',
  YELLOW: 'Yellow',
  GREEN: 'Green',
  DARK_BLUE: 'Dark Blue',
  RAILROAD: 'Railroads',
  UTILITY: 'Utilities',
};

type BoardTile = Pick<Space, 'index' | 'kind' | 'name' | 'price'> & { group: GroupKey | null };

const tiles = board.spaces as BoardTile[];
export const BOARD_TILES_BY_INDEX: Record<number, BoardTile> = Object.fromEntries(tiles.map(tile => [tile.index, tile]));

export const normalizeGroupKey = (group: string | null | undefined): GroupKey | null => {
  if (!group) return null;
  const normalized = group.toUpperCase().replace(/\s+/g, '_');
  if (normalized in GROUP_LABELS) {
    return normalized as GroupKey;
  }
  return null;
};

export const normalizeSpaceKey = (name: string): string => {
  return name.trim().replace(/[^A-Za-z0-9]+/g, '_').replace(/^_+|_+$/g, '').toUpperCase();
};

export const SPACE_INDEX_BY_KEY: Record<string, number> = Object.fromEntries(
  tiles.map(tile => [normalizeSpaceKey(tile.name), tile.index])
);

export const getSpaceName = (index: number): string => {
  return BOARD_TILES_BY_INDEX[index]?.name ?? `Space ${index}`;
};

export const getSpaceNameByKey = (key: string) => {
  const index = SPACE_INDEX_BY_KEY[key.toUpperCase()];
  return index === undefined ? key : getSpaceName(index);
};

export const getGroupDisplayName = (group: GroupKey): string => {
  return GROUP_LABELS[group] ?? group;
};

export const GO_INDEX = 0;
export const JAIL_INDEX = 10;
