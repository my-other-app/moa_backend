"""Batch 9, app: the Tickets tab's "₹199 paid" and "Student pass" on
/events/list rows, and a `projects` count in the past event's recap."""
from decimal import Decimal

from app.api.competitions.models import CompetitionSubmissions
from tests.test_batch8_app import API, past  # noqa: F401  (the fixture)


async def test_list_rows_carry_the_amount_paid_and_the_ticket_type(client, session, past):  # noqa: F811
    mine = past["mine"]
    mine.paid_amount = Decimal("199")
    mine.ticket_label = "Student pass"
    await session.commit()
    r = await client.get(f"{API}/events/list?is_ended=true&limit=20", headers=past["h"])
    assert r.status_code == 200, r.text
    row = next(i for i in r.json()["items"] if i["id"] == past["event"].id)
    assert row["paid_amount"] == 199.0 and row["paid_amount_paise"] == 19900 and row["ticket_type_name"] == "Student pass"
    theirs = next(i for i in (await client.get(f"{API}/events/list?is_ended=true&limit=20", headers=past["other_h"])).json()["items"]
                  if i["id"] == past["event"].id)
    assert theirs["paid_amount"] == 0.0 and theirs["ticket_type_name"] is None  # paid nothing, no type


async def test_recap_counts_complete_project_submissions(client, session, past):  # noqa: F811
    from datetime import datetime, timezone

    from sqlalchemy import select

    from app.api.competitions.models import CompetitionTeams

    owls = await session.scalar(select(CompetitionTeams).where(CompetitionTeams.name == "Owls",
                                                               CompetitionTeams.competition_id == past["bots"].competition_id))
    session.add(CompetitionSubmissions(team_id=past["bots"].id, fields={"repo": "https://x"}, completed_at=datetime.now(timezone.utc)))
    session.add(CompetitionSubmissions(team_id=owls.id, fields={}))  # started, not complete
    await session.commit()
    recap = (await client.get(f"{API}/events/info/{past['event'].id}", headers=past["h"])).json()["recap"]
    assert recap["projects"] == 1
