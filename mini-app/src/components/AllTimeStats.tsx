import { useQuery } from "@tanstack/react-query";

import { getPublicStats } from "@/api/client";

/**
 * Social proof, all time since launch. Shown only once the numbers are
 * convincing: a small real number ("9 people") argues against the bot.
 */
const MIN_USERS = 100;
const MIN_SEATS = 50;

export function AllTimeStats({ className }: { className?: string }) {
  const q = useQuery({ queryKey: ["publicStats"], queryFn: getPublicStats, staleTime: 10 * 60_000 });
  const s = q.data;
  if (!s || (s.users < MIN_USERS && s.seats_found < MIN_SEATS)) return null;
  const fmt = (n: number) => n.toLocaleString("ru-RU");
  return (
    <p className={className ?? "text-body-sm text-muted"}>
      Ishga tushganidan beri: <span className="font-medium text-ink tabular-nums">{fmt(s.seats_found)}</span> marta
      bo'sh joy topildi · <span className="font-medium text-ink tabular-nums">{fmt(s.users)}</span> foydalanuvchi
    </p>
  );
}
