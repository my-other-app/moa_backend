"""GET /me/certificates: the signed-in person's certificates in one paged
query -- issued and not revoked only, searched and sorted on the server,
walked by a keyset cursor."""
from datetime import datetime, timedelta, timezone

from tests.conftest import auth_header

URL = "/api/v1/me/certificates"
T0 = datetime(2026, 6, 1, tzinfo=timezone.utc)


async def _world(session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Zeta Robotics", email="zeta@example.com")
    owner2, club2 = await make_club(name="Alpha Arts", email="alpha@example.com")
    me = await make_user(email="holder@example.com")
    other = await make_user(email="someone@example.com")
    names = ["Hack Night", "Build Day", "Paint Jam", "Code Camp", "Revoked One", "Never Issued"]
    for i, name in enumerate(names):
        ev = await make_event(club=club2 if name == "Paint Jam" else club, created_by=owner, name=name, event_datetime=T0 - timedelta(days=30 - i), duration=2.0)
        reg = await make_registration(event=ev, user=me, full_name="Holder")
        if name != "Never Issued":
            reg.certificate_issued_at = T0 + timedelta(hours=i)
        if name == "Revoked One":
            reg.certificate_revoked_at = T0 + timedelta(days=1)
        theirs = await make_registration(event=ev, user=other, full_name="Someone")
        theirs.certificate_issued_at = T0
    await session.commit()
    return auth_header(await mint_token(me))


async def test_my_certificates_page_search_and_sort(client, session, make_club, make_event, make_user, make_registration, mint_token):
    h = await _world(session, make_club, make_event, make_user, make_registration, mint_token)

    seen, after, pages = [], None, 0
    while True:
        body = (await client.get(URL, params={"limit": 2, **({"after": after} if after else {})}, headers=h)).json()
        assert len(body["items"]) <= 2
        seen += [i["name"] for i in body["items"]]
        pages += 1
        after = body["next_cursor"]
        if not after:
            break
    assert seen == ["Code Camp", "Paint Jam", "Build Day", "Hack Night"] and pages == 2  # newest issued first; revoked and unissued left out
    row = (await client.get(URL, params={"limit": 1}, headers=h)).json()["items"][0]
    assert row["has_certificate"] is True and row["certificate_no"] and row["ticket_id"] and row["club"]["name"] == "Zeta Robotics"

    oldest = [i["name"] for i in (await client.get(URL, params={"sort": "oldest"}, headers=h)).json()["items"]]
    assert oldest == seen[::-1]
    by_name = []
    after = None
    while True:
        body = (await client.get(URL, params={"sort": "name", "limit": 3, **({"after": after} if after else {})}, headers=h)).json()
        by_name += [i["name"] for i in body["items"]]
        after = body["next_cursor"]
        if not after:
            break
    assert by_name == ["Build Day", "Code Camp", "Hack Night", "Paint Jam"]
    by_club = [i["name"] for i in (await client.get(URL, params={"sort": "club"}, headers=h)).json()["items"]]
    assert by_club[0] == "Paint Jam"  # Alpha Arts before Zeta Robotics

    assert [i["name"] for i in (await client.get(URL, params={"q": "alpha"}, headers=h)).json()["items"]] == ["Paint Jam"]
    assert [i["name"] for i in (await client.get(URL, params={"q": "camp"}, headers=h)).json()["items"]] == ["Code Camp"]
    assert (await client.get(URL, params={"q": "100%"}, headers=h)).json()["items"] == []
    first = (await client.get(URL, params={"limit": 1}, headers=h)).json()
    assert (await client.get(URL, params={"sort": "name", "after": first["next_cursor"]}, headers=h)).status_code == 422
    assert (await client.get(URL, params={"sort": "date"}, headers=h)).status_code == 422
    assert (await client.get(URL)).status_code == 401
