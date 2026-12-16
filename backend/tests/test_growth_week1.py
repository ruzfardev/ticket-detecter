"""Growth, week 1: where users come from, who blocked the bot, the one-time
nudge for users without an alert, and the all-time numbers for social proof."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

import pytest

from app.auth.init_data import verify_init_data
from app.services import growth_stats
from app.services.user_service import clean_source, is_unreachable
from app.tasks import onboarding_nudge as nudge


# ---- sources ------------------------------------------------------------------

@pytest.mark.parametrize("payload,expected", [
    ("src_xorazm_news", "src_xorazm_news"),
    ("ref_a1B2", "ref_a1B2"),
    ("src_tg-ads_dec", "src_tg-ads_dec"),
    ("hello", None),                        # not a campaign
    ("src_", None),
    ("src_bad space", None),
    ("src_" + "x" * 80, None),               # too long
    (None, None),
])
def test_only_campaign_payloads_become_a_source(payload, expected):
    assert clean_source(payload) == expected


def test_mini_app_start_param_is_read_from_init_data():
    token = "123:abc"
    fields = {
        "auth_date": str(int(time.time())),
        "start_param": "src_channel",
        "user": json.dumps({"id": 7, "first_name": "A"}),
    }
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    assert verify_init_data(urlencode(fields), token).start_param == "src_channel"


# ---- unreachable users --------------------------------------------------------

@pytest.mark.parametrize("desc,gone", [
    ("Forbidden: bot was blocked by the user", True),
    ("Telegram server says - Forbidden: user is deactivated", True),
    ("Bad Request: chat not found", True),
    ("Too Many Requests: retry after 5", False),     # a hiccup, not gone
    ("Bad Request: message is too long", False),
    (None, False),
])
def test_only_permanent_refusals_mark_a_user_blocked(desc, gone):
    assert is_unreachable(desc) is gone


# ---- the nudge ----------------------------------------------------------------

def _at(h: int) -> datetime:          # h o'clock Tashkent on 16 Dec
    return datetime(2026, 12, 16, h - 5 if h >= 5 else h + 19, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("hour,ok", [(8, False), (9, True), (14, True), (20, True), (21, False), (23, False)])
def test_nudges_go_out_only_in_the_daytime(hour, ok):
    assert nudge.in_daytime(_at(hour)) is ok


def test_nudge_message_opens_the_wizard_and_offers_an_opt_out():
    p = nudge.payload_for(42, "uz")
    rows = p["reply_markup"]["inline_keyboard"]
    assert p["chat_id"] == 42 and "Birinchi xabarnoma" in p["text"]
    assert rows[0][0]["web_app"]["url"].endswith("/new")
    assert rows[1][0]["callback_data"] == nudge.PROMO_OFF_CALLBACK
    assert "Добавим" in nudge.payload_for(42, "ru")["text"]
    assert nudge.payload_for(42, "en")["text"] == p["text"]      # falls back to Uzbek


class _Pool:
    def __init__(self, due, already_claimed=()):
        self.due, self.claimed, self.skip = due, [], set(already_claimed)
        self.query = None

    async def fetch(self, sql, *args):
        if "JOIN stations" in sql:            # top_routes for the buttons
            return [{"dep_code": "2900000", "arr_code": "2900700",
                     "dep_name": "Toshkent", "arr_name": "Samarqand", "n": 5}]
        self.query = (sql, args)
        return self.due

    async def fetchval(self, sql, uid):
        if uid in self.skip:
            return None
        self.claimed.append(uid)
        return uid


def test_nudge_claims_before_sending_and_skips_rows_claimed_elsewhere(monkeypatch):
    sent = []

    async def fake_send(payload):
        sent.append(payload["chat_id"])
        return 1

    import app.worker.notifier_tg as tg
    monkeypatch.setattr(tg, "_send", fake_send)
    monkeypatch.setattr(nudge.settings, "bot_token", "x")
    pool = _Pool([{"id": 1, "tg_user_id": 11, "lang": "uz"},
                  {"id": 2, "tg_user_id": 22, "lang": "ru"}], already_claimed={2})
    n = asyncio.run(nudge.run(pool, now=_at(12)))
    assert n == 1 and sent == [11] and pool.claimed == [1]
    sql = pool.query[0]
    assert "$1 -" not in sql and "$1::timestamptz -" in sql   # asyncpg cannot infer $1's type
    for guard in ("nudged_at IS NULL", "blocked_at IS NULL", "NOT u.promo_opt_out",
                  "last_promo_at", "NOT EXISTS (SELECT 1 FROM subscriptions"):
        assert guard in sql


def test_no_nudges_at_night(monkeypatch):
    monkeypatch.setattr(nudge.settings, "bot_token", "x")
    pool = _Pool([{"id": 1, "tg_user_id": 11, "lang": "uz"}])
    assert asyncio.run(nudge.run(pool, now=_at(23))) == 0
    assert pool.query is None


# ---- all-time numbers ---------------------------------------------------------

def test_public_totals_are_cached_for_ten_minutes(monkeypatch):
    calls = []

    async def fake_totals(pool):
        calls.append(1)
        return {"users": len(calls)}

    monkeypatch.setattr(growth_stats, "totals", fake_totals)
    monkeypatch.setattr(growth_stats, "_cache", None)
    a = asyncio.run(growth_stats.public_totals(None, now=1000.0))
    b = asyncio.run(growth_stats.public_totals(None, now=1500.0))
    c = asyncio.run(growth_stats.public_totals(None, now=1601.0))
    assert a == b == {"users": 1} and c == {"users": 2}
