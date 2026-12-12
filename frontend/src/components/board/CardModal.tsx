import type { CSSProperties } from 'react';
import type { CardDefinition } from '@/domain/monopoly/cardData';

interface CardModalProps {
    deck: 'CHANCE' | 'COMMUNITY_CHEST';
    card: CardDefinition;
    origin: { x: number; y: number };
    onClose: () => void;
}

const ChanceIcon = () => (
    <svg viewBox="0 0 24 24" className="w-6 h-6" fill="none" stroke="currentColor" strokeWidth="2.5">
        <path d="M9 9a3 3 0 016 0c0 2-3 2-3 4" strokeLinecap="round" />
        <circle cx="12" cy="18" r="1.4" fill="currentColor" stroke="none" />
        <circle cx="12" cy="12" r="9" stroke="currentColor" fill="none" />
    </svg>
);

const ChestIcon = () => (
    <svg viewBox="0 0 24 24" className="w-6 h-6" fill="none" stroke="currentColor" strokeWidth="2">
        <rect x="3" y="8" width="18" height="10" rx="2" />
        <path d="M3 12h18" />
        <rect x="10.5" y="11" width="3" height="4" rx="1" fill="currentColor" stroke="none" />
    </svg>
);

export function CardModal({ deck, card, origin, onClose }: CardModalProps) {
    const isChance = deck === 'CHANCE';
    const primaryColor = isChance ? 'var(--color-neo-pink)' : 'var(--color-neo-blue)';
    const secondaryColor = isChance ? 'var(--color-neo-orange)' : 'var(--color-neo-cyan)';
    const Icon = isChance ? ChanceIcon : ChestIcon;
    const offset = {
        '--from-x': `calc(${origin.x}px - 50vw)`,
        '--from-y': `calc(${origin.y}px - 50vh)`,
    } as CSSProperties;
    return (
        <div className="fixed inset-0 z-[70] flex items-center justify-center perspective-1000">
            <div className="mb-card-backdrop absolute inset-0 bg-black/40 backdrop-blur-sm" />
            <button
                type="button"
                className="mb-card-draw relative w-[340px] max-w-[92vw] h-[210px] cursor-pointer pointer-events-auto bg-white border-2 border-black/90 shadow-[6px_6px_0_0_rgba(0,0,0,0.85)] rounded-[3px] flex flex-col items-center text-center p-4 select-none"
                style={offset}
                onClick={onClose}
            >
                <span className="absolute inset-2.5 border border-black/6 rounded-[2px] pointer-events-none" />
                <span className="absolute inset-0 opacity-[0.03] pointer-events-none bg-[repeating-linear-gradient(135deg,#000,#000_2px,transparent_2px,transparent_6px)]" />
                <span className="w-full flex justify-between items-center mb-2 border-b border-black/15 pb-1.5" style={{ color: primaryColor }}>
                    <span className="font-black uppercase tracking-normal text-[13px]">{isChance ? 'Chance' : 'Community Chest'}</span>
                    <span className="text-xl leading-none opacity-80"><Icon /></span>
                </span>
                <span className="flex-1 flex flex-col justify-center items-center w-full">
                    <span className="font-black text-[16px] leading-tight uppercase mb-2">{card.title}</span>
                    <span className="font-mono text-[11px] leading-snug text-gray-600">{card.description}</span>
                </span>
                <span className="w-full h-1.5 mt-2 rounded-full" style={{ backgroundColor: secondaryColor }} />
                <span className="sr-only">Dismiss card</span>
            </button>
        </div>
    );
}
