# Batch 13: test events, message channels and drafts, door devices, sell at the door, decisions per day, admin fees

Branch `feat/scale-clubs-v2`, from 8c467bd6 (head `b10_cert_unlock`). Scope: BATCH12.md's "Still missing" list, plus the coordinator's `fee_from` item. Nothing was pushed or deployed, and prod was not touched.

## Items

| # | Item | Commit |
|---|------|--------|
| 1 | `events.is_test`: the club can mark an event as a test, and test events are left out of every platform figure | 5941a1a8 |
| 2 | F1.5: delivered/bounced counts for the cancel notice email | b6ee50b7 |
| 3 | F1.4: a theme on each written survey answer (keyword grouper, no AI) | 98fc050b |
| + | W2.1: `fee_from` and `has_multiple_prices` on event cards | 79f338b4 |
| 4 | F5: "door mode on N phones", and the test scans left out of the door figures | 8645eb40 |
| 5 | F8.4: "Sell at the door" on each ticket type; walk-up sales use it | 5e1e5ccb |
| 6 | F4.x messages: read rate, pushes left today, Food & breaks, "not in yet", WhatsApp/email channels, bounces, Save draft | 1aa1b8e7 |
| 7 | F3.5: decisions per day, plus a "For next time" note | 76c3b541 |
| 8 | Admin D18/G19: "Platform fees" this month and "Disputed money held back" | 7ff9d97c |
| 9 | Certificate samples under `samples/` expire after 30 days | 0ee52ada |

### 1. Test events
- `events.is_test` (bool, default false) and `events.test_source` (`club`, `demo`, `name_marker`).
- The migration marks the old test events:
  - events of the demo clubs (club login `{slug}@demo.myotherapp.in`) → `demo`;
  - events named `[TEST]…` → `name_marker`.
- `PUT /api/v1/events/{event_id}/test` `{is_test}` → `{is_test, test_source}`. Only the host can call it (co-hosts cannot). It is audited as `event.test`.
- The event summary carries `is_test` and `test_source`.
- Every platform figure now leaves test events out, through `app/api/events/test_events.py` (`not_test`, `payment_not_test`):
  - admin overview: live events, registrations, captured money, top clubs, refunds/failures, ratings;
  - admin insights trends;
  - `/admin/analytics`;
  - approvals `platform_figures`;
  - discover city stats;
  - analytics `platform_doors`;
  - the feedback benchmark;
  - the new platform fees (item 8).
- A club's own figures for its own event are unchanged.

### 2. Cancel notice counts
The `CancelNotice` state gains `email_delivered` and `email_bounced`, from `emails.service.outcome_counts`.

### 3. Feedback themes
- Each written answer gets one theme from a keyword grouper (`live/feedback_themes.py`). The themes are: Schedule, Queues, Food & breaks, Venue, Sound & screen, Speakers, Content, Organisation, Networking, Swag, Praise and Other.
- Answers are labelled when saved. The old ones are labelled in batches of 200 by the feedback sweep (`label_backlog`).
- `feedback_responses` gains `themes` (jsonb) and `themes_at`.
- Survey results gain `results.themes` (`[{key, label, themes: [{label, count}]}]`).
- Text items and the latest quotes carry `theme`.
- The AI labelling path was **not built** (it was optional).

### + fee_from
- Event cards gain:
  - `fee_from` (rupees, the lowest price among the ticket types that are not deleted, not hidden and still on sale);
  - `fee_from_paise`;
  - `has_multiple_prices`.
- They come from a grouped subquery LEFT JOINed into `card_extras`' first statement, so it adds no extra statement and no query per row. The statement-count budget tests stay green.
- They are **not** on the app's `EventListResponse` (only on discover/search cards).

### 4. Door devices and test scans
- New table `gate_devices`, one row per event and device. The gate's requests update `last_seen_at` at most every 30 s, from a background task after the response. A client may name itself with the `X-Gate-Device` header.
- `GET /api/v1/events/{event_id}/door-devices` lists them.
- The summary's `door_devices` is `{phones, kiosks, window_seconds: 120, last_seen_at}`.
- Analytics: a check-in before the doors open (`event_datetime - opens_before`) is a **test scan**. It is left out of the buckets, doors and vias, and counted in `test_scans {count, first_at, at, before}`.

### 5. Sell at the door
- `ticket_types.sell_at_door` (bool, default false) is in the create/update/copy/bulk-save paths and the club read.
- The gate context gains `door_ticket_types`.
- A walk-up takes `ticket_type_id`:
  - a type that is not for sale at the door gets 422 `TICKET_TYPE_NOT_AT_DOOR`;
  - with no id, the first door type is used;
  - with no door type, the old behaviour stays (no ticket type).

### 6. Messages (live updates)
- **Food & breaks:** update kind `food`.
  - Checked first: the app's `live_room.dart` shows an unknown kind as "Update" with the default icon, and the site uses `KIND[k] || "Update"`, so old clients do not crash.
