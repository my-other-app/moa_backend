"""Doors, and every admission through one.

A door is a place where people are admitted. Check-ins, volunteers and
(later) printers and kiosks point at one, so a door can be renamed, retired
and reported on without its label ever being retyped. A check-in is one
row per guest: where, how and by whom. The registration keeps its
`is_attended` mirror so everything that reads it keeps working.
"""
import enum
import uuid

import sqlalchemy as sa
from sqlalchemy import UUID, Boolean, Column, Enum, ForeignKey, Integer, String
from sqlalchemy.orm import relationship

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel
from app.db.mixins import TimestampsMixin


class DoorKind(enum.Enum):
    door = "door"
    desk = "desk"
    kiosk = "kiosk"


class DoorMode(enum.Enum):
    """Whether the door admits anyone right now."""

    open = "open"
    # Open from `open_before_minutes` before the start until `close_after_minutes` past the end.
    auto = "auto"
    closed = "closed"


class CheckInVia(enum.Enum):
    gate = "gate"
    kiosk = "kiosk"
    walkup = "walkup"
    offline_sync = "offline_sync"
    desk = "desk"
    phone = "phone"
    # The volunteer app.
    app = "app"
    # The Integrations API (app/api/partner): a club's own system or a partner's.
    api = "api"


class Doors(AbstractSQLModel, TimestampsMixin):
    __tablename__ = "doors"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False, index=True)
    name = Column(String(40), nullable=False)
    kind = Column(Enum(DoorKind), nullable=False, default=DoorKind.door)
    sort_order = Column(Integer, nullable=False, default=0)
    active = Column(Boolean, nullable=False, default=True)
    # The gate link: a key a volunteer's phone opens the console with. Only
    # its hash is kept; the prefix is shown so the organiser can tell links apart.
    link_hash = Column(String(64), nullable=True, unique=True)
    link_prefix = Column(String(8), nullable=True)
    link_can_walkup = Column(Boolean, nullable=False, default=False)
    link_expires_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # What the door is for: none for an entrance (every door made before
    # quests, and any made without one); "station" (a scan records a visit,
    # app/api/quests) or "swag_desk" (a scan shows the guest's rewards). A
    # station or a swag desk never admits anyone. Set when it is made.
    purpose = Column(String(16), nullable=True)

    event = relationship("Events")

    # One door per name on an event, whatever the case: a door is found by
    # lower(name) ("gate a" is "Gate A"), so that is what is unique.
    __table_args__ = (
        sa.Index("uq_doors_event_lower_name", event_id, sa.func.lower(name), unique=True),
        sa.CheckConstraint("purpose IS NULL OR purpose IN ('station', 'swag_desk')", name="ck_doors_purpose"),
    )


class CheckIns(AbstractSQLModel, TimestampsMixin):
    __tablename__ = "check_ins"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)
    # By event through ix_check_ins_event_checked_in_at (below): a second
    # index on event_id alone would only cost a write per check-in.
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id"), nullable=False, unique=True)
    door_id = Column(UUID(as_uuid=True), ForeignKey("doors.id", ondelete="SET NULL"), nullable=True, index=True)
    door_label = Column(String(40), nullable=True)
    checked_in_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    via = Column(Enum(CheckInVia), nullable=False, default=CheckInVia.gate)
    # When the guest was admitted: the device's clock for a scan made offline.
    checked_in_at = Column(TZAwareDateTime(timezone=True), nullable=False)
    scanned_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # From the device, so a retried scan admits once.
    client_ref = Column(String(64), nullable=True, unique=True)
    # The kiosk that made it, when one did: "this isn't me" may undo only its own.
    kiosk_device_id = Column(UUID(as_uuid=True), ForeignKey("kiosk_devices.id", ondelete="SET NULL"), nullable=True)
    # Batch 21 (owner, 11 Dec): times an organiser let this guest in again
    # after they were already in (check_in_reentries), kept here so the log's
    # row says `again` with no second read.
    reentry_count = Column(Integer, nullable=False, default=0, server_default=sa.text("0"))
    last_reentry_at = Column(TZAwareDateTime(timezone=True), nullable=True)

    registration = relationship("EventRegistrationsLink")
    door = relationship("Doors")
    by = relationship("Users")

    __table_args__ = (
        # An event's check-ins, in time order (made by add_doors_check_ins).
        sa.Index("ix_check_ins_event_checked_in_at", "event_id", "checked_in_at"),
    )


