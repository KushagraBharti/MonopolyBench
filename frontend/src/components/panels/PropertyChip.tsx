import type { Space } from '@/net/contracts';
import { getDeedColor } from '@/domain/monopoly/colors';
import { buildingLabel } from '@/domain/monopoly/portfolio';
import { cn } from '@/components/ui/cn';

const formatChipLabel = (name: string): string => {
  const cleaned = name
    .replace(/\b(Avenue|Street|Place|Railroad|Company|Gardens|Park|Line|Works)\b/gi, '')
    .replace(/\s+/g, ' ')
    .trim();
  const base = cleaned.length > 0 ? cleaned : name;
  const words = base.split(' ');
  const short = words.slice(0, 2).join(' ');
  return short.length > 10 ? short.slice(0, 10) : short;
};

const buildTitle = (space: Space): string => {
  const parts = [space.name];
  if (space.group) {
    parts.push(`Group: ${space.group}`);
  }
  if (space.mortgaged) {
    parts.push('Mortgaged');
  }
  if (space.hotel || space.houses) parts.push(buildingLabel(space));
  return parts.join(' - ');
};

type PropertyChipProps = {
  space: Space;
  isSelected: boolean;
  onSelect: () => void;
};

export const PropertyChip = ({ space, isSelected, onSelect }: PropertyChipProps) => {
  const title = buildTitle(space);
  const label = formatChipLabel(space.name);

  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={isSelected}
      aria-label={`${title}. Highlight on board`}
      title={title}
      className={cn(
        'flex max-w-full min-h-7 pointer-coarse:min-h-9 items-center gap-1 px-1.5 py-0.5 rounded-[2px] border-[1.5px] text-[10px] font-bold uppercase tracking-wide transition-colors',
        'bg-white text-gray-800 hover:border-black cursor-pointer select-none',
        space.mortgaged && 'bg-gray-100',
        isSelected ? 'ring-[1.5px] ring-neo-pink border-neo-pink' : 'border-black/60'
      )}
    >
      <span
        className="w-2 h-2 rounded-[1px] border-[1.5px] border-black/50 shrink-0"
        style={{ backgroundColor: getDeedColor(space) }}
      />
      <span className="truncate max-w-[80px]">{label}</span>
      {space.mortgaged && <span className="text-[10px] font-black text-red-800">M</span>}
    </button>
  );
};
