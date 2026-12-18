"""The one place that opens connections to eticket.

Since 2026-12-17 eticket drops every TCP connection from the prod server's IP,
so eticket traffic can leave through a SOCKS5 proxy instead:
ETICKET_PROXY_URL, e.g. ``socks5://user:pass@127.0.0.1:18080``, the server end
of a reverse SSH tunnel to a machine on an Uzbek connection (see
ops/eticket-tunnel). Only eticket goes that way: Telegram, payments and the
rest stay direct, so the bot keeps talking to users while the tunnel is down.

Every eticket client must come from `eticket_client()` and map its transport
errors with `network_error()`, so a dead tunnel reads as `EgressDown` (pause
and alert the admins) rather than as eticket itself failing.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from socksio import ProtocolError as SocksProtocolError

from app.core.config import settings
from app.core.errors import RailwayUnavailable

ETICKET_HOST = "eticket.uzrailpass.uz"

# Extra seconds on top of a client's own timeout before a request is cut off.
_DEADLINE_SLACK_S = 10.0
# How long the proxy check may take.
PROBE_TIMEOUT_S = 5.0


class EgressDown(RailwayUnavailable):
    """The proxy eticket traffic goes through cannot be reached."""

    code = "eticket_egress_down"


def proxy_url() -> str | None:
    """The configured proxy, or None for a direct connection."""
    return settings.eticket_proxy_url.strip() or None


class _DeadlineTransport(httpx.AsyncBaseTransport):
    """Cuts off a request that has had no response headers for `deadline_s`.

    httpx's SOCKS handshake runs without any timeout: a tunnel whose far end
    is gone (the SSH session is stale but its port still accepts) would hold
    a call open forever. Applies to direct connections too; it costs nothing.
    """

    def __init__(self, inner: httpx.AsyncBaseTransport, deadline_s: float) -> None:
        self._inner = inner
        self._deadline_s = deadline_s

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            async with asyncio.timeout(self._deadline_s):
                return await self._inner.handle_async_request(request)
        except TimeoutError:
            raise httpx.ConnectTimeout(
                f"no response within {self._deadline_s:.0f}s", request=request,
            ) from None
        except SocksProtocolError as e:
            # httpcore lets this one through unwrapped: the "proxy" hung up or
            # answered garbage (the tunnel is up, the proxy behind it is not).
            raise httpx.ProxyError(f"SOCKS handshake failed: {e}", request=request) from e

    async def aclose(self) -> None:
        await self._inner.aclose()


def eticket_client(*, timeout: float = 20, **kwargs: Any) -> httpx.AsyncClient:
    """An httpx client for eticket, through the proxy when one is set.

    `trust_env=False`: HTTP(S)_PROXY / ALL_PROXY in the environment must not
    decide where eticket traffic goes; ETICKET_PROXY_URL alone does.
    """
    inner = httpx.AsyncHTTPTransport(proxy=proxy_url(), trust_env=False)
    return httpx.AsyncClient(
        transport=_DeadlineTransport(inner, timeout + _DEADLINE_SLACK_S),
        timeout=timeout, trust_env=False, **kwargs,
    )


async def proxy_alive(host: str = ETICKET_HOST, port: int = 443) -> bool:
    """Can the proxy open a TCP connection to eticket right now?

    A full SOCKS5 handshake (with the password) and CONNECT to eticket, then
    hang up: proves the tunnel, the proxy and the proxy's internet all work.
    True when no proxy is set.
    """
    url = proxy_url()
    if not url:
        return True
    from python_socks.async_.asyncio import Proxy

    try:
        sock = await Proxy.from_url(url).connect(
            dest_host=host, dest_port=port, timeout=PROBE_TIMEOUT_S)
    except Exception:
        return False
    sock.close()
    return True


async def network_error(context: str, exc: Exception) -> RailwayUnavailable:
    """The application error for a transport failure talking to eticket.

    With a proxy set, a failed call is blamed on the proxy only after a quick
    check of the proxy fails too: a closed tunnel, a proxy that hangs up and
    a silent stale tunnel all fail in different ways, while a healthy proxy
    passes the check when the fault is eticket's.
    """
    if proxy_url() and not await proxy_alive():
        return EgressDown(
            f"eticket proxy (tunnel) unreachable during {context}: "
            f"{type(exc).__name__} {exc}".strip()
        )
    return RailwayUnavailable(f"{context} network error: {type(exc).__name__} {exc}".strip())
