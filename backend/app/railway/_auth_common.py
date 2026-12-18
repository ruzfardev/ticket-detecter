"""
Shared helpers for eticket.railway.uz authentication.

Used by both:
- `railway/auth.py` — the single shared service account (worker polling)
- `railway/user_auth.py` — per-user accounts (auto-buy linking)

The CSRF + JWT login flow itself is identical for both; only persistence
differs.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings
from app.core.errors import RailwayUnavailable
from app.core.logging import logger
from app.railway.http import eticket_client, network_error

# eticket's only working host. The old name, eticket.railway.uz, answers its
# API with a 301 to this host or a 502 (seen from prod, 2026-12-03), so search,
# the shared login and account linking all failed there. A token is only good
# on the host that issued it: tokens from the old host get 401 here.
BASE_URL = "https://eticket.uzrailpass.uz"
CSRF_URL = f"{BASE_URL}/api/v1/csrf-token"
LOGIN_URL = f"{BASE_URL}/api/v1/auth/login"

# The cabinet (v2 + v3 orders) has lived on this host since late September
# 2026, while everything else was still on the old one. Both are one host now;
# the name stays for the cabinet session, which keeps its own login.
CABINET_BASE_URL = BASE_URL

COMMON_HEADERS = {
    "Origin": BASE_URL,
    "Referer": f"{BASE_URL}/uz/auth/login",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/145.0.0.0 Safari/537.36"
    ),
    # Client hints. A real Chrome 145 on Windows sends these with every
    # request (the site's own calls carry sec-ch-ua*, seen 2026-12-17), so a
    # Chrome/145 User-Agent without them is a mismatch. Keep the three in step
    # with the User-Agent above.
    "sec-ch-ua": '"Not:A-Brand";v="99", "Google Chrome";v="145", "Chromium";v="145"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "Accept": "application/json",
    "Accept-Language": "uz",
    "device-type": "BROWSER",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}


@dataclass(slots=True)
class AuthHeaders:
    access_token: str
    csrf_token: str
    cookie_str: str

    def as_headers(self, referer: str | None = None) -> dict[str, str]:
        """Headers for an authenticated call.

        `referer` is the site page the call would come from; the browser sends
        the current page's URL, so pass it when the page is known. Left out, the
        login page from COMMON_HEADERS stays.
        """
        return {
            **COMMON_HEADERS,
            **({"Referer": referer} if referer else {}),
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.access_token}",
            "X-XSRF-TOKEN": self.csrf_token,
            "Cookie": self.cookie_str,
        }


@dataclass(slots=True)
class LoginResult:
    access_token: str
    refresh_token: str
    csrf_token: str
    cookie_str: str
    exp_at: datetime
    railway_user_id: str | None = None


def extract_railway_user_id(access_token: str) -> str | None:
    """Pull eticket's user UUID from the JWT 'id' claim."""
    try:
        payload = jwt.decode(access_token, options={"verify_signature": False})
        uid = payload.get("id")
        return str(uid) if uid else None
    except Exception:
        return None


def fernet() -> Fernet:
    if not settings.railway_cred_key:
        raise RuntimeError("RAILWAY_CRED_KEY env var is empty — generate with cryptography.fernet")
    return Fernet(settings.railway_cred_key.encode())


def decrypt(enc: str) -> str:
    try:
        return fernet().decrypt(enc.encode()).decode()
    except InvalidToken:
        raise RuntimeError("Fernet payload has wrong RAILWAY_CRED_KEY")


def encrypt(plain: str) -> str:
    return fernet().encrypt(plain.encode()).decode()


def is_jwt_expiring(token: str, buffer_seconds: int = 60) -> bool:
    try:
        payload = jwt.decode(token, options={"verify_signature": False})
        return time.time() >= (payload.get("exp", 0) - buffer_seconds)
    except Exception:
        return True


def headers_for(base_url: str) -> dict[str, str]:
    """COMMON_HEADERS as the site on `base_url` would send them."""
    if base_url == BASE_URL:
        return COMMON_HEADERS
    return {**COMMON_HEADERS, "Origin": base_url, "Referer": f"{base_url}/uz/auth/login"}