- **"Not in yet":** audience `not_checked_in` (registered, not checked in). `audience` counts gain `not_checked_in`.
- **Channels:** `channels: ["push","whatsapp","email"]` on each update (optional; none means the push alone, as before).
  - Each person gets one channel: the push when they are on phones; else WhatsApp when they opted in, are not bounced and WhatsApp is configured; else email when they have a real address that has not bounced.
  - WhatsApp and email are sent by the job `live.update_channels` after the commit.
  - WhatsApp uses the existing `whatsapp.event_update` template (GuestNotices ref `update:{id}`, metered as `update`). Email is a broadcast message (`live_updates.email_message_id`).
  - `reach` records how many each channel was to reach.
- **Read rate and bounces:** each sent update in the club list carries:
  - `app_lines`;
  - `read {app, whatsapp: null, rate_pct}`;
  - `whatsapp {sent, failed}`;
  - `email {delivered, bounced}`;
  - `bounced`.
- **Save draft:** `status` is `draft` or `sent`. Drafts never reach the room, the banner or the inbox.
- **Pushes left today:** `pushes {per_day, used_today, left_today, last_sent_at, resets_at}`. See the risks section for what it actually counts.
- **Paging:** `GET .../live/updates` now pages by keyset on (sent_at, id): `?before=` takes the `next_before` from the last page. The first page also carries `drafts` and `pushes`.
- The room's feed is unchanged: it still uses `UpdateOut`, and the club gets the new `ClubUpdateOut`.

### 7. Decisions per day
- `GET /api/v1/events/registration/{event_id}/requests/decisions` → `{series, insight}`.
- `series` is one row per day in India: `{day, confirmed, declined, held}`.
  - It counts by `decided_at`. Declined means status `declined`. Every other decided request counts as confirmed (approved, and what an approval became: lapsed, withdrawn or closed).
  - `held` is a decision kept but not yet sent, counted on its `decision_at` day.
- `insight` holds:
  - `decisions`;
  - `busiest_day {day, decisions}`;
  - `median_hours` and `p90_hours` (from request to decision);
  - `late_share_pct` (the share decided in the last 4 days before the event);
  - `text` (one line).
- It takes two grouped reads.

### 8. Admin D18/G19, the definitions used
`GET /api/v1/admin/payouts/summary` gains:
- **`platform_fees`** = commission earned + plan revenue, **this calendar month in India**:
  - commission is the negated sum of `club_balance_entries` with kind `commission`, net of reversals, test events left out;
  - plan revenue is `subscription_charges.amount_paise - refunded_paise` for charges not `failed`;
  - the response is `{month_start, paise, rupees, commission_paise, plans_paise}`.
- **`disputes_held`** = the sum of `payment_disputes.amount_paise` whose status is open (`open`, `under_review`, `action_required`): `{paise, rupees, count, deducted_paise}`.
  - Every recorded dispute is on a platform-gateway payment, because only the platform's Razorpay sends the dispute webhook.
  - `deducted_paise` is what Razorpay actually took.

These are the default definitions from the task. The owner should confirm them (see the open questions).

### 9. Sample expiry
- `doc_cache_sweep.run_samples_if_due` deletes `samples/certificate/{event}/{ver}-{24hex}.(png|json)` last written more than `APP_SAMPLE_CACHE_DAYS` ago. The default is **30**; 0 turns it off.
- It runs once a day, on its own lock (`SAMPLE_CACHE_SWEEP` 773_153) and its own `scheduled_runs` row `sample-cache-sweep`.
- Any other key is left alone, and it never lists outside `samples/`.
- It runs from the existing sweep loop, whether or not `DOC_CACHE_DAYS` is on.
- The editor draws a sample again when it is next asked for.
- Do not also add a bucket lifecycle rule on `samples/` with another day count.

## Migrations

| Migration | Revises | Does |
|---|---|---|
| `b13_event_is_test` | `b10_cert_unlock` | columns `is_test`, `test_source`; partial index `ix_events_is_test` (CONCURRENTLY); backfill of demo and `[TEST]` events |
| `b13_feedback_themes` | `b13_event_is_test` | `feedback_responses.themes` and `themes_at`; partial index for the backlog (CONCURRENTLY) |
| `b13_gate_devices` | `b13_feedback_themes` | table `gate_devices`; FK added NOT VALID, then validated |
| `b13_door_tickets` | `b13_gate_devices` | `ticket_types.sell_at_door` |
| `b13_live_update_channels` | `b13_door_tickets` | enum values `updatekind.food` and `audience.not_checked_in` (autocommit); `live_updates.status`, `channels`, `reach`, `email_message_id`; FK NOT VALID, then validated |
| `b13_commission_ix` | `b13_live_update_channels` | `ix_club_balance_entries_commission` (occurred_at) WHERE kind='commission' (CONCURRENTLY) |

