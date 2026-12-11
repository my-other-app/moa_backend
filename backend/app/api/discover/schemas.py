"""What the public discover site reads. The website is built against these
exact names: add fields, never rename them."""
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.api.agenda.schemas import AgendaItemOut
from app.api.cohosts.schemas import CohostRefUrl
from app.api.event_partners.schemas import PagePartner
from app.api.interests.schemas import TopicRef
from app.api.threads.schemas import ThreadOut


class Where(BaseModel):
    city: Optional[str] = None
    region: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    source: Literal["browser", "ip", "none"] = "none"


class CategoryRef(BaseModel):
    id: int
    name: str


class EventClub(BaseModel):
    id: int
    name: str
    slug: str
    logo: Optional[str] = None
    #: The public "Verified" tag an admin gives (batch 5); not "approved".
    verified: bool = False


class CityRef(BaseModel):
    """The city an event is in (app/core/cities.py). `known`: the site has a
    city page for it (/events/in/{slug}); a city the club typed outside the
    list has none."""
    slug: str
    name: str
    state: Optional[str] = None
    known: bool = True


class EventCard(BaseModel):
    id: int
    name: str
    slug: str
    poster: Optional[str] = None
    starts_at: str
    ends_at: str
    location_name: Optional[str] = None
    city: Optional[CityRef] = None
    is_online: bool
    lat: Optional[float] = None
    lng: Optional[float] = None
    distance_km: Optional[float] = None
    has_fee: bool
    fee: Optional[float] = None
    #: Batch 13 (website W2.1, "From ₹299"): the lowest price of the ticket
    #: types on sale (not hidden, not past their sales end), in rupees and in
    #: paise; with no ticket types, the event's fee. Null for a free event.
    fee_from: Optional[float] = None
    fee_from_paise: Optional[int] = None
    #: The types on sale have more than one price: show "From".
    has_multiple_prices: bool = False
    category: Optional[CategoryRef] = None
    club: Optional[EventClub] = None
    going: int
    #: On an event that reviews registrations (`requires_approval`), how
    #: many applied: every registration ever made for it, whatever became
    #: of it, so it never drops ("108 applied"). Null on any other event.
    applied_count: Optional[int] = None
    capacity: Optional[int] = None
    #: "full": nothing left as the ticket picker counts it (holds count).
    status: Literal["upcoming", "closing_soon", "full", "live", "ended"]
    #: The club confirms each place (docs/APPROVALS.md), and its "High
    #: demand" label is on: a chip, never a number.
    requires_approval: bool = False
    high_demand: bool = False
    url: str
    # The description as one line of plain text, at most 200 characters (cut
    # at a word, with an ellipsis): enough for a feed without the event page.
    summary: Optional[str] = None
    # When the event was made, first published (batch 6: sort=newest and
    # event alerts order by this) and last changed, ISO 8601.
    created_at: Optional[str] = None
    published_at: Optional[str] = None
    updated_at: Optional[str] = None
    # The distinct topics of the event's interests, in topic order.
    topics: list[TopicRef] = []
    #: The clubs co-hosting it, in the order they accepted; `club` is the
    #: host (app/api/cohosts, docs/COHOSTS.md).
    cohosts: list[CohostRefUrl] = []


class ClubCard(BaseModel):
    id: int
    name: str
    slug: str
    logo: Optional[str] = None
    cover: Optional[str] = None
    tagline: Optional[str] = None
    location_name: Optional[str] = None
    #: The public "Verified" tag an admin gives (batch 5).
    verified: bool = False
    followers: int
    upcoming_events: int
    interests: list[str]
    distance_km: Optional[float] = None
    website_url: Optional[str] = None
    # The distinct topics of all the club's interests, in topic order.
    topics: list[TopicRef] = []
    #: Batch 22 (app D5), on /discover/clubs: "At CET" (the reader's college's
    #: club) or "Around Kochi" (the list's place); `group_kind` college / around.
    group: Optional[str] = None
    group_kind: Optional[Literal["college", "around"]] = None
    #: Batch 23: the signed-in reader follows this club (null signed out).
    is_following: Optional[bool] = None


class CategoryCount(BaseModel):
    id: int
    name: str
    icon: Optional[str] = None
    upcoming: int


class SearchCategory(BaseModel):
    id: int
    name: str
    upcoming: int


class SearchTopic(BaseModel):
    """A topic beside the search, with its upcoming events (as /interests/topics counts them)."""
    id: int
    slug: str
    name: str
    color: Optional[str] = None
    upcoming: int


