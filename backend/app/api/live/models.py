"""The room while the event runs: a quiz the host drives, questions the floor
asks and votes up, polls and word clouds, the feedback survey afterwards, and
the updates pushed to phones. Everything hangs off the event; the audience
is identified by a key its browser keeps, never by an account."""
import enum
import uuid

import sqlalchemy as sa
from sqlalchemy import DDL, JSON, BigInteger, Boolean, Column, Enum, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy import event as sa_event
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.core.storage.fields import S3ImageField
from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel
from app.db.mixins import TimestampsMixin


def _uuid_pk():
    return Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)


# --- quiz ----------------------------------------------------------------------


class QuizStatus(enum.Enum):
    draft = "draft"
    live = "live"
    ended = "ended"


class LiveQuizzes(AbstractSQLModel, TimestampsMixin):
    """A quiz of an event: one round of several, in their order, at most one
    live at a time (uq_live_quizzes_one_live). Players join with the code on
    the host screen; the host moves it question by question."""

    __tablename__ = "live_quizzes"
    __table_args__ = (
        sa.Index("ix_live_quizzes_event_order", "event_id", "sort_order"),
        # One round live per event, whatever two consoles press at once.
        sa.Index("uq_live_quizzes_one_live", "event_id", unique=True, postgresql_where=sa.text("status = 'live'")),
    )

    id = _uuid_pk()
    # By event through ix_live_quizzes_event_order.
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    title = Column(String(160), nullable=False, default="Quiz")
    intro = Column(String(300), nullable=True)
    status = Column(Enum(QuizStatus), nullable=False, default=QuizStatus.draft)
    join_code = Column(String(8), nullable=True, unique=True)
    # -1 in the lobby; the index of the open question once it is running.
    current_index = Column(Integer, nullable=False, default=-1)
    question_opened_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    ended_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    #: The round's place among the event's rounds.
    sort_order = Column(Integer, nullable=False, default=0, server_default="0")
    #: What the organiser changed of the round's settings (app/api/live/settings.py); null: none.
    settings = Column(JSON, nullable=True)
    #: While the open question's clock is stopped: since when.
    paused_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    #: When the host revealed the open question (reveal by the host), else null.
    revealed_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    #: The ids of the questions asked this run, in the order asked (for streaks).
    asked = Column(JSON, nullable=True)

    questions = relationship("LiveQuizQuestions", order_by="LiveQuizQuestions.sort_order", cascade="all, delete-orphan", lazy="selectin")


class LiveQuizQuestions(AbstractSQLModel, TimestampsMixin):
    __tablename__ = "live_quiz_questions"

    id = _uuid_pk()
    quiz_id = Column(UUID(as_uuid=True), ForeignKey("live_quizzes.id", ondelete="CASCADE"), nullable=False, index=True)
    prompt = Column(String(300), nullable=False)
    # [{"key": "a", "label": "512 KB"}, ...] — two to six of them.
    options = Column(JSON, nullable=False, default=list)
    correct_key = Column(String(2), nullable=False)
    seconds = Column(Integer, nullable=False, default=20)
    sort_order = Column(Integer, nullable=False, default=0)
    #: single (null, as every question before the kinds), multi, true_false, type, order, poll.
    kind = Column(String(16), nullable=True)
    #: The kind's own fields and the question's overrides (settings.clean_question); null: none.
    settings = Column(JSON, nullable=True)


class LiveQuizPlayers(AbstractSQLModel, TimestampsMixin):
    __tablename__ = "live_quiz_players"
    __table_args__ = (
        UniqueConstraint("quiz_id", "player_key", name="uq_live_quiz_players_key"),
        # The board: a quiz's players, best first, the faster first among
        # equals (the room's quiz snapshot reads it in this order; ordered by
        # join time among equals it is an incremental sort on its prefix).
        sa.Index("ix_live_quiz_players_rank", "quiz_id", sa.text("score DESC"), sa.text("saved_ms DESC"), "created_at"),
    )

    id = _uuid_pk()
    # By quiz through uq_live_quiz_players_key and the board's index, not one of its own.
    quiz_id = Column(UUID(as_uuid=True), ForeignKey("live_quizzes.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(60), nullable=False)
    # The secret the phone keeps; it is the player's whole identity.
    player_key = Column(String(64), nullable=False)
    registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="SET NULL"), nullable=True)
    score = Column(Integer, nullable=False, default=0)
    #: Who joined, for the event's overall board across rounds: a keyed hash of
    #: the account or client key (null for a join with neither).
    person = Column(String(64), nullable=True)
    team = Column(String(16), nullable=True)
    #: The time left on the clock over every answer, in ms: the faster player first among equals.
    saved_ms = Column(BigInteger, nullable=False, default=0, server_default="0")
    #: Right answers in a row, and the question the last one was on.
    streak = Column(Integer, nullable=False, default=0, server_default="0")
    streak_at = Column(UUID(as_uuid=True), nullable=True)


