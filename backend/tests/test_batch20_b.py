"""Batch 20 group B (docs/scale/BATCH20.md): the admin redesign's last
fields, the alert kinds' emitters, and the schedule shift's exemption from
the daily update push limit."""
from datetime import timedelta

from app.config import settings
from tests.test_batch13_update_channels import NOW, _base, world  # noqa: F401  (fixture)


async def test_a_schedule_shift_goes_past_the_push_limit_and_uses_none_of_it(client, session, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "LIVE_UPDATE_PUSHES_PER_DAY", 1)
    base, h = _base(world), world["h"]
    a_url = f"/api/v1/events/{world['event'].id}/agenda"
    item = await client.post(a_url, json={"starts_at": (NOW + timedelta(hours=1)).isoformat(), "title": "Keynote"}, headers=h)
    assert item.status_code == 201, item.text
    shift = f"/api/v1/events/{world['event'].id}/live/schedule/shift"

    # Before any update: the shift's notice is not counted.
    r = await client.post(shift, json={"item_id": item.json()["id"], "minutes": 10}, headers=h)
    assert r.status_code == 200, r.text
    assert (await client.get(base, headers=h)).json()["pushes_left_today"] == 1

    # The one update of the day, then a typed one is refused but a shift still goes.
    assert (await client.post(base, json={"kind": "general", "text": "Doors open", "audience": "registered"}, headers=h)).status_code == 201
    refused = await client.post(base, json={"kind": "schedule", "text": "Typed schedule note", "audience": "registered"}, headers=h)
    assert refused.status_code == 429 and refused.json()["error_code"] == "PUSH_LIMIT_REACHED"
    again = await client.post(shift, json={"item_id": item.json()["id"], "minutes": 5}, headers=h)
    assert again.status_code == 200, again.text
    assert "now starts at" in again.json()["update"]["text"]
    page = (await client.get(base, headers=h)).json()
    assert page["pushes_left_today"] == 0 and page["pushes_limit"] == 1
