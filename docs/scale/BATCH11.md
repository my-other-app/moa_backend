# Batch 11: erasure on account deletion, admins can't delete themselves, the payments hotfix check

Branch `feat/scale-clubs-v2`, after batch 10 (BATCH10.md, head `18e481da`, migration `b10_cert_unlock`). The rules are the same as before:
- backward compatible: new fields are optional and old routes answer as before, except where listed under Risks;
- targeted pytest only;
- one commit per item;
- idempotent and audited.

Nothing was pushed or deployed. Prod was not touched.

Owner decisions applied (10 Dec, BATCH10 open questions 2 and 3):
- question 2: a deleted account's registrations and requests are **anonymised** everywhere they hold personal data;
- question 3: admin accounts can **not** delete themselves;
- plus: check whether batch 10's payments-list 500 is on prod, and prepare a hotfix.

## Items

| # | Change | Migration | Tests | Commit |
|---|---|---|---|---|
| 1 | **Account deletion anonymises the person everywhere**, plus the admin's DPDP erase | none | test_batch11_erasure | 89598912, d3e60bd1 |
| 2 | **Admins can't delete their own account** | none | test_batch11_admin_delete | 802dc0b3 |
| 3 | **Payments-list hotfix: not needed on prod** | none | (none: no branch) | none |

### Item 1: anonymised on deletion

**Where.** `app/api/users/erasure.py`. `DELETE /user/delete` (`users.service.delete_user`) calls it in the same transaction as the deletion.

**What goes, and from where.** These are the person's rows (their account, plus their guest records, see below):

| Table | Scrubbed |
|---|---|
| `event_registrations_link` (live or given back) | `full_name` → "Deleted user", `email` → `deleted@deleted.invalid`, `phone`, `admission_no`, bounce reasons, `whatsapp_opt_in`; identifying form answers |
| `registration_requests` | name, email, phone, `team_note`, `decline_note`, `decision_note`, WhatsApp ticks; identifying answers |
| `waitlist_entries` | name, email → the placeholder (`ck_waitlist_contact` needs one of email or phone), phone |
| `ticket_cancellations` | name, email, the reason they typed |
| `guideline_agreements`, `volunteers` | email → the placeholder |
| `event_alerts` | email → the placeholder; ended (`end_reason` removed) |
| `support_cases` (they raised) | requester name and email |
| `club_whatsapp_conversations`, `club_whatsapp_broadcast_recipients` | profile, contact, user and first names |
| `archived_contacts` (closeout) | name, email, phone |
| `live_questions` | `author_name` |
| `live_quiz_players` | name → "Deleted user" |
| `delivery_attempts` | the address each ticket or certificate mail went to |
| `competition_seekers` | deleted ("find me teammates") |
| `event_ratings_link`, `feedback_responses` | `show_name` → false (the answers stay; they are already anonymous to clubs) |
| `payment_logs.payment_details` | `vpa`, `name`, `email`, `contact`, `payer_name`, `card.name` |
| `razorpay_webhook_logs.payload` | the payment entity's `email`, `contact`, `vpa`, `upi.vpa`, `card.name` (matched by the person's payment ids) |
| `payment_orders.notes` | cleared |
| `data_exports` (their own "Download my data") | expired now; the files leave the bucket after the commit |

**Form answers.** An answer is kept only when it is one of a choice question's own options (`select`, `radio`, `checkbox`), so a club's breakdown by year or track still adds up. Everything else is dropped:
- free text, email, phone, number, date, link and file answers;
- answers to questions the form no longer has.

**What stays** for the club's and the platform's accounts:
- every row, and so every count;
- ticket ids, roles, check-in facts (`is_attended`, `check_ins`), certificate numbers;
- `paid_amount` and the refunds;
- Razorpay order, payment and refund ids, amounts and statuses.

Payments stay linked to the account row, which deletion already scrubs (name "Deleted user", an address that takes no mail), so they no longer lead to a name.

**Guest records.** These are guest accounts under the same address (case and spaces ignored), retired or not, including the merge's archives. They are included only when the account has proven it owns the address, the same rule as the guest merge (`merges_into`: Google or Apple, or a verified address). They are found before deletion scrubs the address. Their rows are anonymised, and the guest account itself is retired and scrubbed (name, address, phone, handle, password).

**Exports.** Club CSV and Excel exports are built from the rows on demand, so they now read "Deleted user". The person's own data export files are expired and removed.

**Idempotent.** Every write is "set to the scrubbed value where it differs", so a second run changes nothing and reports zero counts.

**Audited.** Each run writes **`user.anonymised`** (entity `user`, the id):
- details: `{by: self|admin, reason, guests: [ids], changed: {table: rows}}`;
- no name or address in the entry;
- the actor is null for a self-deletion and the admin for an erase.

