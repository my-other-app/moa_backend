"""A deleted person's registrations, requests and everything else that names
them, anonymised (batch 11, owner decision 10 Dec; DPDP Act erasure).

What goes: the name (to "Deleted user"), the email address (to an address
that takes no mail, or null), the phone, the admission number, the form
answers that could identify them, their notes and typed reasons, and their
name on live questions, quiz boards, ratings and feedback.

What stays, because the club's and the platform's accounts need it: every
row and its counts, ticket ids, roles, check-in facts, certificate numbers,
amounts paid and refunded, Razorpay order, payment and refund ids, and the
feedback's answers (already anonymous to clubs). A payment stays linked to
the account row, which deletion has already scrubbed, so it no longer leads
to a name.

Form answers: an answer is kept only when it is one of a choice question's
own options (select, radio, checkbox) -- a club's breakdown by year or track
still adds up. Free text, email, phone, number, date, link and file answers,
and any answer to a question the form no longer has, are dropped.

Whose rows: the account's own, and its guest records -- guest accounts
under the same address (the ones the guest merge folds into it, retired
merge archives included). Only when the account has proven it owns the
address (users.service.merges_into), as the merge itself requires.

Idempotent: every write is "set to the scrubbed value where it is not
already", so a second run changes nothing and its counts are zero. The
caller audits and commits; `anonymise` only writes in its transaction.
"""
from __future__ import annotations

import contextlib
import logging
import secrets
from datetime import datetime, timezone

from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy import false as sa_false

from app.db.base import AbstractSQLModel

logger = logging.getLogger(__name__)

DELETED_NAME = "Deleted user"
#: What a NOT NULL email column holds once its person is gone: the reserved
#: .invalid domain takes no mail.
DELETED_EMAIL = "deleted@deleted.invalid"
DELETED_DOMAIN = "deleted.invalid"
#: Keys stripped from a payment's stored method details: the UPI address
#: and the payer's name and contact (Razorpay's ids and amounts stay).
_PAYMENT_PERSON_KEYS = ("vpa", "name", "email", "contact", "payer_name")
_CHOICE = ("select", "radio", "checkbox")


def _t(name):
    return AbstractSQLModel.metadata.tables[name]


def _now():
    return datetime.now(timezone.utc)


async def tied_guest_ids(session, user, email: str | None) -> list[int]:
    """The guest accounts under the account's (pre-deletion) address, retired
    or not, when the account proved it owns that address."""
    from app.api.users.models import UserTypes, Users
    from app.api.users.service import same_email

    kind = getattr(user.user_type, "value", user.user_type)
    # merges_into's rule, read the same for an account already deleted.
    if not (email or "").strip() or email.strip().lower().endswith("@" + DELETED_DOMAIN):
        return []
    if kind != UserTypes.app_user.value or not user.email_verified:
        return []
    rows = await session.scalars(
        select(Users.id).where(
            same_email(Users.email, email), Users.user_type == UserTypes.guest, Users.id != user.id,
        ).execution_options(include_deleted=True)
    )
    return list(rows.all())


def _kept_answers(answers, questions) -> dict | None:
    """Only the answers that are one of a choice question's options."""
    if not isinstance(answers, dict) or not answers:
        return None
    choice = {}
    for q in questions or []:
        if not isinstance(q, dict):
            continue
        kind = q.get("field_type")
        kind = getattr(kind, "value", kind)
        if kind in _CHOICE:
            opts = {str(o) for o in (q.get("options") or [])}
            for name in (q.get("key"), q.get("label")):
                if name:
                    choice[name] = opts
    out = {}
    for key, value in answers.items():
        opts = choice.get(key)
        if not opts:
            continue
        values = value if isinstance(value, list) else [value]
        if values and all(v is not None and str(v) in opts for v in values):
            out[key] = value
    return out or None


