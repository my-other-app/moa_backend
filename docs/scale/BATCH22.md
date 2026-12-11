# Batch 22: the redesigns' last asks (M5, RV1, admin, app Explore, club tickets)

Branch `feat/scale-clubs-v2`, on top of batch 21 (`ef305988`). Nothing was pushed or deployed. Prod and every real `.env` were left alone.

**Migration `b22_admin_asks`** (revises `b21_admin_fields`). Deploy with `migrate=true`.

## Migration `b22_admin_asks`

| Change | Notes |
|---|---|
| `payment_disputes.card_last4` varchar(4) | nullable (M5) |
| `tracking_links.ticket_type_id` integer, FK `ticket_types` SET NULL | nullable (G23 short links) |
| `uq_tracking_links_ticket_type (ticket_type_id) WHERE ticket_type_id IS NOT NULL AND is_deleted = false` | unique, CONCURRENTLY |
| `ix_speaker_profiles_city (city) WHERE deleted_at IS NULL AND city IS NOT NULL` | CONCURRENTLY (SPL1 `cities`) |
| Table `game_prizes` (`id`, `event_id`, `registration_id`, `game`, `given_at`, `given_by`, `created_at`) | new table; `uq_game_prizes_player (event_id, registration_id, game)` and `ix_game_prizes_event_game` built with it |
| 4 FKs | tracking_links → ticket_types (SET NULL); game_prizes → events, registrations (CASCADE), users (SET NULL). Added NOT VALID, then validated outside the transaction. `lock_timeout` 3 s. |

**Proven on scratch DB `moa_b22_scratch`** (dropped afterwards):
1. Base → `b21_admin_fields`; seeded a dispute and a tracking link (FKs off for the seed).
2. → `b22_admin_asks`: both old rows read null in the new columns; all 4 FKs validated; the 4 indexes valid; an unknown event refused by `fk_game_prizes_event`.
3. Down to `b21_admin_fields`: the table, both columns and the index gone; both rows kept.
4. Up again to `b22_admin_asks`.

`scripts/check_migrations.py`: no new findings (the 2 it lists are older).

## 1. M5 disputes (`GET /admin/disputes`, `GET /admin/disputes/{id}`)

| Field | What |
|---|---|
| `?state=answer\|waiting\|won\|lost` | Overrides `status`. answer = `open`, `action_required` (Razorpay waits for evidence); waiting = `under_review`; won = `won`; lost = `lost` + `closed` (Razorpay's word for a dispute the merchant accepted). answer/waiting sort by deadline, won/lost latest first. |
| `counts` {answer, waiting, won, lost} | one grouped count by status, the `q` search applied |
| `state` | each row's view |
| `payer_says` | Razorpay's `reason_description` (the cardholder's claim as Razorpay words it) |
| `plan_name`, `charge_for` | subscription disputes: the charge's plan; "December" (the India month of a monthly charge) or "the year from Dec 2026" (yearly). Null for tickets. |
| `charged_at` | the subscription charge's `charged_at`, or the ticket payment's time |
| `card_last4` | from the webhook's `payload.payment.entity.card.last4` when Razorpay sends it (stored); else a card ticket payment's `payment_details.card.last4`; else null |
| `card_owner` {name, role} | subscription: the club account's name, "club owner"; ticket: the paying account's name, "guest"; null when unknown (a guest checkout with no account) |
| `earlier_disputes` | disputes on the same club opened before this one |
| `club.plan_name`, `club.plan_since` | the club's plan now (admin_console.club_plans rules); since = activation (paid/comp) or trial start; null on Free |

Cost: one keyed read each for charges, logs (+orders, users), club owners, current plans, subscriptions; one grouped self-join for `earlier_disputes` on `payment_disputes.club_id`.

## 2. RV1 revenue (`GET /admin/revenue`)

