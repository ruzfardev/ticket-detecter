"""subscriptions: the seats a user picked on the купе / плацкарт map

`berth` (lower / upper / any) was the only seat filter. The mini-app now
shows the car's map and lets the user mark seats as "only these" or "not
these", per car type, since car numbers change from train to train:

    {"купе": {"mode": "only", "seats": [1, 3, 5]},
     "плацкарта": {"mode": "except", "seats": [37, 38]}}

NULL keeps every existing subscription matching as before. See
app.railway.seat_layout.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE subscriptions ADD COLUMN seat_prefs JSONB")


def downgrade() -> None:
    op.execute("ALTER TABLE subscriptions DROP COLUMN seat_prefs")
