# Batch 10: cancel my ticket, the certificate lock lifts, admin refund reasons, account deletion

Branch `feat/scale-clubs-v2`, after batch 9 (BATCH9.md, head `c099d59c`, migration `b9_admin_ix`). The rules are the same as before:
- backward compatible: new fields are optional and old routes answer as before, except where listed under Risks;
- indexes are built CONCURRENTLY;
- targeted pytest only;
- one commit per item;
- money in integer paise, idempotent and audited.

Nothing was pushed or deployed. Prod and the real Razorpay were not touched.

Owner decisions applied (BATCH9 open questions):
- question 1: the club sees the admin's refund reason;
- question 2: "Certificate after feedback" lifts when the survey closes.

## Items

| # | Change | Migration | Tests | Commit |
|---|---|---|---|---|
| 1 | **Signed-in "Cancel my ticket"** | none | test_batch10_ticket_cancel, test_ticket_self_cancel | 1bdfe5f4 |
| 2 | **Certificate lock lifts when the survey closes** | `b10_cert_unlock` | test_batch10_certificates, test_batch9_certificates | fe232f4e |
| 3 | **Clubs see an admin's refund and its reason** | none | test_batch10_refund_reason | e9d95f0b |
| 4 | **Account deletion: checked, plus one gap closed** | none | test_batch10_delete_account, test_accounts_integrity | ee467067 |

### Item 1: signed-in "Cancel my ticket"

**Routes** (signed in, `DependsAuth`), for the app's ticket ⋮ menu:
- `GET /tickets/cancel/mine/{ticket_code}`: the same preview as the email link's `GET /tickets/cancel/{token}`.
- `POST /tickets/cancel/mine/{ticket_code}` `{reason?}`: the same cancel as `POST /tickets/cancel/{token}`.
- Rate limits are the link's: 30/minute for the preview and 10/minute for the cancel.

