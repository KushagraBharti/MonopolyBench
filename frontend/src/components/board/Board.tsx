import { useMemo } from 'react';
import type { ReactNode } from 'react';
import type { Player, Space } from '@/net/contracts';
import { Tile } from '@/components/board/Tile';
import { cn } from '@/components/ui/cn';
import { TokenLayer } from '@/components/board/TokenLayer';
import { BOARD_TRACKS, getGridPosition } from '@/components/board/utils';

type BoardHighlightState = {
    deedHighlight?: number | null;
    eventHighlight?: number[] | null;
    decisionHighlight?: number[] | null;
};

interface BoardProps {
    spaces: Space[];
    className?: string;
    players: Player[];
    activePlayerId: string | null;
    highlightState?: BoardHighlightState;
    centerContent?: ReactNode;
    /** Model id per player_id from the run configuration; tokens show that model's lab logo. */
    playerModels?: Record<string, string>;
    /** Accessible name for the board region. */
    label?: string;
    /** Display name per player_id for token and owner labels. Defaults to the snapshot name. */
    playerLabels?: Record<string, string>;
    /** Engine phase of the shown snapshot. GAME_OVER suppresses the active-turn token. */
    phase?: string | null;
}

export const Board = ({
    spaces,
    className,
    players,
    activePlayerId,
    highlightState,
    centerContent,
    playerModels,
    label,
    playerLabels,
    phase,
}: BoardProps) => {
    const { deedHighlight, eventHighlight, decisionHighlight } = highlightState ?? {};
    const ownerNames = useMemo(
        () => Object.fromEntries(players.map(player => [player.player_id, playerLabels?.[player.player_id] ?? player.name])),
        [players, playerLabels]
    );

    // Ensure we have 40 spaces
    const safeSpaces = useMemo(() => {
        if (spaces.length === 40) return spaces;
        return Array.from({ length: 40 }).map((_, i) => ({
            index: i,
            kind: 'PROPERTY',
            name: `Space ${i}`,
            group: null,
            price: null,
            owner_id: null,
            mortgaged: false,
            houses: 0,
            hotel: false,
        } as Space));
    }, [spaces]);

    return (
        <div className={cn('relative p-3', className)} data-board-root="true" role={label ? 'region' : undefined} aria-label={label}>
            {/* Board Physical Base */}
            <div className="relative w-full h-full bg-[#e4f1e1] border-2 border-black shadow-[6px_6px_0px_0px_rgba(0,0,0,0.85)] overflow-hidden">
                {/* The Grid */}
                <div
                    className="absolute inset-0 grid gap-px bg-black"
                    style={{ gridTemplateColumns: BOARD_TRACKS, gridTemplateRows: BOARD_TRACKS }}
                >
                    {safeSpaces.map((space) => {
                        const { row, col } = getGridPosition(space.index);
                        return (
                            <div
                                key={space.index}
                                style={{
                                    gridRow: row,
                                    gridColumn: col,
                                }}
                                className="relative min-w-0 min-h-0"
                            >
                                <Tile
                                    space={space}
                                    ownerName={space.owner_id ? ownerNames[space.owner_id] : null}
                                    highlightSource={
                                        deedHighlight === space.index
                                            ? 'deed'
                                            : decisionHighlight?.includes(space.index)
                                                ? 'decision'
                                                : eventHighlight?.includes(space.index)
                                                    ? 'event'
                                                    : null
                                    }
                                />
                            </div>
                        );
                    })}

                    {/* Center Board Area */}
                    <div className="row-start-2 row-end-11 col-start-2 col-end-11 bg-[#cfe5d0] flex items-center justify-center flex-col relative overflow-hidden min-w-0 min-h-0">
                        {centerContent ?? (
                            <div className="z-10 flex h-full w-full max-w-full items-center justify-center">
                                <img
                                    src={`${import.meta.env.BASE_URL}logo2.png`}
                                    alt="Monopoly Bench"
                                    className="h-auto max-h-[60%] w-auto max-w-[70%] object-contain"
                                />
                            </div>
                        )}
                    </div>
                </div>

                {/* Token Overlay */}
                <TokenLayer players={players} activePlayerId={phase === 'GAME_OVER' ? null : activePlayerId} playerModels={playerModels} playerLabels={ownerNames} />
            </div>
        </div>
    );
};
