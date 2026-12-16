import httpx

from app.railway.client import RailwayClient


def _client() -> RailwayClient:
    return RailwayClient(pool=None)  # type: ignore[arg-type]


def test_newest_flow_cookie_replaces_the_stored_one():
    c = _client()
    h = {"Cookie": "XSRF-TOKEN=a; __Host-tass-flow=old"}
    assert c._with_flow(h)["Cookie"] == h["Cookie"]          # nothing newer yet
    c._remember_flow(httpx.Response(200, headers={"set-cookie": "__Host-tass-flow=new; Path=/; Secure"}))
    assert c._with_flow(h)["Cookie"] == "XSRF-TOKEN=a; __Host-tass-flow=new"


def test_a_fresh_login_resets_the_carried_cookie():
    c = _client()
    h1 = {"Cookie": "XSRF-TOKEN=a; __Host-tass-flow=one"}
    c._with_flow(h1)
    c._remember_flow(httpx.Response(200, headers={"set-cookie": "__Host-tass-flow=two; Path=/"}))
    h2 = {"Cookie": "XSRF-TOKEN=b; __Host-tass-flow=three"}   # re-login
    assert c._with_flow(h2)["Cookie"] == h2["Cookie"]