class LiveQuizAnswers(AbstractSQLModel, TimestampsMixin):
    __tablename__ = "live_quiz_answers"
    __table_args__ = (UniqueConstraint("question_id", "player_id", name="uq_live_quiz_answers_once"),)

    id = _uuid_pk()
    # By question through uq_live_quiz_answers_once, not an index of its own.
    question_id = Column(UUID(as_uuid=True), ForeignKey("live_quiz_questions.id", ondelete="CASCADE"), nullable=False)
    player_id = Column(UUID(as_uuid=True), ForeignKey("live_quiz_players.id", ondelete="CASCADE"), nullable=False, index=True)
    option_key = Column(String(2), nullable=False)
    correct = Column(Boolean, nullable=False, default=False)
    points = Column(Integer, nullable=False, default=0)
    answered_at = Column(TZAwareDateTime(timezone=True), nullable=False)
    #: The answer as given and what it came to, for the kinds past one key:
    #: {"option_keys" | "text" | "order", "credit", "elapsed_ms", "saved_ms",
    #: "streak_before", "streak_at_before"}. Null for an answer from before.
    response = Column(JSON, nullable=True)


# --- Q&A ----------------------------------------------------------------------


class QuestionStatus(enum.Enum):
    pending = "pending"
    approved = "approved"
    answered = "answered"
    rejected = "rejected"


class LiveQuestions(AbstractSQLModel, TimestampsMixin):
    __tablename__ = "live_questions"

    id = _uuid_pk()
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False, index=True)
    text = Column(String(500), nullable=False)
    author_name = Column(String(60), nullable=True)
    author_key = Column(String(64), nullable=False)
    registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="SET NULL"), nullable=True)
    status = Column(Enum(QuestionStatus), nullable=False, default=QuestionStatus.pending)
    pinned = Column(Boolean, nullable=False, default=False)
    votes = Column(Integer, nullable=False, default=0)
    answered_at = Column(TZAwareDateTime(timezone=True), nullable=True)


class LiveQuestionVotes(AbstractSQLModel):
    __tablename__ = "live_question_votes"
    __table_args__ = (
        UniqueConstraint("question_id", "voter_key", name="uq_live_question_votes_once"),
        # What one browser voted for: read once per browser, not once per question per poll.
        sa.Index("ix_live_question_votes_voter", "voter_key", "question_id"),
    )

    id = _uuid_pk()
    # By question through uq_live_question_votes_once, not an index of its own.
    question_id = Column(UUID(as_uuid=True), ForeignKey("live_questions.id", ondelete="CASCADE"), nullable=False)
    voter_key = Column(String(64), nullable=False)
    created_at = Column(TZAwareDateTime(timezone=True), server_default=sa.func.now(), nullable=False)


# --- polls ----------------------------------------------------------------------


class PollKind(enum.Enum):
    choice = "choice"
    words = "words"
    rating = "rating"
    ranking = "ranking"
    text = "text"


class PollStatus(enum.Enum):
    draft = "draft"
    live = "live"
    closed = "closed"


class LivePolls(AbstractSQLModel, TimestampsMixin):
    __tablename__ = "live_polls"

    id = _uuid_pk()
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False, index=True)
    kind = Column(Enum(PollKind), nullable=False, default=PollKind.choice)
    prompt = Column(String(300), nullable=False)
    # The choices of a multiple-choice poll; empty for words and ratings.
    options = Column(JSON, nullable=False, default=list)
    status = Column(Enum(PollStatus), nullable=False, default=PollStatus.draft)
    launched_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    closed_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    sort_order = Column(Integer, nullable=False, default=0)
    #: What the organiser changed of the poll's settings (settings.poll_settings); null: none.
    settings = Column(JSON, nullable=True)
    #: A poll with a timer closes by itself then.
    closes_at = Column(TZAwareDateTime(timezone=True), nullable=True)


