/** How much premium is left, for the Home header, Settings and the Premium page. */

const DAY_MS = 86_400_000;
const TASHKENT_MS = 5 * 3_600_000;
const MONTHS_UZ = [
  "yanvar", "fevral", "mart", "aprel", "may", "iyun",
  "iyul", "avgust", "sentabr", "oktabr", "noyabr", "dekabr",
];

export type PremiumLeft = {
  /** Calendar days left in Tashkent; 0 on the last day. */
  days: number;
  /** "20 kun" / "bugun tugaydi"; empty for an open-ended (admin) premium. */
  short: string;
  /** "4-yanvargacha" — the last day, in Tashkent time. */
  until: string;
  /** Three days or less: worth a warning colour. */
  urgent: boolean;
};

/** null when there is no active premium (free tier, or already expired). */
export function premiumLeft(
  tier: string | null | undefined,
  premiumUntil: string | null | undefined,
  now: number = Date.now(),
): PremiumLeft | null {
  if (tier !== "premium" || !premiumUntil) return null;
  const end = Date.parse(premiumUntil);
  if (Number.isNaN(end) || end <= now) return null;

  // Count calendar days in Tashkent, whatever the phone's own timezone is:
  // premium to 4 Jan 23:59 has "20 kun" left on 15 Dec, at any hour.
  const t = new Date(end + TASHKENT_MS);
  const until = `${t.getUTCDate()}-${MONTHS_UZ[t.getUTCMonth()]}gacha`;
  const days = Math.floor((end + TASHKENT_MS) / DAY_MS) - Math.floor((now + TASHKENT_MS) / DAY_MS);

  if (days > 365) return { days, short: "", until, urgent: false };
  const short = days <= 0 ? "bugun tugaydi" : `${days} kun`;
  return { days, short, until, urgent: days <= 3 };
}
