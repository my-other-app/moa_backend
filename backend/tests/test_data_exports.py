"""“Download my data” (batch 4): asked for, made in the background from the
DPDP export, fetched by a short-lived link, gone after its days."""
import gzip
import uuid

import orjson
import pytest
from sqlalchemy import select

from app.api.data_exports import service
from app.api.data_exports.models import DataExports
from tests.conftest import auth_header

URL = "/api/v1/user/data-export"


@pytest.fixture
def bucket(monkeypatch):
    held: dict[str, bytes] = {}

    def upload(path, key):
        with open(path, "rb") as f:
            held[key] = f.read()

    monkeypatch.setattr(service, "_upload", upload)
    monkeypatch.setattr(service, "_delete", lambda key: held.pop(key, None))
    from app.core.storage import objects

    monkeypatch.setattr(objects, "presigned_url", lambda key, expires=3600: f"https://bucket.example/{key}?ttl={expires}")
    mails: list = []
    from app.core.email import email as email_mod

    monkeypatch.setattr(email_mod, "send_email", lambda **kw: mails.append(kw))
    return held, mails


async def test_ask_build_download_and_expire(client, session, make_user, mint_token, bucket):
    held, mails = bucket
    me = await make_user(email="mine@example.com", username="minedata")
    other = await make_user(email="notmine@example.com", username="notminedata")
    await session.commit()
    h, oh = auth_header(await mint_token(me)), auth_header(await mint_token(other))

    # One being made (the build job has not run yet): a second ask is refused,
    # and there is nothing to download.
    uid = me.id
    waiting = DataExports(id=uuid.uuid4(), user_id=uid, status="pending")
    wid = waiting.id
    session.add(waiting)
    await session.commit()
    again = await client.post(URL, headers=h)
    assert (again.status_code, again.json()["error_code"]) == (409, "EXPORT_IN_PROGRESS")
    early = await client.get(f"{URL}/{wid}/download", headers=h)
    assert (early.status_code, early.json()["error_code"]) == (409, "EXPORT_NOT_READY")
    await session.delete(waiting)
    await session.commit()

    # Asked for: the build job runs after the reply (inline in the suite).
    asked = await client.post(URL, headers=h)
    assert asked.status_code == 200, asked.text
    eid = asked.json()["id"]
    listed = (await client.get(URL, headers=h)).json()["items"]
    assert listed[0]["status"] == "ready" and listed[0]["rows"] >= 1 and listed[0]["expires_at"]
    (key,) = held
    lines = [orjson.loads(x) for x in gzip.decompress(held[key]).splitlines()]
    assert lines[0]["kind"] == "meta" and lines[0]["user_id"] == uid
    users_rows = [x["row"] for x in lines if x.get("table") == "users"]
    assert users_rows and "password" not in users_rows[0]
    assert [m["recipients"] for m in mails] == [["mine@example.com"]] and "/account/data" in mails[0]["text"]

    got = await client.get(f"{URL}/{eid}/download", headers=h)
    assert got.status_code == 200 and got.json()["url"].startswith("https://bucket.example/exports/users/")
    assert (await client.get(f"{URL}/{eid}/download", headers=oh)).status_code == 404
    # Built again (a retried job): nothing changes.
    await service.build(session, uuid.UUID(eid))
    assert len(held) == 1

    await service.expire(session, uuid.UUID(eid))
    assert held == {}
    gone = await client.get(f"{URL}/{eid}/download", headers=h)
    assert gone.status_code == 409
    row = await session.scalar(select(DataExports).where(DataExports.id == uuid.UUID(eid)).execution_options(populate_existing=True))
    assert row.status == "expired" and row.storage_key is None


async def test_three_a_day(client, session, make_user, mint_token, bucket):
    me = await make_user(email="daily@example.com", username="dailydata")
    await session.commit()
    h = auth_header(await mint_token(me))
    for _ in range(3):
        r = await client.post(URL, headers=h)
        assert r.status_code == 200
    r = await client.post(URL, headers=h)
    assert r.status_code == 429, r.text
    assert (r.status_code, r.json()["error_code"]) == (429, "EXPORT_DAILY_LIMIT")
