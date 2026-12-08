"""My security dates + the owner's "lost both" reset (admin redesign).

- users.totp_enabled_at, users.password_changed_at, users.totp_reset_at:
  nullable, no default (catalogue-only, no rewrite of the big table).
- trg_users_security_dates (BEFORE INSERT OR UPDATE OF password, totp_enabled): stamps
  password_changed_at on a new password, totp_enabled_at when two-factor turns
  on (clears it when off) and clears totp_reset_at once it is on again. A
  BEFORE trigger on two columns: no extra write, nothing on other updates.
- Existing rows: no backfill (the dates are unknown); an enrolled admin shows
  "on" without a date until they next turn it on.

Downgrade drops the trigger, the function and the columns.

Revision ID: admin_security_dates
Revises: volunteers_confirmed_at
"""
import sqlalchemy as sa
from alembic import op

revision = "admin_security_dates"
down_revision = "volunteers_confirmed_at"
branch_labels = None
depends_on = None

FUNCTION = """
CREATE OR REPLACE FUNCTION moa_users_security_dates() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.password IS NOT NULL THEN NEW.password_changed_at := now(); END IF;
    IF NEW.totp_enabled THEN NEW.totp_enabled_at := now(); END IF;
    RETURN NEW;
  END IF;
  IF NEW.password IS DISTINCT FROM OLD.password AND NEW.password IS NOT NULL THEN
    NEW.password_changed_at := now();
  END IF;
  IF NEW.totp_enabled AND NOT OLD.totp_enabled THEN
    NEW.totp_enabled_at := now();
    NEW.totp_reset_at := NULL;
  ELSIF OLD.totp_enabled AND NOT NEW.totp_enabled THEN
    NEW.totp_enabled_at := NULL;
  END IF;
  RETURN NEW;
END $$
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for name in ("totp_enabled_at", "password_changed_at", "totp_reset_at"):
        op.add_column("users", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.execute(FUNCTION)
    op.execute("DROP TRIGGER IF EXISTS trg_users_security_dates ON users")
    op.execute(
        "CREATE TRIGGER trg_users_security_dates BEFORE INSERT OR UPDATE OF password, totp_enabled ON users "
        "FOR EACH ROW EXECUTE FUNCTION moa_users_security_dates()"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DROP TRIGGER IF EXISTS trg_users_security_dates ON users")
    op.execute("DROP FUNCTION IF EXISTS moa_users_security_dates()")
    for name in ("totp_reset_at", "password_changed_at", "totp_enabled_at"):
        op.drop_column("users", name)