async def _scrub_answers(session, table, column: str, ids_where) -> int:
    """Each row's answers cut down to the kept ones; rows already cut are
    left alone (so a second run counts nothing)."""
    ev = _t("events")
    rows = (await session.execute(
        select(table.c.id, table.c[column], ev.c.additional_details)
        .join(ev, ev.c.id == table.c.event_id)
        .where(ids_where, table.c[column].isnot(None))
    )).all()
    changed = 0
    for row_id, answers, questions in rows:
        kept = _kept_answers(answers, questions)
        if kept == answers:
            continue
        await session.execute(update(table).where(table.c.id == row_id).values({column: kept}))
        changed += 1
    return changed


async def _set(session, table, where, values: dict, *, differs) -> int:
    """UPDATE … SET values WHERE where AND (any column still differs)."""
    result = await session.execute(update(table).where(and_(where, or_(*differs))).values(values))
    return result.rowcount or 0


def _not(col, value):
    return col.is_distinct_from(value)


async def anonymise(session, person_ids: list[int]) -> dict:
    """Anonymise every row naming these accounts (the person and their
    guest records). Counts of rows changed, by what they are."""
    ids = sorted({int(i) for i in person_ids})
    if not ids:
        return {}
    now = _now()
    counts: dict[str, int] = {}

    # Registrations (tickets), live or given back.
    r = _t("event_registrations_link")
    reg_ids = list((await session.scalars(select(r.c.id).where(r.c.user_id.in_(ids)))).all())
    counts["registrations"] = await _set(
        session, r, r.c.user_id.in_(ids),
        dict(full_name=DELETED_NAME, email=DELETED_EMAIL, phone=None, admission_no=None,
             email_bounce_reason=None, wa_bounce_reason=None, whatsapp_opt_in=False),
        differs=[_not(r.c.full_name, DELETED_NAME), _not(r.c.email, DELETED_EMAIL), r.c.phone.isnot(None),
                 r.c.admission_no.isnot(None), r.c.whatsapp_opt_in.is_(True)],
    )
    counts["registration_answers"] = await _scrub_answers(session, r, "additional_details", r.c.user_id.in_(ids))

    # Registration requests ("confirm each registration").
    q = _t("registration_requests")
    counts["requests"] = await _set(
        session, q, q.c.user_id.in_(ids),
        dict(full_name=DELETED_NAME, email=DELETED_EMAIL, phone=None, team_note=None, decline_note=None,
             decision_note=None, whatsapp_opt_in=False, club_updates_whatsapp=False, updated_at=now),
        differs=[_not(q.c.full_name, DELETED_NAME), _not(q.c.email, DELETED_EMAIL), q.c.phone.isnot(None),
                 q.c.team_note.isnot(None), q.c.decline_note.isnot(None), q.c.decision_note.isnot(None)],
    )
    counts["request_answers"] = await _scrub_answers(session, q, "answers", q.c.user_id.in_(ids))

    # Waiting lists.
    w = _t("waitlist_entries")
    counts["waitlist"] = await _set(
        session, w, w.c.user_id.in_(ids),
        # ck_waitlist_contact wants an address or a phone: the one that takes no mail.
        dict(full_name=DELETED_NAME, email=DELETED_EMAIL, phone=None, whatsapp_opt_in=False),
        differs=[_not(w.c.full_name, DELETED_NAME), _not(w.c.email, DELETED_EMAIL), w.c.phone.isnot(None)],
    )

    # Their own cancellations (name, address and the reason they typed).
    c = _t("ticket_cancellations")
    counts["cancellations"] = await _set(
        session, c, c.c.user_id.in_(ids), dict(full_name=DELETED_NAME, email=DELETED_EMAIL, reason=None),
        differs=[_not(c.c.full_name, DELETED_NAME), _not(c.c.email, DELETED_EMAIL), c.c.reason.isnot(None)],
    )

    # Agreements to an event's guidelines.
    g = _t("guideline_agreements")
    counts["guideline_agreements"] = await _set(
        session, g, g.c.user_id.in_(ids), dict(email=DELETED_EMAIL), differs=[_not(g.c.email, DELETED_EMAIL)],
    )

    # Volunteer places.
    v = _t("volunteers")
    counts["volunteers"] = await _set(
        session, v, v.c.user_id.in_(ids), dict(email=DELETED_EMAIL), differs=[_not(v.c.email, DELETED_EMAIL)],
    )

    # Event alerts: ended, and the address gone.
    a = _t("event_alerts")
    counts["event_alerts"] = await _set(
        session, a, a.c.user_id.in_(ids),
        dict(email=DELETED_EMAIL, ended_at=func.coalesce(a.c.ended_at, now), end_reason=func.coalesce(a.c.end_reason, "removed")),
        differs=[_not(a.c.email, DELETED_EMAIL), a.c.ended_at.is_(None)],
    )

    # Ratings: no longer shown by name.
    rt = _t("event_ratings_link")
    counts["ratings"] = await _set(session, rt, rt.c.user_id.in_(ids), dict(show_name=False), differs=[rt.c.show_name.is_(True)])

    # Support desk cases they raised.
    s = _t("support_cases")
    counts["support_cases"] = await _set(
        session, s, s.c.requester_user_id.in_(ids), dict(requester_name=DELETED_NAME, requester_email=None),
        differs=[_not(s.c.requester_name, DELETED_NAME), s.c.requester_email.isnot(None)],
    )

    # WhatsApp: the names on the club's conversations and broadcast lists.
    wc = _t("club_whatsapp_conversations")
    counts["whatsapp_conversations"] = await _set(
        session, wc, or_(wc.c.user_id.in_(ids), wc.c.registration_id.in_(reg_ids) if reg_ids else sa_false()),
        dict(profile_name=None, contact_name=None, username=None),
        differs=[wc.c.profile_name.isnot(None), wc.c.contact_name.isnot(None), wc.c.username.isnot(None)],
    )
    wb = _t("club_whatsapp_broadcast_recipients")
    counts["whatsapp_recipients"] = await _set(
        session, wb, or_(wb.c.user_id.in_(ids), wb.c.registration_id.in_(reg_ids) if reg_ids else sa_false()),
        dict(first_name=None), differs=[wb.c.first_name.isnot(None)],
    )

    # Payments: Razorpay's ids and amounts stay; the UPI address and any
    # payer name or contact in the method details go.
    counts["payments"] = await _scrub_payments(session, ids)

    if reg_ids:
        # Rows kept by registration.
        ac = _t("archived_contacts")
        counts["archived_contacts"] = await _set(
            session, ac, ac.c.registration_id.in_(reg_ids), dict(name=DELETED_NAME, email=None, phone=None),
            differs=[_not(ac.c.name, DELETED_NAME), ac.c.email.isnot(None), ac.c.phone.isnot(None)],
        )
        fr = _t("feedback_responses")
        counts["feedback"] = await _set(
            session, fr, fr.c.registration_id.in_(reg_ids), dict(show_name=False),
            differs=[fr.c.show_name.is_(True)],
        )
        lq = _t("live_questions")
        counts["live_questions"] = await _set(
            session, lq, lq.c.registration_id.in_(reg_ids), dict(author_name=None), differs=[lq.c.author_name.isnot(None)],
        )
        lp = _t("live_quiz_players")
        counts["quiz_players"] = await _set(
            session, lp, lp.c.registration_id.in_(reg_ids), dict(name=DELETED_NAME), differs=[_not(lp.c.name, DELETED_NAME)],
        )
        # The address each ticket or certificate mail went to.
        d, da = _t("deliveries"), _t("delivery_attempts")
        counts["delivery_addresses"] = await _set(
            session, da, da.c.delivery_id.in_(select(d.c.id).where(d.c.registration_id.in_(reg_ids))),
            dict(address=None), differs=[da.c.address.isnot(None)],
        )
        cs = _t("competition_seekers")
        counts["teammate_asks"] = (await session.execute(delete(cs).where(cs.c.registration_id.in_(reg_ids)))).rowcount or 0

    return {k: n for k, n in counts.items() if n}