| Field | What |
|---|---|
| `mrr_last_month_paise`, `arr_year_ago_paise` | **From the ledger** (`revenue.ledger_mrr_at`): there is no history of subscription rows. At a moment: each Razorpay subscription's latest kept payment (paid less refunded; never a failed one) whose cycle still covered it, a monthly one taken in the 35 days before, a yearly one in the 366 days before at a twelfth. Last month = the last instant of last month (India); a year ago = this moment a year back (×12). One range read on `subscription_charges.charged_at`. Close to, but not the same source as, today's `mrr_paise` (which counts past-due payers in grace). |
| `counts.at_risk_paise` | MRR of paying subscriptions that are past due |
| `counts.in_grace_first_ends_at` | the soonest grace end still running |
| `upcoming_renewals.next_14_days` {count, amount_paise, items} | active renewing subscriptions due in 14 days; `items` the soonest 5: `club {id, name}`, `plan_name`, `cycle`, `renews_at`, `retry_at` (**always null**: Razorpay decides its retries and doesn't tell us), `amount_paise` (last charge, else the price) |
| `by_plan[]` per cycle | one row per (plan, cycle) with anyone on it, plus `cycle` and `price_paise` (the plan's list price for that cycle). A plan with nobody: one monthly row. Pro shows twice on the old page (owner: fine). |
| `series[].credits_paise` | credit packs kept (paid less refunded) by India month; one grouped read on `ix_message_credit_purchases_paid` |

## 3. Admin additions

**S4 settings history `note`.** `PUT /admin/settings/{key}` takes `{value, note?}` (≤200); `DELETE /admin/settings/{key}?note=`. Kept in the audit entry's details (only when given) and returned on each `history[]` item.

**S5 Trash.**
- `GET /admin/trash/deleted-by` items add `how` (`deleted`, or `rejected` for a club turned down via `club.reject`), `reason` (the reason given on the rejection; null for a plain delete), and `removed_for_good_at` (from the `{kind}.purge` audit entry; null while it is in the Trash).
- **New `DELETE /admin/trash/{club|event|org|speaker}/{id}`**, reason as JSON `{"reason": …}` or `?reason=` (3–300 chars).
  - Owner only (DESTROY + MANAGE_ADMINS); others 403 `OWNER_ONLY`.
  - 422 `REASON_REQUIRED`; 404 `NOT_IN_TRASH` for a live or unknown item; 404 `UNKNOWN_KIND`.
  - **409 `STILL_REFERENCED`** with `errors.tables` (the first 5) while any row in any table points at it through a foreign key (looked up from `pg_constraint`; one `EXISTS … LIMIT 1` per referencing column). A delete that races a new reference is caught (IntegrityError) and answers the same.
  - Audited as `{kind}.purge` with the reason and name. Answer: `{kind, id, name, removed_for_good_at, reason}`.
  - In practice a club or event with any history (events, registrations, payments, followers…) is refused; a rejected application with nothing attached can go.
- **No timed purge exists**, so nothing has a future `removed_for_good_at` (see owner questions).

**S6 integrations.**
- `GET /admin/integrations/clubs` rows: `since` (allocation `created_at`), `requests_30d`, `requests_per_min` (today's requests over the minutes since midnight India, one decimal), `webhook_failing` (an enabled endpoint with `failing_since`). Two reads for the list (grouped sum on `ix_partner_usage_daily_club`; failing endpoints' partial index).
- `GET /admin/integrations/usage` adds `previous_requests`: the same number of days just before the window.

**S7 backups.**
- `POST /admin/backups` takes an optional `{label}` (≤120). The label and `created_by {id, name}` are kept in a sidecar `.{name}.meta.json` beside the dump, like the pin (no table; survives a restore). The nightly run has `created_by` null.
- Each item: `label`, `created_by`, `expires_at` (created + `keep_days`; null when pinned or no age limit). The list: `keep_days`.
- **New setting `APP_BACKUP_KEEP_DAYS`** (default 0 = no age limit, `keep_days` null). When set, `scripts/backup.py`'s prune also deletes dumps older than that, never the newest and never a pinned one (still only after a good off-site upload). Owner step: set `APP_BACKUP_KEEP_DAYS=30` on the box if the 30 days the design shows is wanted.

**SPL1 speakers `cities`.** On page 1 of `GET /admin/speakers`: the trimmed cities of speakers not merged and not in the Trash, most speakers first, at most 50 (`ix_speaker_profiles_city`). Not on later pages or the xlsx.

## 4. App Explore D2–D5

No spec beyond PROGRESS.md's one-liners existed, so these shapes are mine; the app reads all of them as optional.

**D2 place sheet counts: new `GET /discover/places`** (public, 120/min, `Cache-Control: public, max-age=300`, kept 5 min server-side).
```
{"places": [{"slug": "kochi", "name": "Kochi", "state": "Kerala", "lat": 9.98, "lng": 76.3, "radius_km": 25,
             "upcoming": 14, "upcoming_capped": false}, …],
 "online": 6, "online_capped": false}
```
The cities are `app/core/cities.py` (same list and order as the app's `discover_cities.dart` and the website's city pages, Kerala first); each count is the events the search would show within that city's own radius, capped at 1,000.

**D3 no results: `relax` on `GET /discover/events`.** Only on a first page (no `after`, offset 0) with `total == 0`; null otherwise.
```
"relax": [{"drop": "q", "total": 3, "total_capped": false}, {"drop": "price", "total": 1, …}, {"drop": "radius", "total": 0, …}]
```
`drop` is one of `q`, `when` (the day/dates), `category`, `topic` (or `interest`), `type`, `price`, `radius` (anywhere), listed only for filters that are on, in that order. Each is the count with every other filter kept. Words are matched by Postgres here even when Meilisearch is on.

**D4 topic page: `GET /interests/topics/{slug}`** adds `followers` (people who picked any of its interests; kept 10 minutes per topic; one read on `ix_user_interests_interest`) and `following` (the signed-in reader picked one; null signed out). Signed in, the answer is `Cache-Control: private, max-age=60`. Not on the `/interests/topics` list.

**D5 clubs directory: `GET /discover/clubs`** cards add `group` and `group_kind`:
- `"At CET"`, `college`: the club belongs to the signed-in reader's college (their profile's organisation), its short name else its name;
- `"Around Kochi"`, `around`: otherwise, the city of the place the list is for (`where.city`);
- both null when signed out with no place.
The order is unchanged; the app groups. Two keyed reads per page.

## 5. Club ticket and update asks

| Ask | Where | What |
|---|---|---|
| `short_link` (G23) | `GET /events/{id}/ticketing/types` (`TicketTypeOut`) | A hidden type's short link, `{POSTER_LINK_BASE or PUBLIC_SITE_URL}/l/{code}`, i.e. **`https://myotherapp.in/l/AB12CD34`** in prod: the same domain and path the "I'm attending" posters print. The website forwards `/l/<code>` to the API's tracking-link route, which counts the click and lands on the event page with `ticket_type` and `ticket_key`. It is a tracking link (kind `ticket_type`, named "Ticket link · {type}") so it shows on the club's Tracking links page with clicks and sign-ups. Made the first time the organiser's list shows the hidden type (one per type, advisory lock + unique index); door staff (`links=False`) get none. Shown types: null. |
| `sell_at_door` | ticket types | Already there (an earlier batch): settable on PUT and returned. No change. |
| `walk_ins` per type | `GET /events/{id}/ticketing/sales` | `types[].walk_ins` and `totals.walk_ins`: registrations made at the door (`walk_up`, or the walk-up address domain), in the same grouped read. |
| `ended_at` | event summary (`/analytics` console summary) | Null before the scheduled end; after it, the scheduled end or the last admission after it within the door's `close_after_minutes`, whichever is later. One read on the check-ins' event/time index. Nothing records a door being shut by hand, so the last admission stands in for it. |
| updates reach per channel | `GET /events/{id}/live/updates` | `reach: {checked_in: {push, whatsapp, email, none}, not_checked_in: {…}, registered: the sum}`: what a send on every channel would reach now. First page only. Two audience reads (registered = the two added). |
| per-update read %, bounced, channels | update items | Already there (batch 13/21): `read_pct`, `bounced`, `channels`. No change. |

## 6. Decided follow-ups (owner, 11 Dec)

- **Prize given tick.** Table `game_prizes`, one per player and game.
  - `POST /events/{id}/games/prizes/{cards|hunt}/{registration_id}`: tick (idempotent; a second tick keeps the first time and giver). 422 `BAD_GAME`, 404 `NOT_REGISTERED`.
  - `DELETE` the same path: untick (`{removed}`).
  - `GET /events/{id}/games/prizes?game=cards`: the ticks.
  - The board export CSV gains a "prize given" column.
  - Admin GM1 `cards.prizes_claimed` now counts the Hero Cards ticks at the range's events (was null).
- **`daily_takings`**: the body now ends "refunds ₹X · net ₹Y"; `data` adds `gross_paise`, `refunds_paise`, `refunds_count`, `net_paise`. The title is unchanged (NT1's fixture). Refunds = ticket and store refunds made that India day (`payment_refunds.created_at`). Plan and credit refunds have no time of their own (kept on the charge), so they are not in a day's figure. An alert also goes on a day with refunds but no takings.
- **"This term"** stays Jan–Jun / Jul–Dec. No change.
- **by_plan showing Pro twice** on the old page: accepted, built (item 2).

## Tests (targeted, one process at a time)
- **New `tests/test_batch22.py` (16):** dispute views/counts/facts; subscription dispute plan/month/owner; ledger MRR + credits by month; settings note; trash how/reason + purge (refused while referenced, owner only, reason required); integrations figures; backup label/author/expiry; prune by age; speaker cities; place counts; relax; club groups; topic followers/following; short links + walk-ins + reach + ended_at; prize tick; daily takings gross/refunds/net.
- **Updated:** `test_revenue.py` (new counts keys, by_plan per cycle, series `credits_paise`, response keys), `test_discover.py` (card `group`/`group_kind`), `test_batch20_b.py` (`prizes_claimed` 0).
- **Run:** disputes + list sorting + revenue + batch22 (30); ledger (22); backups/backup_schedule/backup_offsite/batch6_admin/admin_ops_settings/partner_api/admin_roles (142 passed; see below); settings + batch22 + speakers ×3 + admin_console (71); discover + topics_discover + discovery_polish + discover_cache_json + batch22 (95); discover_scale + discover_integrity; ticketing, batch21_club, batch13_update_channels, live, event_analytics, console_analytics (68); tracking_links, site_tracking, hot_reads, closeout, live_notify (48); games cards/hunt/access (69); batch20_b (9).

**Failing on a clean tree too (not caused here):**
- `test_backup_offsite.py` drills and `test_backup_schedule.py` (2): the local `pg_restore` rejects `transaction_timeout` (client/server version mismatch on this Mac), and the Discord alert test.
- `test_discover_scale.py::test_statements_per_request_do_not_grow_with_the_number_of_events`: `/discover/home` makes 33 statements against a budget of 32, also with this batch's discover changes reverted.

## Deploy notes
- `migrate=true` (`b22_admin_asks` after `b21_admin_fields`). requirements.txt unchanged.
- Optional env: `APP_BACKUP_KEEP_DAYS`.
- The website must forward `/l/<code>` (it already does for posters); ticket short links use the same path.

## Owner questions
1. **Trash auto-purge.** The S5 design shows "removed for good on {date}" 30 days ahead. Nothing deletes on a timer today, and with the integrity rule most real clubs/events can't be deleted for good at all (they have history). Want a timed purge of items with nothing attached, or keep `removed_for_good_at` as "when an owner deleted it"?
2. **Dispute `payer_says`** is Razorpay's reason description, not the customer's own words (Razorpay doesn't pass those). OK?
3. **`retry_at`** on renewals is always null: Razorpay doesn't tell us its retry dates. Drop it from the design, or show a guess (e.g. +2 days)?
4. **Backups `keep_days`**: set `APP_BACKUP_KEEP_DAYS=30` on the box?
5. **`ended_at`** uses the last admission after the end as "the door shut". Want an explicit "Close the door" time recorded instead?

## Owner/coordinator answers (11 Dec, recorded in batch 23)
1. Trash: keep `removed_for_good_at` as when an owner deleted it; no timed purge.
2. `payer_says` = Razorpay's reason description: OK.
3. `retry_at` stays null; the frontends hide it (no guesses).
4. (Backups `keep_days`: still the owner's box setting.)
5. `ended_at` keeps the last-admission rule.
