"""Club application checks (G8; CL1's Checks column, C1's Checks + Similar club).

For up to MAX_IDS clubs in one statement (no per-club round trips):
- email_confirmed: the club account's address was confirmed (users.email_verified_at);
- known_organisation: the club names an organisation that is verified and not blocked;
- web_address_free: its address (slug) is well formed, not one the platform
  keeps, and no other club's old address (slug_aliases) points elsewhere;
- similar_name: the closest other clubs by trigram similarity of the name
  (`%` on ix_clubs_name_trgm, threshold SIMILAR_AT), at most SIMILAR_MAX.
  "Clear" when none is found. Batch 8: each with its organisation and
  follower count.

Batch 8 also gives `email_confirmed_at` and the organisation's short name
and city (its own, else initials of its name; `short_name_set` says which).

`all_clear` is true when every check passes: CL1's bulk approve is offered
only then.
"""
from __future__ import annotations

import sqlalchemy as sa

MAX_IDS = 50
SIMILAR_AT = 0.5
SIMILAR_MAX = 3

_SQL = """
SELECT c.id, c.name, c.slug, c.org_id, c.application_reason, c.application_team,
       u.email_verified_at IS NOT NULL AS email_confirmed, u.email_verified_at AS email_confirmed_at,
       (o.id IS NOT NULL AND o.is_verified AND NOT o.is_blocked AND NOT o.is_deleted) AS known_org,
       o.name AS org_name, o.short_name AS org_short_name, o.city AS org_city,
       EXISTS (SELECT 1 FROM slug_aliases a WHERE a.kind = 'club' AND a.slug = c.slug AND a.target_id <> c.id) AS slug_aliased,
       (SELECT coalesce(json_agg(json_build_object('id', s.id, 'name', s.name, 'slug', s.slug, 'is_verified', s.is_verified,
                                                   'similarity', round(s.sim::numeric, 2),
                                                   'followers_count', s.follower_count,
                                                   'organisation', CASE WHEN s.org_id IS NULL THEN NULL ELSE
                                                     json_build_object('id', s.org_id, 'name', s.org_name) END)
                                 ORDER BY s.sim DESC), '[]'::json)
          FROM (SELECT o2.id, o2.name, o2.slug, o2.is_verified, o2.follower_count, o2.org_id, org2.name AS org_name,
                       similarity(o2.name, c.name) AS sim
                  FROM clubs o2
                  LEFT JOIN organizations org2 ON org2.id = o2.org_id
                 WHERE NOT o2.is_deleted AND o2.id <> c.id AND o2.name % c.name
                 ORDER BY sim DESC LIMIT :similar_max) s) AS similar
FROM clubs c
LEFT JOIN users u ON u.id = c.user_id
LEFT JOIN organizations o ON o.id = c.org_id
WHERE c.id = ANY(:ids)
"""


def initials(name: str | None) -> str | None:
    """"College of Engineering Trivandrum" -> "CET": the capitalised words'
    first letters, when an organisation has no short name of its own."""
    words = [w for w in (name or "").replace("-", " ").split() if w[:1].isupper()]
    if len(words) < 2:
        return None
    return "".join(w[0] for w in words)[:10]


def _slug_ok(slug: str) -> bool:
    from app.api.slugs import service as slugs

    try:
        slugs.check(slugs.CLUB, slug)
        return True
    except Exception:  # noqa: BLE001 - SLUG_INVALID / SLUG_RESERVED
        return False


async def checks(session, ids: list[int]) -> list[dict]:
    ids = sorted({int(i) for i in ids})[:MAX_IDS]
    if not ids:
        return []
    await session.execute(sa.text(f"SET LOCAL pg_trgm.similarity_threshold = {SIMILAR_AT}"))
    rows = (await session.execute(sa.text(_SQL).bindparams(sa.bindparam("ids", type_=sa.ARRAY(sa.Integer))),
                                  {"ids": ids, "similar_max": SIMILAR_MAX})).mappings().all()
    out = []
    for r in rows:
        similar = r["similar"] or []
        items = {
            "email_confirmed": bool(r["email_confirmed"]),
            "known_organisation": bool(r["known_org"]),
            "web_address_free": _slug_ok(r["slug"] or "") and not r["slug_aliased"],
            "similar_name": not similar,
        }
        out.append({
            "club_id": r["id"], "name": r["name"], "slug": r["slug"],
            "organisation": {"id": r["org_id"], "name": r["org_name"], "short_name": r["org_short_name"] or initials(r["org_name"]),
                             "short_name_set": bool(r["org_short_name"]), "city": r["org_city"]} if r["org_id"] else None,
            # Batch 8: when the owner's address was confirmed (null: not yet).
            "email_confirmed_at": r["email_confirmed_at"].isoformat() if r["email_confirmed_at"] else None,
            "checks": items, "all_clear": all(items.values()), "similar_clubs": similar,
            # D12 (batch 6): the application's own words (null for clubs that applied before).
            "application": {"why": r["application_reason"], "team": r["application_team"] or []},
        })
    order = {i: n for n, i in enumerate(ids)}
    return sorted(out, key=lambda x: order[x["club_id"]])