class LivePollResponses(AbstractSQLModel):
    __tablename__ = "live_poll_responses"
    __table_args__ = (
        UniqueConstraint("poll_id", "voter_key", name="uq_live_poll_responses_once"),
        # A poll's results by GROUP BY value, read from the index alone.
        sa.Index("ix_live_poll_responses_counts", "poll_id", "value", "created_at"),
        # What one browser answered.
        sa.Index("ix_live_poll_responses_voter", "voter_key", "poll_id"),
    )

    id = _uuid_pk()
    # By poll through uq_live_poll_responses_once and the counts' index, not one of its own.
    poll_id = Column(UUID(as_uuid=True), ForeignKey("live_polls.id", ondelete="CASCADE"), nullable=False)
    voter_key = Column(String(64), nullable=False)
    value = Column(String(120), nullable=False)
    created_at = Column(TZAwareDateTime(timezone=True), server_default=sa.func.now(), nullable=False)
    #: An open-text answer's moderation: pending, approved or rejected; null for every other kind.
    status = Column(String(10), nullable=True)
    #: The name an open-text answer shows when the poll is not anonymous.
    author_name = Column(String(60), nullable=True)


# --- the room's look ----------------------------------------------------------------------


class LiveThemes(AbstractSQLModel):
    """An event's live theme (app/api/live/theme.py) and the big screen's
    controls. No row, or a null theme: the room looks as it always has."""

    __tablename__ = "live_themes"

    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), primary_key=True)
    theme = Column(JSON, nullable=True)
    screen = Column(JSON, nullable=True)
    updated_at = Column(TZAwareDateTime(timezone=True), server_default=sa.func.now(), nullable=False)


#: A live picture is fitted inside each box, never cropped or enlarged.
MEDIA_SIZES = {
    "thumbnail": {"width": 240, "height": 240},
    "medium": {"width": 960, "height": 960},
    "large": {"width": 1920, "height": 1920},
}
MEDIA_KINDS = ("logo", "background", "option")


class LiveMedia(AbstractSQLModel):
    """A picture uploaded for an event's live room: the theme's logo or
    background, a poll option's image."""

    __tablename__ = "live_media"
    __table_args__ = (sa.Index("ix_live_media_event", "event_id", "created_at"),)

    id = _uuid_pk()
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(16), nullable=False)
    image = Column(S3ImageField(upload_to="events/live/", max_size=10 * 1024 * 1024, allowed_extensions=["jpg", "jpeg", "png", "webp"], variations=MEDIA_SIZES, public=True), nullable=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TZAwareDateTime(timezone=True), server_default=sa.func.now(), nullable=False)


# --- feedback ----------------------------------------------------------------------


#: The channels a survey may go on, cheapest first -- and that is the order
#: every send tries them in. A push to a phone that has the app costs
#: nothing; a WhatsApp and an email each cost the club one of its month's
#: messages (app/api/message_quota).
PUSH, WHATSAPP, EMAIL = "push", "whatsapp", "email"
FEEDBACK_CHANNELS = (PUSH, WHATSAPP, EMAIL)
#: What a club gets without choosing: a push to whoever has the app, the
#: email only for the people a push cannot reach.
DEFAULT_CHANNELS = [PUSH, EMAIL]


class FeedbackSurveys(AbstractSQLModel, TimestampsMixin):
    """The event's survey: its questions, which channels it may go on, and
    when it goes out."""

    __tablename__ = "feedback_surveys"

    id = _uuid_pk()
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False, unique=True, index=True)
    auto_send = Column(Boolean, nullable=False, default=True)
    delay_minutes = Column(Integer, nullable=False, default=60)
    # The channels the club allows, a non-empty subset of FEEDBACK_CHANNELS.
    # What one guest is sent is the cheapest allowed channel that can reach
    # them (service.pick_channel), so allowing more never costs more.
    channels = Column(JSON, nullable=False, default=lambda: list(DEFAULT_CHANNELS), server_default=sa.text("""'["push", "email"]'::json"""))
    # [{"key": "overall", "kind": "rating" | "nps" | "text", "label": "..."}]
    questions = Column(JSON, nullable=False, default=list)
    sent_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    sent_count = Column(Integer, nullable=False, default=0)
    # When it goes out by itself: the event's end plus the delay. Written by
    # the database (FEEDBACK_DUE_SQL below) on every insert, every change of
    # the delay and every change of the event's start or length, so the
    # minute sweep reads only the surveys whose time has come
    # (ix_feedback_surveys_due) instead of every survey never sent.
    due_at = Column(TZAwareDateTime(timezone=True), nullable=True)

    __table_args__ = (
        sa.Index("ix_feedback_surveys_due", "due_at", postgresql_where=sa.text("auto_send AND sent_at IS NULL AND due_at IS NOT NULL")),
    )


