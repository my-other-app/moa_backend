"""'Already a lead' (D9, mail) and 'Already an organisation' (D35, leads), batch 6.

A thread's sender matches a lead by a contact with the same address (the
lower(email) index of lead_contacts) or by its organisation's mail domain
(ix_leads_email_domain; free mail services never match). A lead matches an
organisation by the same name key (lower name, ix on organisations name) or
by the domain of the organisation's contact address or website. Each answer is a few
rows from indexed lookups, newest first, merged leads left out.
"""
from __future__ import annotations

from email.utils import parseaddr
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import select

from app.response import CustomHTTPException

LIMIT = 5


def _address(raw: Optional[str]) -> Optional[str]:
    addr = parseaddr(raw or "")[1].strip().lower()
    return addr if "@" in addr else None


async def leads_for(session, email: Optional[str]) -> dict:
    from app.api.leads import service as leads
    from app.api.leads.models import LeadContacts, Leads

    domain = leads.domain_of(email)
    found: dict[int, tuple] = {}
    if email:
        rows = (await session.scalars(
            select(Leads).join(LeadContacts, LeadContacts.lead_id == Leads.id)
            .where(sa.func.lower(LeadContacts.email) == email, LeadContacts.email.isnot(None), Leads.merged_into_id.is_(None))
            .order_by(Leads.updated_at.desc()).limit(LIMIT)
        )).all()
        for lead in rows:
            found.setdefault(lead.id, (lead, "contact"))
    if domain and len(found) < LIMIT:
        rows = (await session.scalars(
            select(Leads).where(Leads.email_domain == domain, Leads.merged_into_id.is_(None))
            .order_by(Leads.updated_at.desc()).limit(LIMIT)
        )).all()
        for lead in rows:
            found.setdefault(lead.id, (lead, "domain"))
    picked = list(found.values())[:LIMIT]
    # Batch 21 (admin N3): whose lead it is and when they last talked, one keyed read of the owners.
    from app.api.users.models import Users

    owner_ids = {lead.owner_id for lead, _ in picked if lead.owner_id}
    owners = dict((await session.execute(select(Users.id, Users.full_name).where(Users.id.in_(owner_ids)))).all()) if owner_ids else {}
    items = [{**leads.match_out([lead])[0], "via": via, "owner_name": owners.get(lead.owner_id), "last_contact_at": lead.last_activity_at}
             for lead, via in picked]
    return {"email": email, "domain": domain, "leads": items}


async def from_orgs(session, threads) -> dict:
    """Batch 21 (admin N3): {thread id: "Nimbus Cloud" | None}: the
    organisation a thread's sender writes from, as a lead knows it: a lead
    contact with their address, else a lead with their mail domain (free
    mail never matches). Two keyed reads for the page."""
    from app.api.leads import service as leads
    from app.api.leads.models import LeadContacts, Leads

    sender = {}
    for t in threads:
        first = next((p for p in (t.participants or []) if isinstance(p, str) and "@" in p), None)
        if first:
            sender[t.id] = first.strip().lower()
    if not sender:
        return {}
    by_email = dict((await session.execute(
        select(sa.func.lower(LeadContacts.email), Leads.name).join(Leads, Leads.id == LeadContacts.lead_id)
        .where(sa.func.lower(LeadContacts.email).in_(set(sender.values())), Leads.merged_into_id.is_(None))
    )).all())
    domains = {d for d in (leads.domain_of(a) for a in sender.values()) if d}
    by_domain = {}
    if domains:
        for d, n in (await session.execute(
            select(Leads.email_domain, Leads.name).where(Leads.email_domain.in_(domains), Leads.merged_into_id.is_(None)).order_by(Leads.updated_at)
        )).all():
            by_domain[d] = n  # the most recently updated wins
    return {tid: by_email.get(a) or by_domain.get(leads.domain_of(a)) for tid, a in sender.items()}


async def for_thread(session, thread_id: int) -> dict:
    from app.api.platform_mail.models import PlatformMailMessages, PlatformMailThreads

    thread = await session.get(PlatformMailThreads, thread_id)
    if thread is None:
        raise CustomHTTPException(404, message="There's no such mail thread.", error_code="THREAD_NOT_FOUND")
    # The sender: the newest message that came in (ix (thread_id, id) order), else the thread's last sender.
    sender = await session.scalar(
        select(PlatformMailMessages.from_address).where(PlatformMailMessages.thread_id == thread_id, PlatformMailMessages.direction == "in")
        .order_by(PlatformMailMessages.id.desc()).limit(1)
    )
    return {"thread_id": thread_id, **await leads_for(session, _address(sender or thread.last_from))}


async def orgs_for_lead(session, lead) -> list[dict]:
    """D35: organisations a lead may already be. Candidates by the lead's
    name key on ix_organizations_search_trgm (at most 50), kept when the
    name key is the same, or when the organisation's address or website
    has the lead's mail domain ("via")."""
    from app.api.leads import service as leads
    from app.api.orgs.models import Organizations as O

    from app.api.admin_console.search import _like
    from app.api.search import text as stext

    key = leads.key_of(lead.name)
    folded = await stext.normalise_org(session, lead.name)
    if len(key) < 3 or len(folded) < 3:
        return []
    # The name, folded as the organisations' search_text is, on its trigram index; exact matching below.
    rows = (await session.scalars(
        select(O).where(O.is_deleted == False, O.search_text.like(_like(folded), escape="\\"))  # noqa: E712
        .order_by(O.id).limit(50)
    )).all()
    out = []
    for o in rows:
        via = "domain" if lead.email_domain and (leads.domain_of(o.email) == lead.email_domain or leads.domain_of(o.website) == lead.email_domain) \
            else ("name" if leads.key_of(o.name) == key else None)
        if via:
            out.append({"id": o.id, "name": o.name, "type": o.type.value if hasattr(o.type, "value") else o.type,
                        "is_blocked": bool(o.is_blocked), "via": via})
    return out[:LIMIT]