class InterestCount(BaseModel):
    id: int
    name: str
    clubs: int


class Stats(BaseModel):
    upcoming_events: int
    clubs: int
    # Places events were held, a venue within 25 km of another counted as the
    # same city (stats.py); events with no point on the map are not counted.
    cities: int
    #: Batch 19: upcoming public online events (the home page's "Online" chip).
    online_upcoming: Optional[int] = None


class Home(BaseModel):
    where: Where
    near: list[EventCard]
    this_week: list[EventCard]
    online: list[EventCard]
    popular: list[EventCard]
    categories: list[CategoryCount]
    # With a place: the clubs within 50 km, nearest first; with none that
    # near, or no place, the most followed, with no distance. A club in
    # here with a distance is near.
    clubs: list[ClubCard]
    # With a place: the nearest clubs further than 50 km, nearest first, each
    # with its distance; empty without a place.
    clubs_more: list[ClubCard] = []
    threads: list[ThreadOut]
    stats: Stats


class RelaxCount(BaseModel):
    #: q, when, category, topic, type, price or radius (anywhere); batch 25:
    #: when_month (any date this month) and interest_to_topic (the interest
    #: widened to its topic, `topic_id`).
    drop: str
    total: int
    total_capped: bool = False
    topic_id: Optional[int] = None


class PlaceCount(BaseModel):
    slug: str
    name: str
    state: str
    lat: float
    lng: float
    radius_km: float
    upcoming: int
    upcoming_capped: bool = False


class PlaceCounts(BaseModel):
    """Batch 22 (app D2): the place sheet's cities with what is on near each."""
    places: list[PlaceCount]
    online: int
    online_capped: bool = False
    #: Batch 25: every upcoming event, anywhere (capped at 1,000).
    everywhere: int = 0
    everywhere_capped: bool = False


class EventSearch(BaseModel):
    items: list[EventCard]
    # Exact up to 1,000; past that 1,000 with total_capped ("1,000+"), and
    # the pages go on: load more until a page comes back short.
    total: int
    total_capped: bool = False
    offset: int
    limit: int
    where: Where
    categories: list[SearchCategory]
    # Every topic, in topic order, whether anything is on in it or not.
    topics: list[SearchTopic] = []
    # Pass as `after` for the next page (offset stops at 1,000); null on the last page.
    next_cursor: Optional[str] = None
    #: The order used: the one asked for, or what it fell back to (relevance
    #: without words and distance without a place are date). Null from the
    #: search engine's answers, which keep the order asked for.
    sort: Optional[str] = None
    #: The numbered pager (batch 5): this page's number (null on a cursor
    #: page), how many pages (capped at `max_page`, `pages_capped` then, or
    #: when the total is capped), and the deepest page a number reaches.
    page: Optional[int] = None
    pages: int = 0
    pages_capped: bool = False
    max_page: int = 0
    #: Batch 22 (app D3): on a first page that found nothing, what taking each
    #: filter that is on off would find. Null otherwise.
    relax: Optional[list[RelaxCount]] = None


class ClubEvents(BaseModel):
    """A club's events, a page at a time (past: newest first; upcoming: soonest first)."""
    items: list[EventCard]
    total: int
    offset: int
    limit: int


class CalendarMonth(BaseModel):
    """How many public events touch each day of a month ("YYYY-MM-DD", days
    in India); days with none are left out."""
    month: str
    days: dict[str, int]


class ClubSearch(BaseModel):
    items: list[ClubCard]
    # As EventSearch's.
    total: int
    total_capped: bool = False
    offset: int
    limit: int
    where: Where
    interests: list[InterestCount]
    next_cursor: Optional[str] = None


class Socials(BaseModel):
    instagram: Optional[str] = None
    linkedin: Optional[str] = None
    youtube: Optional[str] = None
    website: Optional[str] = None


class ClubDetail(ClubCard):
    about: Optional[str] = None
    contact_email: Optional[str] = None
    socials: Socials
    events_held: int
    # Whether to offer "Get updates from <club> on WhatsApp": the club can
    # broadcast from its own number (club_whatsapp.consent.offered).
    whatsapp_updates: bool = False


class TeamLinks(BaseModel):
    instagram: Optional[str] = None
    linkedin: Optional[str] = None
    x: Optional[str] = None
    website: Optional[str] = None


class TeamMember(BaseModel):
    name: str
    role: Optional[str] = None
    photo: Optional[str] = None
    links: TeamLinks


class Partner(BaseModel):
    name: str
    role: Optional[str] = None
    logo: Optional[str] = None


