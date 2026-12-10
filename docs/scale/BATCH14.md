# Batch 14: ticket transfer, door test mode

Branch `feat/scale-clubs-v2`, from 517f17de (head `b13_commission_ix`). Scope: the owner's decisions of 10 Dec (ticket transfer, W12.3 plus the app; explicit door test mode) and `checked_in` on the ticket payload (website Q27). Nothing was pushed or deployed, and prod was not touched.

## Items

| # | Item | Commit |
|---|------|--------|
| 1 | Ticket transfer: once, by email, with a club switch and cutoff; `transfer`, `checked_in` and `checked_in_at` on the ticket payload | d27b78a1 |
| 2 | Door test mode replaces batch 13's "before the doors open" rule | 39a230f6 |

### 1. Ticket transfer (`app/api/ticket_transfer`)
**Flow**
1. The holder offers the ticket to an email address. They can do it signed in (by the ticket code) or through the ticket's own emailed link.
   - The emailed link uses the file link's `s` signature. That signature is tied to the ticket code, so it stops working when the code changes.
   - A `ticket_transfers` row is written with status `pending`. The recipient gets an email with a signed accept link: `{transfer id}.{HMAC(id + nonce)}`, sent to `/tickets/transfer?t=…` on the site.
2. The recipient opens the link (preview) and accepts. They can accept:
   - signed in with an account under the invited address; or
   - as a guest. A fresh guest is created and gets an `auth_token`, as on public registration.

   If they are signed in under another address, they get 409 `SIGNED_IN_AS_OTHER`. Sending `as_guest: true` takes the ticket as a guest instead.
3. On accept, the registration itself moves:
   - `user_id`, `full_name`, `email` and `phone` become the new holder's;
   - it gets a **fresh `ticket_id`**;
   - `transferred_at` is set and `holder_version` goes up by 1;
   - WhatsApp consent, bounce flags, `badge_printed_at` and `missing_form` are reset.

   The old code is INVALID at the door. The old file/PDF/poster links (keyed by ticket code) and the old cancel link (signed with `holder_version`) stop working.

   The old holder is recorded in three places:
   - on the transfer row: `from_*`, `from_ticket_id`, and `from_answers` when the new holder answered afresh;
   - in the audit log (`ticket.transfer.accept`);
   - by an email telling them the ticket moved.

   The club's bell shows `ticket_transferred`. The new holder's ticket goes out through the usual delivery queue, so the attendee list shows it landing.

**Questions:** if the event has questions, the new holder answers them on accept. The answers are checked like a registration's, and a missing required one gets a 400. If the event has no questions, the answers move with the ticket.

**Refusals** (409, `error_code` = the reason in upper case, `errors.reason` = the reason):

| Reason | When |
|---|---|
| `cancelled` | The ticket was given back, removed or revoked |
| `already_transferred` | The ticket moved once already (once only) |
| `checked_in` | The ticket was used at the door |
| `started` | The event has started |
| `not_allowed` | The club turned transfers off, or the event is cancelled, closed or archived |
| `cutoff` | Past `event_datetime - transfer_cutoff_hours` |
| `role` | A speaker or staff ticket (my addition, see risks) |
| `pending_payment` | A paid event and the ticket is not paid, or a store order on it is pending |
| `transfer_pending` | Another transfer is open to a different address |