**One code path.** `service.cancel` and the new `cancel_mine` both call `cancel_registration(rid)`, so the two cannot drift. That covers:
- every refusal (409 with the reason code as `error_code`);
- paid self-cancel (the club's own Razorpay, within `paid_self_cancel_until`, no store pieces);
- the refund less the gateway's fee;
- the club's bell, the guest's email, and "off the list" as the club's removal does it.

**Only the owner.** The ticket is looked up by `ticket_id` and `user_id`. Given-back tickets are included, so a second press answers `already_cancelled`.
- Anyone else's code gets **404 TICKET_NOT_FOUND**. That includes the club and admins.
- The email token is never sent to the app or accepted from it.
- `/tickets/cancel/mine/…` was already excluded from the path-secret log redaction (`redact._PATH_TOKEN`). The code itself is still masked as `[ticket]`.

**New fields** (additive, on both the link's and the app's preview):
- `cancel_deadline`: the paid deadline when one is set, else the event's start. Null when the ticket can't be cancelled.
- `refund.note`: the "gateway fee kept" line, for example "₹488.20 comes back to the account you paid from. The payment gateway's fee of ₹11.80 is kept: it is not returned by the gateway."

**`GET /events/tickets/{code}`**, for the holder only (null for the club, co-hosts and admins):
- `can_cancel`;
- `cancel_deadline`;
- `cancel_refusal`: one of `paid`, `started`, `checked_in`, `already_cancelled`, `not_allowed` or `deadline`.

These cost the refusal's reads (a check-in count, store orders, captured payments), for the owner only.

### Item 2: the certificate lock lifts when the survey closes

**When "closes" is.** Survey links never expire (`live.service.survey_open`), so "closes" means the feedback window. It ends `SURVEY_OPEN_DAYS` = **7 days** after the first of these that is set:
1. the survey went out (`sent_at`);
2. the survey was due to go out by itself (`due_at`);
3. the event ended, when it has no survey.

Answers sent after the window are still taken; the window only controls the lock.

**The sweep** (`certificates/feedback_lock.py`) runs every minute inside the feedback sweep's loop and singleton lock (`live.service.sweep_loop`). For events still locked whose window has passed (`ix_events_cert_lock_open`, batches of 50), it:
- sets `events.certificate_unlocked_at`;
- writes the audit entry **`club.event.certificate_unlocked`**. It has no actor (the system), and its details are `{reason: survey_closed, closed_at, waiting, mailed, club_id}`;
- **mails the waiting guests** if the club has already sent this event's certificates: their ids are queued as `only="unsent"` sends in chunks of 1000, so nobody gets a second copy. If the club has not sent any certificates yet, nothing is mailed.

**One rule everywhere.** `events.certificates.locks(event)` means the switch is on and `certificate_unlocked_at` is null. These read it:
- `waits_for_feedback`, and so `availability`: download, image, the emailed link, the verifier, `has_certificate` and `certificate_waits_for_feedback`;
- deliveries' eligibility and the worker's skip;
- the feedback forms' `certificate_state`;
- the certificates summary and settings.

**Turning the switch on again** clears `certificate_unlocked_at`. If the window has already passed, the sweep lifts the lock again within the minute.

**New fields:**
- `GET`/`PUT /events/{id}/certificates/settings` and the summary gain `unlocked_at`.
- `/events/info` gains `certificate_unlocked_at`.
- After the lift, the forms' `certificate_after_feedback` reads **false** (the lock is no longer in force) and `certificate.unlocked` reads true. The raw switch is still `after_feedback` in settings and `certificate_after_feedback` on `/events/info`.

### Item 3: clubs see an admin's refund and its reason

**On the list.** `GET /events/{id}/payments` (the club's payments and refunds view) puts an admin's refunds (`payment_refunds`) in each payment's `refunds` beside the club's:
- `source: "admin"`;
- `by: "MyOtherApp support"` (the admin's own name is never shown);
- `reason` as the admin gave it.

An admin refund still being asked of Razorpay (`asking`, under 15 minutes old) reads as `pending`. A dead worker's leftover is left out, matching `admin_ops.refunds._counted`. The `id` is a stable uuid5 of the row; the retry route answers 404 for it.

**Counted everywhere.** Admin refunds now count in:
- `refunded`, `refundable` and `partially_refunded`;
- the totals (one SQL aggregate over both tables);
- the Refunded tab.

As a result, **the club can no longer ask for more than an admin's part refund left** (422 AMOUNT_TOO_HIGH). Before, it could, and Razorpay refused. Event cancel's "what is left to refund" uses the same sums.

**Bug fixed.** `RefundOut.source` was `Literal["club","cancellation"]`, but batch 4 writes `self_cancel`, so a payments list holding a self-cancel refund failed validation (a 500). It now accepts `club | cancellation | self_cancel | admin`.

### Item 4: account deletion

**The contract matches the app.**
- The app's `settings_page.dart` calls `DELETE {API_BASE_URL}/user/delete` signed in, where `API_BASE_URL` already ends in `/api/v1`, and treats 200 as success.
- The backend route is `DELETE /api/v1/user/delete` (`UserAuth`: app users and admins), and it answers 200 `{"message": "User deleted successfully."}`.
- The app's `delete_account_test` expectations (method, path, auth sent, 200 → sign out, 503 → snackbar) all fit. Its failure is the test's base URL only, as stated.

**The server side was already sound** (test_accounts_integrity covers it):
- the account is soft-deleted and scrubbed (email freed, phone, name, username, password, TOTP);
- `token_version` is bumped, so the token is dead at once and the app's sign-out call after it gets 401;
- every session is revoked and device tokens are deleted;
- follows, registrations (with the `registration.cancelled` webhooks), interests and the profile are soft-deleted;
- the Apple token is revoked after the commit.

**Gap closed.** The account's open **waiting-list entries** and open **registration requests** used to stay open. A deleted account could then:
- be offered a place, holding it for the offer window;
- have a claim link mailed to its old address;
- have a pending request confirmed into a ticket.

They now close with the account:
- waiting-list entries become `left`, and the offer token is cleared;
- registration requests become `withdrawn`;
- events where an offer was freed get `waitlist.fill_soon`, so the line moves. The test shows the next person getting the offer.

## Migrations

Chain after `b9_admin_ix`: `b10_cert_unlock` (head).

| Migration | Changes |
|---|---|
| `b10_cert_unlock` | `events.certificate_unlocked_at` timestamptz NULL (catalogue only). `ix_events_cert_lock_open` (id) WHERE certificate_after_feedback AND certificate_unlocked_at IS NULL AND NOT is_deleted, built CONCURRENTLY. |

- The column add runs under `lock_timeout = '3s'`.
- The index drops and rebuilds an INVALID leftover.
- requirements.txt is unchanged. Deploy needs `migrate=true`.

**Proven on a scratch DB** (local Postgres 16, 9 Dec, `moa_b10_chain`). Steps:
1. `upgrade b9_admin_ix` from empty;
2. `upgrade head`: the column and the index are there;
3. `downgrade b9_admin_ix`: both are gone;
4. `upgrade head`, then `upgrade head` again as a no-op.

Results:
- Head is `b10_cert_unlock`.
- 0 indexes with `indisvalid = false` and 0 constraints with `convalidated = false`.
- EXPLAIN with seqscan off: an index-only scan of `ix_events_cert_lock_open`.

The scratch DB was dropped, and so was the isolated test DB `moa_b10_test`.

## Deploy notes

1. Deploy with `migrate=true`.
2. **On the first minute after deploy**, the sweep lifts the lock on every event whose switch is on and whose survey went out more than 7 days ago. Where the club had already sent certificates, it queues the waiting guests' mails. This is the owner's decision applied retroactively. To hold any event back, turn its switch off before deploying.

## Frontend notes

- **App**
  - Ticket ⋮ "Cancel my ticket": show it when `can_cancel` on `GET /events/tickets/{code}`, with `cancel_deadline`.
  - On tap, `GET /tickets/cancel/mine/{code}`. Show `refund.refund` and `refund.note` for a paid ticket.
  - Then `POST` with an optional reason. A 409 `error_code` is the refusal (the same codes as the website).
  - Hide the option and say why from `cancel_refusal`.
  - Certificates: stop showing "finishing unlocks your certificate" once `/events/info.certificate_unlocked_at` is set (the forms' `certificate_after_feedback` is already false).
  - Delete account: no change. Fix the test's base URL.
- **Club dashboard**
  - Payments: render `source: "admin"` rows as "Refunded by MyOtherApp support", with the reason, and no Retry. Render `self_cancel` as "Guest cancelled".
  - Certificates settings: show "Unlocked for everyone on {unlocked_at}: the survey closed" when set.
- **Website**
  - The cancel page may show `refund.note` and `cancel_deadline` (new, optional).

## Notes and risks

**Rule changes (intended, owner):**
- Certificates locked for feedback now unlock 7 days after the survey goes out, mailed if the club sent the others. This applies retroactively on deploy (see Deploy notes).
- The club can no longer ask for a refund larger than what an admin's part refund left. This is a correctness fix; Razorpay refused such asks before.

**Admin accounts can delete themselves.** `DELETE /user/delete` admits `admin` (`UserAuth`), as before. An admin signed into the app can delete their own account. Unchanged; flagged.

**What deletion keeps:**
- Registration and request rows keep the name and email typed on the form. They are soft-deleted or withdrawn, but not scrubbed, because they are the club's record. Change this if DPDP erasure must reach them.
- A paid upcoming ticket is soft-deleted with no refund, as before. The app's dialog should warn about this.

**"Survey closes" is fixed at 7 days.** It is not per event. The survey keeps taking answers after the window.

**Cancel by code** answers 404 for a non-owner, so the club and admins cannot use it on a guest's behalf. They keep "Take someone off the list" and the refund routes.

**Admin refunds from before batch 9** (full refunds with no `payment_refunds` row) show as a refunded payment with no reason line. The reason for those lives only in the audit log.

**Not run:** the full suite. Targeted suites are green:
- test_batch10_* (ticket_cancel, certificates, refund_reason, delete_account) and test_batch9_*;
- test_ticket_self_cancel, test_event_detail, test_revoked_ticket_documents, test_cohosts, test_redact, test_etags, test_club_access, test_certificate_verify;
- test_certificates, test_app_certificates, test_my_certificates, test_certificate_caching;
- test_event_feedback_link, test_feedback_channels, test_live, test_deliveries, test_batch8_app, test_cohost_routes;
- test_club_refunds, test_admin_ops_refunds, test_refund, test_payment_endpoint_edges, test_club_gateway, test_event_cancel;
- test_batch7_payouts, test_batch8_payouts, test_finance;
- test_accounts_integrity, test_apple_token_revoke, test_profiles, test_soft_delete, test_waitlist, test_approvals;
- test_events_list, test_ticketing, test_jobs, test_lock_keys, test_emails, test_old_links, test_admin_ops_settings.

## Open questions (owner)

1. **Survey window:** is 7 days right, and should clubs be able to set it per event? Should answers stop when it closes?
2. **Deletion and DPDP:** should a deleted account's registrations and requests also have the name, email and phone scrubbed?
3. **Admins deleting themselves** from the app: allow or refuse?
4. Batch 9 questions 3 (owner mail cap), 4 (unknown college counting blocked or merged organisations) and batch 8 questions 3 and 6 are still open.
