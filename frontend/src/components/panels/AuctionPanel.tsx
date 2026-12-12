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
        <span className="text-[10px] font-black uppercase tracking-wide">Auction</span>
        <span className="text-[8px] font-bold uppercase text-neo-orange bg-neo-orange/10 px-1.5 py-px rounded-[2px]">Live</span>
      </div>
      <div className="text-[9px] font-mono text-gray-400 leading-none">
        {getSpaceNameByKey(auction.property_space_key)}
      </div>
      <div className="mt-2 text-[10px] space-y-1 bg-neo-bg/60 rounded-[2px] px-2 py-1.5">
        <div className="flex justify-between">
          <span className="text-[8px] uppercase text-gray-400">High Bid</span>
          <span className="font-mono font-bold tabular-nums">${auction.current_high_bid}</span>
        </div>
        <div className="flex justify-between">
          <span className="text-[8px] uppercase text-gray-400">Leader</span>
          <span className="font-mono text-[10px]">{currentLeader ?? 'None'}</span>
        </div>
        <div className="flex justify-between">
          <span className="text-[8px] uppercase text-gray-400">Bidder</span>
          <span className="font-mono text-[10px]">{currentBidder ?? 'Unknown'}</span>
        </div>
      </div>
      <div className="mt-1.5 pt-1.5 border-t border-black/5">
        <span className="text-[8px] uppercase text-gray-400">Active Bidders</span>
        <div className="font-mono text-[10px] mt-0.5">{activeBidders.join(', ') || 'None'}</div>
      </div>
    </NeoCard>
  );
};
