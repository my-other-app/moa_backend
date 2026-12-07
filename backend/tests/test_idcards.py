"""ID cards: designed per event, printed per guest, the rule for a second one."""
import uuid
from datetime import datetime, timezone

import pytest

from app.api.events.volunteer.models import Volunteer
from app.core.layout.model import TicketLayoutFields, dump
from app.core.layout.starters import badge_starter
from tests.conftest import auth_header
from tests.doc_designs_fake import install


@pytest.fixture(autouse=True)
def designs(monkeypatch):
    """The designer's designs and the render service (Backend A's), faked:
    a card with no saved design is the default design (D7), drawn there."""
    return install(monkeypatch)

START = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)


@pytest.fixture
async def world(client, session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Yukthi", email="cards@example.com")
    event = await make_event(club=club, created_by=owner, name="Build Night", event_datetime=START, duration=3.0, location_name="Innovation Hall")
    a = await make_user(email="ananya-i@example.com")
    s = await make_user(email="sita-i@example.com")
    r_a = await make_registration(event=event, user=a, full_name="Ananya Iyer")
    r_s = await make_registration(event=event, user=s, full_name="Sita Raman", role="speaker")
    vol_user = await make_user(email="vani-i@example.com")
    session.add(Volunteer(email=vol_user.email, event_id=event.id, user_id=vol_user.id, is_approved=True))
    await session.commit()
    return {"event": event, "a": r_a, "s": r_s, "club": auth_header(await mint_token(owner)), "vol": auth_header(await mint_token(vol_user))}


def _url(world, path=""):
    return f"/api/v1/events/{world['event'].id}/idcards{path}"


async def test_the_card_design_is_edited_like_a_ticket_and_the_custom_card_is_the_cr80(client, world):
    h = world["club"]
    layout = await client.get(f"/api/v1/events/{world['event'].id}/designs/badge/layout", headers=h)
    assert layout.status_code == 200, layout.text
    assert layout.json()["kind"] == "badge" and layout.json()["qrRequired"] is True
    # Unsaved, the card is the designer's default -- its v2 starter since layout
    # v2 (V4), the preset in a build without starters; the custom card is the CR80.
    from app.api.doc_presets.config import default_layout

    assert layout.json()["presetDefault"]["id"] == "badge/06-thermal-mono" and layout.json()["v2"]["from"] == "default"
    assert layout.json()["active"] == ("preset" if default_layout("badge") is None else "custom")
    assert layout.json()["page"] == {"widthMm": 54, "heightMm": 85.6}
    assert list(layout.json()["starters"]) == ["card_cr80"]
    assert any(l["id"] == "photo" for l in layout.json()["layers"])

    st = badge_starter("card_cr80", page=None)
    saved = await client.put(f"/api/v1/events/{world['event'].id}/designs/badge/layout", json=dump(TicketLayoutFields(canvas=st["canvas"], layers=st["layers"], page=st["page"])), headers=h)
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 1 and saved.json()["isOwn"] is True and saved.json()["active"] == "custom"
    assert saved.json()["page"] == {"widthMm": 54, "heightMm": 85.6}
    card = await client.get(f"/api/v1/events/{world['event'].id}/designs/badge/layout/starters/card_cr80", headers=h)
    assert card.json()["page"] == {"widthMm": 54, "heightMm": 85.6}
    # The other card starters are gone.
    assert (await client.get(f"/api/v1/events/{world['event'].id}/designs/badge/layout/starters/insert", headers=h)).status_code == 404

    png = await client.post(f"/api/v1/events/{world['event'].id}/designs/badge/layout/preview", json=dump(TicketLayoutFields(canvas=st["canvas"], layers=st["layers"], page=st["page"])), headers=h)
    assert png.status_code == 200 and png.headers["content-type"] == "image/png"
    summary = await client.get(_url(world, "/summary"), headers=h)
    assert summary.json()["design_version"] == 1


async def test_a_card_prints_for_a_guest_and_the_rule_decides_a_second_one(client, world):
    h = world["club"]
    first = await client.get(_url(world, f"/{world['a'].id}.pdf"), params={"record": "true", "source": "manual"}, headers=h)
    assert first.status_code == 200, first.text
    assert first.headers["content-type"].startswith("application/pdf") and first.content[:4] == b"%PDF"
    summary = await client.get(_url(world, "/summary"), headers=h)
    assert summary.json()["registered"] == 2 and summary.json()["printed"] == 1 and summary.json()["jobs"] == 1
    assert [r["role"] for r in summary.json()["by_role"]] == ["attendee", "speaker"]

    # Anyone may print again by default; a preview never counts.
    assert (await client.get(_url(world, f"/{world['a'].id}.pdf"), params={"record": "true"}, headers=world["vol"])).status_code == 200
    assert (await client.get(_url(world, f"/{world['s'].id}.pdf"), params={"record": "false"}, headers=world["vol"])).status_code == 200
    summary = await client.get(_url(world, "/summary"), headers=h)
    assert summary.json()["printed"] == 1 and summary.json()["jobs"] == 2

    # The organiser only: a volunteer's door prints a first card, not a second.
    assert (await client.patch(_url(world, "/settings"), json={"reprint_policy": "organiser"}, headers=h)).json()["reprint_policy"] == "organiser"
    refused = await client.get(_url(world, f"/{world['a'].id}.pdf"), params={"record": "true"}, headers=world["vol"])
    assert refused.status_code == 403 and "running it" in refused.json()["message"]
    assert (await client.get(_url(world, f"/{world['s'].id}.pdf"), params={"record": "true"}, headers=world["vol"])).status_code == 200
    assert (await client.get(_url(world, f"/{world['a'].id}.pdf"), params={"record": "true"}, headers=h)).status_code == 200

    # Never: even the organiser needs to say so.
    assert (await client.patch(_url(world, "/settings"), json={"reprint_policy": "never"}, headers=h)).status_code == 200
    assert (await client.get(_url(world, f"/{world['a'].id}.pdf"), params={"record": "true"}, headers=h)).status_code == 403
    overrode = await client.get(_url(world, f"/{world['a'].id}.pdf"), params={"record": "true", "override": "true"}, headers=h)
    assert overrode.status_code == 200
    jobs = await client.get(_url(world, "/jobs"), headers=h)
    assert jobs.json()[0]["overrode"] is True and jobs.json()[0]["guest"] == "Ananya Iyer"
    assert (await client.patch(_url(world, "/settings"), json={"preprinted_carries": ["nope"]}, headers=h)).status_code == 422
    assert (await client.patch(_url(world, "/settings"), json={"preprinted_carries": ["background", "org_logo"]}, headers=h)).json()["preprinted_carries"] == ["background", "org_logo"]


async def test_a_batch_prints_every_card_or_only_the_ones_not_yet_printed(client, world):
    h = world["club"]
    assert (await client.get(_url(world, f"/{world['a'].id}.pdf"), params={"record": "true"}, headers=h)).status_code == 200
    unprinted = await client.get(_url(world, "/batch.pdf"), params={"scope": "not_printed", "record": "true"}, headers=h)
    assert unprinted.status_code == 200, unprinted.text
    assert unprinted.headers["x-cards"] == "1" and unprinted.content[:4] == b"%PDF"
    everyone = await client.get(_url(world, "/batch.pdf"), params={"scope": "all", "role": "speaker"}, headers=h)
    assert everyone.headers["x-cards"] == "1"
    nothing = await client.get(_url(world, "/batch.pdf"), params={"scope": "not_printed"}, headers=h)
    assert nothing.status_code == 200 and nothing.headers["x-cards"] == "0"
    summary = await client.get(_url(world, "/summary"), headers=h)
    assert summary.json()["printed"] == 2
    assert [j["source"] for j in (await client.get(_url(world, "/jobs"), headers=h)).json()] == ["batch", "manual"]


async def test_a_check_in_says_whether_to_print(client, world):
    h = world["club"]
    scan = lambda: client.post(f"/api/v1/events/{world['event'].id}/gate/scan", json={"code": world["a"].ticket_id, "door": "Gate A", "client_ref": uuid.uuid4().hex}, headers=h)  # noqa: E731
    first = await scan()
    assert first.json()["outcome"] == "CHECKED_IN" and first.json()["badge"] == {"auto": False, "may_print": True, "printed_at": None, "policy": "anyone"}
    ctx = await client.get(f"/api/v1/events/{world['event'].id}/gate/context", headers=h)
    assert ctx.json()["event"]["auto_print_badges"] is False and ctx.json()["event"]["reprint_policy"] == "anyone"

    assert (await client.patch(_url(world, "/settings"), json={"auto_print_badges": True}, headers=h)).status_code == 200
    assert (await client.delete(f"/api/v1/events/{world['event'].id}/gate/check-in/{world['a'].id}", headers=h)).status_code == 200
    again = await scan()
    assert again.json()["badge"]["auto"] is True
    assert (await client.get(_url(world, f"/{world['a'].id}.pdf"), params={"record": "true", "source": "checkin", "door": "Gate A"}, headers=h)).status_code == 200
    resweep = await scan()
    assert resweep.json()["outcome"] == "ALREADY_CHECKED_IN" and resweep.json()["badge"]["auto"] is False
    assert resweep.json()["attendee"]["badge_printed_at"] is not None


async def test_card_jobs_page_filter_and_sum_in_sql(client, session, world):
    import uuid
    from datetime import timedelta

    from app.api.idcards.models import PrintJobs, PrintSource

    ev = world["event"].id
    for i in range(5):
        session.add(PrintJobs(
            id=uuid.uuid4(), event_id=ev, source=PrintSource.batch if i % 2 else PrintSource.manual, cards=i + 1,
            error="jam" if i == 4 else None, overrode=i == 3, created_at=START + timedelta(minutes=i),
        ))
    await session.commit()
    h = world["club"]
    seen = []
    for offset in (0, 2, 4):
        seen += [j["cards"] for j in (await client.get(_url(world, "/jobs"), params={"limit": 2, "offset": offset}, headers=h)).json()]
    assert seen == [5, 4, 3, 2, 1]
    assert [j["cards"] for j in (await client.get(_url(world, "/jobs"), params={"failed": "true"}, headers=h)).json()] == [5]
    assert [j["cards"] for j in (await client.get(_url(world, "/jobs"), params={"source": "batch"}, headers=h)).json()] == [4, 2]
    assert (await client.get(_url(world, "/jobs"), params={"source": "fax"}, headers=h)).status_code == 422
    s = (await client.get(_url(world, "/jobs/summary"), headers=h)).json()
    assert s == {"jobs": 5, "cards": 15, "failed": 1, "overrode": 1, "by_source": {"manual": {"jobs": 3, "cards": 9}, "batch": {"jobs": 2, "cards": 6}}}
