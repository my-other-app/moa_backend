from datetime import datetime, timezone
from pydantic import ConfigDict
from sqlalchemy import (
    ARRAY,
    UUID,
    Boolean,
    Column,
    Enum,
    ForeignKey,
    Integer,
    String,
    JSON,
    Float,
    Numeric,
    UniqueConstraint,
)
from sqlalchemy.orm import deferred, relationship
from app.core.utils import answer_search
import sqlalchemy as sa
from sqlalchemy import DDL, event as sa_event

from app.api.templates_audience import RegistrationRole
from app.api.users.models import UserAvatarTypes
from app.api.checkins.models import DoorMode
from app.api.idcards.models import ReprintPolicy
from app.api.kiosk.models import SelfCheckInVerify
from app.api.closeout.models import EventStatus, RetentionMode
from app.db.base import AbstractSQLModel
from app.db.mixins import SoftDeleteMixin, TimestampsMixin
from app.core.storage import shapes
from app.core.storage.fields import S3FileField, S3ImageField
from app.core.storage.shapes import MovedImageField
from app.core.utils.db_fields import TZAwareDateTime
from app.core.utils.keys import generate_certificate_no, generate_certificate_public_id


class EventCategories(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    __tablename__ = "event_categories"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(50), nullable=False)
    icon = Column(String, nullable=True)
    icon_type = Column(Enum(UserAvatarTypes))
    # Null for a type the product ships; a user for one a club added.
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)

    created_by = relationship("Users")


