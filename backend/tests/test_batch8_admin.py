"""Batch 8, admin data Figma's copy needs: the owner's name on club rows,
the checks' email-confirmed date, organisation short name + city, similar
clubs' organisation and followers, and the picked plan's trial length."""
from datetime import datetime, timezone

from app.api.orgs.models import Organizations
from app.api.subscriptions.models import Plans
from tests.conftest import auth_header

API = "/api/v1"


async def test_admin_club_rows_checks_and_page_carry_the_new_fields(client, session, make_club, make_admin, mint_token):
    org = Organizations(name="College of Engineering Trivandrum", type="college", city="Thiruvananthapuram", is_verified=True)
    other = Organizations(name="Model Engineering College", type="college", short_name="MEC")
    session.add_all([org, other])
    await session.flush()
    owner, club = await make_club(name="Robotics Society CET", email="b8-robo@example.com")
    owner.full_name, owner.email_verified_at = "Anu Joseph", datetime(2026, 12, 1, tzinfo=timezone.utc)
    club.org_id, club.requested_plan = org.id, "growth"
    _, twin = await make_club(name="Robotics Society MEC", email="b8-robo2@example.com")
    twin.org_id, twin.follower_count = other.id, 42
    session.add(Plans(key="growth", name="Growth", trial_days=14))
    admin = await make_admin()
    await session.commit()
    h = auth_header(await mint_token(admin))

    rows = (await client.get(f"{API}/clubs/admin/list", params={"search": "Robotics Society CET"}, headers=h)).json()["items"]
    assert next(r for r in rows if r["id"] == club.id)["owner_name"] == "Anu Joseph"

    c = (await client.get(f"{API}/admin/clubs/{club.id}/checks", headers=h)).json()
    assert c["email_confirmed_at"].startswith("2026-12-01")
    assert c["organisation"]["short_name"] == "CET" and c["organisation"]["short_name_set"] is False
    assert c["organisation"]["city"] == "Thiruvananthapuram"
    sim = next(s for s in c["similar_clubs"] if s["id"] == twin.id)
    assert sim["followers_count"] == 42 and sim["organisation"]["name"] == "Model Engineering College"

    page = (await client.get(f"{API}/clubs/admin/{club.id}", headers=h)).json()
    assert page["requested_plan_trial_days"] == 14
