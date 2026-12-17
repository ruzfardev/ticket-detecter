"""Our eticket calls should look like the site's own (checked live 2026-12-17)."""
import json
import re

import httpx
import pytest

from app.railway import client as client_mod
from app.railway._auth_common import (
    BASE_URL,
    COMMON_HEADERS,
    TRAINS_PAGE_REFERER,
    AuthHeaders,
    headers_for,
    without_origin,
)


def _auth() -> AuthHeaders:
    return AuthHeaders(access_token="jwt", csrf_token="csrf", cookie_str="XSRF-TOKEN=csrf")


def test_client_hints_match_the_user_agent():
    ua = COMMON_HEADERS["User-Agent"]
    major = re.search(r"Chrome/(\d+)", ua).group(1)
    assert "Windows" in ua and COMMON_HEADERS["sec-ch-ua-platform"] == '"Windows"'
    assert COMMON_HEADERS["sec-ch-ua-mobile"] == "?0"
    assert f'v="{major}"' in COMMON_HEADERS["sec-ch-ua"]


def test_get_headers_carry_no_origin_but_post_headers_do():
    assert "Origin" in COMMON_HEADERS and "Origin" in _auth().as_headers()
    assert "Origin" not in without_origin(COMMON_HEADERS)
    assert "Origin" not in without_origin(headers_for(BASE_URL))
    # the rest is untouched
    assert without_origin(COMMON_HEADERS)["User-Agent"] == COMMON_HEADERS["User-Agent"]


def test_referer_defaults_to_login_page_and_can_be_set():
    assert _auth().as_headers()["Referer"].endswith("/uz/auth/login")
    assert _auth().as_headers(referer=TRAINS_PAGE_REFERER)["Referer"] == f"{BASE_URL}/uz/pages/trains-page"


class _Pool:
    async def execute(self, *a, **k):
        return None


@pytest.mark.asyncio
async def test_train_search_sends_route_type_and_trains_page_referer(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"data": {"directions": {"forward": {"trains": []}}}})

    async def fake_auth(pool):
        return _auth()

    class _Bucket:
        async def acquire(self):
            return None

    monkeypatch.setattr(client_mod, "get_or_refresh_auth", fake_auth)
    monkeypatch.setattr(client_mod, "get_bucket", lambda: _Bucket())

    c = client_mod.RailwayClient(pool=_Pool())  # type: ignore[arg-type]
    c._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await c.list_trains("2900000", "2900790", "2026-12-21", cache_ttl=0)

    assert seen["body"]["routeType"] == "INTERCITY"
    assert seen["body"]["directions"]["forward"]["depStationCode"] == "2900000"
    h = seen["headers"]
    assert h["referer"] == TRAINS_PAGE_REFERER
    assert h["origin"] == BASE_URL                       # POSTs keep Origin
    assert h["sec-ch-ua-platform"] == '"Windows"'
    assert h["device-type"] == "BROWSER"
    assert h["authorization"] == "Bearer jwt"
