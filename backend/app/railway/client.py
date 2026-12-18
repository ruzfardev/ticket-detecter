"""
Async HTTP client for eticket train search, without logging in.

eticket's login has needed a reCAPTCHA v3 token since 2026-12-17, so the shared
service account can no longer sign in. Train search and train detail never
needed it: the site serves both to any visitor. This client behaves like a
visitor's browser: it loads the CSRF token and the line-runner cookie, then
searches, keeping every cookie eticket sets (the `__Host-tass-flow` cookie
rotates on each response) in its own jar.

Exposes:
  - list_trains(dep, arr, date) -> list[TrainSummary]
  - get_train_detail(...)       -> list[CarDetail]
  - global TokenBucket for rate limiting
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import asyncpg
import httpx

from app.core.config import settings
from app.core.errors import RailwayUnavailable, RateLimited
from app.core.logging import logger
from app.railway._auth_common import (
    BASE_URL,
    COMMON_HEADERS,
    CSRF_URL,
    TRAINS_PAGE_REFERER,
    without_origin,
)
from app.railway.http import EgressDown, eticket_client, network_error
from app.railway.models import (
    CarDetail,
    CarSummary,
    TrainSummary,
    normalize_car_type,
)

TRAINS_LIST_URL = f"{BASE_URL}/api/v3/handbook/trains/list"
TRAIN_DETAIL_URL = f"{BASE_URL}/api/v1/handbook/trains"
LINE_RUNNER_URL = f"{BASE_URL}/api/v1/line-runner"

# A visitor session is renewed this often even when it still works, the way a
# reloaded page would get a fresh one; a 401/403 renews it at once.
SESSION_MAX_AGE_S = 20 * 60
# Each 429 in a row doubles the pause (base: RAILWAY_COOLDOWN_429), up to this.
# A flat 5 min kept poking a throttled IP and so kept it throttled.
MAX_COOLDOWN_S = 3600

# ---- Token bucket -----------------------------------------------------------

class TokenBucket:
    """Per-process leaky bucket. Worker shares one instance globally."""

    def __init__(self, rate: float, capacity: int):
        self._rate = rate
        self._capacity = capacity
        self._tokens = float(capacity)
        self._last = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                elapsed = now - self._last
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
                self._last = now
                if self._tokens >= 1:
                    self._tokens -= 1
                    return
                wait = (1 - self._tokens) / self._rate
            await asyncio.sleep(wait)


_bucket: TokenBucket | None = None


def get_bucket() -> TokenBucket:
    global _bucket
    if _bucket is None:
        _bucket = TokenBucket(
            rate=settings.watcher_rate_per_second,
            capacity=int(settings.watcher_rate_per_second * 5) or 10,
        )
    return _bucket


# ---- Client -----------------------------------------------------------------

@dataclass(slots=True)
class _CacheEntry:
    data: list[TrainSummary]
    fetched_at: float


class RailwayClient:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool
        self._http = eticket_client(timeout=20, follow_redirects=False)
        self._list_cache: dict[tuple[str, str, str], _CacheEntry] = {}
        self._session_at: float | None = None   # when the visitor session opened
        # One call on the wire at a time: the flow cookie rotates per response,
        # so two overlapping calls would both send the same (soon stale) value.
        self._wire = asyncio.Lock()
        self._egress_down_until = 0.0            # monotonic; proxy retry time
        self._egress_reason = ""                 # the error that marked it down
        self._cooldown_until = 0.0               # monotonic; after a 429
        self._cooldown_streak = 0                # 429s in a row

    async def aclose(self) -> None:
        await self._http.aclose()

    def _xsrf(self) -> str:
        """The newest XSRF-TOKEN cookie in the jar ('' if none)."""
        value = ""
        for c in self._http.cookies.jar:
            if c.name == "XSRF-TOKEN" and c.value:
                value = c.value
        return value

    async def _open_session(self) -> None:
        """What a visitor's browser does on page load: no login."""
        self._http.cookies.clear()
        self._session_at = None
        base = without_origin(COMMON_HEADERS)       # same-origin GETs carry no Origin
        r = await self._http.get(CSRF_URL, headers=base)
        if r.status_code != 200 or not self._xsrf():
            raise RailwayUnavailable(f"eticket csrf-token {r.status_code}")
        # Sets the `__Host-tass-flow` cookie search needs (answers 204). Since
        # 2026-12-16 search without it is refused with 403 RISK_FLOW_REQUIRED.
        r = await self._http.get(LINE_RUNNER_URL, headers={**base, "X-XSRF-TOKEN": self._xsrf()})
        if r.status_code >= 400:
            raise RailwayUnavailable(f"eticket line-runner {r.status_code}")
        self._session_at = time.monotonic()
        logger.info("railway_visitor_session_opened")

    async def _post(self, url: str, payload: dict, referer: str | None = None) -> httpx.Response:
        """POST to eticket in the visitor session, renewing it when needed.

        Raises EgressDown (fast, without touching the network) while the proxy
        is known to be down, until `eticket_egress_retry_s` has passed.
        """
        self._fail_fast()
        await get_bucket().acquire()
        short = url.replace(BASE_URL, "")
        async with self._wire:
            self._fail_fast()        # it may have gone down while we queued
            r: httpx.Response | None = None
            for attempt in (1, 2):
                try:
                    if (self._session_at is None
                            or time.monotonic() - self._session_at > SESSION_MAX_AGE_S):
                        await self._open_session()
                    headers = {
                        **COMMON_HEADERS,
                        **({"Referer": referer} if referer else {}),
                        "Content-Type": "application/json",
                        "X-XSRF-TOKEN": self._xsrf(),
                    }
                    r = await self._http.post(url, json=payload, headers=headers)
                except httpx.HTTPError as e:
                    # A pooled connection the far end already closed ("Server
                    # disconnected"): one more try on a fresh connection.
                    # The session's cookies are still good; only the socket died.
                    if attempt == 1 and isinstance(e, (httpx.RemoteProtocolError, httpx.ReadError)):
                        logger.info("railway_connection_dropped_retry", error=type(e).__name__)
                        continue
                    err = await network_error(short, e)
                    if isinstance(err, EgressDown):
                        self._mark_egress_down(err)
                    raise err from None
                except RailwayUnavailable:
                    self._session_at = None
                    raise
                self._mark_egress_up()
                if r.status_code in (401, 403) and attempt == 1:
                    # The session expired or lost its flow cookie: a new one, once.
                    logger.info("railway_visitor_session_refused",
                                status=r.status_code, body=r.text[:120])
                    self._session_at = None
                    continue
                break
            assert r is not None
            return r

    def _fail_fast(self) -> None:
        """Refuse without touching the network during a 429 cooldown or while
        the proxy is known to be down (until its next retry is due)."""
        now = time.monotonic()
        if now < self._cooldown_until:
            raise RateLimited("eticket cooldown after 429")
        if now < self._egress_down_until:
            raise EgressDown(self._egress_reason)

    def _mark_egress_down(self, err: EgressDown) -> None:
        if not self._egress_down_until:
            logger.warning("eticket_egress_down", error=str(err)[:200])
        self._egress_reason = str(err)
        self._egress_down_until = time.monotonic() + settings.eticket_egress_retry_s

    def _mark_egress_up(self) -> None:
        if self._egress_down_until:
            logger.info("eticket_egress_up")
        self._egress_down_until = 0.0

    async def list_trains(
        self,
        dep_code: str,
        arr_code: str,
        date: str,
        cache_ttl: int | None = None,
    ) -> list[TrainSummary]:
        ttl = settings.watcher_list_cache_ttl if cache_ttl is None else cache_ttl
        key = (dep_code, arr_code, date)
        now = time.monotonic()
        cached = self._list_cache.get(key)
        if cached and (now - cached.fetched_at) < ttl:
            return cached.data

        payload = {
            "directions": {
                "forward": {
                    "date": date,
                    "depStationCode": dep_code,
                    "arvStationCode": arr_code,
                }
            },
            # The site's own search sends this too (seen 2026-12-17); we only
            # ever search inter-city trains.
            "routeType": "INTERCITY",
        }
        r = await self._post(TRAINS_LIST_URL, payload, referer=TRAINS_PAGE_REFERER)
        self._maybe_handle_status(r)

        data = r.json().get("data", {})
        trains_raw = data.get("directions", {}).get("forward", {}).get("trains", []) or []

        result: list[TrainSummary] = []
        for t in trains_raw:
            cars = []
            for c in t.get("cars", []) or []:
                raw_type = str(c.get("type") or "")
                ctype = normalize_car_type(raw_type)
                if not ctype:
                    continue
                # Cheapest class within this car type — the "from" price.
                prices = [
                    int(tf.get("tariff"))
                    for tf in (c.get("tariffs") or [])
                    if isinstance(tf, dict) and tf.get("tariff")
                ]
                cars.append(CarSummary(
                    type=ctype,
                    free_seats=int(c.get("freeSeats") or 0),
                    price_uzs=min(prices) if prices else None,
                    raw_type=raw_type,
                ))
            sub = t.get("subRoute") or {}
            result.append(TrainSummary(
                number=str(t.get("number") or ""),
                brand=str(t.get("brand") or ""),
                departure=str(t.get("departureDate") or ""),
                arrival=str(t.get("arrivalDate") or ""),
                time_on_way=str(t.get("timeOnWay") or ""),
                dep_station=str(sub.get("depStationName") or ""),
                arr_station=str(sub.get("arvStationName") or ""),
                cars=cars,
                train_id=t.get("trainId"),
            ))

        self._list_cache[key] = _CacheEntry(data=result, fetched_at=now)
        return result

    async def get_train_detail(
        self,
        dep_code: str,
        arr_code: str,
        date: str,
        train_number: str,
        train_id: str | None,
    ) -> list[CarDetail]:
        payload = {
            "depDate": date,
            "depStationCode": dep_code,
            "arvStationCode": arr_code,
            "trainNumber": train_number,
            "trainId": train_id,
        }
        r = await self._post(TRAIN_DETAIL_URL, payload, referer=TRAINS_PAGE_REFERER)
        self._maybe_handle_status(r)

        cars_out: list[CarDetail] = []
        car_groups = (r.json().get("data", {}).get("train") or {}).get("carGroup") or []
        for g in car_groups:
            # `type` is the stable Cyrillic code (Сидячий / Купе / Плацкартный);
            # `typeShow` is a localised label that varies by brand and language
            # ("O'rindiqli", "Kupe", "Sitting"). Preferring typeShow meant seated
            # cars normalised to "o'rindiqli", which never equalled the
            # "сидячий" a subscriber had stored — so no seated train could ever
            # match. Judge on `type`, keep typeShow only for display.
            raw_ctype = str(g.get("type") or "")
            ctype = normalize_car_type(g.get("type") or g.get("typeShow") or "")
            class_service = str((g.get("services") or {}).get("type") or "")
            for car in g.get("cars") or []:
                places = car.get("places") or []
                cars_out.append(CarDetail(
                    number=str(car.get("number") or ""),
                    type=ctype,
                    places=[int(p) for p in places if isinstance(p, int)],
                    class_service=class_service,
                    raw_car_type=raw_ctype,
                ))
        return cars_out

    def _maybe_handle_status(self, r: httpx.Response) -> None:
        if r.status_code == 429:
            self._cooldown_streak += 1
            seconds = min(settings.railway_cooldown_429 * 2 ** (self._cooldown_streak - 1),
                          MAX_COOLDOWN_S)
            self._cooldown_until = time.monotonic() + seconds
            logger.warning("railway_cooldown_set", seconds=seconds, streak=self._cooldown_streak)
            raise RateLimited("railway.uz returned 429")
        if r.status_code < 400:
            self._cooldown_streak = 0
        if r.status_code >= 500:
            raise RailwayUnavailable(f"railway.uz {r.status_code}")
        if r.status_code in (401, 403):
            # Refused even with a brand-new visitor session (see _post).
            self._session_at = None
            raise RailwayUnavailable(f"railway.uz {r.status_code} {r.text[:120]}")
        if r.status_code != 200:
            logger.warning("railway_unexpected_status",
                           status=r.status_code, body=r.text[:200])
            raise RailwayUnavailable(f"railway.uz {r.status_code}")


# ---- Global singleton client ------------------------------------------------

_client: RailwayClient | None = None


def get_client(pool: asyncpg.Pool | None = None) -> RailwayClient:
    global _client
    if _client is None:
        from app.db import get_pool
        _client = RailwayClient(pool or get_pool())
    return _client


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
