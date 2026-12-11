from typing import Optional
from uuid import UUID

from pydantic import BaseModel

from app.api.approvals.schemas import PlacesFigures, RequestStats


# --- the shape of the door -------------------------------------------------


class ArrivalBucket(BaseModel):
    starts_at: str
    admits: int
    cumulative: int


class DoorFigures(BaseModel):
    door_id: Optional[UUID]
    name: str
    kind: str
    admits: int
    share_pct: float
    last_admit_at: Optional[str]
    peak_admits: int
    #: Batch 20 (club F5.2): let in by hand at the desk (no ticket scanned). Absent from reports frozen before it.
    lost_tickets: Optional[int] = None
    #: Batch 21: guests let in again here by an organiser. Absent from reports frozen before it.
    re_entries: Optional[int] = None
    #: Batch 21: who admitted people here, [{id, name, admits}], most first (the owner included). Absent from older reports.
    scanners: Optional[list[dict]] = None


class TypeFigures(BaseModel):
    role: str
    label: str
    color: str
    registered: int
    checked_in: int


class DeliveryFigures(BaseModel):
    channel: str
    sent: int
    failed: int
    skipped: int
    pending: int


class ViaFigures(BaseModel):
    via: str
    label: str
    admits: int


class CardFigures(BaseModel):
    printed: int
    failed: int
    holders: int


class Timing(BaseModel):
    #: Batch 20 (club F5.2): when an automatic door opened; none for a door opened by hand.
    door_opened_at: Optional[str] = None
    first_admit_at: Optional[str]
    last_admit_at: Optional[str]
    peak_starts_at: Optional[str]
    peak_admits: int
    half_house_at: Optional[str]
    half_house_minutes: Optional[int]


class ContactFigures(BaseModel):
    phone: int
    email: int
    bounced: int


class EventFigures(BaseModel):
    total_admitted: int
    #: Batch 21: re-entries (an organiser's "Let in again"); absent from older reports.
    re_entries: Optional[int] = None
    arrivals: list[ArrivalBucket]
    by_door: list[DoorFigures]
    by_type: list[TypeFigures]
    deliveries: list[DeliveryFigures]
    via: list[ViaFigures]
    cards: CardFigures
    timing: Timing
    contacts: ContactFigures
    #: Batch 13 (club F5.4): admissions before the doors could open, left out
    #: of every figure above: {count, first_at, at (the latest), before (the
    #: doors' opening)}. Null on a report frozen before batch 13.
    #: Batch 14: counted from the door's test mode only (checkins/test_mode.py),
    #: `source` "test_mode"; real early admissions are admissions.
    test_scans: Optional[dict] = None


# --- the live summary ------------------------------------------------------


class RecentCheckIn(BaseModel):
    id: UUID
    name: str
    door: str
    by: Optional[str]
    via: str
    checked_in_at: str


class SourceFigures(BaseModel):
    source: str
    label: str
    registered: int
    checked_in: int


class MerchFigures(BaseModel):
    item_id: UUID
    name: str
    collected: int
    total: int


class TicketFigures(BaseModel):
    issued: int
    missing: int
    pending: int
    older_design: int
    revoked: int
    design_version: int


class AppUse(BaseModel):
    #: Guests on the list signed in to the MyOtherApp app on a phone.
    with_app: int = 0


class RetentionFigures(BaseModel):
    mode: str
    state: Optional[str]
    run_at: Optional[str]


class EventSummary(BaseModel):
    event_id: int
    status: str
    stage: Optional[str] = None  # adds "ended" (batch 3)
    status_clock: bool
    door_open: bool
    starts_at: str
    ends_at: str
    #: Batch 22 (F8.5): when it really ended (scheduled end, or the last
    #: admission after it within the door's window); null before the end.
    ended_at: Optional[str] = None
    #: Batch 25: phones with the door console open in the last 10 minutes.
    door_phones: int = 0
    timezone: str
    capacity: Optional[int]
    registered: int
    checked_in: int
    recent: list[RecentCheckIn]
    by_source: list[SourceFigures]
    merch: list[MerchFigures]
    tickets: TicketFigures
    app: AppUse = AppUse()
    #: Club O5: the event's door volunteers and how many confirmed; null when
    #: it has none.
    volunteers: Optional[dict] = None
    #: Club O5: the next reminder email waiting to go ({scheduled_at}); null
    #: when none is scheduled.
    reminder: Optional[dict] = None
    #: Batch 12 (club F1.3): {waiting}: live Q&A questions waiting for the organiser.
    qa: Optional[dict] = None
    #: Batch 13 (club F1.6): a test event, kept out of the platform's figures;
    #: `test_source` "club" | "demo" | "name_marker".
    is_test: bool = False
    test_source: Optional[str] = None
    #: Batch 13 (club F2.x, "door mode on 3 phones"): {phones, kiosks,
    #: window_seconds, last_seen_at}, the door consoles and kiosks seen lately.
    door_devices: Optional[dict] = None
    #: Batch 14: the door's test-mode scans {count, first_at, at}, left out of every figure.
    test_scans: Optional[dict] = None
    #: Registration requests waiting for the club (docs/APPROVALS.md).
    requests_pending: int = 0
    #: Every request's figure for the funnel; null for an event that never
    #: confirmed each place and has no requests (docs/APPROVALS.md §7).
    requests: Optional[RequestStats] = None
    #: The places as the ticket picker counts them.
    places: Optional[PlacesFigures] = None
    retention: RetentionFigures
    analytics: EventFigures
    from_report: bool
    generated_at: str


# --- the dashboard ---------------------------------------------------------


class EventCounts(BaseModel):
    total: int
    draft: int
    published: int
    live: int
    closed: int
    archived: int


class DashboardStats(BaseModel):
    events: EventCounts
    on_file: int
    retention_due: int
    next_retention_at: Optional[str]
    doors_open: int


class AttentionItem(BaseModel):
    kind: str
    tone: str
    title: str
    body: str
    event_id: Optional[int]


class LiveEvent(BaseModel):
    event_id: int
    name: str
    club: Optional[str]
    registered: int
    checked_in: int
    gates: list[str]
    volunteers: int
    door_open: bool
    starts_at: str
    #: Confirm each registration, and the requests beside `registered`.
    requires_approval: bool = False
    requests_total: int = 0
    requests_pending: int = 0


class ClubDashboard(BaseModel):
    stats: DashboardStats
    attention: list[AttentionItem]
    live: list[LiveEvent]
    generated_at: str


class ClubLifetime(BaseModel):
    events_run: int
    registered: int
    guests_admitted: int
    average_turnout_pct: Optional[int]
    reports_delivered: int


class PlatformDoors(ClubDashboard):
    clubs_live: int