class GateDevices(AbstractSQLModel):
    """A phone (or browser) with the event's door console open (batch 13,
    club F2.x "door mode on 3 phones"). One row per event and device, its
    `last_seen_at` moved by the gate's own requests (checkins/devices.py) at
    most every TOUCH_SECONDS. The device is the console's X-Gate-Device
    header, else a hash of who is asking and their browser."""

    __tablename__ = "gate_devices"

    id = Column(sa.BigInteger, primary_key=True, autoincrement=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE", name="fk_gate_devices_event"), nullable=False)
    device_key = Column(String(64), nullable=False)
    #: gate:door:{id} or gate:user:{id} (gate_auth.actor_key).
    actor_key = Column(String(80), nullable=False)
    name = Column(String(80), nullable=True)
    #: "app" (the phone app, X-App-Version), else "web".
    kind = Column(String(8), nullable=False, default="web", server_default="web")
    first_seen_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))
    last_seen_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))

    __table_args__ = (
        sa.UniqueConstraint("event_id", "device_key", name="uq_gate_devices_event_device"),
        sa.Index("ix_gate_devices_event_seen", "event_id", "last_seen_at"),
    )


class DoorTestScans(AbstractSQLModel):
    """A scan made with the door console in test mode (batch 14, owner
    decision 10 Dec): the team trying the scanner. It never admits anyone:
    nothing is written to check_ins or the registration, and no figure
    counts it. One row per event and client_ref, so a retried test scan is
    recorded once. `outcome` is what a real scan would have answered."""

    __tablename__ = "door_test_scans"

    id = Column(sa.BigInteger, primary_key=True, autoincrement=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE", name="fk_door_test_scans_event"), nullable=False)
    registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="SET NULL", name="fk_door_test_scans_registration"), nullable=True)
    door_id = Column(UUID(as_uuid=True), ForeignKey("doors.id", ondelete="SET NULL", name="fk_door_test_scans_door"), nullable=True)
    door_label = Column(String(40), nullable=True)
    outcome = Column(String(24), nullable=False)
    via = Column(String(16), nullable=False, default="gate", server_default="gate")
    scanned_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL", name="fk_door_test_scans_user"), nullable=True)
    client_ref = Column(String(64), nullable=False)
    scanned_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))

    __table_args__ = (
        sa.UniqueConstraint("event_id", "client_ref", name="uq_door_test_scans_event_ref"),
        sa.Index("ix_door_test_scans_event_at", "event_id", "created_at"),
    )


class CheckInReentries(AbstractSQLModel):
    """A guest already in, let in again by an organiser (batch 21, owner
    decision 11 Dec). A volunteer or a gate link only ever sees "Already
    in"; the club's owner, an admin or editor member, a co-host or a
    platform admin may "Let in again". One row per re-entry: who, when,
    which door. Goes with the check-in (an undone check-in takes its
    re-entries with it). One row per event and client_ref, so a retried
    "let in again" (the offline queue's included) is recorded once."""

    __tablename__ = "check_in_reentries"

    id = Column(sa.BigInteger, primary_key=True, autoincrement=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE", name="fk_check_in_reentries_event"), nullable=False)
    check_in_id = Column(UUID(as_uuid=True), ForeignKey("check_ins.id", ondelete="CASCADE", name="fk_check_in_reentries_check_in"), nullable=False)
    registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="CASCADE", name="fk_check_in_reentries_registration"), nullable=False)
    door_id = Column(UUID(as_uuid=True), ForeignKey("doors.id", ondelete="SET NULL", name="fk_check_in_reentries_door"), nullable=True)
    door_label = Column(String(40), nullable=True)
    let_in_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL", name="fk_check_in_reentries_user"), nullable=True)
    via = Column(String(16), nullable=False, default="gate", server_default="gate")
    client_ref = Column(String(64), nullable=False)
    let_in_at = Column(TZAwareDateTime(timezone=True), nullable=False)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))

    __table_args__ = (
        sa.UniqueConstraint("event_id", "client_ref", name="uq_check_in_reentries_event_ref"),
        sa.Index("ix_check_in_reentries_event_at", "event_id", "let_in_at"),
        sa.Index("ix_check_in_reentries_check_in", "check_in_id"),
    )
