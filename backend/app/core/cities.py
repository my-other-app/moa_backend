"""The city an event is in, for the public site's breadcrumb (batch 5, item 1).

The same cities and the same matching as the website's src/seo/cities.js
(its city pages, /events/in/{slug}), so the crumb links to a page that
exists and lists the event:

  1. the club's own city on the event (events.city_name), when it typed one;
  2. the city the venue's words name LAST (an address runs from the room to
     the city: "…, Payyannur, Kannur 670309" is Kannur), by its name or a
     name it also goes by (Ernakulam, Cochin, Trivandrum, …);
  3. else the nearest city whose radius holds the venue's point;
  4. else none. Online events are in no city.

Pure and in memory: a few dozen patterns, so working it out per card costs
nothing next to the row it is read from. To add a city, add the row here
AND in the website's src/seo/cities.js (test_cities pins a few cases).
"""
from __future__ import annotations

import math
import re
import unicodedata
from typing import Optional

KERALA = "Kerala"

#: slug, name, other names (and big localities written instead), state, centre, radius in km.
CITIES: list[dict] = [
    dict(slug="kochi", name="Kochi", also=["Ernakulam", "Cochin", "Kakkanad", "Kalamassery", "Edappally", "Vyttila", "Aluva", "Fort Kochi"], state=KERALA, lat=9.9816, lng=76.2999, radius_km=25),
    dict(slug="thiruvananthapuram", name="Thiruvananthapuram", also=["Trivandrum", "Technopark", "Kazhakkoottam", "Kovalam"], state=KERALA, lat=8.5241, lng=76.9366, radius_km=25),
    dict(slug="kozhikode", name="Kozhikode", also=["Calicut"], state=KERALA, lat=11.2588, lng=75.7804, radius_km=25),
    dict(slug="thrissur", name="Thrissur", also=["Trichur"], state=KERALA, lat=10.5276, lng=76.2144, radius_km=25),
    dict(slug="kannur", name="Kannur", also=["Cannanore", "Payyannur", "Thalassery", "Tellicherry"], state=KERALA, lat=11.8745, lng=75.3704, radius_km=40),
    dict(slug="kottayam", name="Kottayam", also=["Pala", "Changanassery"], state=KERALA, lat=9.5916, lng=76.5222, radius_km=25),
    dict(slug="kollam", name="Kollam", also=["Quilon"], state=KERALA, lat=8.8932, lng=76.6141, radius_km=20),
    dict(slug="alappuzha", name="Alappuzha", also=["Alleppey"], state=KERALA, lat=9.4981, lng=76.3388, radius_km=15),
    dict(slug="palakkad", name="Palakkad", also=["Palghat"], state=KERALA, lat=10.7867, lng=76.6548, radius_km=25),
    dict(slug="malappuram", name="Malappuram", also=["Manjeri", "Tirur"], state=KERALA, lat=11.051, lng=76.0711, radius_km=20),
    dict(slug="bengaluru", name="Bengaluru", also=["Bangalore"], state="Karnataka", lat=12.9716, lng=77.5946, radius_km=40),
    dict(slug="chennai", name="Chennai", also=["Madras"], state="Tamil Nadu", lat=13.0827, lng=80.2707, radius_km=40),
    dict(slug="coimbatore", name="Coimbatore", also=[], state="Tamil Nadu", lat=11.0168, lng=76.9558, radius_km=25),
    dict(slug="mangaluru", name="Mangaluru", also=["Mangalore"], state="Karnataka", lat=12.9141, lng=74.856, radius_km=25),
    dict(slug="hyderabad", name="Hyderabad", also=["Secunderabad"], state="Telangana", lat=17.385, lng=78.4867, radius_km=40),
    dict(slug="mumbai", name="Mumbai", also=["Bombay", "Navi Mumbai", "Thane"], state="Maharashtra", lat=19.076, lng=72.8777, radius_km=40),
    dict(slug="pune", name="Pune", also=[], state="Maharashtra", lat=18.5204, lng=73.8567, radius_km=30),
    dict(slug="delhi", name="Delhi", also=["New Delhi", "Delhi NCR", "Gurugram", "Gurgaon", "Noida"], state="Delhi", lat=28.6139, lng=77.209, radius_km=40),
]

_PATTERNS = [
    (c, re.compile(r"(?<![^\W_])(?:" + "|".join(re.escape(n) for n in [c["name"], *c["also"]]) + r")(?![^\W_])", re.IGNORECASE))
    for c in CITIES
]


def slugify(name: Optional[str]) -> str:
    """"Navi Mumbai" → "navi-mumbai" (as the site's slugify)."""
    text = unicodedata.normalize("NFKD", str(name or "")).lower()
    return re.sub(r"^-+|-+$", "", re.sub(r"[^a-z0-9]+", "-", text))


_BY_ANY_NAME = {slugify(n): c for c in CITIES for n in [c["name"], *c["also"]]}


def _out(c: dict) -> dict:
    return {"slug": c["slug"], "name": c["name"], "state": c["state"], "known": True}


def in_text(text: Optional[str]) -> Optional[dict]:
    """The listed city the words name last, or None."""
    if not isinstance(text, str) or not text.strip():
        return None
    best, at = None, -1
    for city, pattern in _PATTERNS:
        for m in pattern.finditer(text):
            if m.start() > at:
                best, at = city, m.start()
    return best


def _km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    rad = math.pi / 180
    h = math.sin((lat2 - lat1) * rad / 2) ** 2 + math.cos(lat1 * rad) * math.cos(lat2 * rad) * math.sin((lng2 - lng1) * rad / 2) ** 2
    return 2 * 6371 * math.asin(min(1.0, math.sqrt(h)))


def near(lat: Optional[float], lng: Optional[float]) -> Optional[dict]:
    """The nearest listed city whose radius holds the point, or None."""
    if lat is None or lng is None or not (math.isfinite(lat) and math.isfinite(lng)) or (lat == 0 and lng == 0):
        return None
    best, best_km = None, math.inf
    for c in CITIES:
        km = _km(lat, lng, c["lat"], c["lng"])
        if km <= c["radius_km"] and km < best_km:
            best, best_km = c, km
    return best


def of(*, is_online=False, city=None, location_name=None, venue_address=None, lat=None, lng=None) -> Optional[dict]:
    """{slug, name, state, known} or None. `known`: one of the site's city
    pages (a typed city outside the list still shows, with no page to link)."""
    if is_online:
        return None
    if city and str(city).strip():
        typed = str(city).strip()
        hit = _BY_ANY_NAME.get(slugify(typed)) or in_text(typed)
        return _out(hit) if hit else {"slug": slugify(typed), "name": typed, "state": None, "known": False}
    hit = in_text(venue_address) or in_text(location_name) or near(lat, lng)
    return _out(hit) if hit else None


def of_event(e) -> Optional[dict]:
    """The city of an Events row (or anything with its attributes)."""
    return of(
        is_online=bool(getattr(e, "is_online", False)), city=getattr(e, "city_name", None),
        location_name=getattr(e, "location_name", None), venue_address=getattr(e, "venue_address", None),
        lat=getattr(e, "lat", None), lng=getattr(e, "lng", None),
    )
