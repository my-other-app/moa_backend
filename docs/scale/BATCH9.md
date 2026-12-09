# Batch 9: admin refunds, certificate after feedback, speaker mail, admin P1/E2 data, app fields

Branch `feat/scale-clubs-v2`, after batch 8 (BATCH8.md, head `caff847c`, migration `b8_org_short_city`). The rules are the same as before:
- backward compatible: new fields are optional and old routes answer as before, except where the owner's decision changes a rule (listed under Risks);
- indexes are built CONCURRENTLY;
- keyset paging, with an index behind every new list;
- targeted pytest only;
- one commit per item;
- money in integer paise, idempotent and audited.

Nothing was pushed or deployed. Prod and the real Razorpay were not touched.

Owner decisions applied (MASTER_PLAN "Money (8–9 Dec, owner)", "Certificates (owner)", "My calls"):
- admin ticket refunds for platform-gateway payments;
- commission kept on refunds and applied to the whole payment;
- "Certificate after feedback";
- speaker messages emailed to the owner of a club without Mail;
- the E17 cap of 300 characters;
- admins fill organisation short names and cities.

The coordinator's items 9 and 10 (app) are included.

## Items

| # | Change | Migration | Tests | Commit |
|---|---|---|---|---|
| 1 | **Admin ticket refunds** (platform Razorpay only) | `b9_admin_refunds` | test_batch9_refunds, test_club_refunds, test_admin_ops_refunds, test_refund, test_payment_endpoint_edges, test_club_gateway | 0f089583 |
| 2 | **Commission as built** (kept on refunds, whole payment) | none | test_batch9_refunds (`…keeps_commission_on_the_whole_payment`) | 0f089583 (test) |
| 3 | **Certificate after feedback** | `b9_cert_after_feedback` | test_batch9_certificates, test_event_feedback_link, test_cohost_routes | d85e0eff |
| 4 | **Speaker message → club owner's email when no Mail** | none | test_batch9_speakers | 278f1f2b |
| 5 | **Feedback text answers ≤ 300 characters** | none | test_batch9_certificates (`…capped_at_300…`) | f17791cb |
| 6 | **Admin person page (P1) data** | none | test_batch9_admin | aeeaf592 |
| 7 | **Admin event page (E2) data + guest fixes** | `b9_admin_ix` | test_batch9_admin | bd5913de |
| 8 | **Org short name and city (admin, audited)** | none | test_batch9_admin | a23efd0a |
| 9 | **`/events/list`: amount paid + ticket type name** | none | test_batch9_app | 31eee0c0 |
| 10 | **`recap.projects`** | none | test_batch9_app | 55e7f668 |

### Item 1: admin ticket refunds

**Who may refund what:**
- Owner or finance only (`MoneyAuth` = MANAGE_MONEY). Viewer, support and content roles get 403 INSUFFICIENT_ADMIN_ROLE.
- A payment taken on the **club's own Razorpay** (`payment_orders.payment_gateway_id` set) answers **403 CLUBS_REFUND** on every admin path. That covers:
  - `POST /admin/refunds/payments/{id}` and `POST /payments/logs/{id}/refund`;
  - an admin calling the club's refund, retry, cancel or cancel-retry routes, directly or acting as the club. Cancel checks every captured payment of the event (`refuse_admin_actor_own_keys`).
- The runtime switch `admin_ticket_refunds` now **defaults to on**. It is kept as the owner's off switch: off, every admin ticket or store refund is 403 CLUBS_REFUND, as in batch 4.
- An admin acting as the club may refund a platform payment through the club route. That route already needs a reason and records `impersonated_by`.

**Reason:**
- The part-refund route already required one (3–300 characters).
- The full refund `POST /payments/logs/{id}/refund` now takes a body `{reason}`; without it the answer is **422 REASON_REQUIRED**.
- The full refund also writes a `payment_refunds` row (kind `rest`, with the reason and the admin), so every admin refund lives in one table.

**Off the club's next payout:**
- Both routes call `club_balance.post_payment_now`, which posts the payment's sale, fee and commission (if missing) and the admin's refund entries at once.
- These use the same `entry_key`s as the 5-minute sync, so the sync adds nothing afterwards (tested).
- A released event's refund comes off the next payout. An event still in its hold nets against that event's held money. That is batch 7's rule, unchanged.

