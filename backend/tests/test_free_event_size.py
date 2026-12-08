"""free_event_size (Settings): the most places a free-plan club opens for
one event, on create and update, with a clear 422; 0 is no limit."""
import pytest

from app.api.admin_ops import runtime
from app.api.subscriptions import gates
from app.response import CustomHTTPException


@pytest.fixture
def cap():
    runtime._apply_values({"free_event_size": 50})
    yield 50
    runtime._apply_values({})


async def test_off_by_default_nothing_is_held(session, make_club):
    _, club = await make_club(name="Open Club", email="open-size@example.com")
    assert runtime.switch("free_event_size") == 0
    assert await gates.check_event_size(session, club.id, 5000) == 5000
    assert await gates.check_event_size(session, club.id, None) is None


async def test_a_free_club_is_held_to_the_cap_on_create_and_update(session, make_club, cap):
    _, club = await make_club(name="Small Club", email="small-size@example.com")
    assert await gates.on_free_plan(session, club.id)
    assert await gates.check_event_size(session, club.id, 50) == 50
    # Made without a limit: it gets the cap.
    assert await gates.check_event_size(session, club.id, None) == 50
    with pytest.raises(CustomHTTPException) as too_big:
        await gates.check_event_size(session, club.id, 51)
    assert too_big.value.status_code == 422 and too_big.value.error_code == "FREE_EVENT_TOO_BIG"
    # An update judges only a change: an event already bigger keeps its places.
    assert await gates.check_event_size(session, club.id, 400, before=400, creating=False) == 400
    for wanted in (401, None):
        with pytest.raises(CustomHTTPException):
            await gates.check_event_size(session, club.id, wanted, before=400, creating=False)
    assert await gates.check_event_size(session, club.id, 30, before=400, creating=False) == 30


async def test_admins_and_paid_plans_are_not_held(session, make_club, make_admin, cap, monkeypatch):
    _, club = await make_club(name="Big Club", email="big-size@example.com")
    admin = await make_admin()
    assert await gates.check_event_size(session, club.id, 900, actor=admin) == 900

    async def paid(session, club_id):
        return False

    monkeypatch.setattr(gates, "on_free_plan", paid)
    assert await gates.check_event_size(session, club.id, 900) == 900


async def test_the_settings_take_only_values_within_their_bounds():
    for key, lo, hi in (("free_event_size", 0, 100000), ("refund_window_days", 1, 365)):
        spec = runtime.SPECS[key]
        assert (spec.kind, spec.min_value, spec.max_value) == ("int", lo, hi)
        with pytest.raises(ValueError):
            runtime.coerce(spec, hi + 1)
        with pytest.raises(ValueError):
            runtime.coerce(spec, lo - 1)
