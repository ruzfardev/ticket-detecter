"""growth: referrals, feedback, and the flags that keep follow-ups one-shot

users
    referred_by           who invited them (from a ref_<code> start link)
    referral_rewarded_at  the invite paid out (both got +7 days Premium)
    premium_warned_for    the premium_until the "ends tomorrow" note was sent
                          for; a renewal moves premium_until, so it fires again
    feedback_asked_at     last time we asked "did Chiptachi help?"
subscriptions
    followup_sent_at      "no seats came up — watch the next days?" was sent
feedback
    one 👍/👎 per ask, plus the sentence a happy user writes back

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-16
"""
from __future__ import annotations

from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE users
          ADD COLUMN referred_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
          ADD COLUMN referral_rewarded_at TIMESTAMPTZ,
          ADD COLUMN premium_warned_for TIMESTAMPTZ,
          ADD COLUMN feedback_asked_at TIMESTAMPTZ
    """)
    op.execute("CREATE INDEX idx_users_referred_by ON users (referred_by) WHERE referred_by IS NOT NULL")
    op.execute("ALTER TABLE subscriptions ADD COLUMN followup_sent_at TIMESTAMPTZ")
    op.execute("""
        CREATE TABLE feedback (
            id          BIGSERIAL PRIMARY KEY,
            user_id     BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            rating      SMALLINT CHECK (rating IN (-1, 1)),
            text        TEXT,
            context     TEXT NOT NULL DEFAULT 'trip',
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX idx_feedback_user ON feedback (user_id, created_at DESC)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS feedback")
    op.execute("ALTER TABLE subscriptions DROP COLUMN IF EXISTS followup_sent_at")
    op.execute("DROP INDEX IF EXISTS idx_users_referred_by")
    op.execute("""
        ALTER TABLE users
          DROP COLUMN IF EXISTS feedback_asked_at,
          DROP COLUMN IF EXISTS premium_warned_for,
          DROP COLUMN IF EXISTS referral_rewarded_at,
          DROP COLUMN IF EXISTS referred_by
    """)
