# Batch 16: the optional fields the admin redesign reads

Branch `feat/scale-clubs-v2`, on top of batch 15 (head `b15_event_decide_by`). Scope: the fields and filters the admin redesign (moa_web `feat/admin-redesign`, `apps/admin`) already reads as optional. Code commit: f97d84eb. Shapes were taken from its gateway fixtures in `apps/admin/e2e/fixtures` (N1, M4, B1, P1, S1, M2). Nothing was pushed or deployed, and prod was not touched.

## Items

| Screen | Endpoint | Added |
|---|---|---|
| N1 Support | `GET /admin/support/cases` | `counts.overdue`; `channel` filter |
| M4 Payouts | `GET /admin/payouts/summary` | `payouts_this_month`, `fees_this_month`, `run_cadence` |
| M4 Payouts | `GET /admin/payouts` | `notify` on each row |
| B1 Badges | `GET /badges/admin/{id}/stats` | `badge.created_at`; `recent_awards[].event_name` |
| B1/U1 Users | `GET /user/admin/list` | `events_attended` on each row |
| S1 Admins | `GET /admin/admins` | `total`, `by_role` |
| M2 Payments | `GET /payments/admin/list` | `for_label`, `club`, `kind`, `refund_to` on each row; `since` filter |

### Support (`app/api/support/cases.py`, `admin_router.py`)
- **`counts.overdue`** (int): cases past a due time, by the same rule as each row's `overdue`. That means one of:
  - no first reply yet, still new or open, and `first_reply_due` has passed;
  - unfinished (new, open or waiting) and `resolution_due` has passed.

  Spam is left out, as in every tab but Spam. It is one more `FILTER` in the counts query that already runs, so it adds no extra statement.
- **`channel`** filter: one of `app`, `web`, `dashboard`, `email`, `manual`. Anything else is a 422 (pattern on the query, and `INVALID_FILTER` from `cases.filters`). It applies to the xlsx export too.