**Idempotent:**
- The drawer may send `client_ref` (8–64 characters). The same ref again answers with the first refund and makes no second Razorpay call. A ref still in flight answers 409 REFUND_IN_PROGRESS.
- Concurrency: under the payment row's lock, the amount is reserved with a `payment_refunds` row of kind `asking` before Razorpay is asked.
  - If Razorpay refuses, the row is deleted.
  - A row left behind by a dead worker stops counting after 15 minutes.
  - On success the row gets its kind, its refund id and `created_at` = now (the sync's watermark).

**Audited:**
- `payment.refund_part` details now include `amount_paise`, `reason`, `club_id`, `client_ref` and `payout_line`.
- `payment.refund` now includes `reason`.

**Preview:** `GET /admin/refunds/payments/{id}` gains `admin_refund`:
- `allowed`, `refused` (`CLUBS_REFUND` | null), `own_keys`, `gateway`, `reason_required: true`;
- `payout {text: "Taken from the club's next payout", line, event_released, release_at, next_payout_on, club_id}`.

### Item 2: commission stays as built

- Confirmed with no code change: the commission is **kept** when a ticket is refunded, and it is computed on the **whole payment**, merch included. The ledger has no per-line split.
- New test: a ₹700 payment (₹500 ticket + ₹200 store order) at 1000 bps, refunded in full by an admin. Its balance lines are `sale +70000, fee −1652, commission −6835, refund −70000`.
  - The commission is 10% of (70000 − fee), so the ₹200 of merch is included.
  - It stays after the refund.
  - The sync agrees.
- Batch 8's open questions 1 and 2 are closed by this decision.

### Item 3: certificate after feedback

**The switch:**
- `events.certificate_after_feedback`, default false. Every existing event stays off, so nothing changes for them.
- `GET`/`PUT /events/{id}/certificates/settings {after_feedback}` (the club, its co-hosts and admins, as for the other certificate routes) returns `{after_feedback, waiting_feedback}`.
- Changes are audited as `club.event.certificate_after_feedback`.
- When turned on, guests who already answered are marked first, with one UPDATE from the event's `feedback_responses`, so they are not locked out.

**Recording feedback:** `event_registrations_link.feedback_submitted_at` is set the first time a guest sends feedback (`live.service.save_answers`, used by both the link form and the app form).

**When on, an issued certificate is locked** (`availability` → `feedback_needed`):
- Download and image (`/events/certificates/{ticket}/pdf|image`) answer **403 CERTIFICATE_NEEDS_FEEDBACK**. The event's club, co-hosts and admins can still open it.
- The emailed link answers 403 with an "unlocks after your feedback" page for browsers.
- The public verifier answers "not found", as for an unissued certificate.
- `/events/info` and the event list show `has_certificate: false` and `certificate_waits_for_feedback: true`.
- Club sends skip the guest: they are not queued, and a worker skips with "waiting for the guest's feedback".

**Unlocking:**
- Sending feedback unlocks the certificate. If the club had already sent this event's certificates, it is queued at once for that guest.
- The POST answers `certificate_unlocked`.

**For the app:**
- `/events/info.certificate_after_feedback`.
- `GET /events/{id}/my-feedback` and the link form's GET gain `certificate_after_feedback` and `certificate {issued, unlocked}`.
- The certificates summary gains `after_feedback` and `waiting_feedback`.

**"Issue" is unchanged:** the club still issues to an audience. The lock is on everything that follows from issuing.

### Item 4: speaker messages to clubs without Mail

- When the hosting club cannot read its inbox (`club_mailbox.on()` false or the plan lacks `mailbox`), `engage.message` also queues `admin.owner_mail` (the existing retried mail job, HIGH) to the club owner's sign-in address.
  - The mail gives the sender's name and address, the speaker and the event, the message, and "reply to {sender}". The speaker's own address is never used.
  - The footer points to Mail.
- **Rate limit:** at most `OWNER_MAILS_PER_DAY` = 10 per club in 24 hours, counted on `ix_club_mail_threads_speaker`. It is deduped per thread.
- The thread is still kept in the inbox, and its message's `verdicts.owner_emailed` is true.

### Item 5: feedback answers capped at 300 characters

- In `save_answers` (the app and link forms), text is tidied of extra spaces and must then be at most **300** characters. Longer gives **422 ANSWER_TOO_LONG**, with `errors` keyed by question. Before, text was cut silently at 1000.
- **Telling the client:** both forms carry `text_max_length: 300`, and each text question has `max_length: 300` in the output only. The stored survey is not changed.

### Item 6: admin person page (P1, PARITY §4.1)

**`GET /user/admin/{id}` `stats` gains:**
- `events_upcoming`;
- `events_past` and `events_past_attended` ("73% of past events" = attended / past, where past means the event has ended);
- `payments_count` and `payments_refunded` (refunded in full, or in part by an admin or the club);
- `latest_follow {club_id, name, at}`.

**`GET /user/admin/{id}/events` rows gain:**
- `is_attended`;
- `is_refunded`: the order was refunded in full, found with one read by receipt per page;
- `event.status`.

All of these use the user's own indexes: `ix_registrations_user`, `ix_payment_orders_user_created` and `ix_club_users_user`.

### Item 7: admin event page (E2, PARITY §4.2, proposed names kept)

**`/events/info` for admins only** (null for everyone else):
- `confirmed_count`: `paid_count` for a paid event, else `going_count`. Both are kept by triggers.
- `waitlist_count`: waiting or offered entries.
- `refunds {count, amount, amount_paise, this_week, by_club, by_platform}`: club refunds that did not fail, plus admin refunds of this event's registrations.
- `hosts [{club_id, name, role: host|cohost, plan {id,key,name}, verified, can_see_guests}]`.
- `payments_to` (platform = "Held for the club", club = the club's own Razorpay) was already on `/events/info` for everyone. It is unchanged; no new field was needed.

**`GET /events/admin/{id}/guest-fixes?kind&limit≤200&after`** (any admin):
- Answers `{items:[{kind, registration_id, name, email, college, guests}], total, counts, next}`.
- Kinds:
  - `bounced_email`: uses `ix_registrations_event_bounced`;
  - `unknown_college`: the form's college answer matches no organisation's name or short name, case-insensitively (`ix_organizations_name_lower` / `_short_name_lower`);
  - `duplicate`: one email on two or more of the event's registrations; `guests` is the group size.
- **Paging:** keyset on registration id when `kind` is given. Without `kind`, it returns the first `limit` of each kind and `next` is null. Unknown event: 404.

### Item 8: organisation short name and city

- `PATCH /orgs/admin/{id}/details {short_name?, city?}`: content or owner role (as for the other org edits).
  - A field that is sent is set; an empty string clears it; a field left out is unchanged.
- Audited as `org.short_city`, with `{field: {from, to}}` for each change. Sending the same values again writes nothing.
- The batch 8 form fields on `/orgs/update/{id}` still work.

### Item 9: Tickets tab fields on `/events/list`

The signed-in caller's rows gain:
- `paid_amount` / `paid_amount_paise`: the stored `paid_amount`, or 0 when unpaid;
- `ticket_type_name`: the stored `ticket_label` (as printed on the ticket), else the ticket type's name. The name comes from an outer join in the same registrations read, so nothing is computed per row in Python.

The fields are null when the caller is not registered.

### Item 10: `recap.projects`

- Project data exists: `competition_submissions` has one row per team, and `completed_at` is set once everything required is in.
- `recap.projects` = complete submissions of the event's competition, or 0 for an event without one. It is one count through the unique `competitions.event_id`, the `competition_teams.competition_id` index and the unique `team_id`.

## Migrations

Chain after `b8_org_short_city`: `b9_admin_refunds` → `b9_cert_after_feedback` → `b9_admin_ix` (head).

| Migration | Changes |
|---|---|
| `b9_admin_refunds` | `payment_refunds.client_ref` varchar(64) NULL. `uq_payment_refunds_client_ref` (payment_log_id, client_ref) WHERE client_ref IS NOT NULL, unique. `ix_payment_refunds_registration` (registration_id) WHERE registration_id IS NOT NULL. Both CONCURRENTLY. |
| `b9_cert_after_feedback` | `events.certificate_after_feedback` boolean NOT NULL DEFAULT false (a constant default: catalogue only). `event_registrations_link.feedback_submitted_at` timestamptz NULL. |
| `b9_admin_ix` | `ix_registrations_event_bounced` (event_id, id) WHERE email_bounced_at IS NOT NULL AND NOT is_deleted. `ix_organizations_name_lower` (lower(btrim(name))) WHERE NOT is_deleted. `ix_organizations_short_name_lower` (lower(short_name)) WHERE NOT is_deleted AND short_name IS NOT NULL. All CONCURRENTLY. |

- Column adds run under `lock_timeout = '3s'`.
- Each CONCURRENTLY index drops and rebuilds an INVALID leftover.
- No foreign keys or checks were added, so nothing needed NOT VALID.
- requirements.txt is unchanged. Deploy needs `migrate=true`.

**Proven on a scratch DB** (local Postgres 16, 9 Dec, `moa_b9_chain`). Steps:
1. `upgrade b8_org_short_city` from empty;
2. `upgrade head`;
3. `downgrade b8_org_short_city`, after which all 3 columns and 5 indexes were gone;
4. `upgrade head`, then `upgrade head` again as a no-op.

Results:
- Head is `b9_admin_ix`.
- 0 indexes with `indisvalid = false` and 0 constraints with `convalidated = false`.

EXPLAIN with seqscan off:
- an event's admin refunds: `ix_payment_refunds_registration`;
- bounced guests: an index-only scan of `ix_registrations_event_bounced`;
- the college lookups: `ix_organizations_name_lower` / `_short_name_lower`;
- client_ref: an index-only scan of `uq_payment_refunds_client_ref`.

The scratch DB was dropped, and so was the isolated test DB `moa_b9_test`.

## Deploy notes

1. **Admin refunds:** before deploying, check Settings: a stored `admin_ticket_refunds = off` row overrides the new default (on). Remove it ("Put back") if admins should refund from day one.
2. Deploy with `migrate=true`.

## Frontend notes

- **Admin**
  - **Payment drawer (M2):**
    - enable Refund when `admin_refund.allowed`;
    - require a reason;
    - send a `client_ref` per open dialog;
    - show `admin_refund.payout.text` ("Taken from the club's next payout");
    - when `own_keys`, show "Only the club can refund this (their own Razorpay)".
  - **Full refund:** the old full-refund button must send `{reason}`.
  - **P1:** the new `stats` fields and the row flags.
  - **E2:** the new `/events/info` fields and the guest-fixes panel. Page with `kind` + `after`.
  - **Organisations:** short name and city via `PATCH /orgs/admin/{id}/details`.
- **Club dashboard**
  - Event settings, certificates: a "Certificate after feedback" toggle (`/certificates/settings`). Show `waiting_feedback` on the certificates page (summary).
- **App**
  - E17: cap text answers at `max_length` (300). On 422 ANSWER_TOO_LONG, show the field error.
  - When `certificate_after_feedback`, show "Finishing unlocks your certificate". After submit, `certificate_unlocked` says whether to show it.
  - Tickets tab: `paid_amount` and `ticket_type_name` on `/events/list` rows.
  - Recap: `recap.projects`.
  - Ticket and certificate screens: `certificate_waits_for_feedback`.
- **Website**
  - The feedback link form: the same 300 cap, `text_max_length`, and the certificate line.

## Notes and risks

**Rule changes (intended, owner):**
- Admins can refund again by default.
- The full refund route now needs a reason (422 without one).
- An admin refunding an own-key payment is now refused even with the switch on; batch 4 allowed it with the switch on.
- Text feedback over 300 characters is now rejected (422) where it used to be cut at 1000. An old website form that lets people type more will get 422 until it is updated.

**Refund in flight:** a crash between "asked Razorpay" and "recorded" leaves an `asking` row. After 15 minutes it no longer counts as refunded, while Razorpay may have refunded. Reconcile by hand from Razorpay; the `refund.processed` webhook does not repair part refunds. The same gap existed before as an unrecorded refund.

**Certificate lock and the verifier:** a locked certificate verifies as "not found" (not "locked"), so a third party learns nothing. Bundle ZIP and club previews still include locked certificates.

**Turning the switch on** runs one UPDATE over the event's feedback responses. This is fine at event sizes; a 10k-guest event updates 10k rows in one statement.

**Owner mail:** it reuses `admin.owner_mail`, which has no reply-to. The owner is told to reply to the sender's address. The sender's address is visible to the club owner, as it already is in the inbox thread.

**Guest fixes:**
- `duplicate` groups the event's registrations on each read. This is bounded by event size, with no index on lower(email) per event.
- "Unknown college" relies on the free-text college answer matching an organisation's name or short name exactly (case-insensitive). Expect noise until short names are filled.

**E2 `confirmed_count`** is `paid_count` or `going_count`; approval-flow requests are not counted.

**`payments_to`** says where the club's *new* sales go. A club that switched gateways mid-event has payments of both kinds.

**Not run:** the full suite. Targeted suites are green:
- test_batch9_* (refunds, certificates, speakers, admin, app);
- test_batch7_payouts, test_batch8_payouts;
- test_club_refunds, test_admin_ops_refunds, test_refund, test_payment_endpoint_edges, test_club_gateway;
- test_admin_roles, test_club_access, test_permission_hardening, test_admin_roles_finance_content;
- test_admin_ops_payouts, test_finance, test_lock_keys;
- test_event_cancel, test_admin_ops_settings, test_cohost_routes;
- test_certificates, test_certificate_verify, test_app_certificates, test_my_certificates, test_certificate_caching;
- test_batch8_app, test_event_feedback_link, test_feedback_channels, test_live;
- test_deliveries, test_event_detail, test_old_links, test_emails;
- test_batch8_speakers, test_speakers, test_jobs, test_admin_console;
- test_user_admin_detail, test_event_page, test_batch6_admin, test_batch8_admin, test_org_admin, test_org_search;
- test_events_list, test_ticketing, test_cov_sweeps.

## Open questions (owner)

1. **Refund reason visibility:** should the club see the admin's refund reason in its payments list? Today only admins see it, in the drawer and the audit log.
2. **Certificate after feedback when the survey closes:** a guest who never sends feedback never gets the certificate. Should the lock lift when the survey closes, or stay?
3. **Owner mail cap:** is 10 a day per club right? Messages past the cap stay in the inbox only.
4. **Guest fixes, unknown college:** should it also count answers that name an organisation that is blocked or merged?
5. **Batch 8 open questions 3 (negative balances after 30 days) and 6 (chip lists):** still open. Questions 1, 2, 4 and 5 are now decided.
