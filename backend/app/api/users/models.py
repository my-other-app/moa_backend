import enum
import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    Column,
    Enum,
    ForeignKey,
    Integer,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB
from app.db.mixins import SoftDeleteMixin, TimestampsMixin
from sqlalchemy.orm import deferred, relationship
from app.db.base import AbstractSQLModel
from app.core.storage.fields import S3ImageField
from app.core.utils.db_fields import TZAwareDateTime

#: Who sees each section of a public profile, unless the person says
#: otherwise (app/api/profiles/models.py has the sections and levels).
DEFAULT_VISIBILITY = {"links": "everyone", "projects": "everyone", "achievements": "everyone", "interests": "everyone", "org": "everyone"}
DEFAULT_VISIBILITY_SQL = '{"links": "everyone", "projects": "everyone", "achievements": "everyone", "interests": "everyone", "org": "everyone"}'


class UserAvatarTypes(enum.Enum):
    emoji = "emoji"
    url = "url"


class UserTypes(enum.Enum):
    app_user = "app_user"
    guest = "guest"
    club = "club"
    admin = "admin"


class AdminRoles(enum.Enum):
    """
    What an admin may do.

    There was one `admin` user_type and nothing else, so anyone who needed to
    look at the dashboard could delete clubs, refund payments and impersonate
    users. These narrow that without a second auth system: `user_type` still
    gates who is an admin at all, this gates what kind.
    """

    # Read anything, change nothing. For analysts and new joiners.
    viewer = "viewer"
    # Day-to-day moderation: approve, suspend, award, announce. No money, no
    # deletion of established records, no impersonation.
    support = "support"
    # Everything, including refunds, deletion and impersonation.
    owner = "owner"
    # Money: payments, payouts, refunds, subscriptions, revenue, disputes.
    # Reads everything; changes nothing outside money.
    finance = "finance"
    # Catalogue and moderation: topics, badges, speakers, avatars,
    # announcements, flagged content. No money, no deletion, no impersonation.
    content = "content"


class SigninProviders(enum.Enum):
    google = "google"
    apple = "apple"
    email = "email"


#: Providers that check the address before they hand it over. An account
#: made through one owns its address from the start.
ADDRESS_CHECKING_PROVIDERS = frozenset({SigninProviders.google.value, SigninProviders.apple.value})


class UserAvatars(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    __tablename__ = "user_avatars"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(20), nullable=False)
    # The stock avatars people choose from (an admin uploads them): the
    # same pictures for everyone, so public -- signed for a week, or on the
    # media CDN. A person's own photo (UserProfiles.profile_pic) is not.
    image = Column(
        S3ImageField(
            upload_to="avatars/",
            variations={
                "thumbnail": {"width": 150, "height": 150},
                "medium": {"width": 500, "height": 500},
                "large": {"width": 800, "height": 800},
            },
            public=True,
        ),
        nullable=False,
    )
    #: Hidden: not offered to pick (people who have it keep it). Batch 3, AV1.
    is_hidden = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    #: The order offered (1 first; the first 12 at sign-up); null after the ordered ones, by id.
    position = Column(Integer, nullable=True)


