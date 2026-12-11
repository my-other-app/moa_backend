"""Batch 24: referrals (the website's W12.4 "Tell your friends") and the
optional referral wallet. docs/scale/BATCH24_REFERRALS.md.

Five new tables, their indexes built with them (empty: nothing to lock):
referral_settings, referrals, referral_rewards, wallets, wallet_entries.
Their foreign keys are added NOT VALID, then validated outside the
transaction. One nullable column on an existing table:
guest_posters.device_hash (a catalogue change, no rewrite).

Revision ID: b24_referrals
Revises: b23_remainder
"""
import sqlalchemy as sa
from alembic import op

revision = "b24_referrals"
down_revision = "b23_remainder"
branch_labels = None
depends_on = None

TABLES = (
    """
    CREATE TABLE IF NOT EXISTS referral_settings (
        event_id integer PRIMARY KEY,
        enabled boolean NOT NULL DEFAULT false,
        reward_text varchar(120),
        top_n integer NOT NULL DEFAULT 3,
        merch_item_id uuid,
        credit_paise integer NOT NULL DEFAULT 0,
        credit_cap_paise integer NOT NULL DEFAULT 0,
        ends_at timestamptz,
        winners_frozen_at timestamptz,
        updated_by integer,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ck_referral_settings_top_n CHECK (top_n BETWEEN 1 AND 50),
        CONSTRAINT ck_referral_settings_credit CHECK (credit_paise >= 0 AND credit_cap_paise >= 0)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS referrals (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        event_id integer NOT NULL,
        referrer_registration_id uuid NOT NULL,
        referred_registration_id uuid NOT NULL,
        tracking_link_id uuid,
        referrer_user_id integer,
        referred_user_id integer,
        referred_email_key varchar(120) NOT NULL,
        status varchar(16) NOT NULL DEFAULT 'pending',
        reason varchar(20),
        note varchar(300),
        credit_paise integer NOT NULL DEFAULT 0,
        device_hash varchar(64),
        ip_hash varchar(64),
        reviewed_at timestamptz,
        reviewed_by integer,
        created_at timestamptz NOT NULL DEFAULT now(),
        confirmed_at timestamptz,
        reversed_at timestamptz,
        CONSTRAINT uq_referrals_referred UNIQUE (referred_registration_id),
        CONSTRAINT ck_referrals_status CHECK (status IN ('pending', 'confirmed', 'pending_review', 'reversed', 'rejected', 'void'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS referral_rewards (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        event_id integer NOT NULL,
        registration_id uuid NOT NULL,
        rank integer NOT NULL,
        confirmed integer NOT NULL DEFAULT 0,
        reward_text varchar(120),
        merch_item_id uuid,
        collected_at timestamptz,
        collected_by integer,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT uq_referral_rewards_winner UNIQUE (event_id, registration_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wallets (
        user_id integer NOT NULL,
        club_id integer NOT NULL,
        balance_paise integer NOT NULL DEFAULT 0,
        expires_at timestamptz,
        updated_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (user_id, club_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wallet_entries (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        user_id integer NOT NULL,
        club_id integer NOT NULL,
        kind varchar(10) NOT NULL,
        amount_paise integer NOT NULL,
        referral_id uuid,
        registration_id uuid,
        event_id integer,
        expires_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ck_wallet_entries_kind CHECK (kind IN ('referral', 'spent', 'returned', 'reversed', 'expired'))
    )
    """,
)

INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_referral_settings_to_freeze ON referral_settings (event_id) "
    "WHERE enabled AND winners_frozen_at IS NULL",
    "CREATE INDEX IF NOT EXISTS ix_referrals_referrer ON referrals (event_id, referrer_registration_id, status)",
    "CREATE INDEX IF NOT EXISTS ix_referrals_event_status ON referrals (event_id, status, confirmed_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_referrals_event_email ON referrals (event_id, referred_email_key)",
    "CREATE INDEX IF NOT EXISTS ix_referrals_ip ON referrals (event_id, ip_hash, created_at) WHERE ip_hash IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_wallets_expiring ON wallets (expires_at) WHERE balance_paise > 0",
    "CREATE INDEX IF NOT EXISTS ix_wallet_entries_user ON wallet_entries (user_id, created_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_wallet_entries_spent ON wallet_entries (registration_id) WHERE kind = 'spent'",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_wallet_entries_returned ON wallet_entries (registration_id) WHERE kind = 'returned'",
)

# (table, name, column, referenced table, on delete)
FKS = (
    ("referral_settings", "fk_referral_settings_event", "event_id", "events", "CASCADE"),
    ("referral_settings", "fk_referral_settings_merch", "merch_item_id", "merch_items", "SET NULL"),
    ("referral_settings", "fk_referral_settings_updated_by", "updated_by", "users", "SET NULL"),
    ("referrals", "fk_referrals_event", "event_id", "events", "CASCADE"),
    ("referrals", "fk_referrals_referrer_registration", "referrer_registration_id", "event_registrations_link", "CASCADE"),
    ("referrals", "fk_referrals_referred_registration", "referred_registration_id", "event_registrations_link", "CASCADE"),
    ("referrals", "fk_referrals_tracking_link", "tracking_link_id", "tracking_links", "SET NULL"),
    ("referrals", "fk_referrals_referrer_user", "referrer_user_id", "users", "SET NULL"),
    ("referrals", "fk_referrals_referred_user", "referred_user_id", "users", "SET NULL"),
    ("referrals", "fk_referrals_reviewed_by", "reviewed_by", "users", "SET NULL"),
    ("referral_rewards", "fk_referral_rewards_event", "event_id", "events", "CASCADE"),
    ("referral_rewards", "fk_referral_rewards_registration", "registration_id", "event_registrations_link", "CASCADE"),
    ("referral_rewards", "fk_referral_rewards_merch", "merch_item_id", "merch_items", "SET NULL"),
    ("referral_rewards", "fk_referral_rewards_collected_by", "collected_by", "users", "SET NULL"),
    ("wallets", "fk_wallets_user", "user_id", "users", "CASCADE"),
    ("wallets", "fk_wallets_club", "club_id", "clubs", "CASCADE"),
    ("wallet_entries", "fk_wallet_entries_user", "user_id", "users", "CASCADE"),
    ("wallet_entries", "fk_wallet_entries_club", "club_id", "clubs", "CASCADE"),
    ("wallet_entries", "fk_wallet_entries_referral", "referral_id", "referrals", "SET NULL"),
    ("wallet_entries", "fk_wallet_entries_registration", "registration_id", "event_registrations_link", "SET NULL"),
    ("wallet_entries", "fk_wallet_entries_event", "event_id", "events", "SET NULL"),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE guest_posters ADD COLUMN IF NOT EXISTS device_hash varchar(64)")
    for ddl in TABLES:
        op.execute(ddl)
    for ddl in INDEXES:
        op.execute(ddl)
    bind = op.get_bind()
    for table, name, column, target, on_delete in FKS:
        if not bind.execute(sa.text("SELECT 1 FROM pg_constraint WHERE conname = :n"), {"n": name}).scalar():
            op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({column}) "
                       f"REFERENCES {target} (id) ON DELETE {on_delete} NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        for table, name, *_ in FKS:
            op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table in ("wallet_entries", "wallets", "referral_rewards", "referrals", "referral_settings"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("ALTER TABLE guest_posters DROP COLUMN IF EXISTS device_hash")
