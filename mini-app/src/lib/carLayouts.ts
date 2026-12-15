/**
 * Купе and плацкарт seat maps, and the user's "only these / not these" choice.
 *
 * Twin of backend/app/railway/seat_layout.py. The berth convention lives in
 * LOWER_IS_ODD (railway.uz numbering: odd = lower, even = upper). eticket draws
 * odd numbers on the top row of its plan-view map; that row is NOT the upper
 * berth. Flip both constants together if eticket ever proves otherwise.
 */

export const LOWER_IS_ODD = true;

export type MapType = "купе" | "плацкарта";
export type SeatMode = "only" | "except";
export type SeatPref = { mode: SeatMode; seats: number[] };
/** Per car type; a missing type is not restricted. */
export type SeatPrefs = Partial<Record<MapType, SeatPref>>;

export const MAP_TYPES: MapType[] = ["купе", "плацкарта"];
export const LAST_SEAT: Record<MapType, number> = { "купе": 38, "плацкарта": 54 };

export const isMapType = (t: string): t is MapType => t === "купе" || t === "плацкарта";
export const isLower = (n: number) => (n % 2 === 1) === LOWER_IS_ODD;
export const isSide = (t: MapType, n: number) => t === "плацкарта" && n >= 37 && n <= 54;

const range = (a: number, b: number) =>
  Array.from({ length: b - a + 1 }, (_, i) => a + i);

/** One drawn row of the map: a compartment (or купе's half compartment by the
 *  conductor) and, in a плацкарт, the side pair across the aisle from it. */
export type MapRow = {
  label: string;
  /** Laid out 2×2: lower pair on the first line, upper pair on the second.
   *  `null` keeps a cell empty (the half compartment has one stack). */
  main: (number | null)[];
  side: number[];
};

export function mapRows(t: MapType): MapRow[] {
  const rows: MapRow[] = [];
  if (t === "купе") {
    const [lo, up] = isLower(37) ? [37, 38] : [38, 37];
    rows.push({ label: "½", main: [lo, null, up, null], side: [] });
  }
  for (let k = 1; k <= 9; k++) {
    const seats = range(4 * k - 3, 4 * k);
    const lower = seats.filter(isLower);
    const upper = seats.filter(n => !isLower(n));
    // Side pair 53/54 faces compartment 1, … 37/38 faces compartment 9.
    const pair = [55 - 2 * k, 56 - 2 * k];
    rows.push({
      label: String(k),
      main: [...lower, ...upper],
      side: t === "плацкарта" ? [...pair.filter(isLower), ...pair.filter(n => !isLower(n))] : [],
    });
  }
  return rows;
}

/** The quick-pick groups. */
export function seatGroups(t: MapType) {
  const all = range(1, LAST_SEAT[t]);
  const main = all.filter(n => !isSide(t, n));
  return {
    lower: main.filter(isLower),
    upper: main.filter(n => !isLower(n)),
    side: all.filter(n => isSide(t, n)),
    all,
  };
}

/** Drops empty choices and types the subscription does not watch; null = none. */
export function cleanPrefs(prefs: SeatPrefs | null | undefined, carTypes: string[]): SeatPrefs | null {
  if (!prefs) return null;
  const out: SeatPrefs = {};
  for (const t of MAP_TYPES) {
    const p = prefs[t];
    if (!p || p.seats.length === 0) continue;
    if (carTypes.length > 0 && !carTypes.includes(t)) continue;
    out[t] = { mode: p.mode, seats: [...new Set(p.seats)].sort((a, b) => a - b) };
  }
  return Object.keys(out).length ? out : null;
}

/** An older subscription's lower/upper filter, as the same seats on the map. */
export function prefsFromBerth(berth: "lower" | "upper" | "any", carTypes: string[]): SeatPrefs | null {
  if (berth === "any") return null;
  const out: SeatPrefs = {};
  for (const t of MAP_TYPES) {
    if (carTypes.length > 0 && !carTypes.includes(t)) continue;
    const g = seatGroups(t);
    const seats = g.all.filter(n => isLower(n) === (berth === "lower"));
    out[t] = { mode: "only", seats };
  }
  return Object.keys(out).length ? out : null;
}

const NAMES: Record<MapType, string> = { "купе": "Kupe", "плацкарта": "Plaskart" };

/** "1, 3, 37–54": runs of three or more consecutive seats are folded. */
export function seatList(seats: number[], max = 10): string {
  const s = [...new Set(seats)].sort((a, b) => a - b);
  const parts: string[] = [];
  for (let i = 0; i < s.length; ) {
    let j = i;
    while (j + 1 < s.length && s[j + 1] === s[j] + 1) j++;
    if (j - i >= 2) parts.push(`${s[i]}–${s[j]}`);
    else for (let k = i; k <= j; k++) parts.push(String(s[k]));
    i = j + 1;
  }
  return parts.length > max ? `${parts.slice(0, max).join(", ")} +${parts.length - max}` : parts.join(", ");
}

/** One row per chosen type, for list screens: { type: "Kupe", text: "Faqat 1, 3" }. */
export function prefRows(prefs: SeatPrefs | null | undefined): { type: string; text: string }[] {
  if (!prefs) return [];
  return MAP_TYPES.filter(t => prefs[t]?.seats.length).map(t => {
    const p = prefs[t]!;
    const list = seatList(p.seats, 8);
    return { type: NAMES[t], text: p.mode === "only" ? `Faqat ${list}` : `Emas: ${list}` };
  });
}

/** Why an auto-buy group cannot be seated under the "only" choice, or null.
 *  Mirrors the worker: one car per order, 'together' = one compartment (side
 *  berths and купе's 37/38 never count). */
export function autobuyProblem(
  prefs: SeatPrefs | null | undefined, passengers: number, together: boolean,
): string | null {
  if (!prefs || passengers < 1) return null;
  for (const t of MAP_TYPES) {
    const p = prefs[t];
    if (!p || p.mode !== "only" || p.seats.length === 0) continue;
    if (p.seats.length < passengers) {
      return `${NAMES[t]}da ${p.seats.length} ta joy tanlangan, yo'lovchi esa ${passengers} ta. Joy qo'shing — aks holda bu vagon turidan chipta olinmaydi.`;
    }
    if (together && passengers > 1 && passengers <= 4) {
      const perComp = new Map<number, number>();
      for (const n of p.seats) {
        if (n > 36) continue;
        const k = Math.floor((n - 1) / 4);
        perComp.set(k, (perComp.get(k) ?? 0) + 1);
      }
      const best = Math.max(0, ...perComp.values());
      if (best < passengers) {
        return `${NAMES[t]}da bitta kupeda eng ko'pi ${best} ta joy tanlangan. ${passengers} kishi birga o'tirishi uchun bitta kupeda ${passengers} ta joy kerak. Joy qo'shing yoki «Yonma-yon» shartini o'chiring.`;
      }
    }
  }
  return null;
}
