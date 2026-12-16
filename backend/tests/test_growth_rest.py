"""Growth, the rest: invites, quick routes, the one-shot follow-ups, campaigns."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest

from app.services import growth
from app.tasks.trip_reminders import _button


@pytest.mark.parametrize("uid", [1, 35, 36, 8212, 9026, 10**9])
def test_invite_code_round_trips(uid):
    code = growth.ref_code(uid)
    assert code.isalnum() and code == code.lower()
    assert growth.user_id_from_ref(f"ref_{code}") == uid


@pytest.mark.parametrize("payload", ["src_x", "ref_", "ref_!!", "hello", None, "ref_" + "z" * 30])
def test_not_an_invite(payload):
    assert growth.user_id_from_ref(payload) is None


def test_invite_link_and_share_sheet():
    link = growth.ref_link(8212)
    assert link == f"https://t.me/{growth.settings.bot_username}?start=ref_{growth.ref_code(8212)}"
    share = urlparse(growth.share_url(8212))
    q = parse_qs(share.query)
    assert share.netloc == "t.me" and share.path == "/share/url"
    assert q["url"] == [link] and "+7 kun Premium" in q["text"][0]
    assert "+7 дней" in parse_qs(urlparse(growth.share_url(8212, "ru")).query)["text"][0]


def test_wizard_url_carries_the_route():
    u = urlparse(growth.wizard_url("2900000", "2900700", "Toshkent", "Samarqand"))
    assert u.path.endswith("/new")
    assert parse_qs(u.query) == {"dep": ["2900000"], "arr": ["2900700"], "dn": ["Toshkent"], "an": ["Samarqand"]}
    assert growth.wizard_url().endswith("/new")


def test_route_buttons_two_a_row():
    routes = [{"dep_code": f"29000{i}0", "arr_code": "2900700", "dep_name": f"A{i}", "arr_name": "B"}
              for i in range(3)]
    rows = growth.route_buttons(routes)
    assert [len(r) for r in rows] == [2, 1]
    assert rows[0][0]["text"] == "A0 → B" and "dep=2900000" in rows[0][0]["web_app"]["url"]


def test_return_trip_button_swaps_the_stations():
    class Leg:
        raw = {"departure": {"code": "2900000"}, "arrival": {"code": "2900790"}}
    kb = _button("uz", Leg())
    back = kb["inline_keyboard"][1][0]
    assert back["text"] == "🔁 Qaytish chiptasi"
    q = parse_qs(urlparse(back["web_app"]["url"]).query)
    assert q["dep"] == ["2900790"] and q["arr"] == ["2900000"]
    assert len(_button("uz")["inline_keyboard"]) == 1                 # the 2-hour note: tickets only

    class NoCodes:
        raw = {}
    assert len(_button("uz", NoCodes())["inline_keyboard"]) == 1


def test_campaign_uses_the_users_own_route_and_offers_an_opt_out():
    t = {"tg_user_id": 5, "lang": "uz", "dep_code": "2900000", "arr_code": "2900790",
         "dep_name": "Toshkent", "arr_name": "Urganch"}
    p = growth.campaign_payload(t, "Navro'z")
    assert "Navro'z yaqinlashmoqda" in p["text"] and "Toshkent → Urganch" in p["text"]
    rows = p["reply_markup"]["inline_keyboard"]
    assert "dep=2900000" in rows[0][0]["web_app"]["url"] and rows[1][0]["callback_data"] == "promo:off"
    nr = growth.campaign_payload({**t, "dep_code": None, "arr_code": None}, "Hayit")
    assert "Chiptalar tez tugaydi" in nr["text"] and nr["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"].endswith("/new")


def _at(h: int) -> datetime:
    return datetime(2027, 1, 3, h - 5, 0, tzinfo=timezone.utc)


class _Pool:
    def __init__(self, rows):
        self.rows, self.sql = rows, []

    async def fetch(self, sql, *args):
        self.sql.append(sql)
        return self.rows

    async def fetchval(self, sql, *args):
        return 1

    async def execute(self, sql, *args):
        return None


def test_premium_ending_note_goes_out_once_per_end_date(monkeypatch):
    sent = []

    async def fake_send(p):
        sent.append(p)
        return 1

    import app.worker.notifier_tg as tg
    monkeypatch.setattr(tg, "_send", fake_send)
    monkeypatch.setattr(growth.settings, "bot_token", "x")
    end = datetime(2027, 1, 4, 18, 59, 59, tzinfo=timezone.utc)
    pool = _Pool([{"id": 1, "tg_user_id": 11, "lang": "uz", "premium_until": end}])
    assert asyncio.run(growth.warn_premium_ending(pool, now=_at(12))) == 1
    assert "Premium ertaga tugaydi" in sent[0]["text"] and "4-yanvar" in sent[0]["text"]
    assert "premium_warned_for IS DISTINCT FROM premium_until" in pool.sql[0]
    assert "blocked_at IS NULL" in pool.sql[0]
    assert asyncio.run(growth.warn_premium_ending(pool, now=_at(23))) == 0    # night


def test_empty_alert_follow_up_offers_the_next_days(monkeypatch):
    sent = []

    async def fake_send(p):
        sent.append(p)
        return 1

    import app.worker.notifier_tg as tg
    monkeypatch.setattr(tg, "_send", fake_send)
    monkeypatch.setattr(growth.settings, "bot_token", "x")
    pool = _Pool([{"id": 7, "travel_date": datetime(2027, 1, 2).date(), "tg_user_id": 11,
                   "lang": "uz", "route": "Toshkent → Samarqand"}])
    assert asyncio.run(growth.follow_up_empty_alerts(pool, now=_at(10))) == 1
    btns = sent[0]["reply_markup"]["inline_keyboard"][0]
    assert [b["callback_data"] for b in btns] == ["follow:7:1", "follow:7:2"]
    assert "3.01" in btns[0]["text"] and "4.01" in btns[1]["text"]
    assert "NOT EXISTS (SELECT 1 FROM notification_log" in pool.sql[0]


def test_every_time_parameter_is_typed():
    # Seen on prod: "$1 - interval" with an untyped $1 resolves to interval -
    # interval, and "timestamptz < interval" then fails. Every $1 in date
    # arithmetic must carry its type.
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "app"
    for f in (root / "services" / "growth.py", root / "tasks" / "onboarding_nudge.py"):
        src = f.read_text()
        assert not re.search(r"\$\d+ [-+] ", src), f.name