class Events(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    __tablename__ = "events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    slug = Column(String(120), nullable=False, unique=True, index=True)
    name = Column(String(100), nullable=False)
    poster = Column(
        # Portrait 4:5, 1080 x 1350 asked for (storage/shapes.py). Stored in
        # events/posters/; the posters uploaded before Oct 2026 are in the club
        # logos' folder, and keep their sizes there.
        MovedImageField(upload_to="events/posters/", earlier=("clubs/logos/",), variations=shapes.POSTER_SIZES, public=True),
        nullable=True,
    )
    images = Column(ARRAY(String), nullable=False, default=[])
    event_datetime = Column(TZAwareDateTime(timezone=True), nullable=False)
    has_fee = Column(Boolean, nullable=False, default=False)
    reg_fee = Column(Numeric(10, 2), nullable=True)
    # Merchandise sold at registration, and free swag counted out at the door.
    merch_enabled = Column(Boolean, nullable=False, default=False)
    swag_enabled = Column(Boolean, nullable=False, default=False)
    # Live Q&A: a question waits for the organiser before the room sees it.
    qa_approve_first = Column(Boolean, nullable=False, default=True, server_default=sa.true())
    # "Confirm each registration": the public form makes a request the club
    # confirms or declines (app/api/approvals, docs/APPROVALS.md).
    requires_approval = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    # Decide, then send: a confirm or decline under review stays the club's
    # own (no email, no ticket, no place taken) until the club sends the
    # outcomes (approvals.service.send_outcomes). Off: each decision goes out
    # at once, as before. New events start with it on (events.service
    # .create_event); events from before keep sending at once.
    hold_review_outcomes = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    # "High demand": a label the club may show on the public page instead of
    # any request numbers (docs/APPROVALS.md §7). No number, only the label.
    high_demand_label = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    # Batch 15 (the website's "Needs approval" card): when applicants hear
    # back, "You'll hear by Mon 25 Jan". Set by the club; null says nothing.
    decide_by = Column(TZAwareDateTime(timezone=True), nullable=True)
    # "Let guests give their ticket back": a free ticket, by the link in its
    # emails, before the start (app/api/ticket_cancel). On unless the club turns it off.
    allow_self_cancel = Column(Boolean, nullable=False, default=True, server_default=sa.true())
    # Paid self-cancel (batch 4): a guest may give a PAID ticket back by the
    # link, until `paid_self_cancel_until` (else until the event starts), and
    # is refunded in full less the gateway's fee through the club's own
    # Razorpay (app/api/ticket_cancel). Off unless the club turns it on.
    paid_self_cancel = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    # Ticket transfer (batch 14, app/api/ticket_transfer): a holder may hand
    # their ticket to someone else once, by email, until `transfer_cutoff_hours`
    # before the start. On unless the club turns it off.
    allow_transfer = Column(Boolean, nullable=False, default=True, server_default=sa.true())
    transfer_cutoff_hours = Column(Integer, nullable=False, default=24, server_default="24")
    # Registration asks "I agree" to event_guidelines (batch 4); each
    # agreement is kept with its time (app/api/guidelines).
    guidelines_agreement = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    paid_self_cancel_until = Column(TZAwareDateTime(timezone=True), nullable=True)
    # "Certificate after feedback" (batch 9, owner): on, a guest's certificate
    # unlocks (to open, download, verify or be sent) only once they have sent
    # this event's feedback. Off unless the club turns it on.
    certificate_after_feedback = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    # Batch 10 (owner): when the lock above lifted for everyone because the
    # event's survey closed (certificates.feedback_lock). Null while it holds.
    certificate_unlocked_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # Batch 13 (Figma F1.6): a test event, set by the club (or, for the demo
    # and "[TEST]" events from before, by the migration b13_event_is_test).
    # Kept out of the feedback benchmark and of every platform figure
    # (app/api/events/test_events.py). `test_source`: "club", "demo" (a demo
    # club's) or "name_marker" (named "[TEST] ...").
    is_test = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    test_source = Column(String(20), nullable=True)
    # "Accept registrations paid outside MyOtherApp": the Integrations API may
    # then register someone on this paid event with a payment the club took
    # itself (app/api/partner). Recorded as external, never as our income.
    external_payments_allowed = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    duration = Column(Float, nullable=False)
    about = Column(String, nullable=True)
    location_name = Column(String, nullable=True)
    location_link = Column(String, nullable=True)
    # The venue's street address and a note for getting there ("Gate 2, the
    # lift to the 3rd floor"), shown under the map (batch 5, item 5); and the
    # city the club types when the venue's words do not say it (the
    # breadcrumb's city otherwise comes from the venue: app/core/cities.py).
    venue_address = Column(String(300), nullable=True)
    venue_notes = Column(String(500), nullable=True)
    #: Batch 25: which way in, e.g. "Gate 2" (the ticket page's "Entry" line).
    entry_point = Column(String(80), nullable=True)
    city_name = Column(String(80), nullable=True)
    # Moved to a new date after it was published (batch 5, item 10): the
    # first date it had ("Was: Sat 23 Jan") and when it moved. Set by
    # events.service.note_reschedule; cleared when moved back.
    rescheduled_from = Column(TZAwareDateTime(timezone=True), nullable=True)
    rescheduled_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # When it first left draft (batch 6, A1): set by the database
    # (trg_events_published_at, below) on the first write that gives it a
    # status other than draft, never moved after; the events published
    # before were filled from created_at. NULL = never published. The
    # "made" time of the Following feed, sort=newest and event alerts, so a
    # draft started weeks ago and published today counts as new today.
    published_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # Where the venue is, for "near you": read from location_link (a map
    # link) when it holds one, found from location_name by the geocoder when
    # it does not, or pinned by hand on the dashboard's map.
    lat = Column(Float, nullable=True)
    lng = Column(Float, nullable=True)
    # Which of those the point came from: 'manual' > 'link' > 'geocoded'; a
    # weaker one never replaces a stronger (app.api.discover.geo.apply_place).
    geo_source = Column(String(10), nullable=True)
    has_prize = Column(Boolean, nullable=False, default=False)
    prize_amount = Column(Numeric(10, 2), nullable=True)
    contact_name = Column(String, nullable=True)
    contact_phone = Column(String, nullable=True)
    contact_email = Column(String, nullable=True)
    url = Column(String, nullable=True)
    is_online = Column(Boolean, nullable=True)
    reg_startdate = Column(
        TZAwareDateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    reg_enddate = Column(TZAwareDateTime(timezone=True), nullable=True)
    max_participants = Column(Integer, nullable=True)
    additional_details = Column(ARRAY(JSON), nullable=True)
    event_guidelines = Column(String, nullable=True)
    page_views = Column(Integer, nullable=False, default=0)
    # How many are registered and have not cancelled: a trigger on
    # event_registrations_link keeps it, in the same transaction as every
    # insert, cancel, delete or move there (see GOING_COUNT_SQL below), so a
    # list can sort by popularity without counting registrations.
    # Reconciled from the rows by app.api.discover.counters.reconcile.
    going_count = Column(Integer, nullable=False, default=0, server_default="0")
    # How many registrations are paid and not cancelled: what a paid event's
    # capacity counts. Kept by a trigger the same way (PAID_COUNT_SQL below);
    # a capture takes a place against it with one conditional UPDATE of this
    # row (payments.capacity.take_paid_place).
    paid_count = Column(Integer, nullable=False, default=0, server_default="0")
    # Attention decayed by age, for "popular" (app.api.discover.popularity):
    # rewritten every few minutes, not by each registration, and indexed over
    # what can be shown so a popular list reads a page, not every event on.
    popularity = Column(Float, nullable=False, default=0.0, server_default="0")
    # When the map link was last followed for a point (geo.missing), so a
    # link that leads nowhere is not followed again for a while, by any process.
    link_checked_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    event_tag = Column(String(50), nullable=True)  # Tag like "Free", "Paid", "Featured", etc.
    # Everything the event is found by -- its name, place and tag, its club's
    # name and place, its category, its interests and their topics --
    # lowercased and unaccented, in one column with one trigram index; kept
    # by triggers (app.api.search.text). Deferred: only SQL reads it.
    search_text = deferred(Column(sa.Text, nullable=True))
    # The 0.5-degree grid cell its point is in, when held in person with a
    # point (app.api.discover.cells): "near you" reads a handful of cells.
    geocell = deferred(Column(Integer, nullable=True))

    category_id = Column(Integer, ForeignKey("event_categories.id"), nullable=False)
    club_id = Column(Integer, ForeignKey("clubs.id"), nullable=True)
    ticket_template_id = Column(Integer, ForeignKey("ticket_templates.id"), nullable=True)
    certificate_template_id = Column(Integer, ForeignKey("certificate_templates.id"), nullable=True)
    # The door. `open` admits anyone with a ticket at any time; `auto` opens
    # `open_before_minutes` before the start (30 for new events; events from
    # before batch 3 keep 1440, a day) and closes `close_after_minutes` past the end.
    door_mode = Column(Enum(DoorMode), nullable=False, default=DoorMode.open)
    # Kept off discovery (website + app listings, search) by an admin, not
    # deleted: its page and its guests' tickets still work (batch 3).
    hidden_from_discovery = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    close_after_minutes = Column(Integer, nullable=False, default=30, server_default=sa.text("30"))  # 30 from batch 3; older events keep theirs
    open_before_minutes = Column(Integer, nullable=False, default=30, server_default=sa.text("30"))
    # Whether a guest registered at the desk is admitted by the same stroke.
    spot_registration_checks_in = Column(Boolean, nullable=False, default=True)
    capture_contact_at_gate = Column(Boolean, nullable=False, default=False)
    require_contact_at_gate = Column(Boolean, nullable=False, default=False)
    # ID cards: who may print a second one, whether a check-in prints, and
    # what the blank stock already carries.
    reprint_policy = Column(Enum(ReprintPolicy), nullable=False, default=ReprintPolicy.anyone)
    auto_print_badges = Column(Boolean, nullable=False, default=False)
    preprinted_carries = Column(JSON, nullable=False, default=list)
    # How each automatic send reaches guests (app/api/deliveries/service.py
    # channel_modes): {"ticket"|"reminder"|"certificate": "both"|"email"|"whatsapp"}.
    # Null, or a kind left out, is "both".
    delivery_channels = Column(JSON, nullable=True)
    # Self check-in from a guest's phone, via a kiosk's QR.
    self_check_in_enabled = Column(Boolean, nullable=False, default=False)
    self_check_in_verify = Column(Enum(SelfCheckInVerify), nullable=False, default=SelfCheckInVerify.email)
    self_check_in_print = Column(Boolean, nullable=False, default=True)
    # Staff mode on a kiosk; checked on the server, never shipped to the
    # tablet. A salted hash (app/api/kiosk/pins.py). The plain `kiosk_pin`
    # column it replaced is emptied by the migration attendance_integrity
    # and is no longer mapped; a later migration drops it.
    kiosk_pin_hash = Column(String(160), nullable=True)

    # The status clock: published → live at the start, → closed after the
    # end, → archived once retention has run. Stored as "status"; read
    # through the `status` property below, which the app has always used.
    lifecycle = Column("status", Enum(EventStatus), nullable=False, default=EventStatus.published, server_default="published")
    status_clock = Column(Boolean, nullable=False, default=True, server_default=sa.true())
    retention_mode = Column(Enum(RetentionMode), nullable=False, default=RetentionMode.keep, server_default="keep")
    retention_hours = Column(Integer, nullable=False, default=72, server_default="72")
    report_recipients = Column(ARRAY(String), nullable=False, default=list, server_default="{}")
    keep_contacts = Column(Boolean, nullable=False, default=True, server_default=sa.true())

    # How this event numbers its tickets: a prefix, a padded sequence, the
    # event code at the end. Numbers already given out are never rewritten.
    admission_prefix = Column(String(12), nullable=True)
    admission_digits = Column(Integer, nullable=False, default=4, server_default="4")
    admission_include_code = Column(Boolean, nullable=False, default=True, server_default=sa.true())
    admission_seq = Column(Integer, nullable=False, default=0, server_default="0")

    category = relationship("EventCategories")
    club = relationship("Clubs")
    # foreign_keys is required now that the relationship runs both ways:
    # an event points at a club template it was assigned, and an event's
    # own forked design points back at the event. Without naming the column,
    # SQLAlchemy cannot tell which of the two joins is meant.
    ticket_template = relationship(
        "TicketTemplates", foreign_keys=[ticket_template_id]
    )
    certificate_template = relationship(
        "CertificateTemplates", foreign_keys=[certificate_template_id]
    )
    registrations = relationship("EventRegistrationsLink", back_populates="event")
    interests = relationship(
        "Interests",
        secondary="event_interests_link",
        back_populates="events",
        uselist=True,
    )
    files = relationship("EventFiles", back_populates="event")
    ratings = relationship("EventRatingsLink", back_populates="event")
    speakers = relationship("EventSpeakers", back_populates="event", order_by="EventSpeakers.display_order")
    #: The clubs co-hosting it (accepted), in the order they accepted
    #: (app/api/cohosts). Only for the loaders that ask for it -- the
    #: documents' "hosted by" line (events.documents.hosted_by); never lazy.
    cohost_clubs = relationship(
        "Clubs",
        secondary="event_cohosts",
        primaryjoin="and_(Events.id == EventCohosts.event_id, EventCohosts.status == 'accepted')",
        secondaryjoin="Clubs.id == EventCohosts.club_id",
        order_by="EventCohosts.responded_at",
        viewonly=True,
        lazy="raise_on_sql",
    )

    @property
    def topics(self) -> list[dict]:
        """The topics of its interests, when loaded with their categories (app.api.interests.topics.loaded_topics)."""
        from app.api.interests.topics import loaded_topics

        return loaded_topics(self)

    model_config = ConfigDict(from_attributes=True)

    __table_args__ = (
        # Batch 13: the few test events, for the platform figures' anti-join.
        sa.Index("ix_events_is_test", "id", postgresql_where=sa.text("is_test")),
        # Batch 10: the events whose certificates still wait for feedback,
        # for the minute sweep that lifts the lock when the survey closes.
        sa.Index("ix_events_cert_lock_open", "id",
                 postgresql_where=sa.text("certificate_after_feedback AND certificate_unlocked_at IS NULL AND NOT is_deleted")),
        # What the public lists walk: what is on or to come, soonest first.
        # The predicate is written out, not bound, by the queries that use it
        # (see discover.service._in), so a cached generic plan can use it too.
        sa.Index("ix_events_shown_start", "event_datetime", "id", postgresql_where=sa.text("NOT is_deleted AND status IN ('published', 'live')")),
        # When each event ends, for "not over yet" without reading every row.
        sa.Index(
            "ix_events_ends_at",
            sa.func.timezone(sa.literal_column("'UTC'"), sa.func.timezone(sa.literal_column("'UTC'"), event_datetime) + duration * sa.text("INTERVAL '1 hour'")),
            postgresql_where=sa.text("NOT is_deleted"),
        ),
        sa.Index("ix_events_club_start", "club_id", "event_datetime", postgresql_where=sa.text("NOT is_deleted")),
        sa.Index("ix_events_category_start", "category_id", "event_datetime", postgresql_where=sa.text("NOT is_deleted")),
        # "Near you": a latitude/longitude box first, the exact distance after.
        # sort=newest on the public lists (the feeds): what can be shown, the latest made first.
        sa.Index("ix_events_shown_created", "created_at", "id", postgresql_where=sa.text("NOT is_deleted AND status IN ('published', 'live')")),
        # The app's Following feed (batch 5, threads.service.following_feed): each followed club's
        # newest public events, merged with its posts by when each was made.
        # Batch 6: by when each was published (ix_events_club_created, by created_at, replaced).
        sa.Index("ix_events_club_published", "club_id", "published_at", "id",
                 postgresql_where=sa.text("NOT is_deleted AND status IN ('published', 'live', 'closed', 'archived')")),
        # sort=newest and event alerts (batch 6): what can be shown, the latest published first.
        sa.Index("ix_events_shown_published", "published_at", "id", postgresql_where=sa.text("NOT is_deleted AND status IN ('published', 'live')")),
        # The home page's stats.online_upcoming (batch 19): online events that can be shown, by start.
        sa.Index("ix_events_shown_online", "event_datetime", "id", postgresql_where=sa.text("NOT is_deleted AND status IN ('published', 'live') AND is_online")),
        # sort=popular: what can be shown, the most popular first (discover.popularity).
        sa.Index("ix_events_shown_popular", sa.text("popularity DESC"), "event_datetime", "id", postgresql_where=sa.text("NOT is_deleted AND status IN ('published', 'live')")),
        # The rows whose map link may still give a point, least recently tried first (geo.missing).
        sa.Index(
            "ix_events_link_unchecked", sa.text("link_checked_at NULLS FIRST"), "id",
            postgresql_where=sa.text("location_link IS NOT NULL AND location_link <> '' AND NOT is_deleted AND (lat IS NULL OR geo_source = 'geocoded')"),
        ),
        sa.Index("ix_events_shown_point", "lat", "lng", postgresql_where=sa.text("NOT is_deleted AND status IN ('published', 'live') AND lat IS NOT NULL AND lng IS NOT NULL")),
        # Words anywhere in the name or the place: trigram indexes serve ILIKE '%…%' and similarity.
        # What overlaps a stretch of time, held events included: the calendar
        # and the date-range search. The event as the closed range from its
        # start to its end; never inverted, so a bad duration cannot fail a write.
        # Over every row, not partial: the planner only uses an expression
        # index's statistics when the index is not partial, and without them
        # it takes any stretch of days to hold a few hundred events.
        sa.Index(
            "ix_events_span",
            sa.func.tstzrange(
                event_datetime,
                sa.func.greatest(event_datetime, sa.func.timezone(sa.literal_column("'UTC'"), sa.func.timezone(sa.literal_column("'UTC'"), event_datetime) + duration * sa.text("INTERVAL '1 hour'"))),
                sa.literal_column("'[]'"),
            ),
            postgresql_using="gist",
        ),
        # The name alone, for the dashboards' and the admin's "name contains".
        sa.Index("ix_events_name_trgm", "name", postgresql_using="gin", postgresql_ops={"name": "gin_trgm_ops"}, postgresql_where=sa.text("NOT is_deleted")),
        # Words anywhere an event is found by (search_text): every event, for
        # the app's list and the calendar; and what can be shown only, for the
        # search and its typo fallback, which look among these and not every
        # event ever held (the status clock moves what is over out of them).
        sa.Index("ix_events_search_trgm", "search_text", postgresql_using="gin", postgresql_ops={"search_text": "gin_trgm_ops"},
                 postgresql_where=sa.text("NOT is_deleted")),
        sa.Index("ix_events_shown_search_trgm", "search_text", postgresql_using="gin", postgresql_ops={"search_text": "gin_trgm_ops"},
                 postgresql_where=sa.text("NOT is_deleted AND status IN ('published', 'live')")),
        # "Near you": what can be shown in a handful of grid cells, soonest
        # first within each (app.api.discover.cells).
        sa.Index("ix_events_shown_cell", "geocell", "event_datetime", "id",
                 postgresql_where=sa.text("NOT is_deleted AND status IN ('published', 'live') AND geocell IS NOT NULL")),
        # The few events longer than MAX_EVENT_HOURS (saved before that limit)
        # by when they end: how far back "what is on" must look while one of
        # them is still running (discover.upcoming).
        sa.Index(
            "ix_events_long_ends_at",
            sa.func.timezone(sa.literal_column("'UTC'"), sa.func.timezone(sa.literal_column("'UTC'"), event_datetime) + duration * sa.text("INTERVAL '1 hour'")),
            postgresql_where=sa.text("NOT is_deleted AND duration > 72"),
        ),
    )

    @property
    def status(self) -> str:
        if getattr(self, "is_deleted", False):
            return "cancelled"
        return (self.lifecycle or EventStatus.published).value

    @property
    def high_demand(self) -> bool:
        """What the public reads: the club's "High demand" label is on."""
        return bool(self.high_demand_label)


#: The longest an event may run, in hours, checked when one is created, edited
#: or copied (events.service.check_duration). Lists of what is on use it as a
#: lower bound: an event not over yet started at most this long ago, so their
#: walks start near now, not at the oldest event still marked published
#: (discover.upcoming). ix_events_long_ends_at's predicate repeats the number.
MAX_EVENT_HOURS = 72


def ends_at_sql(model=None):
    """When an event ends, start plus `duration` hours, as SQL.

    Written in UTC wall time: `timestamptz + interval` is only STABLE (a day's
    length depends on the session's zone), so Postgres will not index it;
    `timestamp + interval` and `AT TIME ZONE 'UTC'` are IMMUTABLE. For an
    interval of hours, which is all a duration ever is, the two are the same
    instant in every zone. This exact expression is what ix_events_ends_at
    indexes, so "not over yet" can be a range scan."""
    m = model if model is not None else Events
    utc = sa.literal_column("'UTC'")
    return sa.func.timezone(utc, sa.func.timezone(utc, m.event_datetime) + m.duration * sa.text("INTERVAL '1 hour'"))


def span_sql(model=None):
    """The event as a closed range of instants, start to end, as SQL: what
    ix_events_span indexes, so `span && range` is an index probe. Closed, so
    an event of no length is still a point in time; never inverted (a range
    whose end is before its start is an error), whatever the duration."""
    m = model if model is not None else Events
    return sa.func.tstzrange(m.event_datetime, sa.func.greatest(m.event_datetime, ends_at_sql(m)), sa.literal_column("'[]'"))


class EventSpeakers(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    """Speakers and guests for events."""
    __tablename__ = "event_speakers"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    name = Column(String(100), nullable=False)
    designation = Column(String(200), nullable=True)
    photo = Column(
        S3ImageField(
            upload_to="events/speakers/",
            variations={
                "thumbnail": {"width": 100, "height": 100},
                "medium": {"width": 200, "height": 200},
            },
            public=True,
        ),
        nullable=True,
    )
    display_order = Column(Integer, nullable=False, default=0)
    # A few lines about them, and one place to find out more; the event page shows both.
    bio = Column(String(600), nullable=True)
    link = Column(String(500), nullable=True)
    # The person in the speakers directory (app/api/speakers): the columns
    # above are this event's own copy, which its page shows. Null only until
    # the backfill (speakers.backfill) or the event's next save links it.
    speaker_profile_id = Column(Integer, ForeignKey("speaker_profiles.id", ondelete="SET NULL"), nullable=True)
    # What they talk about at this event.
    talk_title = Column(String(200), nullable=True)

    event = relationship("Events", back_populates="speakers")

    __table_args__ = (
        sa.Index("ix_event_speakers_profile", "speaker_profile_id", postgresql_where=sa.text("speaker_profile_id IS NOT NULL")),
    )


class EventFiles(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    __tablename__ = "event_files"

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
        default=sa.text("gen_random_uuid()"),
    )
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    file = Column(
        S3FileField(
            upload_to="events/files/",
            allowed_extensions=[
                "pdf",
                "doc",
                "docx",
                "ppt",
                "pptx",
                "xls",
                "xlsx",
                "txt",
                "png",
                "jpg",
                "jpeg",
                "gif",
            ],
        ),
        nullable=False,
    )
    name = Column(String, nullable=False)
    description = Column(String, nullable=True)

    event = relationship("Events", back_populates="files")


class EventPageViews(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    __tablename__ = "event_page_views"

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
        default=sa.text("gen_random_uuid()"),
    )
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    user_agent = Column(String, nullable=True)
    ip_address = Column(String, nullable=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)

    event = relationship("Events")
    user = relationship("Users")


class EventInterestsLink(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    __tablename__ = "event_interests_link"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    interest_id = Column(Integer, ForeignKey("interests.id"), nullable=False)

    __table_args__ = (
        sa.Index("ix_event_interests_event", "event_id", postgresql_where=sa.text("NOT is_deleted")),
        sa.Index("ix_event_interests_interest", "interest_id", "event_id", postgresql_where=sa.text("NOT is_deleted")),
    )


class EventRegistrationsLink(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    __tablename__ = "event_registrations_link"

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
        default=sa.text("gen_random_uuid()"),
    )
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    full_name = Column(String(100), nullable=False)
    email = Column(String(100), nullable=False)
    phone = Column(String(15), nullable=True)

    ticket_id = Column(String(60), nullable=False, unique=True, index=True)

    # What this person is at the event, which picks the ticket and
    # certificate variant they are issued. Everyone is an attendee unless
    # the organiser says otherwise.
    role = Column(
        Enum(RegistrationRole),
        nullable=False,
        default=RegistrationRole.attendee,
        server_default=RegistrationRole.attendee.value,
    )
    is_attended = Column(Boolean, nullable=False, default=False)
    attended_on = Column(TZAwareDateTime(timezone=True), nullable=True)
    # Set when the organiser revokes the ticket: the door refuses it by name
    # from the next scan, and nothing is sent for it until it is reinstated.
    ticket_revoked_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # Batch 14 (app/api/ticket_transfer): when the ticket moved to its holder
    # from someone else (once only), and how many times the holder changed --
    # a link signed for the registration's id carries it, so the old holder's
    # links stop working.
    transferred_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    holder_version = Column(Integer, nullable=False, default=0, server_default="0")
    # A certificate is issued by the organiser and can be taken back. Null
    # issued_at with is_attended keeps the certificate attended guests
    # always had, so turning issuing on removes nothing.
    certificate_issued_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    certificate_revoked_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    certificate_design_version = Column(Integer, nullable=False, default=0, server_default="0")
    # The design an issued certificate keeps (app/api/doc_presets/pins.py):
    # {"mode": "legacy"} for those issued before the designer's designs,
    # {"mode": "custom", ...} or {"mode": "preset", "preset": {...}, ...} from
    # the design at issue. Null until issued. Only the club's "apply the
    # current design" changes it after that.
    certificate_design = Column(JSON, nullable=True)
    # The certificate's number (CERT-XXXXX-XXXXX), drawn at registration and
    # unrelated to the ticket id. Every registration has one (the migration
    # certificate_public_ids drew one for the older ones, whose number used
    # to be made from the ticket id); issuing draws one for any that has not.
    certificate_no = Column(String(20), nullable=True, default=generate_certificate_no)
    # The certificate's public address (myotherapp.in/certificates/{this}),
    # drawn when it is issued: 144 random bits, URL-safe, unrelated to the
    # ticket. Every public certificate link and page is keyed by it, never by
    # the ticket id the door scans. Null until issued.
    certificate_public_id = Column(String(32), nullable=True)
    # When the guest first sent this event's feedback (batch 9): what
    # "Certificate after feedback" waits for. Null: not sent.
    feedback_submitted_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # When this guest's ID card last printed; the reprint rule turns on it.
    badge_printed_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # Set by the provider's bounce or complaint notice: later sends skip the
    # address until it is corrected, which clears it.
    email_bounced_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    email_bounce_reason = Column(String(300), nullable=True)
    wa_bounced_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    wa_bounce_reason = Column(String(300), nullable=True)
    # The guest ticked "Send my ticket and event reminders on WhatsApp" on the
    # registration form, and when. WhatsApp's policy wants that consent asked
    # for, so it is never assumed: off for everyone until they tick it.
    whatsapp_opt_in = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    whatsapp_opt_in_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # The admission number the ticket prints beside the scan code.
    admission_no = Column(String(40), nullable=True)
    # The tracking link whose code this sign-up carried, when it came through one.
    tracking_link_id = Column(UUID(as_uuid=True), ForeignKey("tracking_links.id", ondelete="SET NULL"), nullable=True)
    #: The UTM tags the page carried when no tracking link matched (E3):
    #: {source, medium, campaign, content}, each at most 80 characters.
    utm = Column(sa.JSON, nullable=True)
    #: Registered at the door (E4): the desk or a door's walk-up form
    #: (app/api/checkins.walkup). Older walk-ups are known by their
    #: placeholder address (links.source.WALKUP_DOMAIN) only.
    walk_up = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    volunteer_id = Column(Integer, ForeignKey("volunteers.id"), nullable=True)

    is_won = Column(Boolean, nullable=False, default=False)
    position = Column(Integer, nullable=True)

    is_paid = Column(Boolean, nullable=False, default=False)
    paid_amount = Column(Numeric(10, 2), nullable=False, default=0)
    actual_amount = Column(Numeric(10, 2), nullable=False, default=0)
    payment_receipt = Column(String, nullable=True)

    # The ticket type it was bought as, the discount code used on it and what
    # that took off (app/api/ticketing), and the type's name as the ticket
    # prints it when the event sells more than one type (null: the role's).
    ticket_type_id = Column(
        Integer, ForeignKey("ticket_types.id", ondelete="SET NULL", name="fk_registrations_ticket_type"), nullable=True
    )
    discount_code_id = Column(
        Integer, ForeignKey("discount_codes.id", ondelete="SET NULL", name="fk_registrations_discount_code"), nullable=True
    )
    discount_amount = Column(Numeric(10, 2), nullable=True)
    ticket_label = Column(String(80), nullable=True)

    additional_details = Column(JSON, nullable=True)
    # The required questions this person has not validly answered, as of the
    # form whose hash is `missing_form` (app.api.missing_answers.service
    # refresh_missing). A changed answer sets missing_form back to NULL (the
    # trigger below), and a changed form changes the hash, so either way the
    # row is worked out again before the Missing filter reads it.
    missing_keys = deferred(Column(ARRAY(String), nullable=True))
    missing_form = deferred(Column(String(16), nullable=True))

    event = relationship("Events", back_populates="registrations")
    user = relationship("Users")
    volunteer = relationship("Volunteer")

    __table_args__ = (
        # Search by name, email, phone, ticket id or answer (app/core/utils/answer_search.py).
        sa.Index(
            "ix_registrations_search_trgm", sa.text(f"({answer_search.REGISTRATIONS_SQL}) gin_trgm_ops"),
            postgresql_using="gin",
        ),
        # One live registration per account per event. Only the live one:
        # the old UNIQUE(event_id, user_id, is_deleted) allowed a single
        # retired row too, so a second removal of the same guest was a 500.
        sa.Index(
            "uq_registrations_event_user_live", "event_id", "user_id",
            unique=True, postgresql_where=sa.text("NOT is_deleted"),
        ),
        # An admission number is one guest's on its event, whatever the case
        # it is typed in: staff search finds a guest by it.
        sa.Index(
            "uq_registrations_event_admission", "event_id", sa.func.upper(admission_no),
            unique=True, postgresql_where=sa.text("NOT is_deleted AND admission_no IS NOT NULL"),
        ),
        # A certificate is looked up by its number (the public verifier), and
        # no two share one, deleted or not: a number once printed stays its own.
        sa.Index(
            "uq_registrations_certificate_no", "certificate_no",
            unique=True, postgresql_where=sa.text("certificate_no IS NOT NULL"),
        ),
        # A certificate's public page and links, by its public id.
        sa.Index(
            "uq_registrations_certificate_public_id", "certificate_public_id",
            unique=True, postgresql_where=sa.text("certificate_public_id IS NOT NULL"),
        ),
        # The attendee list, by name: a page walks this in order instead of
        # sorting the whole event (registration.service.list_event_registrations).
        sa.Index(
            "ix_registrations_event_name", "event_id", sa.func.lower(full_name), "id",
            postgresql_where=sa.text("NOT is_deleted"),
        ),
        # One person's registrations: the app's ticket lists and the For You feed.
        sa.Index("ix_registrations_user", "user_id", postgresql_where=sa.text("NOT is_deleted")),
        # An address already on an event's list (registration's duplicate
        # check, the public form's): lower(btrim(email)) is what
        # users.service.same_email compares.
        sa.Index(
            "ix_registrations_event_email", "event_id", sa.func.lower(sa.func.btrim(email)),
            postgresql_where=sa.text("NOT is_deleted"),
        ),
        # The guests who asked for WhatsApp, by event: the reminder sweep's
        # minute look at the events starting within a day reads these alone.
        sa.Index(
            "ix_registrations_whatsapp_opt_in", "event_id",
            postgresql_where=sa.text("whatsapp_opt_in AND NOT is_deleted"),
        ),
        # An event's registrations by when they came, with whether each is
        # paid: the plan's monthly count (this month's, event by event), a
        # paid event's places, and the counter check's slices, all read from
        # the index alone.
        sa.Index(
            "ix_registrations_event_created", "event_id", "created_at",
            postgresql_include=["is_paid"], postgresql_where=sa.text("NOT is_deleted"),
        ),
        # The sign-ups a tracking link brought. Most registrations came
        # through none, so only those that did are indexed.
        sa.Index(
            "ix_event_registrations_link_tracking_link_id", "tracking_link_id",
            postgresql_where=sa.text("tracking_link_id IS NOT NULL"),
        ),
        # The registration a payment order is for, by the receipt it carries
        # (capture, refund, finance's refunds). Only the ones paid online have one.
        # A person's certificates, newest first (GET /me/certificates).
        sa.Index(
            "ix_registrations_user_certificates", "user_id", sa.text("certificate_issued_at DESC"), sa.text("id DESC"),
            postgresql_where=sa.text("NOT is_deleted AND certificate_issued_at IS NOT NULL"),
        ),
        # Guest search (`ILIKE '%x%'` on name and email, scoped by event):
        # trigram indexes the planner ANDs with the event's own.
        sa.Index("ix_registrations_name_trgm", "full_name", postgresql_using="gin", postgresql_ops={"full_name": "gin_trgm_ops"}, postgresql_where=sa.text("NOT is_deleted")),
        sa.Index("ix_registrations_email_trgm", "email", postgresql_using="gin", postgresql_ops={"email": "gin_trgm_ops"}, postgresql_where=sa.text("NOT is_deleted")),
        # The Missing filter and count: an event's people with something missing.
        sa.Index(
            "ix_registrations_event_missing", "event_id", "missing_form",
            postgresql_where=sa.text("NOT is_deleted AND cardinality(missing_keys) > 0"),
        ),
        sa.Index(
            "ix_registrations_payment_receipt", "payment_receipt",
            postgresql_where=sa.text("payment_receipt IS NOT NULL"),
        ),
        # A ticket type's registrations (its sales, one person's tickets of
        # it), and a discount code's uses (app/api/ticketing).
        sa.Index("ix_registrations_ticket_type", "ticket_type_id", postgresql_where=sa.text("NOT is_deleted")),
        # Check-ins over a window, platform-wide (admin Home, batch 7).
        sa.Index("ix_registrations_attended_on", "attended_on", postgresql_where=sa.text("attended_on IS NOT NULL")),
        # Batch 9: an event's bounced guests (E2 guest fixes).
        sa.Index("ix_registrations_event_bounced", "event_id", "id",
                 postgresql_where=sa.text("email_bounced_at IS NOT NULL AND NOT is_deleted")),
        sa.Index(
            "ix_registrations_discount_code", "discount_code_id",
            postgresql_where=sa.text("discount_code_id IS NOT NULL"),
        ),
    )

    @property
    def institution(self) -> str | None:
        if self.additional_details and isinstance(self.additional_details, dict):
            return (
                self.additional_details.get("College Name")
                or self.additional_details.get("Institution")
                or self.additional_details.get("college")
            )
        return None

    @property
    def name(self) -> str:
        return self.full_name


@sa_event.listens_for(EventRegistrationsLink, "before_insert")
@sa_event.listens_for(EventRegistrationsLink, "before_update")
def _certificate_public_id(mapper, connection, target) -> None:
    """A certificate issued through the ORM (a seed, a script, a test) gets
    its public id and a number of its own as it is written, as one issued
    by certificates.service.issue does: an issued certificate is never left
    without a public address but its ticket id."""
    if target.certificate_issued_at is not None and not target.certificate_public_id:
        target.certificate_public_id = generate_certificate_public_id()
    if target.certificate_issued_at is not None and not target.certificate_no:
        target.certificate_no = generate_certificate_no()


class EventRatingsLink(AbstractSQLModel, TimestampsMixin, SoftDeleteMixin):
    __tablename__ = "event_ratings_link"

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
        default=sa.text("gen_random_uuid()"),
    )
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    rating = Column(Float, nullable=False)
    review = Column(String, nullable=True)
    #: The rater ticked "show my name" (batch 8; default off). Ratings are
    #: anonymous to clubs: the rater is kept for abuse checks, admins only.
    show_name = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    #: "What stood out?" chips picked from the event's list (batch 8, D11; events/rating_chips).
    tags = Column(JSON, nullable=True)

    event = relationship("Events", back_populates="ratings")
    user = relationship("Users")

    __table_args__ = (
        UniqueConstraint("event_id", "user_id", "is_deleted"),
        # A person's ratings (badges read them after each check-in).
        sa.Index("ix_event_ratings_user", "user_id", postgresql_where=sa.text("NOT is_deleted")),
    )


# ─── events.going_count, kept by the database ─────────────────────────────
#
# A trigger rather than application code: registrations are written from the
# public form, the app, the desk, the kiosk, imports, the guest merge, refunds
# and the retention scrub, and a trigger sees every one of them, raw SQL
# included, in the writer's own transaction. Registration already holds the
# event row (SELECT … FOR UPDATE), so the extra update adds no new waiting.
# The migration discover_perf installs the same function and trigger.

GOING_COUNT_SQL = (
    """
    CREATE OR REPLACE FUNCTION moa_going_count() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'UPDATE' AND OLD.event_id = NEW.event_id AND OLD.is_deleted = NEW.is_deleted THEN
        RETURN NULL;
      END IF;
      IF TG_OP IN ('UPDATE', 'DELETE') AND NOT OLD.is_deleted THEN
        UPDATE events SET going_count = going_count - 1 WHERE id = OLD.event_id;
      END IF;
      IF TG_OP IN ('UPDATE', 'INSERT') AND NOT NEW.is_deleted THEN
        UPDATE events SET going_count = going_count + 1 WHERE id = NEW.event_id;
      END IF;
      RETURN NULL;
    END $$
    """,
    """
    CREATE TRIGGER trg_registrations_going_count
    AFTER INSERT OR DELETE OR UPDATE OF event_id, is_deleted ON event_registrations_link
    FOR EACH ROW EXECUTE FUNCTION moa_going_count()
    """,
)

for _sql in GOING_COUNT_SQL:
    sa_event.listen(EventRegistrationsLink.__table__, "after_create", DDL(_sql).execute_if(dialect="postgresql"))


# ─── events.paid_count, kept by the database ──────────────────────────────
#
# The paid places a paid event's capacity counts, kept like going_count and
# for the same reason: is_paid is set by captures, the desk, the organiser
# marking someone paid, refunds and merges, and a trigger sees every one.
# The migration money_integrity installs the same function and trigger.

PAID_COUNT_SQL = (
    """
    CREATE OR REPLACE FUNCTION moa_paid_count() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'UPDATE' AND OLD.event_id = NEW.event_id AND OLD.is_deleted = NEW.is_deleted
         AND OLD.is_paid = NEW.is_paid THEN
        RETURN NULL;
      END IF;
      IF TG_OP IN ('UPDATE', 'DELETE') AND NOT OLD.is_deleted AND OLD.is_paid THEN
        UPDATE events SET paid_count = paid_count - 1 WHERE id = OLD.event_id;
      END IF;
      IF TG_OP IN ('UPDATE', 'INSERT') AND NOT NEW.is_deleted AND NEW.is_paid THEN
        UPDATE events SET paid_count = paid_count + 1 WHERE id = NEW.event_id;
      END IF;
      RETURN NULL;
    END $$
    """,
    """
    CREATE TRIGGER trg_registrations_paid_count
    AFTER INSERT OR DELETE OR UPDATE OF event_id, is_deleted, is_paid ON event_registrations_link
    FOR EACH ROW EXECUTE FUNCTION moa_paid_count()
    """,
)

for _sql in PAID_COUNT_SQL:
    sa_event.listen(EventRegistrationsLink.__table__, "after_create", DDL(_sql).execute_if(dialect="postgresql"))


# ─── missing_keys, worked out again after an answer changes ───────────────
#
# Whatever writes additional_details (the form, the desk, an ask's answer, a
# merge, a bulk move), the row's stored missing answers no longer hold: the
# trigger clears missing_form so the next read works them out again. The
# migration scale_missing_keys installs the same function and trigger.

MISSING_KEYS_SQL = (
    """
    CREATE OR REPLACE FUNCTION moa_missing_keys_stale() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      NEW.missing_form := NULL;
      RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER trg_registrations_missing_keys_stale
    BEFORE UPDATE OF additional_details ON event_registrations_link
    FOR EACH ROW WHEN (OLD.additional_details::text IS DISTINCT FROM NEW.additional_details::text)
    EXECUTE FUNCTION moa_missing_keys_stale()
    """,
)

for _sql in MISSING_KEYS_SQL:
    sa_event.listen(EventRegistrationsLink.__table__, "after_create", DDL(_sql).execute_if(dialect="postgresql"))


#: An event's first publish time, kept by the database so every path that
#: publishes (dashboard, duplicate, MCP, partner API, the status clock) sets
#: it alike (batch 6, A1; migration b6_published_at).
PUBLISHED_AT_SQL = (
    """
    CREATE OR REPLACE FUNCTION moa_events_published_at() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.published_at IS NULL AND NEW.status IS DISTINCT FROM 'draft' THEN
        NEW.published_at := now();
      END IF;
      RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER trg_events_published_at BEFORE INSERT OR UPDATE OF status ON events
    FOR EACH ROW EXECUTE FUNCTION moa_events_published_at()
    """,
)
for _sql in PUBLISHED_AT_SQL:
    sa_event.listen(Events.__table__, "after_create", DDL(_sql).execute_if(dialect="postgresql"))
