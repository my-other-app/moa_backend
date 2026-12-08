"""Mail and WhatsApp into a support case (batch 3, G6): the link back.

- platform_mail_threads.support_case_id, platform_wa_conversations.support_case_id:
  nullable integer, FK support_cases ON DELETE SET NULL. Nullable with no
  default, so only the catalogue changes (lock_timeout 3 s). The FKs are
  added NOT VALID and validated after (no long lock while existing rows are
  checked; every existing value is null).

Downgrade drops both columns.

Revision ID: b3_thread_case_link
Revises: b3_my_week_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_thread_case_link"
down_revision = "b3_my_week_ix"
branch_labels = None
depends_on = None

TABLES = {"platform_mail_threads": "fk_platform_mail_threads_case", "platform_wa_conversations": "fk_platform_wa_conversations_case"}


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table, fk in TABLES.items():
        op.add_column(table, sa.Column("support_case_id", sa.Integer(), nullable=True))
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {fk} FOREIGN KEY (support_case_id) "
                   "REFERENCES support_cases (id) ON DELETE SET NULL NOT VALID")
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {fk}")


def downgrade() -> None:
    for table, fk in TABLES.items():
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {fk}")
        op.drop_column(table, "support_case_id")