#: Razorpay's webhook bodies carry the payer's address, phone and UPI id.
_WEBHOOK_SCRUB_SQL = text(
    """
    UPDATE razorpay_webhook_logs
       SET payload = (payload::jsonb
             #- '{payload,payment,entity,email}' #- '{payload,payment,entity,contact}'
             #- '{payload,payment,entity,vpa}' #- '{payload,payment,entity,upi,vpa}'
             #- '{payload,payment,entity,card,name}')::json
     WHERE (payload::jsonb #>> '{payload,payment,entity,id}') = ANY(:pids)
       AND ((payload::jsonb #> '{payload,payment,entity}') ?| array['email', 'contact', 'vpa']
            OR (payload::jsonb #> '{payload,payment,entity,upi}') ? 'vpa'
            OR (payload::jsonb #> '{payload,payment,entity,card}') ? 'name')
    """
)


async def _scrub_webhooks(session, payment_ids: list[str]) -> int:
    """The payer's details in Razorpay's stored webhook bodies for these
    payments. Ids, amounts and statuses stay. A scan of the webhook log
    (no index on the body); deletion is rare."""
    if not payment_ids:
        return 0
    result = await session.execute(_WEBHOOK_SCRUB_SQL, {"pids": payment_ids})
    return result.rowcount or 0


