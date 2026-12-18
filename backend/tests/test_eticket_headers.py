"""Our eticket calls should look like the site's own (checked live 2026-12-17)."""
import re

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


# Train search headers and body: tests/test_flow_cookie.py (visitor session).
