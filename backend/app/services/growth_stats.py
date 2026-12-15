"""All-time numbers for social proof, and the funnel for /stats.

Totals come from stats_daily (migration 0025), which only grows: alerts that
were deleted still count, and a seat-found event is the first alert for one
(subscription, train, day), not every repeat the watcher sends.
"""

from __future__ import annotations

import time
from datetime import date

import asyncpg

_CACHE_TTL_S = 600
_cache: tuple[float, dict] | None = None

_COLS = ("new_users", "alerts_created", "seat_found_events", "tickets_bought")


async def totals(pool: asyncpg.Pool) -> dict:
    row = await pool.fetchrow(
        """
        SELECT MIN(day) AS since,
               COALESCE(SUM(new_users), 0)         AS users,
               COALESCE(SUM(alerts_created), 0)    AS alerts_created,
               COALESCE(SUM(seat_found_events), 0) AS seats_found,
               COALESCE(SUM(tickets_bought), 0)    AS tickets_bought
        FROM stats_daily
        """
    )
    since: date | None = row["since"]
    return {
        "since": since.isoformat() if since else None,
        "users": int(row["users"]),
        "alerts_created": int(row["alerts_created"]),
        "seats_found": int(row["seats_found"]),
        "tickets_bought": int(row["tickets_bought"]),
    }


async def public_totals(pool: asyncpg.Pool, now: float | None = None) -> dict:
    """totals(), cached: this endpoint is public and unauthenticated."""
    global _cache
    now = time.monotonic() if now is None else now
    if _cache and now - _cache[0] < _CACHE_TTL_S:
        return _cache[1]
    data = await totals(pool)
    _cache = (now, data)
    return data


async def funnel(pool: asyncpg.Pool) -> dict:
    """Where users drop off, overall and per start-link source."""
    row = await pool.fetchrow(
        """
        SELECT COUNT(*) AS users,
               COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM subscriptions s WHERE s.user_id = u.id)) AS with_alert,
               COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM notification_log n WHERE n.user_id = u.id)) AS alerted,
               COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM payments p WHERE p.user_id = u.id
                                              AND p.type = 'premium' AND p.refunded_at IS NULL)) AS paid,
               COUNT(*) FILTER (WHERE u.blocked_at IS NOT NULL) AS blocked,
               COUNT(*) FILTER (WHERE u.promo_opt_out) AS opted_out,
               COUNT(*) FILTER (WHERE u.nudged_at IS NOT NULL) AS nudged
        FROM users u
        """
    )
    sources = await pool.fetch(
        """
        SELECT COALESCE(u.source, '—') AS source, COUNT(*) AS users,
               COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM subscriptions s WHERE s.user_id = u.id)) AS with_alert
        FROM users u
        GROUP BY 1 ORDER BY 2 DESC LIMIT 8
        """
    )
    return {**dict(row), "sources": [dict(r) for r in sources]}