class FeedbackSends(AbstractSQLModel):
    """Who the survey went to and how: one row per guest, claimed with the
    channel it is to go on before anything is sent, so sending again (or the
    sweep and a send at once) reaches only those not sent yet.

    The channel is decided once, at the claim (service.pick_channel), and
    kept here: `push` for a guest whose phone has the app, else the cheapest
    other channel the club allows that can reach them, else none at all with
    `skipped_reason` saying why. The club's report is a GROUP BY over this
    column (service.sends_by_channel).

    A push is already out when the row is written (one fan-out for all of
    them, app/api/live/notify.py), so its `delivered_at` is set there and
    then. A WhatsApp or an email is a job per guest (service.SURVEY_MAIL,
    service.SURVEY_WHATSAPP) which sets `delivered_at` once the provider
    took it: a job run again finds it set and sends nobody twice; a guest
    claimed whose message never went has none.

    `mailed_at` is what `delivered_at` was before there were channels:
    it is still written for an email and only for an email, so everything
    reading it (the rows from before this column, a club's own export) still
    means the same thing."""

    __tablename__ = "feedback_sends"

    survey_id = Column(UUID(as_uuid=True), ForeignKey("feedback_surveys.id", ondelete="CASCADE"), primary_key=True)
    registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="CASCADE"), primary_key=True)
    # Claimed: the guest is to be sent it.
    sent_at = Column(TZAwareDateTime(timezone=True), server_default=sa.func.now(), nullable=False)
    # push | whatsapp | email, decided at the claim. Null: nothing could be
    # sent (see skipped_reason), or a row claimed before this column existed,
    # which was always an email.
    channel = Column(String(16), nullable=True)
    # The channel took it. For an email, `mailed_at` says the same.
    delivered_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # Mailed: the provider took it. Emails only.
    mailed_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # Nothing sent, and why: no channel the club allows can reach this guest,
    # or past a Free club's monthly messages (app/api/message_quota).
    skipped_reason = Column(String(300), nullable=True)

    __table_args__ = (
        # The club's split by channel, read from the index alone.
        sa.Index("ix_feedback_sends_channel", "survey_id", "channel"),
    )


class FeedbackResponses(AbstractSQLModel):
    __tablename__ = "feedback_responses"
    __table_args__ = (
        UniqueConstraint("survey_id", "registration_id", name="uq_feedback_responses_once"),
        # A club's chosen reviews (batch 3, live/feedback_more.club_reviews).
        sa.Index("ix_feedback_responses_shown", "survey_id", "shown_at", postgresql_where=sa.text("show_on_club_page")),
        # Batch 13: the answers not given a theme yet, for the sweep's backlog.
        sa.Index("ix_feedback_responses_unthemed", "submitted_at", postgresql_where=sa.text("themes_at IS NULL")),
    )

    id = _uuid_pk()
    survey_id = Column(UUID(as_uuid=True), ForeignKey("feedback_surveys.id", ondelete="CASCADE"), nullable=False, index=True)
    registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="CASCADE"), nullable=False)
    answers = Column(JSON, nullable=False, default=dict)
    submitted_at = Column(TZAwareDateTime(timezone=True), server_default=sa.func.now(), nullable=False)
    # Shown on the club's page (batch 3): which written answer is quoted, and when it was chosen.
    show_on_club_page = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    shown_key = Column(String(40), nullable=True)
    shown_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    #: The guest ticked "show my name" (batch 8; default off): only then does
    #: a club, its page or its tools see who wrote it. Admins always can.
    show_name = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    #: Batch 13 (club F1.4): {question key: theme} for its written answers
    #: (live/feedback_themes.py), and when they were labelled (null: not yet).
    themes = Column(JSONB, nullable=True)
    themes_at = Column(TZAwareDateTime(timezone=True), nullable=True)


# --- live updates ----------------------------------------------------------------------


