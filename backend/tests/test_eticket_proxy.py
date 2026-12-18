"""eticket traffic, and only eticket traffic, goes through ETICKET_PROXY_URL."""
import asyncio

import httpx
import pytest
from socksio import ProtocolError

from app.railway import http as eh
from app.services.ops_alerts import SearchHealth


@pytest.fixture
def proxy(monkeypatch):
    monkeypatch.setattr(eh.settings, "eticket_proxy_url", "socks5://u:p@127.0.0.1:18080")


def _pools(client: httpx.AsyncClient):
    return client._transport._inner._pool          # type: ignore[attr-defined]


def test_no_proxy_means_a_direct_connection(monkeypatch):
    monkeypatch.setattr(eh.settings, "eticket_proxy_url", "")
    c = eh.eticket_client()
    assert type(_pools(c)).__name__ == "AsyncConnectionPool"
    assert c._trust_env is False


def test_the_proxy_setting_routes_eticket_through_socks(proxy):
    pool = _pools(eh.eticket_client())
    assert type(pool).__name__ == "AsyncSOCKSProxy"


def test_proxy_env_vars_are_ignored(monkeypatch):
    monkeypatch.setattr(eh.settings, "eticket_proxy_url", "")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    assert type(_pools(eh.eticket_client())).__name__ == "AsyncConnectionPool"


async def test_a_silent_proxy_is_cut_off_at_the_deadline():
    class Hangs(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            await asyncio.sleep(3600)

    t = eh._DeadlineTransport(Hangs(), deadline_s=0.05)
    with pytest.raises(httpx.ConnectTimeout, match="no response"):
        await t.handle_async_request(httpx.Request("GET", "https://eticket.uzrailpass.uz/"))


async def test_a_socks_protocol_error_becomes_an_httpx_proxy_error():
    class HangsUp(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise ProtocolError("Malformed reply")

    t = eh._DeadlineTransport(HangsUp(), deadline_s=5)
    with pytest.raises(httpx.ProxyError, match="Malformed reply"):
        await t.handle_async_request(httpx.Request("GET", "https://eticket.uzrailpass.uz/"))


async def test_errors_are_blamed_on_the_proxy_only_when_its_check_fails(proxy, monkeypatch):
    exc = httpx.ReadError("boom")

    async def alive(*a, **k):
        return True

    async def dead(*a, **k):
        return False

    monkeypatch.setattr(eh, "proxy_alive", alive)
    err = await eh.network_error("/x", exc)
    assert type(err) is eh.RailwayUnavailable

    monkeypatch.setattr(eh, "proxy_alive", dead)
    err = await eh.network_error("/x", exc)
    assert isinstance(err, eh.EgressDown) and "unreachable" in str(err)


async def test_without_a_proxy_nothing_is_blamed_on_it(monkeypatch):
    monkeypatch.setattr(eh.settings, "eticket_proxy_url", "")
    err = await eh.network_error("/x", httpx.ConnectError("refused"))
    assert type(err) is eh.RailwayUnavailable
    assert await eh.proxy_alive() is True


async def test_the_proxy_check_fails_on_a_closed_port(monkeypatch):
    monkeypatch.setattr(eh.settings, "eticket_proxy_url", "socks5://u:p@127.0.0.1:1")
    assert await eh.proxy_alive() is False


def test_the_admin_alert_points_at_the_tunnel():
    h = SearchHealth(now=0)
    h.fail("eticket proxy (tunnel) unreachable during /api/v3/handbook/trains/list: ConnectError")
    assert "Mac" in h.poll(200)
    h2 = SearchHealth(now=0)
    h2.fail("railway.uz 502")
    assert "Mac" not in h2.poll(200)
