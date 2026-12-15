import { memo } from "react";

import { isLower, isSide, mapRows, type MapType, type SeatMode } from "@/lib/carLayouts";

type Props = {
  type: MapType;
  mode: SeatMode;
  selected: Set<number>;
  onToggle: (seat: number) => void;
};

/**
 * The car drawn top to bottom — eticket's map is a wide strip that does not
 * fit a phone, so each compartment becomes a row: lower berths on the first
 * line, upper on the second, the плацкарт side pair across the aisle.
 *
 * Kept deliberately cheap for weak phones: plain buttons in a CSS grid, no
 * images, blur or running animations.
 */
export const SeatMap = memo(function SeatMap({ type, mode, selected, onToggle }: Props) {
  const rows = mapRows(type);
  const plats = type === "плацкарта";
  const dimOthers = mode === "only" && selected.size > 0;

  const cell = (n: number) => {
    const on = selected.has(n);
    const state = on
      ? mode === "only"
        ? "border-coral bg-coral text-on-primary"
        : "border-error bg-error/10 text-error line-through"
      : dimOthers
        ? "border-dashed border-hairline bg-surface-soft text-muted"
        : "border-hairline bg-canvas text-ink";
    return (
      <button
        key={n}
        type="button"
        aria-pressed={on}
        aria-label={`${n}-joy, ${isSide(type, n) ? "yon " : ""}${isLower(n) ? "pastki" : "tepa"}`}
        onClick={() => onToggle(n)}
        className={`h-10 rounded-[9px] border text-[15px] font-semibold tabular-nums transition-colors duration-100 ${state}`}
      >
        {n}
      </button>
    );
  };

  return (
    <div className="flex flex-col gap-1.5 rounded-[22px] border-2 border-body/60 bg-surface-soft p-2">
      <div className="flex h-7 items-center justify-center rounded-[10px] bg-surface-card text-[12px] text-muted">
        Konduktor · hojatxona
      </div>
      {rows.map(row => (
        <div
          key={row.label}
          className={`grid items-stretch gap-1.5 ${
            plats ? "grid-cols-[18px_minmax(0,1fr)_4px_60px]" : "grid-cols-[18px_minmax(0,1fr)_4px_24px]"
          }`}
        >
          <div className="flex items-center justify-center text-[12px] font-semibold text-muted">
            {row.label}
          </div>
          <div className="grid grid-cols-2 gap-[5px] rounded-xl bg-surface-card p-[5px]">
            {row.main.map((n, i) => (n === null ? <div key={`g${i}`} className="h-10" /> : cell(n)))}
          </div>
          <div className="border-l border-dashed border-hairline" />
          {plats && (
            <div className="flex flex-col justify-center gap-[5px] py-[5px]">
              {row.side.map(cell)}
            </div>
          )}
        </div>
      ))}
      <div className="flex h-7 items-center justify-center rounded-[10px] bg-surface-card text-[12px] text-muted">
        Hojatxona
      </div>
    </div>
  );
});
