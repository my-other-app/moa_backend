# Batch 25: website, club dashboard, admin and app asks

Branch feat/scale-clubs-v2. Migration head **b25_asks** (after b24_referrals).
Every field below is optional and additive. A client that ignores it keeps working.

**Migration `b25_asks`.** It adds these nullable columns: `events.entry_point` varchar(80), `live_updates.title` varchar(80), `leads.value_period` varchar(6), `agenda_items.slides_url` varchar(500) and `agenda_items.recording_url` varchar(500).
- `ck_leads_value_period` is added NOT VALID and then validated.
- `ck_lead_activities_kind` is widened to allow `created`. The new check is added NOT VALID and validated before the old one is dropped.
- `ix_support_cases_assignee_open` is built CONCURRENTLY.
- Downgrade turns `created` lines back into `system`.
- Proven up/down/up on a scratch DB with seeded rows, which were kept. Bad `value_period` and bad `kind` are refused, and both checks are validated. The index is valid, and a second upgrade does nothing. The scratch DB was then dropped.

## Website

| Where | Field | Meaning |
|---|---|---|
| Event create/edit (form), `/events/info/{id}`, `GET /discover/events/{ref}` → `event` | `entry_point` | Which way in ("Gate 2"), at most 80 characters. Send it in `clear_fields` to clear it. It is null on an online event's public page. |
| `POST /events/registration/{id}/register` response | `hold_expires_at` | Set only when a place is being **held** for this person. For a waitlist offer it is the offer's expiry. For a pending store hold it is `held_until`. Otherwise it is null, including for an ordinary paid ticket waiting on checkout. |
| Ticketing read → `waitlist.typical_openings` | `{low, high, events}` | How many waitlist places opened before the day, at this club's last 30 past events with a waiting list. `low` and `high` are the lower and upper quartiles, and `events` is how many events were counted. It is null when fewer than 3 events qualify. It is only present while the waitlist is on, and is kept for 10 minutes. |
| Guest poster read (`GET /posters/{ticket_id}`) → `event` | `venue` | The venue's short name (`location_name`). Null for an online event. |
| `GET /discover/events/{ref}` → `event.recap` | `{attended_count, demos_count, rating_avg, rating_count, winners: [{place, name, team}], photos: [url]}` | Set once the event has ended; null before that and for a cancelled event. See below. Kept for 5 minutes. |
| Agenda items (club `POST/PATCH /events/{id}/agenda`, public reads, the event page's `agenda.items`) | `slides_url`, `recording_url` | Club-set links. They must be https (otherwise 422). Sending `""` clears a link. They are not copied when an event is duplicated. |
| `GET /discover/events/{ref}/viewer` | `certificate_url` | The signed-in reader's own certificate page, once it is issued and not revoked. Null otherwise. |

**Recap definitions** (`app/api/discover/recap.py`, five indexed reads):
- `attended_count`: checked-in registrations that were not removed.
- `demos_count`: complete competition submissions. Null when the event has no competition switched on.
- `rating_avg`: the mean star rating, to one decimal place. Null when there are no ratings. `rating_count` is the number of ratings.
- `winners`: the registrations the club marked as winners (`is_won` + `position`), by place, at most 10. `name` is the first name plus the last initial ("Ananya R."). `team` is their competition team's name, or null.
- `photos`: images from the hosting club's **own public posts** (threads that are not held or deleted), from the event's start to 14 days after its end, at most 12. There is no separate event album yet.

**Why `certificate_url` is on `/viewer`, not on the page:** the event page is the same for every reader and the site caches it (ISR). Per-reader fields go on `/viewer`, which the site already calls after drawing the page when someone is signed in.

## Club dashboard

| Where | Field | Meaning |
|---|---|---|
| Live/day updates: `POST /events/{id}/live/updates` (also drafts), feed and club reads | `title` | At most 80 characters, with spaces collapsed. It is optional. With a title, the push and inbox heading is `"{event name}: {title}"` (cut at 120 characters). Without one, the heading is the event's name, as before. |
| `GET /events/registration/{id}/list` rows | `attended_on` | When the guest was checked in. Null when they were not checked in. |
| `GET /events/{id}/summary` | `door_phones` | Devices in door mode seen in the last 10 minutes (`checkins/devices.py` `RECENT_MINUTES`). |
| Cancellation notice | `email_sent` | Notice emails with status `sent`. `email_bounced` already existed. |
| `GET /events/{id}/deliveries` rows | `read_in_app` | `true`: the guest read an in-app line about this event written at or after this send (with 1 minute of slack). `false`: such a line exists but is unread. `null`: there is no such line (not on the app, or nothing reached the app). One batched read per page. |

## Admin

- **Leads page (`GET /admin/leads`)**:
  - `value_by_stage` is `{stage: sum of value_inr}` over the filtered leads (stage filter ignored, as `by_stage`), and `open_value_inr` is the sum over stages that are not won and not lost.
  - Each row adds these fields:
    - `value_period`: `year` / `month` / `once`; a null stored value reads `"year"`.
    - `plan_name`: the club's latest subscription plan, for a lead linked to a club.
    - `closed_at`: when the lead moved to won or lost.
    - `lost_reason`, `lost_note`.
    - `last_inbound_at`: the latest activity with direction `in`.
    - `last_activity_kind`.
  - These come from 3 batched reads per page.
- **Lead in/patch**: `value_period` takes `year|month|once`. Anything else returns 422.
- **Lead page**:
  - The first timeline line now has kind `created` (it was `system`).
  - Each item in `linked.organisations[]` adds `clubs_count` and `followers_count`: the clubs of that organisation, and the distinct people following any of them. One grouped read.
- **Team reports**: `support.resolved` counts cases resolved in the range. `leads.won_value_inr` is the value of leads won in the range.
- **Desk settings**:
  - `assign` takes `round_robin` (the default, today's behaviour, so a deploy changes nothing) or `fewest_open`. Anything else returns 422.
  - `fewest_open` picks the available member with the fewest unfinished cases (new/open/waiting). Ties go to whoever was given work longest ago. Admins switch to it in desk settings.

## Follow-ups (coordinator, after the batch)

- Desk `assign` default set to `round_robin` (owner decision).
- `test_cov_sweeps`: the admin alerts loop (`admin_alerts.watch.watch_loop`, lock `ADMIN_WATCH`) now has its row in `LOOPS`, so its pass is tested under its lock. It passes.
- **Not done (stopped by the owner):** `/discover/home` with a place runs 33 statements against the test's cap of 32. This was already failing before batch 24. The count is flat and does not grow with events. Candidates to batch: the three "near you" clubs queries (one per radius step), or the category reads, which run 4 to 5 times per request.

## App

- `GET /discover/places` adds `everywhere`, the count of public upcoming events with no place filter (the same as `/discover/events` `total`), and `everywhere_capped`.
- `relax[]` on `/discover/events` adds two entries:
  - `{drop: "when_month", total}` appears when a `when` filter other than this month is on, and shows how many there would be this month.
  - `{drop: "interest_to_topic", total, topic_id}` appears when an `interest` filter is on, and shows how many there would be under that interest's whole topic.

## Tests

`tests/test_batch25.py` has 12 tests, and they all pass. Updated tests: `test_leads` (kind `created`), `test_batch13_cancel_notice` (`email_sent`), `test_event_page` (keys), `test_batch5_event_page` (viewer `certificate_url`).
