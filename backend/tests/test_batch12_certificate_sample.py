"""Batch 12 item 2 (Figma F9.3): GET /events/{id}/certificates/sample-preview,
the chosen design for a sample guest, kept by design version, with an
estimate of how long issuing takes."""
from datetime import datetime, timedelta, timezone

import pytest

from app.api.certificates import sample
from app.core.storage import objects
from tests.conftest import auth_header

API = "/api/v1"


@pytest.fixture
def bucket(monkeypatch):
    store: dict[str, bytes] = {}

    def put(key, data, content_type):
        store[key] = data

    monkeypatch.setattr(objects, "put_bytes", put)
    monkeypatch.setattr(objects, "fetch", lambda key, quiet_if_missing=False: store.get(key))
    monkeypatch.setattr(objects, "presigned_url", lambda key, expires=3600: f"https://bucket.test/{key}?sig")
    return store


@pytest.fixture
def draws(monkeypatch):
    calls = []

    async def fake(event, style, serial):
        calls.append(serial)
        return b"\x89PNG sample"

    monkeypatch.setattr(sample, "_draw", fake)
    return calls


async def _world(session, make_club, make_event, make_user, make_registration, mint_token, *, guests=3, attended=1):
    owner, club = await make_club(name="GDG Hyderabad", email="gh-club@example.com")
    event = await make_event(club=club, created_by=owner, name="DevFest", event_datetime=datetime.now(timezone.utc) - timedelta(days=1), duration=3.0)
    for i in range(guests):
        user = await make_user(email=f"gh-guest-{i}@example.com")
        await make_registration(event=event, user=user, is_attended=i < attended)
    await session.commit()
    return event, auth_header(await mint_token(owner))


async def test_drawn_once_kept_by_version_and_estimated(client, session, make_club, make_event, make_user, make_registration,
                                                         mint_token, bucket, draws):
    event, h = await _world(session, make_club, make_event, make_user, make_registration, mint_token)
    url = f"{API}/events/{event.id}/certificates/sample-preview"
    first = await client.get(url, headers=h)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["serial"] == "GH-0001" and body["sample_name"] == "Aisha Rahman" and body["cached"] is False
    assert f"samples/certificate/{event.id}/0-" in body["image_url"]  # under the bucket's base path
    assert body["image_url"].split("?")[0].endswith(".png") and body["made_at"]
    assert body["guests"] == 1 and body["guests_basis"] == "attended"
    assert body["estimate"]["minutes"] == 1 and body["estimate"]["text"].startswith("Takes")
    assert draws == ["GH-0001"]
    assert any(k.endswith(".png") for k in bucket) and any(k.endswith(".json") for k in bucket)

    again = (await client.get(url, headers=h)).json()
    assert again["cached"] is True and again["made_at"] == body["made_at"] and again["image_url"] == body["image_url"]
    assert len(draws) == 1

    # A change to what it prints draws a new one.
    event.name = "DevFest 2026"
    await session.commit()
    third = (await client.get(url, headers=h)).json()
    assert third["cached"] is False and third["image_url"] != body["image_url"] and len(draws) == 2


async def test_only_the_club_and_render_failures(client, session, make_club, make_event, make_user, make_registration,
                                                 mint_token, bucket, monkeypatch):
    event, h = await _world(session, make_club, make_event, make_user, make_registration, mint_token, guests=0)
    other, _ = await make_club(name="Other", email="gh-other@example.com")
    url = f"{API}/events/{event.id}/certificates/sample-preview"
    assert (await client.get(url, headers=auth_header(await mint_token(other)))).status_code in (403, 404)

    from app.api.doc_presets import engine as preset_engine

    async def down(event, style, serial):
        raise preset_engine.Unavailable("render service down")

    monkeypatch.setattr(sample, "_draw", down)
    monkeypatch.setattr(preset_engine, "unavailable", lambda kind, exc: None)
    r = await client.get(url, headers=h)
    assert r.status_code == 503 and r.json()["error_code"] == "RENDER_UNAVAILABLE"
    assert bucket == {}  # a failed render is never kept


async def test_the_preset_path_prints_the_serial_and_name(session, make_club, make_event, make_user, make_registration, mint_token,
                                                          monkeypatch):
    from app.api.doc_presets import engine as preset_engine
    from app.api.doc_presets import jobs as preset_jobs
    from app.api.doc_presets.config import default_preset

    event, _ = await _world(session, make_club, make_event, make_user, make_registration, mint_token, guests=0)
    seen = {}
    real = preset_jobs.mapped_for

    def spy(kind, ev, subject, style, preset):
        seen["subject"] = subject
        return real(kind, ev, subject, style, preset)

    async def pdf(html):
        seen["html"] = html
        return b"%PDF"

    monkeypatch.setattr(preset_jobs, "mapped_for", spy)
    monkeypatch.setattr(preset_engine, "pdf", pdf)
    monkeypatch.setattr("app.core.layout.renderer.pdf_to_png", lambda pdf, width_px=None: b"\x89PNG")
    await session.refresh(event, ["club", "cohost_clubs"])
    png = await sample._draw(event, {"preset": default_preset("certificate")}, "GH-0001")
    assert png == b"\x89PNG"
    assert seen["subject"].certificate_no == "GH-0001" and seen["subject"].full_name == "Aisha Rahman"
    assert "GH-0001" in seen["html"]


async def test_serial_and_estimate(session):
    assert sample.serial_for("GDG Hyderabad") == "GH-0001"
    assert sample.serial_for("Hackers") == "HA-0001"
    assert sample.serial_for("") == "MO-0001"
    assert sample.serial_for("X") == "XO-0001"
    # 2 render threads at 2 s each: 60 a minute.
    assert sample.estimate(288, 2.0)["minutes"] == 5 and sample.estimate(288, 2.0)["text"] == "Takes about 5 minutes"
    assert sample.estimate(10, 2.0)["text"] == "Takes under a minute"
    assert sample.estimate(0, 2.0)["minutes"] == 0
    assert sample.estimate(100, 0.0)["per_minute"] == 240  # clamped to MIN_SECONDS