**Admin action, for DPDP requests:** `POST /admin/users/{user_id}/erase` with body `{reason}` (3–300 characters, the request's reference). It sits beside batch 3's `GET /admin/users/{id}/data-export`.
- **Who:** `DestroyAuth`, so owners only; 10/hour per admin.
- **A live account** is deleted exactly as its owner's own deletion does (sessions, devices, follows, lines and requests, Apple token), and anonymised.
- **An account already deleted** (by its owner before batch 11, or by an admin, which keeps details) has its leftovers anonymised, and the account row is scrubbed too (counted as `account`).
- **Answers** `{user_id, guests, changed, already}`. `already: true` means nothing was left to change; that run is still audited.
- **Refusals:**
  - 409 `ADMIN_MUST_BE_REMOVED_FIRST` for an admin;
  - 409 `CLUB_ACCOUNT` for a club's own account (delete the club instead);
  - 404 `USER_NOT_FOUND`;
  - 403 for a non-owner admin;
  - 422 without a reason.

### Item 2: admins can't delete themselves

`DELETE /user/delete` answers **409 `ADMIN_MUST_BE_REMOVED_FIRST`** for an account with `user_type = admin`, or any account still holding an `admin_role`. Nothing changes and the token stays valid.

The message: "Admin accounts can't be deleted here. Another owner must remove you as an admin first."

After Admins → Remove (`admin_ops.admins.remove_admin`, which makes the account `app_user` with no role), the deletion works as before.

The same guard (`users.service.refuse_admin_deletion`) protects the admin erase route.

### Item 3: the payments-list 500 (e9d95f0b) is not on prod

**Checked** `origin/master` `d74236f0`, reading `git show`/`git grep` only:
- `club_ops/schemas.py:62` has `RefundOut.source: Literal["club", "cancellation"]`, the same narrow type.
- But **nothing on master writes any other source.**
  - `club_ops/models.py` defines only `CLUB` and `CANCELLATION`.
  - The only writers are `refunds.py:230` (`CLUB`) and `cancel.py:221` (`CANCELLATION`).
  - `ticket_cancel/service.py` on master moves no money ("refunds are the club's").
  - No migration writes `self_cancel`.
- `source = "self_cancel"` arrives with batch 4's paid self-cancel (`20a7721d`), which is **not** an ancestor of `origin/master`.
- The admin-refund rows (`source: "admin"`) are batch 10's, also branch-only.

So on prod's code the payments list cannot meet a `self_cancel` row, and the 500 is unreachable. **No hotfix branch was cut**: a deploy for an unreachable path adds risk for nothing. The fix ships with this branch, which is also the first code that can write `self_cancel`.

If the owner still wants it, the minimal patch is one line on `club_ops/schemas.py:62` (widen the `Literal` to `"club", "cancellation", "self_cancel", "admin"`), plus a schema test.

## Migrations

None. The head stays **`b10_cert_unlock`**. requirements.txt is unchanged.

## Deploy notes

- No migration is needed for this batch (batch 10's `migrate=true` still applies if not yet deployed).
- Deletions after deploy anonymise. **Accounts deleted before** keep their registrations' names until an owner runs the erase for them. There is no automatic backfill (see Open questions).

## Frontend notes

- **App** (settings → Delete account): on 409 with `error_code` `ADMIN_MUST_BE_REMOVED_FIRST`, show a note rather than the generic error: "You're an admin. Ask another owner to remove you as an admin first, then delete your account." Don't sign out. The account still works.
- **App** (delete dialog): say that the club's records keep only "Deleted user" and that payments stay for accounting.
- **Admin portal** (person page, beside "Export data"): add "Erase (DPDP)". It needs a reason field and a confirm that names the irreversibility. Show `changed` counts, and "Already anonymised" when `already`. Hide it for admins and club accounts, or show their 409 message.
- **Club dashboard:** no change. Deleted people show as "Deleted user" with `deleted@deleted.invalid`; it may hide that address.

## Notes and risks

**Rule changes (intended, owner):**
- A deleted person shows as "Deleted user" in every club list, export, check-in history, Review page and the public certificate verifier.
- Their form answers except choice options are gone, so a club's per-answer export loses those columns for them.
- An admin can no longer delete their own account from the app (409).

**What erasure does not reach** (flagged; change if DPDP must cover them):
- Message bodies: the support desk's and club mailbox's (`support_messages`, `club_mail_messages`, `platform_mail_messages` addresses and text), WhatsApp message bodies, and the conversation's `wa_id` (the phone, kept so the club's inbox threads still work), and thread comments' text.
- Older audit log entries that already name them, sign-in, session and page-view IP addresses, `email_suppressions` (kept so a bounced address stays suppressed), notifications' `data`, rendered ticket or certificate files cached in the bucket, backups and Sentry.
- Club staff notes outside requests (`notes`), and staff names (`decided_by_name`, `requested_by_name`), which are the club's people, not the guest.

**Other risks:**
- **Guest records** are only reached when the account's address was verified (the merge's rule). For an account already scrubbed before batch 11, the address is gone, so its guests are not found: erase the guest ids directly.
- **A guest record's live ticket** is anonymised, not cancelled. Only the account's own registrations are soft-deleted, as before.
- **The webhook-body scrub** scans `razorpay_webhook_logs`, which has no index on the body, once per deletion that has payments. It is fine at today's size, but watch it if the table grows into the millions (an expression index on the payment id would fix it).
- **A paid upcoming ticket** is still soft-deleted with no refund on deletion (unchanged from batch 10).

**Tests run** (local Postgres 16, isolated DB `moa_b11_test`, one process at a time):
- test_batch11_erasure, test_batch11_admin_delete;
- test_batch10_delete_account, test_accounts_integrity, test_apple_token_revoke, test_admin_console, test_soft_delete;
- test_guest_merge, test_data_exports, test_admin_ops_admins, test_profiles, test_waitlist, test_approvals, test_deliveries.

All are green. The full suite was not run.

## Open questions (owner)

1. **Backfill:** should accounts deleted before this batch be anonymised in one pass (a one-off job over `users` deleted with the `deleted.invalid` address)? Today it is per person, through the erase route.
2. **Message bodies and the WhatsApp phone** (see "What erasure does not reach"): in scope for DPDP erasure or not?
3. **Choice answers kept:** is "keep only a choice question's own options" the right line? Some clubs put a college list in a select.
4. Batch 10 question 1 (survey window), batch 9 questions 3 and 4, and batch 8 questions 3 and 6 are still open.
