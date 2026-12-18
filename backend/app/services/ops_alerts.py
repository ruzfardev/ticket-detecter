"""Tell the admins when the service itself is unhealthy.

Two watchers, each one alert when it goes bad and one when it recovers (plus a
reminder every half hour while it stays bad), so a long outage is not 8,000
messages:

* SearchHealth  — runs in the worker. eticket train search failing for
  `fail_after_s` straight (e.g. the 403 RISK_FLOW_REQUIRED block of 2026-12-16).
* StallWatch    — runs in the backend. The worker has stopped polling routes.

A server that is completely down cannot message anyone: that needs an outside
uptime monitor on /health.
"""

from __future__ import annotations

import asyncio
import time

from app.core.config import settings
from app.core.logging import logger

FAIL_AFTER_S = 180
REPEAT_S = 1800
STALL_AFTER_S = 180


class SearchHealth:
    """Success/failure of eticket train-list calls -> alert messages."""

    def __init__(self, fail_after_s: int = FAIL_AFTER_S, repeat_s: int = REPEAT_S,
                 now: float | None = None) -> None:
        self.fail_after_s = fail_after_s
        self.repeat_s = repeat_s
        self.last_ok = time.monotonic() if now is None else now
        self.failed_since_ok = False
        self.reason = ""
        self.alerted_at: float | None = None
        self.recovered = False

    def ok(self, now: float) -> None:
        self.last_ok = now
        self.failed_since_ok = False
        if self.alerted_at is not None:
            self.recovered = True

    def fail(self, reason: str) -> None:
        self.failed_since_ok = True
        self.reason = reason

    def poll(self, now: float) -> str | None:
        if self.recovered:
            self.recovered = False
            self.alerted_at = None
            return "✅ eticket search works again. The bot is healthy."
        down = now - self.last_ok
        if self.alerted_at is None:
            if self.failed_since_ok and down >= self.fail_after_s:
                self.alerted_at = now
                hint = ("\nThe eticket tunnel is down: is the Mac awake and online? "
                        "(ops/eticket-tunnel)" if "proxy" in self.reason else "")
                return (f"⚠️ eticket train search has been failing for {int(down // 60)} min, "
                        f"so no seat alerts can go out.\nLast error: {self.reason}{hint}")
        elif now - self.alerted_at >= self.repeat_s:
            self.alerted_at = now
            return (f"⚠️ still failing ({int(down // 60)} min). Last error: {self.reason}")
        return None


class StallWatch:
    """The worker's freshest route poll -> alert messages."""

    def __init__(self, stall_after_s: int = STALL_AFTER_S, repeat_s: int = REPEAT_S) -> None:
        self.stall_after_s = stall_after_s
        self.repeat_s = repeat_s
        self.alerted_at: float | None = None

    def poll(self, now: float, idle_s: float | None) -> str | None:
        """`idle_s` = seconds since any route was polled; None = nothing to poll."""
        stalled = idle_s is not None and idle_s >= self.stall_after_s
        if stalled:
            if self.alerted_at is None or now - self.alerted_at >= self.repeat_s:
                first = self.alerted_at is None
                self.alerted_at = now
                return (f"🛑 the worker has not polled any route for {int(idle_s // 60)} min "
                        f"({'seat alerts are not going out' if first else 'still stalled'}). "
                        "Check ticketbot-worker.")
            return None
        if self.alerted_at is not None:
            self.alerted_at = None
            return "✅ the worker is polling routes again."
        return None


# ---- worker side -------------------------------------------------------------

search_health = SearchHealth()


async def search_health_tick() -> None:
    msg = search_health.poll(time.monotonic())
    if msg:
        logger.warning("ops_alert", kind="search", text=msg)
        from app.bot.admin_notify import notify_admins
        await notify_admins(msg)


# ---- backend side ------------------------------------------------------------

async def worker_watch_loop(pool) -> None:
    """Every minute: has the worker polled a route recently?"""
    watch = StallWatch()
    while True:
        try:
            await asyncio.sleep(60)
            idle = await pool.fetchval(
                """
                SELECT EXTRACT(EPOCH FROM now() - MAX(last_polled_at))
                FROM watch_groups WHERE travel_date >= CURRENT_DATE
                HAVING COUNT(*) > 0
                """
            )
            msg = watch.poll(time.monotonic(), float(idle) if idle is not None else None)
            if msg:
                logger.warning("ops_alert", kind="worker_stall", text=msg)
                from app.bot.admin_notify import notify_admins
                await notify_admins(msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("worker_watch_failed", error=str(e)[:160])
