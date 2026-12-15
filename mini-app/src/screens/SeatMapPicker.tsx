import { useCallback, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { CheckCircle2, XCircle } from "lucide-react";

import { useHaptic } from "@/hooks/useHaptic";
import { useWizardField } from "@/hooks/useWizardField";
import { useWizardGuard } from "@/hooks/useWizardGuard";
import { useWizard } from "@/store/wizard";
import { Screen } from "@/components/Screen";
import { SeatMap } from "@/components/SeatMap";
import { StickyAction } from "@/components/StickyAction";
import { Button } from "@/components/ui/button";
import {
  isMapType, LAST_SEAT, seatGroups, seatList,
  type MapType, type SeatMode, type SeatPref,
} from "@/lib/carLayouts";

const TAB_LABEL: Record<MapType, string> = { "купе": "Kupe · 2K", "плацкарта": "Plaskart · 3P" };

/**
 * The купе / плацкарт map: the user marks seats and says whether they are the
 * only ones wanted or the ones to avoid. Replaces the old lower/upper step —
 * "Pastki" / "Tepa" are now quick picks on the same map. The choice applies to
 * every car of that type, in every chosen train.
 */
export function SeatMapPicker() {
  useWizardGuard(["dep_code", "arr_code", "travel_date", "train_numbers", "car_types"]);
  const navigate = useNavigate();
  const haptic = useHaptic();
  const setField = useWizard(s => s.setField);
  const carTypes = useWizardField("car_types");
  const prefs = useWizardField("seat_prefs");

  const types = useMemo(() => carTypes.filter(isMapType), [carTypes]);
  const [tab, setTab] = useState<MapType>(types[0] ?? "купе");
  const type: MapType = types.includes(tab) ? tab : (types[0] ?? "купе");

  const pref: SeatPref = prefs[type] ?? { mode: "only", seats: [] };
  const selected = useMemo(() => new Set(pref.seats), [pref.seats]);
  const groups = useMemo(() => seatGroups(type), [type]);

  const save = useCallback((next: SeatPref) => {
    setField("seat_prefs", { ...useWizard.getState().seat_prefs, [type]: next });
  }, [setField, type]);

  const toggle = useCallback((n: number) => {
    haptic.selection();
    const cur = useWizard.getState().seat_prefs[type] ?? { mode: "only" as SeatMode, seats: [] };
    const seats = cur.seats.includes(n) ? cur.seats.filter(x => x !== n) : [...cur.seats, n];
    save({ ...cur, seats });
  }, [haptic, save, type]);

  const setMode = (mode: SeatMode) => {
    haptic.selection();
    save({ ...pref, mode });
  };

  const toggleGroup = (g: number[]) => {
    haptic.selection();
    const all = g.every(n => selected.has(n));
    const seats = all ? pref.seats.filter(n => !g.includes(n)) : [...new Set([...pref.seats, ...g])];
    save({ ...pref, seats });
  };

  const chips = [
    { label: "Hammasi", on: pref.seats.length === 0, pick: () => { haptic.selection(); save({ ...pref, seats: [] }); } },
    { label: "Pastki", on: groups.lower.every(n => selected.has(n)), pick: () => toggleGroup(groups.lower) },
    { label: "Tepa", on: groups.upper.every(n => selected.has(n)), pick: () => toggleGroup(groups.upper) },
    ...(groups.side.length
      ? [{ label: "Yon", on: groups.side.every(n => selected.has(n)), pick: () => toggleGroup(groups.side) }]
      : []),
  ];

  const total = LAST_SEAT[type];
  const count = pref.seats.length;
  const nothingLeft = pref.mode === "except" && count >= total;
  const only = pref.mode === "only";

  let title: string, note: string, titleClass = "text-ink";
  if (count === 0) {
    title = "Istalgan joy mos";
    note = "Vagonda qaysi joy bo'shasa ham xabar beramiz.";
  } else if (only) {
    title = `Faqat ${count} ta joy kuzatiladi`;
    titleClass = "text-coral-active";
    note = "Boshqa joylar bo'shasa, xabar bermaymiz va sotib olmaymiz.";
  } else {
    title = `${count} ta joydan tashqari`;
    titleClass = "text-error";
    note = nothingLeft
      ? "Hamma joy chiqarib tashlandi — kuzatadigan joy qolmadi."
      : `Qolgan ${total - count} ta joy kuzatiladi.`;
  }

  return (
    <Screen padded wizard title="Joylarni tanlang" subtitle="Har bir tanlangan turdagi vagonga qo'llanadi">
      <div className="flex flex-col gap-4">
        {types.length > 1 && (
          <div role="tablist" aria-label="Vagon turi" className="grid grid-cols-2 gap-1 rounded-[14px] bg-surface-card p-1">
            {types.map(t => (
              <button
                key={t}
                type="button"
                role="tab"
                aria-selected={t === type}
                onClick={() => { haptic.selection(); setTab(t); }}
                className={`h-10 rounded-[11px] text-[14px] font-semibold ${
                  t === type ? "bg-canvas text-ink shadow-sm" : "text-muted"
                }`}
              >
                {TAB_LABEL[t]}
              </button>
            ))}
          </div>
        )}

        <div className="flex flex-col gap-2">
          <div className="text-[13px] font-semibold text-body">Tanlangan joylar bilan nima qilamiz?</div>
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              aria-pressed={only}
              onClick={() => setMode("only")}
              className={`flex min-h-[56px] items-center gap-2 rounded-[14px] px-2.5 py-2 text-left ${
                only ? "border-2 border-coral bg-coral/10" : "border border-hairline bg-canvas"
              }`}
            >
              <CheckCircle2 className="h-5 w-5 shrink-0 text-coral-active" strokeWidth={2} />
              <span className="flex flex-col">
                <span className="text-[14px] font-semibold text-ink">Faqat shu joylar</span>
                <span className="text-[12px] text-muted">boshqasi kerak emas</span>
              </span>
            </button>
            <button
              type="button"
              aria-pressed={!only}
              onClick={() => setMode("except")}
              className={`flex min-h-[56px] items-center gap-2 rounded-[14px] px-2.5 py-2 text-left ${
                !only ? "border-2 border-error bg-error/10" : "border border-hairline bg-canvas"
              }`}
            >
              <XCircle className="h-5 w-5 shrink-0 text-error" strokeWidth={2} />
              <span className="flex flex-col">
                <span className="text-[14px] font-semibold text-ink">Bu joylar emas</span>
                <span className="text-[12px] text-muted">qolgani bo'laveradi</span>
              </span>
            </button>
          </div>
        </div>

        <div className="flex flex-wrap gap-2">
          {chips.map(c => (
            <button
              key={c.label}
              type="button"
              aria-pressed={c.on}
              onClick={c.pick}
              className={`h-9 rounded-pill border px-3.5 text-[14px] font-medium ${
                c.on ? "border-coral bg-coral/10 text-ink" : "border-surface-card bg-surface-card text-ink"
              }`}
            >
              {c.label}
            </button>
          ))}
        </div>

        <p className="text-[12px] text-muted">
          Har kupeda yuqori qator — pastki o'rin (toq raqam), quyi qator — tepa o'rin (juft).
        </p>

        <SeatMap type={type} mode={pref.mode} selected={selected} onToggle={toggle} />

        {/* Room for the taller summary bar below. */}
        <div aria-hidden className="h-16" />
      </div>

      <StickyAction>
        <div className="mb-3 flex flex-col gap-0.5">
          <div className={`text-[16px] font-bold ${titleClass}`}>{title}</div>
          {count > 0 && (
            <div className="text-[14px] tabular-nums text-ink">{seatList(pref.seats, 14)}</div>
          )}
          <div className="text-[13px] text-muted">{note}</div>
        </div>
        <Button
          full
          disabled={nothingLeft}
          onClick={() => {
            haptic.impact("light");
            navigate("/new/confirm");
          }}
        >
          Davom etish
        </Button>
      </StickyAction>
    </Screen>
  );
}