Other refusals on start:
- 422 `SAME_HOLDER` (their own address) and 422 `CLUB_EMAIL` (a club account's address);
- 409 `RECIPIENT_REGISTERED` (the recipient already holds a ticket for the event; checked again on accept);
- 429 `TOO_MANY_TRANSFERS` (more than 5 starts on one ticket, cancelled and expired ones included).

**Pending, cancel and expiry**
- At most one pending transfer per ticket, and one accepted transfer per ticket. Both are enforced by partial unique indexes.
- A pending transfer expires after **72 h**, or at the cutoff if that comes first. Expiry is applied lazily, on the next read or action; there is no sweep.
- The sender can cancel a pending transfer. A cancelled or expired link answers 409 `TRANSFER_CANCELLED` or `TRANSFER_EXPIRED`.
- The rules are checked again on accept. This means turning transfers off, or passing the cutoff, also blocks a pending transfer from being accepted.

**Paid tickets:** no money moves, and the ticket stays paid. The new holder owns the ticket, so they get "Cancel my ticket" and its paid self-cancel refund. Razorpay sends that refund back to the card that paid (see risks).

**Idempotent:** a start repeated to the same address, or with the same `client_ref`, returns the same transfer (200 with `created: false`; a new one is 201). An accept repeated after success returns `replayed: true`, with the ticket code only for the new holder. A cancel with nothing pending returns `cancelled: false`.

**Rate limits:** start 5/min, cancel 10/min, accept 10/min, previews and state 30/min.

**Audit actions:** `ticket.transfer.start`, `ticket.transfer.cancel`, `ticket.transfer.accept`, `club.event.ticket_transfer`.

**Ticket payload:** `GET /api/v1/events/tickets/{code}` gains:
- `transfer`, for the holder only, else null: `{can_transfer, refusal, enabled, cutoff_at, pending {id, status, to_email, to_email_masked, to_name, created_at, expires_at} | null, transferred_at, received_by_transfer}`;
- **`checked_in`** and **`checked_in_at`** (website Q27), for every caller allowed to read the ticket.

### 2. Door test mode (`app/api/checkins/test_mode.py`)
**What counts as a test:** a scan is a test only when the console says so. It can send `test_mode: true` in the body of `gate/scan`, in each scan of `gate/scan-batch`, or on `gate/check-in/{id}`. Or it can send the header `X-Gate-Test-Mode: 1` on every request of a session.

**The answer:** a test scan reads the ticket exactly as a real scan does. It returns the outcome a real scan would have given, plus `test_mode: true` and `test {would_admit, door_open}`. A ticket that is good but scanned while the door is shut answers `CHECKED_IN` with `would_admit: false`.

**No side effects:** a test scan never admits anyone for real. Nothing is written to `check_ins` or the registration, and no job, push, quest, webhook or card print runs. Quest stations are bypassed in test mode.

**Recording:** each test scan is a row in the new table `door_test_scans`, one per (event, client_ref). A retry is recorded once and comes back with `replayed: true`.

**Figures:**
- Batch 13's rule ("a check-in before `event_datetime - opens_before` is a test scan") is gone. Every check-in counts, including a real early admission.
- `figures.test_scans` is now `{count, first_at, at, before, source: "test_mode"}`. It counts `door_test_scans` rows. `before` is kept for the old shape.
- The live summary gains the same block: `summary.test_scans {count, first_at, at, source}`.

## Migrations

| Migration | Revises | Does |
|---|---|---|
| `b14_door_test_scans` | `b13_commission_ix` | Creates table `door_test_scans`: unique (event_id, client_ref) and index (event_id, created_at). 4 foreign keys, added NOT VALID and then validated. |
| `b14_ticket_transfer` | `b14_door_test_scans` | Adds `events.allow_transfer` (default true) and `transfer_cutoff_hours` (default 24). Adds `event_registrations_link.transferred_at` and `holder_version` (default 0). Constant defaults, so no table rewrite. Creates table `ticket_transfers`: partial unique indexes for one pending and one accepted per registration, plus two list indexes. 4 foreign keys, added NOT VALID and then validated. |

- New head: **`b14_ticket_transfer`**.
- No index is built on an existing table. The new tables' indexes are built with them, empty, as in batch 13.
- I proved the chain up/down/up on a scratch Postgres 16 DB (`alembic upgrade` from base to `b13_commission_ix`, then the steps below), and dropped the DB afterwards:
  1. Seeded a user, an event and a registration.
  2. Ran up to `b14_ticket_transfer`. Existing rows got `allow_transfer = t`, `cutoff = 24` and `holder_version = 0`. All 8 foreign keys validated, and a second pending transfer was refused by `uq_ticket_transfers_pending`.
  3. Ran down to `b13_commission_ix`. Both tables and all 4 columns were gone, and the seeded rows were kept.
  4. Ran up to head again.
- `scripts/check_migrations.py` reports no new findings. The 2 it lists come from earlier migrations.

## Deploy notes
- Deploy with **`migrate=true`**. requirements.txt is unchanged.
- **Door consoles:** the door console (web) and the app have to send `test_mode` / `X-Gate-Test-Mode` when the team tests the scanner. Until they do, every scan is real, early ones included. Before this change, a pre-doors scan was quietly treated as a test.
- **Site:** the site needs a `/tickets/transfer?t=` page (preview, then accept with the questions). The invite email links there.

## Endpoints (new or changed)
- `GET|POST|DELETE /api/v1/tickets/transfer/mine/{ticket_code}`: the signed-in holder's state, start and cancel.
- `GET|POST|DELETE /api/v1/tickets/transfer/ticket/{ticket_code}?s=`: the same, by the ticket's emailed link.
- `GET /api/v1/tickets/transfer/accept/{token}`: the preview (public; optional auth gives `signed_in_as`). It returns status, event, `from_name`, `to_email`, `questions`, `answers_required` and `acceptable`/`reason`.
- `POST /api/v1/tickets/transfer/accept/{token}`: accept, with `{full_name, phone?, additional_details?, as_guest?}`. It returns `{accepted, ticket_id, registration_id, auth_token?}`.
- `GET /api/v1/events/registration/{event_id}/transfers`: the club's list plus `settings`. Classified ALLOW for co-hosts.
- `PUT /api/v1/events/registration/{event_id}/transfers/settings`: `{enabled, cutoff_hours 0–720}`, audited. Classified ALLOW for co-hosts, since no money moves.
- `GET /api/v1/events/tickets/{code}` gains `transfer`, `checked_in` and `checked_in_at`.
- `POST .../gate/scan`, `.../gate/scan-batch` and `.../gate/check-in/{id}` gain `test_mode`, the `X-Gate-Test-Mode` header, and `test_mode`/`test` in the result.
- The analytics figures' `test_scans` changes source, and the live summary gains `test_scans`.
- The ticket cancel token gains a versioned form, `{rid}.v{n}.{sig}`. It is used only once a ticket has moved; every token already sent keeps working while `holder_version` is 0.

## Notes and risks
- **The refund goes to the original payer.** "Self-cancel refunds belong to the new holder" means the new holder may cancel. Razorpay always refunds the card or account that paid, which is the old holder's. The owner should decide whether a transferred paid ticket should still allow paid self-cancel.
- **Other links signed with the registration id** are not versioned:
  - the feedback survey link (`feedback:{reg_id}`);
  - the missing-answers personal link.

  An old holder who kept one of these could still submit survey feedback or missing answers onto the moved registration. Ticket and file links, the cancel link, posters (by ticket code) and the door are all closed off.
- **Rows that stay with the registration:** guest posters, quest progress, networking and live-room rows keyed by the registration stay with it, so they move to the new holder. Before an event there is normally nothing in them.
- **`role` refusal:** I added it because speaker and staff tickets are personal. The owner can drop it.
- **The guest's earlier session:** a session the old holder got from registering as a guest no longer reaches the ticket, because it is matched by `user_id`.
- **Rules are rechecked on accept,** including the cutoff and the club switch. A transfer started just before the cutoff expires at the cutoff.
- **Expiry is lazy:** a pending transfer past its time stays `pending` in the table until something reads it. The club list shows it as `expired`.
- **Test mode is opt-in by the client:** until the consoles send it, test scans are real admissions. The club can undo one with the existing "Take a check-in back".
- **Two failures on the branch that are not from this batch:**
  - `tests/test_demo_seed.py` (20 unclassified tables, none of them this batch's);
  - `tests/test_media_cdn.py` (`GameHeroes.art`).

## Tests run (targeted, one process at a time)
- The new suites: `tests/test_batch14_door_test_mode.py` and `tests/test_batch14_ticket_transfer.py`. The transfer suite covers:
  - offer, accept, move, replay and the old code at the door;
  - cancel, expiry, own address, club switch, cutoff and the club list;
  - checked-in and unpaid tickets;
  - the ticket's-own-link path.
- `tests/test_batch13_door_devices.py`, with its test-scan test rewritten for the new rule.
- Door and analytics: `test_checkins.py`, `test_event_analytics.py`, `test_console_analytics.py`, `test_cov_checkins.py`, `test_door_privacy.py`, `test_attendance_integrity.py`, `test_admission.py`.
- Tickets and co-hosts: `test_cohost_routes.py`, `test_batch10_ticket_cancel.py`, `test_ticket_self_cancel.py`, `test_identity_and_tickets.py`, `test_ticket_label_on_tickets.py`.
- Every suite that touches `cancel_ticket_url`, club alerts or job handlers: 1307 passed. The only failures were the 5 pre-existing ones in `test_demo_seed.py` and `test_media_cdn.py`.

## Open questions (owner)
1. **Paid self-cancel after a transfer:** keep it, given that the refund goes to the original payer's card? Or turn paid self-cancel off for transferred tickets?
2. **`role` refusal:** keep refusing transfers of speaker and staff tickets?
3. **Accept after the cutoff:** refused for now. Should a transfer started before the cutoff be allowed to finish after it?