- New head: **`b13_commission_ix`**.
- Each migration was proven up/down/up on a scratch Postgres 16 DB with seeded rows (a demo club, a `[TEST]` event, live updates of the new kinds, a draft). The scratch DBs were dropped afterwards.
- `b13_live_update_channels`' downgrade deletes drafts, maps `food` to `general` and `not_checked_in` to `registered`, and rebuilds both enum types.
- `scripts/check_migrations.py` reports no new findings. The 2 it lists come from earlier migrations.

## Deploy notes
- Deploy with **`migrate=true`**. requirements.txt is unchanged.
- The `is_test` backfill marks the demo clubs' events, so **admin platform numbers will drop** by whatever the demo events contributed. This is intended.
- The samples sweep is **on by default (30 days)** and deletes from the bucket within about 10 minutes of the first start. Set `APP_SAMPLE_CACHE_DAYS=0` to hold it.
- Update WhatsApp messages need the `event_update` template approved on Meta and WhatsApp configured. Without that, those people fall through to email.

## Endpoints (new or changed)
- `PUT /api/v1/events/{event_id}/test` (host only).
- `GET /api/v1/events/{event_id}/door-devices`.
- `GET /api/v1/events/{event_id}/live/updates`: gains `?before=`, `drafts`, `pushes` and `next_before`; items are `ClubUpdateOut`.
- `POST /api/v1/events/{event_id}/live/updates`: gains `channels`, kind `food` and audience `not_checked_in`.
- `GET /api/v1/events/{event_id}/live/updates/reach?audience=&channels=`.
- `POST /api/v1/events/{event_id}/live/updates/drafts`, `PATCH .../drafts/{draft_id}`, `POST .../drafts/{draft_id}/send`, `DELETE .../drafts/{draft_id}`.
- `GET /api/v1/events/registration/{event_id}/requests/decisions`.
- `GET /api/v1/admin/payouts/summary`: gains `platform_fees` and `disputes_held`.
- Additive fields elsewhere:
  - event summary: `is_test`, `test_source`, `door_devices`;
  - analytics figures: `test_scans`;
  - cancel notice: `email_delivered`, `email_bounced`;
  - survey results: `themes` and `theme`;
  - event cards: `fee_from`, `fee_from_paise`, `has_multiple_prices`;
  - ticket types: `sell_at_door`;
  - gate context: `door_ticket_types`;
  - walk-up: `ticket_type_id`.
- Every new club event route is classified in the co-host table.

## Notes and risks
- **Pushes left today:** no per-club daily push limit exists. The only daily cap is `LIVE_NOTIFY_PER_DAY` (10) go-live pings per event per India day, and that is what `pushes` reports. Live updates themselves are limited only at 60/hour per account. If Figma's "4 pushes left today" means a club-wide cap on updates, that cap has to be decided and built.
- **Test scans** are any check-in before the doors open (`event_datetime - opens_before`). A real early admission is counted as a test scan.
- **WhatsApp read rate** is `null`, because read receipts are not stored per notice yet.
- **Theme grouper:** it is keyword-based and English only, so it will misfile some answers. `Other` catches the rest.
- **`fee_from`** is not on the app's event list payload.
- **Old clients and new live update values:** an old dashboard posting updates is unaffected. An old client reading the club list gets extra fields, which are additive.
- `tests/test_live.py` compared the whole updates page. That test was changed to compare the old keys, since `audience` gained `not_checked_in`.

## Tests run (targeted, one process at a time)
- All `tests/test_batch13_*.py`: test events, cancel notice, feedback themes, fee_from, door devices, door tickets, update channels, decisions, platform fees, sample sweep.
- Plus:
  - `test_live*.py`, `test_announcements_page.py`, `test_hot_reads.py`;
  - `test_cohost_routes.py`;
  - the approvals suites;
  - `test_batch7_payouts.py`;
  - `test_doc_cache_sweep.py`, `test_cov_sweeps.py`;
  - the admin overview, discover (including the statement budgets), checkins, ticketing, feedback and closeout suites run in items 1–5.
- All green.

## Open questions (owner)
1. **W12.3, ticket transfer on the website:** skipped, needs an owner decision (who may transfer, until when, paid tickets, and whether the old QR is voided).
2. **G16/G17 product gaps:** skipped, need an owner decision.
3. **D18 definitions:** is "Platform fees" commission + plan revenue for the calendar month in India, net of plan refunds? Is "Disputed money held back" the open dispute amount (or the amount Razorpay actually deducted, which is also returned)?
4. **"Pushes left today":** keep it as the go-live ping cap, or add a real per-club daily cap on updates?
5. **Test scans:** is "before the doors open" the right line, or should test scans be marked explicitly at the door?
6. **AI theme labels:** build the optional Gemini pass on top of the keyword grouper?