### Payouts (`app/api/club_balance/router.py`, `app/api/admin_ops/payouts.py`)
- **`payouts_this_month`** (int): payouts marked sent with `paid_on` in this India month, not voided. This is the count behind the existing `paid_out_this_month`, which `figures()` already worked out (`paid_out_this_month_payouts`), so there is no new read.
- **`fees_this_month`** (rupees, float): Razorpay's fees (GST included) on the platform's sales this India month. It sums the ledger's `fee` lines (estimates until the real fee is read), dated by when the sale was paid, and their `fee_adjust` corrections, dated by when Razorpay's real fee was read (each line's `occurred_at`). Test events are left out, as in `platform_fees`. It is one range read on the new partial index `ix_club_balance_entries_fee`; the kind predicate is written out literally, so a cached generic plan still matches the index.
- **`run_cadence`**: `"daily"`. The run makes payouts once a day after `RUN_HOUR` (06:00 IST) while `payout_runs` is on; `runs_on` already says whether it is on.
- **`notify`** on each `/admin/payouts` row: always `null`. **Recording or sending a payout notifies the club of nothing today**: there is no email or alert. The Record dialog shows "They're told · By email" only for `"email"`, so it correctly shows nothing. When a payout notice is built, this becomes `"email"`.

### Badges (`app/api/badges/*`)
- **`badge.created_at`**: the definition's own `created_at` (the table already had it).
- **`recent_awards[].event_name`**: the event whose registration, check-in, rating or placing earned the award.
  - Awards did not record an event, so there is a new nullable column, **`user_badges.event_id`** and **`club_badges.event_id`** (migration `b16_badge_award_event`).
  - `check_and_award_user_badges` / `check_and_award_club_badges` take an optional `event_id`, and all four automatic call sites pass it: registration, check-in, rating, placing.
  - It is null for awards given by hand and for every award made before this change. There is no backfill: the earning event can't be known for old rows.
  - There is no foreign key. An event's hard delete would otherwise walk the award tables with no index. An award whose event is gone reads `event_name: null`.
  - The name comes from an outer join on the page of 10 recent awards, by primary key.

### Users (`app/api/users/router.py`, `schemas.py`)
- **`events_attended`** (int) on each `GET /user/admin/list` row. It uses the person page's rule: registrations not removed, with `is_attended`. One grouped count for the page's ids runs on `ix_registrations_user`; the field is null on other routes that use the schema (the export).

### Admins (`app/api/admin_ops/admins.py`)
- **`total`** (int) and **`by_role`** (`{owner, support, finance, content, viewer, ...}`: every `AdminRoles` value, 0 when none). Both come from the rows the endpoint already loads (the admins, a handful), so there are no more reads. Every non-deleted admin account is counted, suspended ones included, as in `items`.

### Payments (`app/api/payments/admin_rows.py`, `router.py`, `service.py`)
Per row:
- **`kind`**: `ticket`, `store` or `ticket_and_store`, from the payment's own split. A payment from before the split counts as all ticket. Every row here is an event registration's payment: plan charges and message credits are not in this list, so `plan`/`credits` never appear.
- **`for_label`**: `"{event name} · ticket"` (`· merch`, `· ticket + merch`). It is null when the registration or its event is gone. The store piece's own name ("T-shirt" in the fixture) is not used: that would need the store order lines per row, and "merch" says what the split knows.
- **`club`**: `{id, name}` of the event's host club.
- **`refund_to`**: where Razorpay sends a refund, from what it said about the payment. It is null when Razorpay named nothing usable.
  - UPI: `"UPI · ••21"`, the last 2 characters of the UPI id's name part.
  - Card or EMI: `"Card · ••4242"`, the card's last four.
  - Net banking: `"Net banking · HDFC"`.
  - Wallet: `"Wallet · paytm"`.

The event and club come from the registration the order paid for (`payload.event_registration_id`), not the payload's own `event_id`, as `payments.handlers.event_for_payload` does. That is two primary-key reads per page, whatever its size.

**`since`** filter: an India day (`YYYY-MM-DD`); it keeps payments made on or after its start, 00:00 IST. The count, the sums and the page all use it. It is served by the new partial index `ix_payment_logs_created (created_at, id) WHERE NOT is_deleted`, which also serves the list's default newest-first order. Before this, that order had no index and sorted every payment.

## Migrations

| Migration | Revises | Does |
|---|---|---|
| `b16_badge_award_event` | `b15_event_decide_by` | `user_badges.event_id`, `club_badges.event_id` (integer, nullable, no default), `lock_timeout` 3s |
| `b16_admin_ix` | `b16_badge_award_event` | `CREATE INDEX CONCURRENTLY` `ix_club_balance_entries_fee (occurred_at) WHERE kind IN ('fee','fee_adjust')` and `ix_payment_logs_created (created_at, id) WHERE NOT is_deleted`, outside a transaction. An INVALID leftover is dropped and rebuilt. Down drops both `CONCURRENTLY`. |

- New head: **`b16_admin_ix`**.
- Proved up/down/up on a scratch Postgres database (`moa_b15_scratch`, migrated from empty to `b15_event_decide_by`), then dropped it:
  1. **Up to head:** both columns are `integer`, nullable. The file nodes of `user_badges`/`club_badges` were unchanged (19882206/19882228 before and after), so there was no rewrite. Both indexes are `indisvalid = true` with the definitions above.
  2. **Down to `b15_event_decide_by`:** both columns and both indexes are gone.
  3. **Up again:** columns back, both indexes valid, version `b16_admin_ix`.
- `EXPLAIN` (with seqscan off, on the scratch DB):
  - the month-of-fees sum uses `ix_club_balance_entries_fee`;
  - `since` count uses `ix_payment_logs_created`;
  - newest-first page is an index-only backward scan of it.
- `scripts/check_migrations.py`: no new findings (the 2 listed are from earlier migrations).

## Deploy notes
- Deploy with **`migrate=true`**. The two index builds are `CONCURRENTLY`, so they don't block writes to `payment_logs` or the ledger. requirements.txt is unchanged.
- Front end: nothing to change; it already reads every field as optional. It sends `since` as an ISO day, which is what the backend expects.

## Tests run (targeted, one process at a time)
- New: `tests/test_batch16_admin_fields.py` (7 tests):
  - support: overdue count with spam and resolved left out, the channel filter, and a 422 for a bad channel;
  - payouts summary: month payouts with a voided one left out, month fees with a fee correction, a test event and last month's fees, cadence, and `notify` on rows;
  - badges: the earning event's name, null for a hand-given award, `created_at`;
  - user list: `events_attended`, with a removed registration left out;
  - admins: `total` and `by_role`;
  - payments: `refund_to`/`kind` rules, a row's `for_label`/`club`/`kind`/`refund_to`, and `since` with a 422 for a bad day.
- Around it, in one run: the new file, `test_batch15_register_card.py`, `test_support_desk.py`, `test_support_mail_and_sweep.py`, `test_batch12_frontend_gaps.py`, `test_batch7_payouts.py`, `test_batch8_payouts.py`, `test_admin_ops_payouts.py`, `test_batch13_platform_fees.py`, `test_badge_admin.py`, `test_cov_badges.py`, `test_profiles_badge.py`, `test_admin_ops_admins.py`, `test_batch6_admin.py`, `test_admin_roles_finance_content.py`, `test_payments_admin.py`, `test_club_gateway.py`, `test_admin_user_export.py`, `test_user_admin_detail.py`, `test_checkins.py`, `test_hot_reads.py`, `test_demo_seed.py`: **273 passed**.
- The badge award paths:
  - `test_cov_events.py` stubs the two award functions and needed the new `event_id` keyword. It now also checks that the rated event is passed.
  - With `test_event_cancel.py`, `test_guest_registration.py`, `test_admission.py`, `test_approval_stats.py`, `test_live_board.py`, `test_event_admin_access.py`, `test_acting_as_someone_else.py` and `test_email_verification.py`, all passed.
- One failure is **not from this branch's batches**: `test_club_whatsapp_reach.py::test_the_public_pages_offer_the_box_only_while_a_broadcast_could_go`. It pins the discover club page's keys and does not expect `verified`, `events_count`, `events_per_month`, `events_last_year` or `message`. It fails the same way at 9f9b93b8, before batch 15, checked in a temporary worktree.

## Open questions (owner)
- **Payout notice:** recording or sending a payout tells the club nothing. Should it email the club with the bank reference? Figma's Record dialog says "They're told · By email". `notify` stays null until then.
- **`for_label` for store pieces** reads "· merch", not the piece's name. Naming it needs the store lines per row: one more read per page, if wanted.
- **`fees_this_month`** follows the ledger's dates: an estimate falls in the sale's month, and its correction in the month the real fee was read. A sale late in a month can therefore have its estimate in one month and its correction in the next.
