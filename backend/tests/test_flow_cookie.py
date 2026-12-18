"""Train search runs in a visitor session (no login), like a browser would."""
import json
import time

import httpx
import pytest

from app.railway import client as client_mod
from app.railway._auth_common import BASE_URL, TRAINS_PAGE_REFERER
from app.railway.http import EgressDown

EMPTY = {"data": {"directions": {"forward": {"trains": []}}}}


class _Bucket:
    async def acquire(self):
        return None


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    monkeypatch.setattr(client_mod, "get_bucket", lambda: _Bucket())


class FakeEticket:
    """Visitor endpoints with a flow cookie that rotates on every response."""

    def __init__(self, search_statuses=None):
        self.calls: list[httpx.Request] = []
        self.sessions = 0
        self.flow = 0
        self.search_statuses = list(search_statuses or [])

    def _flow_cookie(self) -> str:
        self.flow += 1
        return f"__Host-tass-flow=f{self.flow}; Path=/; Secure; HttpOnly"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if path == "/api/v1/csrf-token":
            self.sessions += 1
            return httpx.Response(200, headers={"set-cookie": f"XSRF-TOKEN=x{self.sessions}; Path=/"})
        if path == "/api/v1/line-runner":
            return httpx.Response(204, headers={"set-cookie": self._flow_cookie()})
        status = self.search_statuses.pop(0) if self.search_statuses else 200
        body = EMPTY if status == 200 else {"code": status, "message": "RISK_FLOW_REQUIRED"}
        return httpx.Response(status, json=body, headers={"set-cookie": self._flow_cookie()})

    def searches(self) -> list[httpx.Request]:
        return [r for r in self.calls if r.url.path.endswith("/trains/list")]


def _client(fake) -> client_mod.RailwayClient:
    c = client_mod.RailwayClient(pool=None)  # type: ignore[arg-type]
    c._http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    return c


async def _search(c):
    return await c.list_trains("2900000", "2900700", "2027-01-12", cache_ttl=0)


async def test_search_opens_a_visitor_session_and_never_logs_in():
    fake = FakeEticket()
    await _search(_client(fake))
    assert [r.url.path for r in fake.calls] == [
        "/api/v1/csrf-token", "/api/v1/line-runner", "/api/v3/handbook/trains/list"]
    s = fake.searches()[0]
    assert "authorization" not in s.headers
    assert s.headers["x-xsrf-token"] == "x1"
    assert "__Host-tass-flow=f1" in s.headers["cookie"]
    assert s.headers["referer"] == TRAINS_PAGE_REFERER
    assert s.headers["origin"] == BASE_URL                       # POSTs keep Origin
    assert "origin" not in fake.calls[0].headers                 # same-origin GETs do not
    assert json.loads(s.content)["routeType"] == "INTERCITY"


async def test_the_newest_flow_cookie_is_sent_and_the_session_reused():
    fake = FakeEticket()
    c = _client(fake)
    await _search(c)
    await _search(c)
    assert fake.sessions == 1
    second = fake.searches()[1].headers["cookie"]
    assert "__Host-tass-flow=f2" in second and "f1" not in second


async def test_a_refused_session_is_replaced_once_then_search_succeeds():
    fake = FakeEticket(search_statuses=[403, 200])
    await _search(_client(fake))
    assert fake.sessions == 2 and len(fake.searches()) == 2


async def test_refused_twice_is_an_error_not_a_loop():
    fake = FakeEticket(search_statuses=[403, 403, 403])
    with pytest.raises(client_mod.RailwayUnavailable, match="403"):
        await _search(_client(fake))
    assert len(fake.searches()) == 2


async def test_an_old_session_is_renewed():
    fake = FakeEticket()
    c = _client(fake)
    await _search(c)
    c._session_at = time.monotonic() - client_mod.SESSION_MAX_AGE_S - 1
    await _search(c)
    assert fake.sessions == 2


async def test_a_dropped_connection_is_retried_once():
    fake = FakeEticket()
    dropped = []

    def flaky(request):
        if request.url.path.endswith("/trains/list") and not dropped:
            dropped.append(1)
            raise httpx.RemoteProtocolError("Server disconnected", request=request)
        return fake(request)

    c = _client(flaky)
    await _search(c)
    assert len(fake.searches()) == 1
    assert fake.sessions == 1        # same session: only the socket died


async def test_while_the_proxy_is_down_calls_fail_fast_until_the_retry_time(monkeypatch):
    hits = []

    def dead(request):
        hits.append(request.url.path)
        raise httpx.ConnectError("All connection attempts failed", request=request)

    async def dead_probe(*a, **k):
        return False

    monkeypatch.setattr(client_mod.settings, "eticket_proxy_url", "socks5://u:p@127.0.0.1:1")
    monkeypatch.setattr(client_mod.settings, "eticket_egress_retry_s", 30)
    monkeypatch.setattr("app.railway.http.proxy_alive", dead_probe)
    c = _client(dead)

    with pytest.raises(EgressDown, match="unreachable"):
        await _search(c)
    tried = len(hits)
    with pytest.raises(EgressDown, match="unreachable"):          # same reason, no network
        await _search(c)
    assert len(hits) == tried

    c._egress_down_until = time.monotonic() - 1                   # retry time reached
    c._http = httpx.AsyncClient(transport=httpx.MockTransport(FakeEticket()))
    await _search(c)                                              # back up
    assert c._egress_down_until == 0.0


async def test_a_429_starts_a_cooldown_without_further_calls():
    fake = FakeEticket(search_statuses=[429])
    c = _client(fake)
    with pytest.raises(client_mod.RateLimited):
        await _search(c)
    with pytest.raises(client_mod.RateLimited):
        await _search(c)
    assert len(fake.searches()) == 1


async def test_429s_in_a_row_double_the_pause_and_success_resets_it(monkeypatch):
    monkeypatch.setattr(client_mod.settings, "railway_cooldown_429", 300)
    fake = FakeEticket(search_statuses=[429, 429, 429, 200])
    c = _client(fake)
    pauses = []
    for _ in range(3):
        with pytest.raises(client_mod.RateLimited):
            await _search(c)
        pauses.append(round(c._cooldown_until - time.monotonic()))
        c._cooldown_until = 0.0                                  # pause over
    assert pauses == [300, 600, 1200]
    await _search(c)
    assert c._cooldown_streak == 0


async def test_the_pause_never_exceeds_an_hour(monkeypatch):
    monkeypatch.setattr(client_mod.settings, "railway_cooldown_429", 300)
    c = _client(FakeEticket(search_statuses=[429]))
    c._cooldown_streak = 9
    with pytest.raises(client_mod.RateLimited):
        await _search(c)
    assert c._cooldown_until - time.monotonic() <= client_mod.MAX_COOLDOWN_S
