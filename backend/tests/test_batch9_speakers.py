"""Batch 9: a speaker message to a club without Mail is also emailed to the
club's owner, through the mail queue, at most OWNER_MAILS_PER_DAY a day."""
from sqlalchemy import select

from app.api.club_mailbox.models import ClubMailMessages, ClubMailThreads
from app.api.speakers import engage
from app.core.jobs import Jobs
from tests.test_speakers import API, _create, _info, world  # noqa: F401  (fixture)


async def _owner_mails(session) -> list:
    return list((await session.scalars(select(Jobs).where(Jobs.name == "admin.owner_mail"))).all())


async def test_a_club_without_mail_gets_it_by_email_too_capped_a_day(client, session, world, monkeypatch):  # noqa: F811
    async def no_mail(session, club_id):
        return False

    monkeypatch.setattr(engage, "club_has_mail", no_mail)
    monkeypatch.setattr(engage, "OWNER_MAILS_PER_DAY", 1)
    eid = await _create(client, world, [{"name": "Dr. Rao"}])
    slug = (await _info(client, eid))["Dr. Rao"]["profile_slug"]
    body = {"message": "Could you share your slides?", "subject": "Slides"}
    r = await client.post(f"{API}/speakers/{slug}/message", json=body, headers=world.fan_h)
    assert r.status_code == 200, r.text
    mails = await _owner_mails(session)
    assert len(mails) == 1
    p = mails[0].payload
    from app.api.subscriptions.notices import owner_address

    assert p["to"] == await owner_address(session, world.club_a.id)
    assert "Dr. Rao" in p["subject"] and "share your slides" in " ".join(p["paragraphs"])
    assert "spk-fan@example.com" in " ".join(p["paragraphs"])
    m = await session.scalar(select(ClubMailMessages).join(ClubMailThreads, ClubMailThreads.id == ClubMailMessages.thread_id)
                             .where(ClubMailThreads.club_id == world.club_a.id))
    assert m.verdicts["owner_emailed"] is True

    # A second within the day: kept in the inbox, not mailed (the cap is 1 here).
    again = await client.post(f"{API}/speakers/{slug}/message", json={**body, "message": "And the recording?"}, headers=world.fan_h)
    assert again.status_code == 200
    assert len(await _owner_mails(session)) == 1


async def test_a_club_with_mail_reads_it_in_its_inbox_only(client, session, world, monkeypatch):  # noqa: F811
    async def has_mail(session, club_id):
        return True

    monkeypatch.setattr(engage, "club_has_mail", has_mail)
    eid = await _create(client, world, [{"name": "Dr. Rao"}])
    slug = (await _info(client, eid))["Dr. Rao"]["profile_slug"]
    r = await client.post(f"{API}/speakers/{slug}/message", json={"message": "Could you share your slides?"}, headers=world.fan_h)
    assert r.status_code == 200, r.text
    assert await _owner_mails(session) == []
