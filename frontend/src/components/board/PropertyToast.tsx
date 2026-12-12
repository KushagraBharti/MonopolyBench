import type { CSSProperties } from 'react';
import type { Space } from '@/net/contracts';
import { getGroupColor } from '@/domain/monopoly/colors';

interface PropertyToastProps {
    space: Space;
    method: 'BOUGHT' | 'WON' | 'TRADED';
    price?: number | null;
    start: { x: number; y: number };
    target: { x: number; y: number };
}

export function PropertyToast({ space, method, price, start, target }: PropertyToastProps) {
    const style = {
        left: target.x, top: target.y,
        '--from-x': `${start.x - target.x}px`,
        '--from-y': `${start.y - target.y}px`,
    } as CSSProperties;
    return (
        <div className="mb-deed-toast fixed -translate-x-1/2 -translate-y-1/2 z-[70] bg-white border-[1.5px] border-black/80 shadow-[4px_4px_0_0_rgba(0,0,0,0.8)] p-2 w-52 rounded-[3px] text-center" style={style}>
            <div
                className="w-full h-6 mb-2 border border-black/40 rounded-[2px] flex items-center justify-center font-black uppercase text-[9px] tracking-normal text-white"
                style={{ backgroundColor: getGroupColor(space.group) }}
            >
                {space.kind === 'PROPERTY' ? 'Title Deed' : space.name}
            </div>
            <h3 className="text-[12px] font-black uppercase leading-tight mb-1.5 px-1">{space.name}</h3>
            <div className="border-t border-black/10 pt-1.5 mt-1 flex items-center justify-center gap-2">
                <span className="text-[8px] font-bold bg-black/90 text-white px-1.5 py-0.5 rounded-[2px] uppercase">{method}</span>
                {typeof price === 'number' && <span className="font-mono text-[11px] text-gray-600">${price}</span>}
            </div>
        </div>
    );
}
