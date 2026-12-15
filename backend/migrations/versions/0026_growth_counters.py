"""growth: permanent all-time counters, where users come from, promo guardrails

Social proof needs totals since launch, and the tables cannot give them:
notification_log rows go with their subscription (ON DELETE CASCADE), so a
deleted or edited alert erases its history, and the watcher re-sends while
seats stay free, so summing its seat counts inflates them many times over.

    stats_daily   one row per Tashkent day, only ever incremented, kept forever:
                  new_users, alerts_created, seat_found_events, tickets_bought.
                  Database triggers bump it at the moment of each event, so no
                  code path can forget to.

A seat-found event is the first alert for one (subscription, train, day); the
repeats the watcher sends for the same seats do not count.

Backfilled from what survives: users and subscriptions by their created_at,
subscriptions that were since deleted from the id sequence (dated to the
first surviving one), seat-found events from notification_log (history
before 2026-09-17 is gone), tickets from paid auto-buy orders.

users gains:
    source         first-touch start link payload (src_<name> / ref_<code>)
    blocked_at     set when Telegram says the user blocked the bot or is gone;
                   cleared when they come back. Broadcasts and nudges skip them.
    promo_opt_out  the user asked for no promotional messages
    last_promo_at  last promotional message: at most one a week
    nudged_at      the one-time "add your first alert" nudge was sent

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels = None
depends_on = None

TK_DAY = "(({ts}) AT TIME ZONE 'Asia/Tashkent')::date"


def _day(ts: str) -> str:
    return TK_DAY.format(ts=ts)


def upgrade() -> None:
    op.execute("""
        ALTER TABLE users
          ADD COLUMN source TEXT,
          ADD COLUMN blocked_at TIMESTAMPTZ,
          ADD COLUMN promo_opt_out BOOLEAN NOT NULL DEFAULT FALSE,
          ADD COLUMN last_promo_at TIMESTAMPTZ,
          ADD COLUMN nudged_at TIMESTAMPTZ
    """)

    op.execute("""
        CREATE TABLE stats_daily (
            day                DATE PRIMARY KEY,
            new_users          INT NOT NULL DEFAULT 0,
            alerts_created     INT NOT NULL DEFAULT 0,
            seat_found_events  INT NOT NULL DEFAULT 0,
            tickets_bought     INT NOT NULL DEFAULT 0
        )
    """)

    op.execute("""
        CREATE FUNCTION stats_bump(col TEXT, d DATE, n INT DEFAULT 1) RETURNS VOID
        LANGUAGE plpgsql AS $$
        BEGIN
            EXECUTE format(
                'INSERT INTO stats_daily (day, %1$I) VALUES ($1, $2)
                 ON CONFLICT (day) DO UPDATE SET %1$I = stats_daily.%1$I + $2', col)
            USING d, n;
        END $$;
    """)

    # ---- triggers ----
    op.execute(f"""
        CREATE FUNCTION trg_stats_new_user() RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM stats_bump('new_users', {_day('NEW.created_at')});
            RETURN NEW;
        END $$;
        CREATE TRIGGER stats_new_user AFTER INSERT ON users
            FOR EACH ROW EXECUTE FUNCTION trg_stats_new_user();
    """)
    op.execute(f"""
        CREATE FUNCTION trg_stats_alert_created() RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM stats_bump('alerts_created', {_day('NEW.created_at')});
            RETURN NEW;
        END $$;
        CREATE TRIGGER stats_alert_created AFTER INSERT ON subscriptions
            FOR EACH ROW EXECUTE FUNCTION trg_stats_alert_created();
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_notification_log_sub_train_sent
            ON notification_log (subscription_id, train_number, sent_at)
    """)
    op.execute(f"""
        CREATE FUNCTION trg_stats_seat_found() RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM notification_log n
                WHERE n.subscription_id = NEW.subscription_id
                  AND n.train_number = NEW.train_number
                  AND n.id <> NEW.id
                  AND {_day('n.sent_at')} = {_day('NEW.sent_at')}
            ) THEN
                PERFORM stats_bump('seat_found_events', {_day('NEW.sent_at')});
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER stats_seat_found AFTER INSERT ON notification_log
            FOR EACH ROW EXECUTE FUNCTION trg_stats_seat_found();
    """)
    op.execute(f"""
        CREATE FUNCTION trg_stats_ticket_bought() RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status = 'paid' AND OLD.status IS DISTINCT FROM 'paid' THEN
                PERFORM stats_bump('tickets_bought', {_day('now()')},
                                   COALESCE(array_length(NEW.seat_numbers, 1), 1));
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER stats_ticket_bought AFTER UPDATE OF status ON autobuy_orders
            FOR EACH ROW EXECUTE FUNCTION trg_stats_ticket_bought();
    """)

    # ---- backfill from what survives ----
    op.execute(f"""
        INSERT INTO stats_daily (day, new_users)
        SELECT {_day('created_at')}, COUNT(*) FROM users GROUP BY 1
        ON CONFLICT (day) DO UPDATE SET new_users = EXCLUDED.new_users
    """)
    op.execute(f"""
        INSERT INTO stats_daily (day, alerts_created)
        SELECT {_day('created_at')}, COUNT(*) FROM subscriptions GROUP BY 1
        ON CONFLICT (day) DO UPDATE SET alerts_created = EXCLUDED.alerts_created
    """)
    # Alerts created and later deleted (or replaced by an edit) left only their
    # ids behind; count them on the first day a surviving alert exists.
    op.execute(f"""
        WITH gone AS (
            SELECT GREATEST(
                (SELECT COALESCE(MAX(id), 0) FROM subscriptions) - (SELECT COUNT(*) FROM subscriptions),
                0) AS n,
                (SELECT MIN({_day('created_at')}) FROM subscriptions) AS d
        )
        INSERT INTO stats_daily (day, alerts_created)
        SELECT d, n FROM gone WHERE d IS NOT NULL AND n > 0
        ON CONFLICT (day) DO UPDATE SET alerts_created = stats_daily.alerts_created + EXCLUDED.alerts_created
    """)
    op.execute(f"""
        INSERT INTO stats_daily (day, seat_found_events)
        SELECT d, COUNT(*) FROM (
            SELECT DISTINCT subscription_id, train_number, {_day('sent_at')} AS d
            FROM notification_log
        ) x GROUP BY d
        ON CONFLICT (day) DO UPDATE SET seat_found_events = EXCLUDED.seat_found_events
    """)
    op.execute(f"""
        INSERT INTO stats_daily (day, tickets_bought)
        SELECT {_day('updated_at')}, SUM(COALESCE(array_length(seat_numbers, 1), 1))
        FROM autobuy_orders WHERE status = 'paid' GROUP BY 1
        ON CONFLICT (day) DO UPDATE SET tickets_bought = EXCLUDED.tickets_bought
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS stats_ticket_bought ON autobuy_orders")
    op.execute("DROP TRIGGER IF EXISTS stats_seat_found ON notification_log")
    op.execute("DROP TRIGGER IF EXISTS stats_alert_created ON subscriptions")
    op.execute("DROP TRIGGER IF EXISTS stats_new_user ON users")
    for fn in ("trg_stats_ticket_bought", "trg_stats_seat_found",
               "trg_stats_alert_created", "trg_stats_new_user"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
    op.execute("DROP FUNCTION IF EXISTS stats_bump(TEXT, DATE, INT)")
    op.execute("DROP INDEX IF EXISTS idx_notification_log_sub_train_sent")
    op.execute("DROP TABLE IF EXISTS stats_daily")
    op.execute("""
        ALTER TABLE users
          DROP COLUMN IF EXISTS nudged_at,
          DROP COLUMN IF EXISTS last_promo_at,
          DROP COLUMN IF EXISTS promo_opt_out,
          DROP COLUMN IF EXISTS blocked_at,
          DROP COLUMN IF EXISTS source
    """)
