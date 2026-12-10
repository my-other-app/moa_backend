"""Batch 11 item 2 (owner, 10 Dec): an admin can't delete their own account.
DELETE /user/delete answers 409 ADMIN_MUST_BE_REMOVED_FIRST for any account
with an admin role; once another owner removes them as an admin, it works."""
from app.api.users.models import UserTypes
from tests.conftest import auth_header

API = "/api/v1"


async def test_an_admin_is_refused_and_kept(client, session, make_admin, mint_token):
    admin = await make_admin(email="b11-admin-self@example.com")
    await session.commit()

    r = await client.delete(f"{API}/user/delete", headers=auth_header(await mint_token(admin)))
    assert r.status_code == 409, r.text
    assert r.json()["error_code"] == "ADMIN_MUST_BE_REMOVED_FIRST"
    await session.refresh(admin)
    assert admin.is_deleted is False and admin.email == "b11-admin-self@example.com"


async def test_once_removed_as_admin_the_account_can_go(client, session, make_admin, mint_token):
    admin = await make_admin(email="b11-admin-removed@example.com")
    # What Admins → Remove does (admin_ops.admins.remove_admin).
    admin.user_type = UserTypes.app_user
    admin.admin_role = None
    await session.commit()

    r = await client.delete(f"{API}/user/delete", headers=auth_header(await mint_token(admin)))
    assert r.status_code == 200, r.text
    await session.refresh(admin)
    assert admin.is_deleted is True


async def test_an_app_user_with_a_leftover_role_is_refused(client, session, make_user, mint_token):
    from app.api.users.models import AdminRoles

    me = await make_user(email="b11-role-left@example.com")
    me.admin_role = AdminRoles.viewer
    await session.commit()
    r = await client.delete(f"{API}/user/delete", headers=auth_header(await mint_token(me)))
    assert r.status_code == 409 and r.json()["error_code"] == "ADMIN_MUST_BE_REMOVED_FIRST", r.text