class UpdateKind(enum.Enum):
    schedule = "schedule"
    room = "room"
    general = "general"
    #: Batch 13 (club F4.x): "Food & breaks". Apps and sites from before show
    #: a kind they don't know as a plain "Update" (checked: they never crash).
    food = "food"


class Audience(enum.Enum):
    checked_in = "checked_in"
    registered = "registered"
    #: Batch 13 (club F4.7): registered, not checked in yet ("not in yet").
    not_checked_in = "not_checked_in"


#: An update's status (batch 13): a saved draft, or sent (every row from before).
UPDATE_DRAFT, UPDATE_SENT = "draft", "sent"


class LiveUpdates(AbstractSQLModel):
    """A line pushed to phones and shown as a banner on the event page."""

    __tablename__ = "live_updates"

    id = _uuid_pk()
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False, index=True)
    kind = Column(Enum(UpdateKind), nullable=False, default=UpdateKind.general)
    text = Column(String(500), nullable=False)
    #: Batch 25: an optional heading ("Lunch is served"), shown above the text.
    title = Column(String(80), nullable=True)
    audience = Column(Enum(Audience), nullable=False, default=Audience.checked_in)
    recipients = Column(Integer, nullable=False, default=0)
    pushed = Column(Integer, nullable=False, default=0)
    sent_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    sent_at = Column(TZAwareDateTime(timezone=True), server_default=sa.func.now(), nullable=False)
    #: Batch 13 (club F4.x). "draft" (saved, not sent: never on the event page,
    #: in an inbox or on a phone) or "sent". A draft's sent_at is when it was saved.
    status = Column(String(8), nullable=False, default=UPDATE_SENT, server_default=UPDATE_SENT)
    #: The channels allowed beside the app ("push", "whatsapp", "email"); each
    #: person gets it once, on the fastest they have. Null: push only (before).
    channels = Column(JSONB, nullable=True)
    #: How many each channel was to reach: {"push", "whatsapp", "email"}.
    reach = Column(JSONB, nullable=True)
    #: Batch 20 group B (owner, 11 Dec): a "shift the schedule" notice. Exempt
    #: from the daily update push limit and not counted in it, so a time
    #: change always reaches the guests.
    from_shift = Column(sa.Boolean, nullable=False, default=False, server_default=sa.false())
    #: The email that carried it to people without the app or WhatsApp.
    email_message_id = Column(UUID(as_uuid=True), ForeignKey("messages.id", ondelete="SET NULL", name="fk_live_updates_email_message"), nullable=True)


# ─── feedback_surveys.due_at, kept by the database ───────────────────────
#
# The event's end (start plus `duration` hours, as events.ends_at_sql) plus
# the survey's delay. On the survey, a BEFORE trigger works it out on insert
# and when the delay, the event or due_at itself changes; on events, a change
# of start or length clears the survey's due_at so its own trigger works it
# out again. The migration discover_integrity installs the same and fills it.

FEEDBACK_DUE_SQL = (
    """
    CREATE OR REPLACE FUNCTION moa_feedback_due() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      SELECT timezone('UTC', timezone('UTC', e.event_datetime) + coalesce(e.duration, 0) * interval '1 hour')
             + make_interval(mins => coalesce(NEW.delay_minutes, 0))
      INTO NEW.due_at FROM events e WHERE e.id = NEW.event_id;
      RETURN NEW;
    END $$
    """,
    """
    CREATE OR REPLACE FUNCTION moa_feedback_due_from_event() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      UPDATE feedback_surveys SET due_at = NULL WHERE event_id = NEW.id;
      RETURN NULL;
    END $$
    """,
    """
    CREATE TRIGGER trg_feedback_surveys_due BEFORE INSERT OR UPDATE OF delay_minutes, event_id, due_at ON feedback_surveys
    FOR EACH ROW EXECUTE FUNCTION moa_feedback_due()
    """,
    """
    CREATE TRIGGER trg_events_feedback_due AFTER UPDATE OF event_datetime, duration ON events
    FOR EACH ROW WHEN (OLD.event_datetime IS DISTINCT FROM NEW.event_datetime OR OLD.duration IS DISTINCT FROM NEW.duration)
    EXECUTE FUNCTION moa_feedback_due_from_event()
    """,
)

# feedback_surveys is made after events (its event_id refers to them).
for _sql in FEEDBACK_DUE_SQL:
    sa_event.listen(FeedbackSurveys.__table__, "after_create", DDL(_sql).execute_if(dialect="postgresql"))