async def _scrub_payments(session, ids: list[int]) -> int:
    o, pl = _t("payment_orders"), _t("payment_logs")
    rows = (await session.execute(
        select(pl.c.id, pl.c.payment_details, pl.c.razorpay_payment_id).join(o, o.c.id == pl.c.order_id)
        .where(o.c.user_id.in_(ids))
    )).all()
    changed = await _scrub_webhooks(session, [r[2] for r in rows if r[2]])
    for row_id, details, _pid in rows:
        if not isinstance(details, dict):
            continue
        kept = {k: v for k, v in details.items() if k not in _PAYMENT_PERSON_KEYS}
        card = kept.get("card")
        if isinstance(card, dict) and "name" in card:
            kept["card"] = {k: v for k, v in card.items() if k != "name"}
        if kept != details:
            await session.execute(update(pl).where(pl.c.id == row_id).values(payment_details=kept))
            changed += 1
    notes = await session.execute(update(o).where(o.c.user_id.in_(ids), o.c.notes.isnot(None)).values(notes=None))
    return changed + (notes.rowcount or 0)


async def scrub_guest_accounts(session, guest_ids: list[int]) -> int:
    """The guest records themselves (or an account an admin deleted earlier,
    which kept its details): retired, and their name, address, phone,
    handle and password gone, as a self-deleted account's are."""
    from app.api.users.models import UserProfiles, Users

    changed = 0
    for g in await session.scalars(select(Users).where(Users.id.in_(guest_ids)).execution_options(include_deleted=True)):
        if (g.email or "").endswith("@" + DELETED_DOMAIN) and g.full_name == DELETED_NAME and g.phone is None:
            continue
        if not g.is_deleted:
            g.soft_delete()
        g.full_name = DELETED_NAME
        g.email = f"deleted-{g.id}-{secrets.token_hex(4)}@{DELETED_DOMAIN}"
        g.phone = None
        g.username = f"deleted_{g.id}_{secrets.token_hex(3)}"
        g.password = None
        changed += 1
    if guest_ids:
        await session.execute(
            update(UserProfiles).where(UserProfiles.user_id.in_(guest_ids))
            .values(full_name=DELETED_NAME, whatsapp=None, is_deleted=True, deleted_at=func.coalesce(UserProfiles.deleted_at, _now()))
            .execution_options(synchronize_session=False, include_deleted=True)
        )
    return changed


