import { useId, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import type { Player, Space } from '@/net/contracts';
import { buildingLabel, isDeed } from '@/domain/monopoly/portfolio';
import { Tile } from '@/components/board/Tile';
import { TokenLayer } from '@/components/board/TokenLayer';
import { BOARD_TRACKS, getGridPosition } from '@/components/board/utils';

type BoardHighlightState = {
    deedHighlight?: number | null;
    eventHighlight?: number[] | null;
    decisionHighlight?: number[] | null;
};

interface BoardProps {
    spaces: Space[];
    inspectable?: boolean;
    className?: string;
    players: Player[];
    activePlayerId: string | null;
    highlightState?: BoardHighlightState;
    centerContent?: ReactNode;
    overlay?: ReactNode;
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
    inspectable,
    className,
    players,
    activePlayerId,
    highlightState,
    centerContent,
    overlay,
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

    const boardId = useId();
    const grid = useRef<HTMLDivElement>(null);
    const [selected, setSelected] = useState<number>();
    const [cursor, setCursor] = useState(0);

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

    const square = inspectable ? safeSpaces.find(space => space.index === selected) : undefined;
    function focusSquare(index: number) {
        grid.current?.querySelector<HTMLButtonElement>(`[data-square="${index}"]`)?.focus();
    }
    return (
        <div className={className} data-board-root="true" role={label ? 'region' : undefined} aria-label={label}>
            {/* Board Physical Base */}
            <div className="relative w-full h-full bg-[#e4f1e1] border-2 border-black shadow-[6px_6px_0px_0px_rgba(0,0,0,0.85)] overflow-hidden">
                {/* The Grid */}
                <div
                    ref={grid}
                    onBlur={e => {
                        if (!e.currentTarget.contains(e.relatedTarget)) setSelected(undefined);
                    }}
                    onKeyDown={e => {
                        if (e.key === 'Escape' && square) {
                            e.preventDefault();
                            setSelected(undefined);
                            focusSquare(square.index);
                        }
                    }}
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
                                <Tile id={boardId + '-' + space.index}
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
                                {inspectable && <button type="button" className="mb-square"
                                    data-square={space.index} aria-labelledby={boardId + '-' + space.index}
                                    aria-expanded={selected === space.index} tabIndex={cursor === space.index ? 0 : -1}
                                    onClick={e => {
                                        e.currentTarget.focus({ preventScroll: true });
                                        setCursor(space.index);
                                        setSelected(selected === space.index ? undefined : space.index);
                                    }}
                                    onKeyDown={e => {
                                        if (e.altKey || e.metaKey || e.ctrlKey || !e.key.startsWith('Arrow')) return;
                                        e.preventDefault();
                                        const x = col + Number(e.key === 'ArrowRight') - Number(e.key === 'ArrowLeft');
                                        const y = row + Number(e.key === 'ArrowDown') - Number(e.key === 'ArrowUp');
                                        const index = safeSpaces.find(tile => {
                                            const target = getGridPosition(tile.index);
                                            return target.col === x && target.row === y;
                                        })?.index;
                                        if (index == null) return;
                                        setCursor(index);
                                        if (square) setSelected(index);
                                        focusSquare(index);
                                    }}
                                />}
                            </div>
                        );
                    })}

                    {/* Center Board Area */}
                    <div className="row-start-2 row-end-11 col-start-2 col-end-11 bg-[#cfe5d0] flex items-center justify-center flex-col relative overflow-hidden min-w-0 min-h-0">
                        {square ? (
                            <div className="mb-square-detail" aria-live="polite">
                                <strong>{square.index} · {square.name}</strong>
                                {isDeed(square) && <>
                                    <p>{square.owner_id ? ownerNames[square.owner_id] ?? square.owner_id : 'Unowned'}</p>
                                    <p>{[square.price != null && '$' + square.price, buildingLabel(square), square.mortgaged && 'Mortgaged'].filter(Boolean).join(' · ')}</p>
                                </>}
                                {players.filter(p => p.position === square.index && !p.bankrupt).map(p =>
                                    <p key={p.player_id}>{p.in_jail ? 'In jail' : 'Here'} · {ownerNames[p.player_id]}</p>)}
                                <button type="button" onClick={() => { setSelected(undefined); focusSquare(square.index); }}>Close square</button>
                            </div>
                        ) : centerContent ?? (
                            <div className="z-10 flex h-full w-full max-w-full items-center justify-center">
                                <img
                                    src={`${import.meta.env.BASE_URL}logo2.webp`}
                                    alt="Monopoly Bench"
                                    className="h-auto max-h-[60%] w-auto max-w-[70%] object-contain"
                                />
                            </div>
                        )}
                    </div>
                </div>

                {/* Token Overlay */}
                <TokenLayer players={players} activePlayerId={phase === 'GAME_OVER' ? null : activePlayerId} playerModels={playerModels} playerLabels={ownerNames} />
                {overlay}
            </div>
        </div>
    );
};
