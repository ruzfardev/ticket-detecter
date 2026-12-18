"""
Application settings loaded from environment variables.

All env var names are prefixed-free (POSTGRES_*, BOT_TOKEN, etc.) to keep the
.env file readable. Settings are validated at import time.
"""

from __future__ import annotations

from datetime import datetime

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---- App
    mode: Literal["dev", "prod"] = "dev"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    version: str = "0.1.0"

    # ---- Postgres
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "ticketbot"
    postgres_user: str = "ticketbot"
    postgres_password: str = "dev"

    # ---- Telegram
    bot_token: str = Field(default="", description="Telegram bot token from BotFather")
    webhook_secret: str = Field(default="", description="X-Telegram-Bot-Api-Secret-Token")
    webhook_url: str = Field(default="", description="Public URL Telegram POSTs to")

    # ---- Internal auth (bot ↔ backend)
    internal_jwt_secret: str = Field(default="change-me-internal-jwt-secret")

    # ---- Encryption for railway credentials
    railway_cred_key: str = Field(
        default="",
        description="Fernet key (44 chars base64). Generate: "
                    "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\"",
    )

    # ---- Railway.uz (initial seed only — credentials are stored in DB after first run)
    railway_username: str = ""
    railway_password: str = ""

    # ---- eticket egress. eticket drops the prod server's IP (2026-12-17), so
    # its traffic (and only its traffic) can go through a SOCKS5 proxy, e.g.
    # socks5://user:pass@127.0.0.1:18080 = a reverse SSH tunnel to a machine
    # on an Uzbek connection (ops/eticket-tunnel). Empty = connect directly.
    eticket_proxy_url: str = ""
    # While the proxy is unreachable, try it again this often (seconds).
    eticket_egress_retry_s: int = 30

    # ---- Worker
    watcher_tick_seconds: int = 10
    watcher_premium_interval_s: int = 10
    watcher_free_interval_s: int = 30
    watcher_dedup_minutes: int = 30
    # Calls per second to eticket, shared by search and detail. Was 2.0; at
    # that rate nonstop the server's IP got dropped (2026-12-17). Through the
    # home-IP proxy, 1.0 plus login bursts drew 429s within minutes (2026-12-18).
    watcher_rate_per_second: float = 0.5
    # Routes polled side by side within one tick.
    watcher_group_concurrency: int = 4
    watcher_detail_jitter: float = 0.5
    watcher_list_cache_ttl: int = 5
    railway_cooldown_429: int = 300
    notif_log_retention_days: int = 30
    watch_groups_refresh_seconds: int = 60
    # Trip reminders (24 h / 2 h before departure) — how often the worker sweeps
    trip_reminder_sweep_s: int = 600
    # Roll seat_samples up into route_car_stats this often
    seat_stats_aggregate_every_s: int = 6 * 3600

    # ---- Per-user friend list sync (eticket /users/friend/list)
    friend_sync_min_interval_s: int = 30

    # ---- Mini-app URL (Telegram WebApp deep-link target for autobuy OTP)
    miniapp_url: str = "https://ticket-detector-mini.vercel.app"
    # The bot's @username, for invite and share links.
    bot_username: str = "railwayuzz_bot"

    # ---- Admin alerts
    admin_chat_id: str = ""
    # Comma-separated TG user ids with admin rights, e.g. "970956519,123456".
    admin_ids: str = ""

    # ---- Gift premium: while this moment is in the future, a new account's
    # trial runs until it instead of TRIAL_DAYS (whichever is later). Set per
    # campaign in .env, e.g. PROMO_PREMIUM_UNTIL=2027-01-04T23:59:59+05:00;
    # it switches itself off once the date passes.
    promo_premium_until: datetime | None = None

    # ---- Misc
    sentry_dsn: str = ""

    @field_validator("railway_cred_key")
    @classmethod
    def _validate_fernet_key(cls, v: str) -> str:
        if not v:
            return v
        if len(v) != 44:
            raise ValueError(
                "railway_cred_key must be a 44-char base64 Fernet key. "
                "Generate with: python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'"
            )
        return v

    @property
    def admin_id_set(self) -> set[int]:
        """TG user ids with admin rights, parsed from ADMIN_IDS."""
        return {
            int(x) for x in self.admin_ids.replace(" ", "").split(",") if x.strip()
        }

    @property
    def database_url(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def database_url_asyncpg(self) -> str:
        # asyncpg.connect() doesn't accept the +asyncpg dialect prefix
        return self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