async def expire_own_exports(session, ids: list[int]) -> list[str]:
    """Their own "Download my data" files: expired now; the stored files'
    keys, for the caller to remove after the commit."""
    from app.api.data_exports.models import EXPIRED, DataExports

    rows = list(await session.scalars(
        select(DataExports).where(DataExports.user_id.in_(ids), DataExports.status != EXPIRED)
    ))
    keys = []
    for row in rows:
        if row.storage_key:
            keys.append(row.storage_key)
        row.status, row.storage_key = EXPIRED, None
    return keys


async def remove_files(keys: list[str]) -> None:
    """After the commit: the expired export files leave the bucket. Best effort."""
    if not keys:
        return
    import asyncio

    from app.api.data_exports.service import _delete

    for key in keys:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(_delete, key)


async def erase(session, user, *, guests: list[int], actor=None, reason: str | None = None,
                request=None, by: str = "self", also: dict | None = None) -> tuple[dict, list[str]]:
    """Anonymise the account and its guest records (`tied_guest_ids`, found
    before deletion scrubbed the address), then audit it, in the caller's
    transaction. Returns the summary and the export files to remove after
    the commit."""
    from app.api.audit import service as audit

    ids = [user.id, *guests]
    counts = {**{k: n for k, n in (also or {}).items() if n}, **await anonymise(session, ids)}
    guests_scrubbed = await scrub_guest_accounts(session, guests)
    if guests_scrubbed:
        counts["guest_accounts"] = guests_scrubbed
    keys = await expire_own_exports(session, ids)
    if keys:
        counts["data_exports"] = len(keys)
    summary = {"user_id": user.id, "guests": guests, "changed": counts, "already": not counts}
    # No address or name in the entry: it is about someone who asked to be forgotten.
    await audit.record(
        session, actor=actor, action="user.anonymised", entity_type="user", entity_id=user.id,
        summary=f"Anonymised user #{user.id}'s registrations and records ({by})"[:255],
        details={"by": by, "reason": reason, "guests": guests, "changed": counts}, request=request,
    )
    return summary, keys


async def admin_erase(session, user_id: int, *, admin, reason: str, request=None) -> dict:
    """An admin's erasure on a DPDP request (batch 11): the account is
    deleted as its owner's own deletion does, and everything is anonymised.
    For an account already deleted (by its owner before batch 11, or by an
    admin, which keeps details) the leftovers are anonymised. Running it
    again changes nothing (`already: true`) and is audited again.

    409 ADMIN_MUST_BE_REMOVED_FIRST for an admin; 409 CLUB_ACCOUNT for a
    club's own account (the club is deleted from the clubs pages)."""
    from app.api.users.models import UserTypes, Users
    from app.api.users.service import delete_user, refuse_admin_deletion
    from app.response import CustomHTTPException

    user = await session.scalar(select(Users).where(Users.id == user_id).execution_options(include_deleted=True))
    if user is None:
        raise CustomHTTPException(404, message="User not found", error_code="USER_NOT_FOUND")
    refuse_admin_deletion(user)
    if getattr(user.user_type, "value", user.user_type) == UserTypes.club.value:
        raise CustomHTTPException(409, message="This is a club's own account: delete the club instead.",
                                  error_code="CLUB_ACCOUNT")
    if not user.is_deleted:
        return await delete_user(session, user_id, actor=admin, reason=reason, request=request, by="admin")
    guests = await tied_guest_ids(session, user, user.email)
    scrubbed = await scrub_guest_accounts(session, [user.id])
    summary, files = await erase(session, user, guests=guests, actor=admin, reason=reason, request=request, by="admin",
                                 also={"account": scrubbed})
    await session.commit()
    await remove_files(files)
    return summary
