# Batch 7: club payouts (platform gateway), admin Home fields, weekly alerts

Branch `feat/scale-clubs-v2`, after batch 6 (BATCH6.md, head `add904bc`, migration `b6_club_teams`). Same rules: backward compatible (new fields optional, old routes answer as before), indexes CONCURRENTLY, foreign keys and checks NOT VALID then validated, keyset paging with an index behind every new list, targeted pytest only, a commit per item. Money is in integer paise, append-only and keyed so that everything is idempotent, and audited. Nothing was pushed or deployed, prod and the real Razorpay were not touched, and no money moves: a payout run only makes records.

Owner decisions applied (8 Dec, MASTER_PLAN "PAYOUTS REVERSED"). D18/D20, skipped in batches 4 and 6, are now built. PARITY O13 ("no clawback") is superseded for clubs on the platform gateway.

## How club gateways work today (read before designing)

- A club's own Razorpay is a `club_payment_gateways` row (migration `club_gateways`). Keys are Fernet-encrypted. At most one row per club is live.
- New orders go to the club's own account when it has an `active` row (`payment_gateways.service.routing_gateway`). Otherwise they go to the platform's account.
- **Which account took the money is recorded per order:** `payment_orders.payment_gateway_id` (null means the platform's). `for_order` refunds through that same account, even after the club changes or disconnects its keys.
- The money ledger (`ledger_entries.gateway_id`, `ledger_platform_monthly.club_gateway`) carries the same split.
- Before this batch, `admin_ops/payouts.py` already worked out what the platform owes each club, on read, from the payment rows:
  - net = gross − Razorpay fee (read, or estimated at 2.36%) − refunds − lost chargebacks;
  - payouts were recorded by hand (`club_payouts`, void never delete).
  - There was no hold, no schedule, no status, and no ledger.
- Club refunds (`club_ops/refunds.py`) already refund platform-gateway payments through the platform's Razorpay. Batch 4's `refuse_admin_actor_refund` refuses only admins, whether calling directly or acting as the club. It is unchanged, and the tests prove both halves.
- **No platform commission rule exists anywhere in the code.** The only deduction is Razorpay's own fee, which the old statement already passed on to the club. Batch 7 keeps that rule and adds no commission (`summary.commission: null`).

## Items

| # | Change | Endpoints / fields | Migration | Tests | Status |
|---|---|---|---|---|---|
| 1 | **Club balance ledger** | See the ledger section below the table. | `b7_club_balance` | test_batch7_payouts | done |
| 2 | **Payout run** | Runs once a day after 06:00 IST, on one worker (`scheduled_runs` `club_balance.run`, xact lock `PAYOUT_RUN`), behind the runtime switch `payout_runs` (default **on**). A club gets a payout when its released open entries sum above zero; the details are below the table. A club at zero or below gets nothing, and its negative balance carries forward. Statuses go due → sent, or due/sent → failed, or sent → returned. Failed and returned post `payout_back` (+), so the next run pays the money again. | `b7_club_balance` (club_payouts columns + `uq_club_payouts_run`) | test_batch7_payouts | done |
| 3 | **Refunds after payout** | A refund on an event past its hold is available at once, so it comes off the next payout. Before the hold ends it nets into what is still held for the event. The refund itself goes to the guest through `for_order`, which means the platform's Razorpay for these payments (unchanged). See the refund-preview note below the table. Batch 4's 403 CLUBS_REFUND still blocks admins, directly or acting as the club, and does not block the club (test_club_refunds `test_clubs_refund_admins_do_not`, unchanged and green; test_batch7 also reads the line as the club). | none | test_batch7_payouts, test_club_refunds | done |
| 4 | **Own keys: nothing owed** | Decided per payment: an order with `payment_gateway_id` never enters the balance (a test proves the ₹999 own-account payment is absent). `payments_to` (`platform`/`club`) is on the club and admin reads. A club that later moved to its own keys is still paid what the platform took for it earlier (see open questions). | none | test_batch7_payouts | done |
| 5 | **Admin + club endpoints** | Admin (read: any admin; write: MANAGE_MONEY, audited `payout.sent` / `payout.failed` / `payout.returned` / `payout.run`): see the endpoint list below the table. Club (`ClubAuth`, under `_MONEY` policy by path): `GET /clubs/finance/payouts?limit≤100&after` → `{payments_to, balance, next_payout, hold_days, items, next}`, and `GET /clubs/finance/payouts/{id}` → the lines. Admin names are stripped from the club's view. | `b7_club_balance` | test_batch7_payouts | done |
| 6 | **H1 admin fields** | See the H1 field list below the table. | `b7_overview_ix` (`ix_registrations_attended_on`, CONCURRENTLY) | test_batch7_admin, test_admin_console, test_batch6_admin, test_admin_overview | done |
| 7 | **Weekly alert digest** | `event_alerts.DIGEST_EVERY` is now 7 days (was 24 h). A digest carries at most 12 events (was 8), with the subject "This week: N new events for …". `club_next` stays a single mail, checked hourly. Alert items gain `frequency` (`weekly` \| `once`) and `next_run_at`. | none | test_event_alerts | done |
| 8 | **ask_owner_mail HIGH** | `support.ask_owner_mail` now runs at `priority=jobs.HIGH` (test_jobs table updated). | none | test_jobs | done |
| + | Perf | The balance sync finds an order's event with one lookup on `ix_registrations_payment_receipt`, not the statement's grouped scan of all registrations. | none | test_batch7_payouts | done |

**Item 1, the club balance ledger:**
- `club_balance_entries` is append-only: a trigger refuses UPDATE, DELETE and TRUNCATE.
- Each entry has a unique `entry_key`. Amounts are signed integer paise from the club's side.
- Kinds:
  - `sale` (+gross)
  - `fee` (−, Razorpay's fee read, else estimated and marked `estimated`)
  - `fee_adjust` (read fee − estimate)
  - `refund` (−; club refunds, admin part refunds, the rest of a payment refunded in full)
  - `chargeback` (− lost disputes)
  - `payout` (−)
  - `payout_back` (+ failed, returned or voided)
- Store and merch money is in the sale: it rides on the same payment.
- Entries are posted by a 5-minute leader-only sync (`club_balance.service.loop`, lock `CLUB_BALANCE_SYNC`). The sync walks each source from a watermark (`scheduled_runs` `club_balance.sync`). Once caught up it re-reads 15 min behind; while behind it walks on by keyset. The first pass backfills history.
- Hand-recorded payouts (`POST /admin/payouts/clubs/{id}`) and voids also post inline.
- `club_balance_open` is the run's work list. `club_payout_items` (append-only) records which entries each payout took.
- An entry counts toward a payout once `not_before` has passed **and** its event ended `payout_hold_days` ago (runtime, default 7). The hold is read from the event each time, so an event that moves later is held later.

**Item 2, the payout a run makes.** It is all one transaction per club:
- a `club_payouts` row with `status=due`, `origin=run` and `run_on` set, at most one per club per day;
- its `payout` entry;
- the items;
- the open rows deleted.

**Item 3, the refund preview.** It is shown for clubs on the platform gateway:
- `GET /events/{id}/payments` gains `payout {event_released, release_at, from_next_payout, next_payout_on, line: taken_from_next_payout | comes_off_this_event_payout}`.
- Each payment gains `from_next_payout`, which is true only for a platform-gateway payment on a released event.

**Item 5, the admin endpoints:**
- `GET /admin/payouts/summary` (M1/M4 tiles) → `held`, `available` (below zero means carried forward), `owed`, `paid_out_this_month` (sent, India month), each in rupees and in `*_paise`. Also `owed_payouts`, `owed_clubs`, `clubs_carrying_negative`, `next_payout_run_at`, `runs_on`, `hold_days` and `commission: null`.
- `GET /admin/payouts/records?status=due|sent|failed|returned|void&club_id&origin=run|manual&limit≤200&after` (M4). Keyset on (created_at, id) desc, served by `ix_club_payouts_created` / `ix_club_payouts_status_created`. Adds `counts` per status and `due_amount`.
- `GET /admin/payouts/records/{id}` (MS1 per payout). Event lines show sales, fees, refunds, chargebacks, net and `paid_before`. `carried_forward` shows refunds after payout, payouts made by hand, payouts back and fee corrections.
- `POST /admin/payouts/{id}/sent {reference, paid_on?, note?}`. It is idempotent with the same reference. 409 PAYOUT_ALREADY_SENT / PAYOUT_NOT_DUE / PAYOUT_VOID; 422 PAYOUT_IN_FUTURE.
- `POST /admin/payouts/{id}/failed {reason, outcome: failed|returned}`. It is idempotent. `returned` applies only to a sent payout; otherwise 409 PAYOUT_STATE.
- `GET /admin/payouts/clubs/{id}/balance?kind&limit≤200&after` (MS1 lines). Keyset on id, served by `ix_club_balance_entries_club`. Returns `payments_to`, `balance`, `next_payout {on, amount}` and the lines, each with `in_payout`.
- Old routes are unchanged in shape. The old overview and statement now count `paid_out` from **sent** payouts only, so a due run payout is still "outstanding" there.

**Item 6, the H1 fields:**
- `/admin/overview` `today` gains `check_ins_last_week` and `new_users_week` (both over the last 7 days), plus `collected_tickets` and `collected_plans` (flat copies of `collected_split`).
- `/admin/needs-you`:
  - `flagged_content.top_reason` and `refunds_failed.top_reason` (the commonest reason or error);
  - `jobs_stuck.job_name` (the commonest name among stuck jobs and jobs dead in the last 24 h);
  - a new queue, `payouts_due` ("Payouts to record").
- `/admin/health`:
  - `mail.today` (the same figures as `last_24h`, counted since India midnight, `delivered_pct` included);
  - `push.sent_today` and `push.limit_per_day`.

## Migrations

Chain after `b6_club_teams`: `b7_club_balance` → `b7_overview_ix` (head).

**`b7_club_balance`:**
- Three new tables, made with their indexes, and the append-only triggers.
- `club_payouts`:
  - new columns: `status` (default `'sent'`) and `origin` (default `'manual'`), both constant defaults so only the catalogue changes; and `run_on`, `sent_at/by`, `failed_at/by` and `failure_reason`, all nullable.
  - `paid_on` and `reference` become nullable.
  - Checks `ck_club_payouts_status` and `ck_club_payouts_sent_ref` (a sent payout has both a date and a reference).
- Foreign keys: `sent_by` and `failed_by` to users, and `club_payout_items.payout_id`.
- CONCURRENTLY indexes, each rebuilt if INVALID:
  - `uq_club_payouts_run` (club_id, run_on) WHERE origin='run'
  - `ix_club_payouts_created`
  - `ix_club_payouts_status_created`
  - `ix_payment_logs_updated` (updated_at, id)
  - `ix_club_refunds_processed` (processed_at, id) WHERE succeeded
  - `ix_payment_fees_fetched`
- Downgrade gives `paid_on`/`reference` NOT NULL back only if no row lacks them.

**`b7_overview_ix`:** `ix_registrations_attended_on` WHERE attended_on IS NOT NULL, CONCURRENTLY.

**Proven on a scratch DB (local Postgres 16, 8 Dec).** On a fresh `moa_b7_chain`, ran `upgrade b6_club_teams` from empty, then `upgrade head` (2 steps), `downgrade b6_club_teams`, and `upgrade head` again. Results:
- No errors, and one head.
- After the downgrade, the new tables and indexes are gone and `paid_on` is NOT NULL again.
- 0 indexes with `indisvalid = false` and 0 constraints with `convalidated = false`. All 8 new indexes are present, as are 3 checks, 3 foreign keys and 4 triggers.

EXPLAIN with seqscan off:
- Payouts list: `ix_club_payouts_created` (backward), or `ix_club_payouts_status_created` with a status filter.
- Balance lines: `ix_club_balance_entries_club` (backward).
- Sync walks: `ix_payment_logs_updated`, `ix_club_refunds_processed` (index only) and `ix_payment_fees_fetched`.
- Order to event: `ix_registrations_payment_receipt`.
- Week of check-ins: `ix_registrations_attended_on`.

The scratch DB was dropped.

Lock notes: everything runs under `SET LOCAL lock_timeout = '3s'`. The `DROP NOT NULL` steps and the NOT VALID adds are catalogue-only. `ix_payment_logs_updated` is built CONCURRENTLY on a busy table, so expect it to take a while on prod. Deploy needs `migrate=true`. requirements.txt is unchanged.

## Frontend notes

- **Admin**
  - Un-skip D18/D20.
    - **M1:** Owed to clubs is `summary.owed`, with `owed_clubs`. "Where the money is" shows Held (`held`), Paid out this month (`paid_out_this_month`) and Next payout run (`next_payout_run_at`). "Payouts to record" uses the needs-you `payouts_due` queue.
    - **M4:** the list is `/records` (tabs: due/sent/failed/returned; `counts`). Add Mark sent (reference, date) and Mark failed (reason; returned when it was sent). "Record a payout" by hand stays (`POST /clubs/{id}`).
  - **MS1:** add a balance card and a lines table (`/clubs/{id}/balance`), and per-payout lines (`/records/{id}`). The old statement and CSV stay.
  - **M2:** the "taken from the club's next payout" line comes back only for platform-gateway clubs. Admin ticket refunds are still off (CLUBS_REFUND), so the admin drawer does not show it. See the open questions.
  - **H1:** the new `today`, needs-you and health fields.
- **Club dashboard**
  - Money page "Payouts" section (`/clubs/finance/payouts`):
    - balance tiles (held, available or "carried forward" when below zero, owed, paid out this month);
    - next payout (`next_payout.on`/`amount`);
    - history with a row detail (`/{id}`).
  - When `payments_to = "club"`, show that the money goes straight to the club's Razorpay and nothing is owed.
  - Refund dialog: when `payout.line == "taken_from_next_payout"` and the row's gateway is platform, show "This is taken from your next payout".
- **Website and app**
  - Alerts copy says weekly. "My alerts" can show `frequency` / `next_run_at`.

## Notes / risks

- **The first run after deploy pays history.** The first sync backfills every platform-gateway sale, so the next 06:00 IST run makes a due payout for every club still owed money from events more than 7 days old. Payouts already recorded by hand are deducted. Money settled off-system but never recorded shows as owed. Admins can mark those payouts sent with the old reference, or the owner can turn `payout_runs` off before deploying and check `summary` first.
- Fees are estimated (2.36%) until "Fetch fees" reads Razorpay's. Fetching stays a manual button. A later read posts `fee_adjust` into the next payout.
- No commission. The only deduction is Razorpay's fee, as the old statement did.
- `refund_window_days` (30) is longer than the 7-day hold, so refunds on days 7–30 come off the next payout. A club with no further sales keeps a negative balance, and nothing collects it.
- A dispute that is lost and later won is not reversed automatically.
- Cancel state (`GET /events/{id}/cancel`) does not carry the payout line. Cancelling an event that ended over 7 days ago is rare.
- A run's due payout can be voided (its money comes back). Prefer Mark failed.
- No bank-transfer API exists. None was added, and nothing moves money.
- Not run: the full suite (about 1 hour). Targeted suites are green:
  - test_batch7_payouts (8), test_batch7_admin (3)
  - test_admin_ops_payouts, test_club_refunds, test_club_gateway
  - test_club_access, test_cohost_routes, test_permission_hardening, test_admin_roles_finance_content (1065 together)
  - test_cov_sweeps (new loop row), test_lock_keys, test_jobs, test_admin_ops_settings
  - test_admin_console, test_batch6_admin, test_admin_overview, test_event_alerts
  - test_event_cancel, test_finance, test_support_desk

## Open questions (owner)

1. **Razorpay's fee:** should it come off the club's payout (as now, carried over from the old statement), or should the platform absorb it?
2. **Commission:** none exists. Should there be one?
3. **History:** should the first run pay everything still owed since the start, or only events after a cut-off date?
4. **Clubs that switched to their own keys:** they are still paid what the platform took for them earlier (per payment). Is that right, or should they be left out entirely, as decision 4 reads?
5. **Negative balance with nothing more to sell:** should the club be invoiced, or should it be left carried forward?
6. **Run time:** is 06:00 IST right, and should the hold be counted from the event's end (as built) or its start?
