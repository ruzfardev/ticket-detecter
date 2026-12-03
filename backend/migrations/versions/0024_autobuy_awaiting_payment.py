"""autobuy_orders: 'awaiting_payment' — seats held, the user pays on the bank page

eticket now offers national cards only through HamkorbankWebView: the payment
happens on Hamkorbank's own page (a `payUrl`), not through a card + SMS code
the bot can submit. Auto-buy still wins the seat; it then hands the user that
link and waits for eticket to report the order paid.

    awaiting_payment   reserved, pay link sent, waiting for the user to pay

`pay_url` keeps the link so the mini-app can offer it again. The status joins
every "in flight" set: one live order per subscription, seat claims, the
expiry sweep.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-03
"""
from __future__ import annotations

from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels = None
depends_on = None

STATUSES = ("'reserving','awaiting_otp','awaiting_payment','paying','paid',"
            "'failed','expired','cancelled'")
INFLIGHT = "('reserving','awaiting_otp','awaiting_payment','paying')"
SEAT_CLAIM = "('reserving','awaiting_otp','awaiting_payment','paying','paid')"

OLD_STATUSES = "'reserving','awaiting_otp','paying','paid','failed','expired','cancelled'"
OLD_INFLIGHT = "('reserving','awaiting_otp','paying')"
OLD_SEAT_CLAIM = "('reserving','awaiting_otp','paying','paid')"


def _indexes(inflight: str, seat_claim: str) -> None:
    for name in ("idx_autobuy_orders_seat_inflight", "idx_autobuy_orders_user_active",
                 "idx_autobuy_orders_expirer", "idx_autobuy_orders_sub_inflight"):
        op.execute(f"DROP INDEX IF EXISTS {name}")
    op.execute(f"""
        CREATE UNIQUE INDEX idx_autobuy_orders_seat_inflight
            ON autobuy_orders (subscription_id, train_number, car_number, seat_number)
            WHERE status IN {seat_claim}
    """)
    op.execute(f"""
        CREATE INDEX idx_autobuy_orders_user_active
            ON autobuy_orders (user_id) WHERE status IN {inflight}
    """)
    op.execute(f"""
        CREATE INDEX idx_autobuy_orders_expirer
            ON autobuy_orders (hold_until) WHERE status IN {inflight}
    """)
    op.execute(f"""
        CREATE UNIQUE INDEX idx_autobuy_orders_sub_inflight
            ON autobuy_orders (subscription_id) WHERE status IN {inflight}
    """)


def upgrade() -> None:
    op.execute("ALTER TABLE autobuy_orders ADD COLUMN pay_url TEXT")
    op.execute("ALTER TABLE autobuy_orders DROP CONSTRAINT autobuy_orders_status_check")
    op.execute(f"""
        ALTER TABLE autobuy_orders ADD CONSTRAINT autobuy_orders_status_check
            CHECK (status IN ({STATUSES}))
    """)
    _indexes(INFLIGHT, SEAT_CLAIM)


def downgrade() -> None:
    op.execute("""
        UPDATE autobuy_orders SET status = 'expired', updated_at = now()
        WHERE status = 'awaiting_payment'
    """)
    _indexes(OLD_INFLIGHT, OLD_SEAT_CLAIM)
    op.execute("ALTER TABLE autobuy_orders DROP CONSTRAINT autobuy_orders_status_check")
    op.execute(f"""
        ALTER TABLE autobuy_orders ADD CONSTRAINT autobuy_orders_status_check
            CHECK (status IN ({OLD_STATUSES}))
    """)
    op.execute("ALTER TABLE autobuy_orders DROP COLUMN pay_url")
