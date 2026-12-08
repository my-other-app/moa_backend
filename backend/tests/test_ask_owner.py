"""Ask an owner (batch 4 A): the owners on /admin/ops/me; a question from the
desk to one owner lands in their bell only, by mail, on the case as a note,
and in the audit log."""
import uuid

from sqlalchemy import select

from app.api.audit.models import AdminAuditLogs
from app.api.support.models import SupportMessages
from app.api.users.models import AdminRoles
from tests.conftest import auth_header
from tests.support_desk_helpers import (  # noqa: F401 - fixtures
    API,
    _reference_fresh,
    ask,
    desk,
    desk_files,
    outbox,
    pushes,
)


async def test_owners_on_ops_me(client, session, desk):
    got = (await client.get(f"{API}/admin/ops/me", headers=desk.h["sup"])).json()
    assert got["owners"] == [{"id": desk.owner.id, "name": "Olivia Owner"}]


async def test_ask_an_owner(client, session, desk, make_admin, mint_token):
    other = await make_admin(email=f"oscar-{uuid.uuid4().hex[:6]}@example.com", role=AdminRoles.owner)
    other.full_name = "Oscar Owner"
    await session.commit()
    oh = auth_header(await mint_token(other))
    cid = (await ask(client)).json()["id"]
    url = f"{API}/admin/support/cases/{cid}/ask-owner"

    r = await client.post(url, json={"owner_id": desk.sup2.id, "question": "?"}, headers=desk.h["sup"])
    assert (r.status_code, r.json()["error_code"]) == (422, "NOT_AN_OWNER")
    r = await client.post(url, json={"owner_id": desk.owner.id, "question": "May we refund?"}, headers=desk.h["outsider"])
    assert r.status_code == 403

    r = await client.post(url, json={"owner_id": desk.owner.id, "question": "May we refund twice?"}, headers=desk.h["sup"])
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["owner"] == {"id": desk.owner.id, "name": "Olivia Owner"}

    note = await session.get(SupportMessages, out["message_id"])
    assert note.kind == "note" and note.case_id == cid and note.body_text == "Asked Olivia Owner: May we refund twice?"

    mine = (await client.get(f"{API}/admin/my-alerts", headers=desk.h["owner"])).json()
    asked = [a for a in mine["items"] if a["kind"] == "owner_asked"]
    assert len(asked) == 1 and asked[0]["data"]["case_id"] == cid and asked[0]["for_admin_id"] == desk.owner.id
    assert mine["unread"] >= 1
    theirs = (await client.get(f"{API}/admin/my-alerts", headers=oh)).json()
    assert not [a for a in theirs["items"] if a["kind"] == "owner_asked"]
    assert (await client.post(f"{API}/admin/my-alerts/{out['alert_id']}/read", headers=oh)).status_code == 404
    shared = (await client.get(f"{API}/admin/alerts", headers=desk.h["owner"])).json()
    assert not [a for a in shared["items"] if a["kind"] == "owner_asked"]

    (mail,) = [m for m in desk.outbox.sent if m["subject"].startswith("Question about case")]
    assert mail["to"] == desk.owner.email and "May we refund twice?" in mail["text"] and f"/teamwork/support/{cid}" in mail["text"]

    logged = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "support.case.ask_owner"))
    assert logged.actor_id == desk.sup.id and logged.details["owner_id"] == desk.owner.id
    assert "refund" not in (logged.summary or "")
