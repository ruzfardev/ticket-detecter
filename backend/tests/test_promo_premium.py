"""A gift campaign stretches a new account's trial to the campaign's end.

New Year 2026/27: everyone gets premium until 4 January, including people who
sign up during the campaign. PROMO_PREMIUM_UNTIL in .env sets the end date;
the trial grant takes whichever is later, now + the trial or that date.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from app.core.config import Settings
from app.services import user_service
from app.services.user_service import UserRow

END = datetime(2027, 1, 4, 23, 59, 59, tzinfo=timezone(timedelta(hours=5)))


def test_env_date_parses_with_its_offset(monkeypatch):
    monkeypatch.setenv("PROMO_PREMIUM_UNTIL", "2027-01-04T23:59:59+05:00")
    assert Settings().promo_premium_until == END


def test_no_campaign_by_default(monkeypatch):
    monkeypatch.delenv("PROMO_PREMIUM_UNTIL", raising=False)
    assert Settings(_env_file=None).promo_premium_until is None


class _Pool:
    def __init__(self):
        self.args = None

    async def fetchrow(self, sql, *args):
        self.args = (sql, args)
        return {"tier": "premium", "premium_until": END}


def _user():
    return UserRow(id=7, tg_user_id=1, lang="uz", tier="free",
                   premium_until=None, created_at=datetime.now(timezone.utc))


def test_trial_grant_passes_the_campaign_end(monkeypatch):
    monkeypatch.setattr(user_service.settings, "promo_premium_until", END)
    pool = _Pool()
    user = asyncio.run(user_service._ensure_trial(pool, _user()))
    sql, args = pool.args
    assert "$3::timestamptz" in sql and "GREATEST" in sql
    assert args == (7, "7", END)
    assert user.premium_until == END


def test_trial_grant_without_a_campaign_passes_null(monkeypatch):
    monkeypatch.setattr(user_service.settings, "promo_premium_until", None)
    pool = _Pool()
    asyncio.run(user_service._ensure_trial(pool, _user()))
    assert pool.args[1] == (7, "7", None)