def without_origin(headers: dict[str, str]) -> dict[str, str]:
    """`headers` as a browser sends them on a same-origin GET.

    A browser adds Origin to POSTs only; on a same-origin GET (csrf-token,
    line-runner, order lists) there is none. Seen on the site, 2026-12-17.
    """
    return {k: v for k, v in headers.items() if k != "Origin"}


# The page a train search is made from (language segment follows Accept-Language).
TRAINS_PAGE_REFERER = f"{BASE_URL}/uz/pages/trains-page"


class LoginCaptchaRequired(RailwayUnavailable):
    """eticket's login wants a reCAPTCHA token, which only a person's browser
    on eticket's own site can produce. Not the user's fault: their password is
    not judged, so callers must not mark the account as broken."""

    code = "eticket_login_captcha"


# Since 2026-12-17 every login answers 400 "reCaptcha token is missing". Each
# try is wasted traffic and a failed login on the user's eticket account, and
# bursts of them got our egress IP rate-limited (429). After one such answer,
# no login is attempted for this long (per process).
CAPTCHA_PAUSE_S = 6 * 3600
_captcha_pause_until = 0.0


def _captcha_paused() -> bool:
    return time.monotonic() < _captcha_pause_until


async def login_flow(
    username: str, password: str, base_url: str = BASE_URL,
) -> LoginResult:
    """Run CSRF + login against eticket and return tokens + cookies.

    Raises RailwayUnavailable on network/5xx; raises RuntimeError on 4xx
    (caller maps to a user-visible 'wrong credentials' error).
    """
    global _captcha_pause_until
    if _captcha_paused():
        raise LoginCaptchaRequired("eticket login needs a captcha; not retrying yet")
    common = headers_for(base_url)
    async with eticket_client(timeout=20, follow_redirects=False) as client:
        # Step 1: CSRF
        try:
            r = await client.get(f"{base_url}/api/v1/csrf-token", headers=without_origin(common))
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise await network_error("csrf step", e)

        csrf_value = None
        cookies: dict[str, str] = {}
        for name, value in r.cookies.items():
            cookies[name] = value
            if name == "XSRF-TOKEN":
                csrf_value = value
        if not csrf_value:
            raise RuntimeError("No XSRF-TOKEN cookie returned by /api/v1/csrf-token")

        # Step 1b: the site's own page-load call. Since 2026-12-16 eticket
        # refuses train search (403 RISK_FLOW_REQUIRED / NO_TOKEN) unless the
        # session carries the `__Host-tass-flow` cookie, which this plain GET
        # (answers 204) sets. Best-effort: a failure here must not break login.
        try:
            lr = await client.get(
                f"{base_url}/api/v1/line-runner",
                headers={**without_origin(common), "X-XSRF-TOKEN": csrf_value,
                         "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())},
            )
            for name, value in lr.cookies.items():
                cookies[name] = value
        except httpx.HTTPError:
            pass

        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())

        # Step 2: login
        try:
            r = await client.post(
                f"{base_url}/api/v1/auth/login",
                json={"username": username, "password": password},
                headers={
                    **common,
                    "Content-Type": "application/json",
                    "X-XSRF-TOKEN": csrf_value,
                    "Cookie": cookie_str,
                },
            )
        except httpx.HTTPError as e:
            raise await network_error("login step", e)
        if r.status_code == 400 and "recaptcha" in r.text.lower():
            _captcha_pause_until = time.monotonic() + CAPTCHA_PAUSE_S
            logger.warning("railway_login_captcha_pause", hours=CAPTCHA_PAUSE_S // 3600)
            raise LoginCaptchaRequired(f"eticket login needs a captcha: {r.text[:120]}")
        if r.status_code != 200:
            raise RuntimeError(f"railway login {r.status_code}: {r.text[:200]}")

        data = r.json()
        access = data.get("token") or ""
        refresh = data.get("refreshToken") or ""

        for name, value in r.cookies.items():
            cookies[name] = value
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())

        try:
            payload = jwt.decode(access, options={"verify_signature": False})
            exp_at = datetime.fromtimestamp(int(payload["exp"]), tz=timezone.utc)
        except Exception:
            exp_at = datetime.now(timezone.utc) + timedelta(minutes=30)

        return LoginResult(
            access_token=access,
            refresh_token=refresh,
            csrf_token=csrf_value,
            cookie_str=cookie_str,
            exp_at=exp_at,
            railway_user_id=extract_railway_user_id(access),
        )
