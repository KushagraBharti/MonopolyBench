import { NeoCard } from '@/components/ui/NeoPrimitive';
import { getSpaceNameByKey } from '@/domain/monopoly/constants';
import { formatTradeBundle } from '@/domain/activity';
import type { Player, TradeState } from '@/net/contracts';

const formatBundle = (bundle: TradeState['current_offer']['offer']) => formatTradeBundle(bundle, getSpaceNameByKey);

export const TradeInspectorPanel = ({ trade, players }: { trade: TradeState; players: Player[] }) => {
  const names = new Map(players.map(player => [player.player_id, player.name]));
  const formatPlayer = (id: string) => names.get(id) ?? id;

  return (
    <NeoCard className="p-2.5 bg-white">
      <div className="flex items-center justify-between mb-1">
        <span className="text-xs font-black uppercase tracking-wide">Trade</span>
        <span className="text-[10px] font-bold uppercase text-neo-blue bg-neo-blue/10 px-1.5 py-px rounded-[2px]">Active</span>
      </div>
      <div className="text-[11px] font-mono text-gray-600 leading-snug">
        {formatPlayer(trade.initiator_player_id)}
        {' <-> '}
        {formatPlayer(trade.counterparty_player_id)}
      </div>
      <div className="mt-2 text-xs space-y-1.5">
        <div className="bg-neo-bg/60 rounded-[2px] px-2 py-1.5">
          <div className="flex justify-between gap-2 mb-1">
            <span className="shrink-0 text-[10px] font-bold uppercase tracking-wide text-gray-600">Exchange</span>
            <span className="font-mono font-bold tabular-nums">
              {trade.exchange_index}/{trade.max_exchanges}
            </span>
          </div>
          <div>
            <span className="text-[11px] uppercase text-gray-600">
              Current offer{trade.current_offer.from_player_id && ` from ${formatPlayer(trade.current_offer.from_player_id)}`}
            </span>
            <div className="font-mono text-xs mt-0.5 space-y-0.5">
              <div className="text-green-800 font-bold">Offer: {formatBundle(trade.current_offer.offer)}</div>
              <div className="text-pink-800 font-bold">Request: {formatBundle(trade.current_offer.request)}</div>
            </div>
          </div>
        </div>
        {trade.history_last_2.length > 0 && (
          <div className="pt-1 border-t border-black/5">
            <span className="shrink-0 text-[10px] font-bold uppercase tracking-wide text-gray-600">Recent Exchanges</span>
            <div className="font-mono text-xs mt-1 space-y-1.5">
              {trade.history_last_2.map((entry, index) => (
                <div key={`trade-history-${index}`} className="bg-neo-bg/40 rounded-[2px] px-1.5 py-1">
                  <div className="text-[11px] font-bold">{formatPlayer(entry.from_player_id)}</div>
                  <div className="text-gray-700">
                    Offer: {formatBundle(entry.offer)}
                  </div>
                  <div className="text-gray-700">
                    Request: {formatBundle(entry.request)}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </NeoCard>
  );
};
