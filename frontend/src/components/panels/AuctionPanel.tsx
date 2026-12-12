import { NeoCard } from '@/components/ui/NeoPrimitive';
import type { AuctionState, Player } from '@/net/contracts';
import { getSpaceNameByKey } from '@/domain/monopoly/constants';

export const AuctionPanel = ({ auction, players }: { auction: AuctionState; players: Player[] }) => {
  const names = new Map(players.map(player => [player.player_id, player.name]));
  const player = (id: string) => names.get(id) ?? id;
  const currentLeader = auction.current_leader_player_id ? player(auction.current_leader_player_id) : null;
  const currentBidder = auction.current_bidder_player_id ? player(auction.current_bidder_player_id) : null;
  const activeBidders = auction.active_bidders_player_ids.map(player);

  return (
    <NeoCard className="p-2.5 bg-white">
      <div className="flex items-center justify-between mb-1">
        <span className="text-xs font-black uppercase tracking-wide">Auction</span>
        <span className="text-[10px] font-bold uppercase text-orange-900 bg-neo-orange/10 px-1.5 py-px rounded-[2px]">Active</span>
      </div>
      <div className="text-[11px] font-mono text-gray-600 leading-snug">
        {getSpaceNameByKey(auction.property_space_key)}
      </div>
      <div className="mt-2 text-xs space-y-1 bg-neo-bg/60 rounded-[2px] px-2 py-1.5">
        <div className="flex justify-between gap-2">
          <span className="shrink-0 text-[10px] font-bold uppercase tracking-wide text-gray-600">High Bid</span>
          <span className="font-mono font-bold tabular-nums">${auction.current_high_bid}</span>
        </div>
        <div className="flex justify-between gap-2">
          <span className="shrink-0 text-[10px] font-bold uppercase tracking-wide text-gray-600">Leader</span>
          <span className="font-mono text-right text-xs">{currentLeader ?? 'None'}</span>
        </div>
        <div className="flex justify-between gap-2">
          <span className="shrink-0 text-[10px] font-bold uppercase tracking-wide text-gray-600">Bidder</span>
          <span className="font-mono text-right text-xs">{currentBidder ?? 'Unknown'}</span>
        </div>
      </div>
      <div className="mt-1.5 pt-1.5 border-t border-black/5">
        <span className="shrink-0 text-[10px] font-bold uppercase tracking-wide text-gray-600">Active Bidders</span>
        <div className="font-mono text-xs mt-0.5">{activeBidders.join(', ') || 'None'}</div>
      </div>
    </NeoCard>
  );
};