class Users(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    full_name = Column(String(100), nullable=False)
    username = Column(String(100), nullable=False, unique=True)
    email = Column(String(100), nullable=False)
    phone = Column(String(20), nullable=True)
    password = Column(String(100), nullable=True)
    provider = Column(Enum(SigninProviders), nullable=True)
    # When the owner of `email` showed it is theirs: a code sent there was
    # typed back, or Google or Apple vouched for it. A password account's
    # address is only typed at sign-up, so until this is set nothing that
    # belongs to the address -- guests' tickets above all -- is given to it.
    email_verified_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    #: "Hide me on leaderboards" (profile, batch 4): public boards show
    #: "A guest" / "Player #n" instead of their first name and initial.
    leaderboard_hidden = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    user_type = Column(Enum(UserTypes), nullable=False, default=UserTypes.app_user)
    token_version = Column(Integer, nullable=False, default=0)
    # Suspension, as distinct from deletion. The only lever an admin had was
    # soft-delete, which is permanent in practice and removes the account
    # rather than restricting it. A suspended user keeps their data and can be
    # reinstated; the auth dependency refuses them while the flag is set.
    is_active = Column(Boolean, nullable=False, default=True, server_default=sa.text("true"))
    suspended_reason = Column(String(255), nullable=True)
    # Only meaningful when user_type is admin. Defaults to owner so existing
    # admins keep the access they have today -- a migration that silently
    # demoted everyone would lock the platform out of itself.
    # Two-factor, for admins. A stolen admin password is otherwise the whole
    # chain: impersonation, refunds and deletion all sit behind it.
    # Encrypted (app.api.auth.totp) when APP_PAYMENT_KEYS_SECRET is set; a
    # secret saved before that, or without it, is the plain base32.
    totp_secret = Column(String(255), nullable=True)
    # The last 30-second step a code was accepted for: a code is good once.
    totp_last_step = Column(sa.BigInteger, nullable=True)
    totp_enabled = Column(
        Boolean, nullable=False, default=False, server_default=sa.text("false")
    )
    # My security's dates (admin redesign SEC1), and an owner's "lost both"
    # reset. Kept by the database (SECURITY_DATES_SQL below), so no code path
    # that sets a password or turns two-factor on or off can leave them stale.
    #: When two-factor was last turned on; null while it is off.
    totp_enabled_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    #: When the password was last set or changed; null: before this was kept.
    password_changed_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    #: An owner turned this admin's two-factor off ("lost both"): every admin
    #: route refuses them until they set it up again (cleared when they do).
    totp_reset_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # An email when a device signs in that has not been seen for this account before.
    notify_new_device = Column(Boolean, nullable=False, default=True, server_default=sa.text("true"))
    # Whether others checked in at the same event see this person in People
    # Like You (app/api/events/networking.py). On unless they turn it off.
    networking_visible = Column(Boolean, nullable=False, default=True, server_default=sa.text("true"))
    # Hashed, never stored in the clear -- they are password equivalents.
    totp_recovery_codes = Column(sa.JSON, nullable=True)
    # Sign in with Apple's refresh token, from the code the app sends at
    # sign-in, encrypted (app.api.auth.apple_tokens): revoked when the
    # account deletes itself, as App Review requires.
    apple_refresh_token = Column(sa.Text, nullable=True)

    # NULL = no role: an admin without one has no access until an owner
    # gives them one (owner decision O1, migration admin_roles_finance_content).
    # No default: every path that makes an admin sets the role explicitly.
    admin_role = Column(Enum(AdminRoles), nullable=True)
    # The name, username and address, lowercased and unaccented, for the
    # admin's search (app.api.search.text). Kept by a trigger; only SQL reads it.
    search_text = deferred(Column(sa.Text, nullable=True))

    profile = relationship("UserProfiles", uselist=False)
    # The person's QR code now (app/api/profiles: one live code a person,
    # the ones replaced keep `replaced_at`). Read only where it was loaded
    # with the account (idcards loads it for a badge's personal QR).
    active_profile_code = relationship(
        "ProfileCodes",
        primaryjoin="and_(Users.id == foreign(ProfileCodes.user_id), ProfileCodes.replaced_at.is_(None))",
        uselist=False,
        viewonly=True,
        lazy="raise",
    )
    club = relationship("Clubs", uselist=False, foreign_keys="Clubs.user_id")
    notifications = relationship(
        "Notifications", back_populates="user", foreign_keys="Notifications.user_id"
    )
    interests = relationship("Interests", secondary="user_interests", uselist=True)

    @property
    def email_verified(self) -> bool:
        """Whether the account has shown it owns its address.

        Google and Apple accounts always have: the provider checked before
        handing the address over. They carry the stamp too (set when made,
        and backfilled), but an account a build without the stamp made in
        the minute around a deploy is still theirs.
        """
        if self.email_verified_at is not None:
            return True
        return getattr(self.provider, "value", self.provider) in ADDRESS_CHECKING_PROVIDERS

    __table_args__ = (
        # One live account per address, and per phone, for each kind of
        # account -- except guests. The public form makes a fresh guest for
        # every sign-up without a sign-in, so one address can stand behind
        # several guests until they are merged into the app account it
        # belongs to. Deleted accounts are left out: they held the address for
        # ever, so a person who deleted their account could never sign up
        # again (a 500 from /user/register and /auth/google).
        sa.Index(
            "uq_users_email_user_type",
            "email",
            "user_type",
            unique=True,
            postgresql_where=sa.text("user_type <> 'guest' AND NOT is_deleted"),
        ),
        sa.Index(
            "uq_users_phone_user_type",
            "phone",
            "user_type",
            unique=True,
            postgresql_where=sa.text("user_type <> 'guest' AND NOT is_deleted"),
        ),
        # Addresses are matched trimmed and case-blind, and the merge looks
        # for guests this way on every app launch.
        sa.Index("ix_users_email_normalised", sa.func.lower(sa.func.btrim(email))),
        # A profile's handle is the username, matched case-blind (/profiles/{handle}).
        sa.Index("ix_users_username_lower", sa.func.lower(username)),
        # The admins by role: the owners list (migration b4_owner_asks).
        sa.Index("ix_users_admin_role", "admin_role", "id", postgresql_where=sa.text("user_type = 'admin'")),
        # The admin's user list: newest first, a page at a time by keyset.
        sa.Index(
            "ix_users_created_id",
            sa.text("created_at DESC"),
            sa.text("id DESC"),
            postgresql_where=sa.text("NOT is_deleted"),
        ),
        # The admin's search: "contains" on the name, username and address,
        # all three in search_text (app.api.search.text), one trigram index.
        sa.Index("ix_users_search_trgm", "search_text", postgresql_using="gin", postgresql_ops={"search_text": "gin_trgm_ops"}, postgresql_where=sa.text("NOT is_deleted")),
    )


class UserProfiles(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    __tablename__ = "user_profiles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    full_name = Column(String(100), nullable=False)
    whatsapp = Column(String(20), nullable=True, unique=True)
    org_id = Column(Integer, ForeignKey("organizations.id"), nullable=True)
    avatar_id = Column(Integer, ForeignKey("user_avatars.id"), nullable=True)
    profile_pic = Column(
        S3ImageField(
            upload_to="users/profile_pic/",
            variations={
                "thumbnail": {"width": 150, "height": 150},
                "medium": {"width": 500, "height": 500},
                "large": {"width": 800, "height": 800},
            },
        ),
        nullable=True,
    )

    # The public profile and the Network (app/api/profiles, feature-register/
    # profiles-networking-contract.md). Who sees each section, and the
    # person's switches; every one has a default here and in the database,
    # so a profile made anywhere else (sign-up, the old /profile/create)
    # starts with them.
    headline = Column(String(120), nullable=True)
    bio = Column(String(300), nullable=True)
    city = Column(String(80), nullable=True)
    #: Batch 23 (app): year of study (1-10), set by the person; null: not said.
    study_year = Column(sa.SmallInteger, nullable=True)
    #: section -> everyone | met | mutual | me (app/api/profiles/models.py SECTIONS).
    visibility = Column(
        JSONB, nullable=False, default=lambda: dict(DEFAULT_VISIBILITY),
        server_default=sa.text(f"'{DEFAULT_VISIBILITY_SQL}'::jsonb"),
    )
    #: nobody | mutual | met: who of the people they met sees their address and number.
    share_email = Column(String(12), nullable=False, default="nobody", server_default="nobody")
    share_phone = Column(String(12), nullable=False, default="nobody", server_default="nobody")
    #: Strangers see only the name, picture and headline until the person saves them.
    is_private = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    #: Search engines may list the public page (off: noindex).
    indexable = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    notify_saves = Column(Boolean, nullable=False, default=True, server_default=sa.true())
    recap_emails = Column(Boolean, nullable=False, default=True, server_default=sa.true())
    #: Others may save them by their QR code (the code answers 403 PROFILE_SCANNING_OFF when off).
    scanning_enabled = Column(Boolean, nullable=False, default=True, server_default=sa.true())
    show_events = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    show_certificates = Column(Boolean, nullable=False, default=True, server_default=sa.true())
    show_talks = Column(Boolean, nullable=False, default=True, server_default=sa.true())
    show_clubs = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    #: An admin hid the profile (a report's "hide profile"): it, its vCard and its code all 404.
    suspended_at = Column(TZAwareDateTime(timezone=True), nullable=True)

    user = relationship("Users", back_populates="profile")
    org = relationship("Organizations")
    avatar = relationship("UserAvatars")

    __table_args__ = (
        sa.Index("ix_user_profiles_user", "user_id"),
        # "N from your college" on an event page (batch 5, app/api/discover/viewer.py): a college's people.
        sa.Index("ix_user_profiles_org_user", "org_id", "user_id", postgresql_where=sa.text("org_id IS NOT NULL AND NOT is_deleted")),
        # Avatars page: people using each avatar (migration b3_avatars).
        sa.Index("ix_user_profiles_avatar", "avatar_id", postgresql_where=sa.text("avatar_id IS NOT NULL AND NOT is_deleted")),
        # One live profile per account. Two requests making the first one at
        # once used to make two, and which one an account showed was then
        # whichever Postgres returned first.
        sa.Index("ux_user_profiles_user_live", "user_id", unique=True, postgresql_where=sa.text("NOT is_deleted")),
        # The few profiles an admin hid: the Network's lists leave them out by
        # a probe of this (app/api/profiles/access.py shown_person_where).
        sa.Index("ix_user_profiles_hidden", "user_id", postgresql_where=sa.text("suspended_at IS NOT NULL AND NOT is_deleted")),
    )

    def __repr__(self):
        return self.username


class UserInterests(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    __tablename__ = "user_interests"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    interest_id = Column(Integer, ForeignKey("interests.id"), nullable=False)

    # user = relationship("Users")
    interest = relationship("Interests")

    __table_args__ = (
        sa.Index("ix_user_interests_user", "user_id"),
        # One row per interest a person picked: selecting is one INSERT ...
        # ON CONFLICT DO NOTHING against this.
        sa.Index("ux_user_interests_user_interest", "user_id", "interest_id", unique=True),
        # Who picked an interest: the new-event push to people whose
        # interests match reads it this way round.
        sa.Index("ix_user_interests_interest", "interest_id", "user_id"),
    )


class UserDeviceTokens(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    """FCM tokens for push notifications: one row per device.

    A token names one install of the app, so it is unique, and belongs to
    whichever account last signed in there. It used to be unique per (user,
    platform), so a second Android phone replaced the first and only one of a
    person's devices ever got their pushes."""
    __tablename__ = "user_device_tokens"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    fcm_token = Column(String(512), nullable=False)
    platform = Column(String(20), nullable=False)  # ios / android
    # The app on this device subscribes to its person's FCM topics (it said
    # `topics: 1` when it registered the token). Broadcasts reach it by
    # topic once PUSH_TOPICS is on; a device without is sent them one by one.
    supports_topics = Column(Boolean, nullable=False, default=False, server_default=sa.false())

    user = relationship("Users")

    __table_args__ = (
        sa.Index("ux_user_device_tokens_token", "fcm_token", unique=True),
        sa.Index("ix_user_device_tokens_user_id", "user_id"),
    )


# ─── Security dates, kept by the database ───────────────────────────────────
SECURITY_DATES_SQL = (
    """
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
    """,
    """
    CREATE TRIGGER trg_users_security_dates BEFORE INSERT OR UPDATE OF password, totp_enabled ON users
    FOR EACH ROW EXECUTE FUNCTION moa_users_security_dates()
    """,
)

for _sql in SECURITY_DATES_SQL:
    sa.event.listen(Users.__table__, "after_create", sa.DDL(_sql).execute_if(dialect="postgresql"))
