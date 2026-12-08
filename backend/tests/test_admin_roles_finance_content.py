"""Finance and Content admin roles, and no role = no access (owner decision O1).

Each route is called with an empty body: a refused role gets 403 from the
auth dependency before anything else runs; an allowed one gets past it (a
404 or 422 from the route itself). So the test reads only "403 or not".
"""
import uuid

import pytest

from app.api.users.models import AdminRoles
from app.core.auth.permissions import ROLE_CAPABILITIES, can, role_of
from tests.conftest import auth_header

R = AdminRoles

# (name, method, path, roles allowed)
ROUTES = [
    ("refund a payment", "post", f"/api/v1/admin/refunds/payments/{uuid.uuid4()}", {R.owner, R.finance}),
    ("record a payout", "post", "/api/v1/admin/payouts/clubs/999999", {R.owner, R.finance}),
    ("create a plan", "post", "/api/v1/admin/plans", {R.owner, R.finance}),
    ("note on a dispute", "post", "/api/v1/admin/disputes/999999/notes", {R.owner, R.finance, R.support}),
    ("create a topic", "post", "/api/v1/interests/category/create", {R.owner, R.content}),
    ("create a badge", "post", "/api/v1/badges/admin", {R.owner, R.content}),
    ("resolve flagged content", "post", "/api/v1/admin/reports/999999/resolve", {R.owner, R.content, R.support}),
    ("delete a club", "delete", "/api/v1/clubs/admin/999999", {R.owner}),
    ("invite an admin", "post", "/api/v1/admin/admins/invite", {R.owner}),
    ("read the club list", "get", "/api/v1/clubs/admin/list", {R.owner, R.finance, R.content, R.support, R.viewer}),
]


async def _call(client, token, method, path):
    kwargs = {"headers": auth_header(token)}
    if method in ("post", "put", "patch"):
        kwargs["json"] = {}
    return await getattr(client, method)(path, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", list(R) + [None], ids=lambda r: getattr(r, "value", "no-role"))
async def test_each_role_reaches_only_its_routes(client, make_admin, mint_token, session, role):
    admin = await make_admin(email=f"{getattr(role, 'value', 'none')}@example.com")
    admin.admin_role = role
    await session.flush()
    token = await mint_token(admin)
    wrong = []
    for name, method, path, allowed in ROUTES:
        response = await _call(client, token, method, path)
        refused = response.status_code == 403
        if refused == (role in allowed):
            wrong.append(f"{name}: {response.status_code} {response.text[:120]}")
        if role is None and refused:
            assert response.json().get("error_code") == "ADMIN_ROLE_REQUIRED", response.text
    assert not wrong, wrong


def test_capability_matrix():
    finance, content = ROLE_CAPABILITIES[R.finance], ROLE_CAPABILITIES[R.content]
    assert finance == {"view", "manage_money", "handle_disputes"}
    assert content == {"view", "moderate", "manage_content"}
    # Owner holds every capability any role has.
    assert set().union(*ROLE_CAPABILITIES.values()) == ROLE_CAPABILITIES[R.owner]


def test_no_role_means_nothing():
    class Admin:
        admin_role = None

    assert role_of(Admin()) is None
    assert not any(can(Admin(), cap) for cap in ROLE_CAPABILITIES[R.owner])


@pytest.mark.asyncio
async def test_a_role_less_admin_can_still_sign_in_and_see_why(client, make_admin, mint_token, session):
    """/auth/me and /admin/ops/me stay open so the portal can say 'ask an owner'."""
    admin = await make_admin(email="waiting@example.com")
    admin.admin_role = None
    await session.flush()
    token = await mint_token(admin)
    me = await client.get("/api/v1/admin/ops/me", headers=auth_header(token))
    assert me.status_code == 200, me.text
    assert me.json()["role"] is None


@pytest.mark.asyncio
async def test_an_owner_can_give_the_new_roles(client, make_admin, mint_token):
    owner = await make_admin(email="theowner@example.com")
    other = await make_admin(email="other@example.com")
    token = await mint_token(owner)
    for role in ("finance", "content"):
        response = await client.put(
            f"/api/v1/user/admin/{other.id}/role", headers=auth_header(token), json={"role": role}
        )
        assert response.status_code == 200, response.text
        assert response.json()["admin_role"] == role


@pytest.mark.asyncio
async def test_removing_an_admin_leaves_no_role(client, make_admin, mint_token, session):
    owner = await make_admin(email="owner2@example.com")
    gone = await make_admin(email="gone@example.com")
    response = await client.delete(f"/api/v1/admin/admins/{gone.id}", headers=auth_header(await mint_token(owner)))
    assert response.status_code == 200, response.text
    await session.refresh(gone)
    assert gone.admin_role is None


@pytest.mark.asyncio
async def test_the_admin_list_shows_a_role_less_admin(client, make_admin, mint_token, session):
    owner = await make_admin(email="owner3@example.com")
    waiting = await make_admin(email="waiting3@example.com")
    waiting.admin_role = None
    await session.flush()
    response = await client.get("/api/v1/admin/admins", headers=auth_header(await mint_token(owner)))
    assert response.status_code == 200, response.text
    roles = {a["email"]: a["role"] for a in response.json()["items"]}
    assert roles["waiting3@example.com"] is None
