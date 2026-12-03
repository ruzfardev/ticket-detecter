"""eticket: drop tokens issued by the old eticket.railway.uz host

eticket.railway.uz no longer serves its API (301 to eticket.uzrailpass.uz, or
502), so every call now goes to the new host. A token is only good on the host
that issued it, and every stored token came from the old one. Clearing them
makes the next call log in again on the new host with the stored credentials,
instead of failing once with a 401 per account first.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-03
"""
from __future__ import annotations

from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE railway_credentials
        SET access_token = NULL, csrf_token = NULL, cookie_str = NULL,
            token_exp_at = NULL
    """)
    op.execute("""
        UPDATE user_railway_accounts
        SET access_token = NULL, csrf_token = NULL, cookie_str = NULL,
            token_exp_at = NULL
    """)


def downgrade() -> None:
    # Nothing to restore: the old tokens are useless on the new host.
    pass
