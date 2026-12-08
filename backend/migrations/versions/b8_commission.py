"""Platform commission per club plan (batch 8, owner decision of 8 Dec).

- plans.commission_bps integer NOT NULL DEFAULT 0 (a constant default: only
  the catalogue changes), with ck_plans_commission_range (0..5000, i.e. at
  most 50%) added NOT VALID, then validated.
- payment_orders.commission_bps integer NULL: the rate stamped on an order
  made on the platform's Razorpay for a club's event, when it is made. Null
  (every order before this) means no commission. A plan's rate changing
  later never touches an order already made. ck_payment_orders_commission_range
  added NOT VALID, then validated.

Revision ID: b8_commission
Revises: b7_overview_ix
"""
from alembic import op

revision = "b8_commission"
down_revision = "b7_overview_ix"
branch_labels = None
depends_on = None

CHECKS = (
    ("plans", "ck_plans_commission_range", "commission_bps >= 0 AND commission_bps <= 5000"),
    ("payment_orders", "ck_payment_orders_commission_range",
     "commission_bps IS NULL OR (commission_bps >= 0 AND commission_bps <= 5000)"),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE plans ADD COLUMN IF NOT EXISTS commission_bps integer NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE payment_orders ADD COLUMN IF NOT EXISTS commission_bps integer")
    for table, name, check in CHECKS:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({check}) NOT VALID")
    with op.get_context().autocommit_block():
        for table, name, _ in CHECKS:
            op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table, name, _ in CHECKS:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
    op.execute("ALTER TABLE payment_orders DROP COLUMN IF EXISTS commission_bps")
    op.execute("ALTER TABLE plans DROP COLUMN IF EXISTS commission_bps")
