import type { Space, StateSnapshot } from '@/net/contracts';

const OWNABLE_KINDS = new Set<Space["kind"]>(["PROPERTY", "RAILROAD", "UTILITY"]);

export const selectOwnedSpaces = (snapshot: StateSnapshot | null, playerId: string): Space[] => {
  if (!snapshot) return [];
  return snapshot.board
    .filter((space) => space.owner_id === playerId && OWNABLE_KINDS.has(space.kind))
    .sort((a, b) => a.index - b.index);
};

export const computeNetWorthSimple = (cash: number, spaces: Space[]): number => {
  return spaces.reduce((total, space) => {
    const price = space.price ?? 0;
    const mortgagePenalty = space.mortgaged ? Math.floor(price / 2) : 0;
    return total + price - mortgagePenalty;
  }, cash);
};