class ClubPage(BaseModel):
    club: ClubDetail
    upcoming: list[EventCard]
    past: list[EventCard]
    threads: list[ThreadOut]
    team: list[TeamMember]
    partners: list[Partner]


class EventContact(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None


class Rescheduled(BaseModel):
    model_config = {"populate_by_name": True}

    from_: str = Field(..., alias="from")
    at: Optional[str] = None


class RecapWinner(BaseModel):
    place: int
    #: First name and last initial ("Ananya R.").
    name: str
    team: Optional[str] = None


class EventRecap(BaseModel):
    attended_count: int
    #: Complete competition submissions; null when the event has no competition.
    demos_count: Optional[int] = None
    rating_avg: Optional[float] = None
    rating_count: int = 0
    winners: list[RecapWinner] = []
    #: Pictures from the club's own public posts around the event.
    photos: list[str] = []


class PageEvent(BaseModel):
    """The event itself. Never the online joining link: that goes to those registered."""
    id: int
    slug: str
    name: str
    about: Optional[str] = None
    poster: Optional[str] = None
    poster_thumb: Optional[str] = None
    #: The link-preview picture: the poster made 1200 x 630 for social posting
    #: (app/api/social); null until it is made (when the event is published).
    share_image_url: Optional[str] = None
    starts_at: str
    ends_at: str
    duration_hours: Optional[float] = None
    timezone: str
    is_online: bool
    #: Batch 17: "Google Meet", "Zoom", "Microsoft Teams" or "YouTube", from
    #: the joining link's host (app/api/events/online.py); null otherwise.
    online_platform: Optional[str] = None
    location_name: Optional[str] = None
    location_link: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    city: Optional[CityRef] = None
    #: The venue's street address and getting-there note, under the map (batch 5); null online.
    venue_address: Optional[str] = None
    venue_notes: Optional[str] = None
    #: Batch 25: which way in ("Gate 2"), set by the club; null online or unset.
    entry_point: Optional[str] = None
    #: Moved to a new date after publishing (batch 5): {"from": the first
    #: date, "at": when it moved}; null otherwise.
    rescheduled: Optional[Rescheduled] = None
    has_fee: bool
    fee: Optional[float] = None
    has_prize: bool
    prize_amount: Optional[float] = None
    capacity: Optional[int] = None
    going: int
    #: As EventCard's: how many applied, on an event that reviews registrations; else null.
    applied_count: Optional[int] = None
    #: What is left as the ticket picker counts it (holds count; a paid
    #: event's cap counts paid tickets). Null: no cap.
    seats_left: Optional[int] = None
    reg_opens_at: Optional[str] = None
    reg_closes_at: Optional[str] = None
    #: "cancelled": the club called it off (app/api/club_ops); `cancellation` says why and when.
    status: Literal["upcoming", "closing_soon", "full", "live", "ended", "cancelled"]
    registration_open: bool
    #: The club confirms each registration: the form makes a request (docs/APPROVALS.md).
    requires_approval: bool = False
    #: The club's "High demand" label is on: a chip, never a number.
    high_demand: bool = False
    #: Batch 15, the "Needs approval" card (app/api/events/register_card.py):
    #: when applicants hear back (ISO; null: none set), the most on a team
    #: (the enabled competition's; null: no teams), and how many questions an
    #: applicant sees at the start (conditional ones left out).
    decide_by: Optional[str] = None
    team_max: Optional[int] = None
    questions_count: int = 0
    cancellation: Optional[dict] = None
    #: Batch 25 (W10.07): once the event has ended, what the public may see of
    #: it (app/api/discover/recap.py); null before, and when cancelled.
    recap: Optional[EventRecap] = None
    category: Optional[CategoryRef] = None
    interests: list[str]
    topics: list[TopicRef] = []
    guidelines: Optional[str] = None
    contact: EventContact
    url: str
    summary: Optional[str] = None
    created_at: Optional[str] = None
    published_at: Optional[str] = None
    updated_at: Optional[str] = None


class PageClub(BaseModel):
    id: int
    name: str
    slug: str
    logo: Optional[str] = None
    tagline: Optional[str] = None
    followers: int
    #: The public "Verified" tag an admin gives (batch 5).
    verified: bool = False
    location_name: Optional[str] = None
    #: The organiser card (batch 5): public events run or coming; held in the
    #: last 12 months, and that over 12 ("runs about one event a month").
    events_count: int = 0
    events_last_year: int = 0
    events_per_month: float = 0.0
    #: "Message the club": {kind: "mailbox" | "email", address}, or null. Follow
    #: is POST /clubs/follow/{id} (unfollow: /clubs/unfollow/{id}); whether the
    #: reader follows is on GET /discover/events/{ref}/viewer.
    message: Optional[dict] = None
    # As ClubDetail's: the registration form offers the club's updates on WhatsApp.
    whatsapp_updates: bool = False


class Speaker(BaseModel):
    id: int
    name: str
    designation: Optional[str] = None
    photo: Optional[str] = None
    bio: Optional[str] = None
    link: Optional[str] = None
    # The speaker's page (/speakers/{slug}); null when their profile is hidden.
    profile_slug: Optional[str] = None
    talk_title: Optional[str] = None


class PageAgenda(BaseModel):
    timezone: str
    items: list[AgendaItemOut]


class FaqItem(BaseModel):
    id: int
    question: str
    answer: str


class EventPage(BaseModel):
    event: PageEvent
    club: PageClub
    speakers: list[Speaker]
    agenda: PageAgenda
    #: The club's questions and answers, in order, at most 30 (batch 5).
    faq: list[FaqItem] = []
    team: list[TeamMember]
    # The event's own organisers when it names them, else the club's team.
    team_source: Literal["event", "club", "none"]
    # The event's own sponsors and partners, each in its order (docs/EVENT_PARTNERS.md).
    sponsors: list[PagePartner] = []
    partners: list[PagePartner] = []
    #: The clubs co-hosting it, beside `club` (the host), in the order they
    #: accepted (app/api/cohosts, docs/COHOSTS.md).
    cohosts: list[CohostRefUrl] = []
    more_from_club: list[EventCard]
    similar: list[EventCard]
    #: The event's quest: {"enabled", "can_take_part": null} -- the page is the
    #: same for everyone; ask GET /events/{id}/quest when enabled (app/api/quests).
    quest: Optional[dict] = None


class SitemapEntry(BaseModel):
    slug: str
    updated_at: str


class Sitemap(BaseModel):
    events: list[SitemapEntry]
    clubs: list[SitemapEntry]


class SitemapPageRef(BaseModel):
    """One page of the paged sitemap: GET /discover/sitemap/{kind}/{page}."""
    kind: Literal["events", "clubs"]
    page: int
    entries: int
    # The newest change on the page, for the sitemap index's <lastmod>.
    updated_at: Optional[str] = None


class SitemapIndex(BaseModel):
    """Every page of the sitemap, events then clubs, each at most page_size entries."""
    page_size: int
    pages: list[SitemapPageRef]


class SitemapPage(BaseModel):
    kind: Literal["events", "clubs"]
    page: int
    pages: int
    items: list[SitemapEntry]


class BackfillCounts(BaseModel):
    checked: int
    resolved: int


class BackfillResult(BaseModel):
    events: BackfillCounts
    clubs: BackfillCounts


class GeocodeCounts(BaseModel):
    # Rows whose words the geocoder has answered for (from its cache or just now).
    checked: int
    # Of those, the rows that got a point.
    geocoded: int
    not_found: int


class GeocodeBackfillResult(BaseModel):
    """What one run of the venue geocoder's backfill did."""
    # False when GEOCODER_ENABLED is off: then nothing was done.
    enabled: bool
    events: GeocodeCounts
    clubs: GeocodeCounts
    # Requests sent to the geocoder in this run (one a second).
    requests: int
    # Rows left without an answer: the request budget ran out, the geocoder
    # paused or did not answer. Run it again for them.
    remaining: int


class ClubPlaceFixes(BaseModel):
    """How many clubs' stored places disagreed with their rows and were put right."""
    clubs: int


class CounterFixes(BaseModel):
    """How many counters had to be recounted: events' going counts, clubs'
    follower counts, posts' likes, comments and views, poll options' votes,
    live questions' votes."""
    events: int
    clubs: int
    posts: int = 0
    poll_options: int = 0
    questions: int = 0


class FromYourCollege(BaseModel):
    count: int
    org_id: int
    org_name: str


class EventViewer(BaseModel):
    """GET /discover/events/{ref}/viewer (batch 5)."""
    signed_in: bool
    #: Confirmed guests whose profile names the reader's college, the reader
    #: left out; null signed out or with no college on the profile.
    from_your_college: Optional[FromYourCollege] = None
    #: Whether the reader follows the hosting club (null signed out).
    following_club: Optional[bool] = None
    #: Batch 25: the reader's own certificate page for this event, once issued
    #: and not revoked; null otherwise (and signed out).
    certificate_url: Optional[str] = None
