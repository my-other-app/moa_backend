# Batch 21: the owner's decisions of 11 Dec, then the rest of batch 20

Branch `feat/scale-clubs-v2`, on top of batch 20. Nothing was pushed or deployed. Prod and every real `.env` were left alone.

**Migration `b21_door_reentries`** (revises `b19_follower_digest`). Part 2 (the club asks) needs no migration.

## Part 1: owner decisions (11 Dec)

| # | Decision | Where |
|---|---|---|
| 1 | Door re-entry: organiser override only | `app/api/checkins/` (models, service, test_mode, gate_auth, router, schemas), `app/api/analytics/` |
| 2 | Cloudflare Turnstile before `POST /auth/email/login-code` | `app/core/turnstile.py`, `app/api/auth/router.py`, `schemas.py`, `app/config.py` |
| 3 | N5: a suspended author is also emailed | `app/api/reports/service.py` (`tell_outcome`, `suspension_mail`) |
| 4 | Digest: muted follows get no digest; 09:00 IST and the all-clubs one-click header stay | Already so in batch 19 (`follower_digest/service.py` filters `is_muted`/`is_hidden`). No change. |
| 5 | Lost tickets: only by-hand desk admissions (`via = desk`) | Already so in batch 20. No change. |
| 6 | Dashboard code sign-in | Not now. Nothing done. |

### 1. Letting a guest in again

The shape matches what the club redesign's console already sends and reads: `features/gate/api.ts` `letInAgain`, `features/gate/schemas.ts` `scanResultSchema`, and `lib/outcome-copy.ts`.

**The rule.**
- A guest already in, scanned again, answers `ALREADY_CHECKED_IN` as before. Nobody is admitted and nothing is written.
- That answer now carries:
  - `again: false`;
  - `reentries`: re-entries so far;
  - `may_let_in_again`: whether this caller may let them in again.
- **Only an organiser** may let them in again, with `again: true`. The answer is then `CHECKED_IN`, with `again: true` and `reentries` (counting this one), and a re-entry is recorded.
- **Anyone else** sending `again: true` gets **403 `ORGANISER_ONLY`**: "Only an organiser can let someone who is already in through again." Nothing is written.

**Who is an organiser** (`GateActor.may_let_in_again`):

| Organiser | Not an organiser |
|---|---|
| the club's own account | volunteers |
| club members with the Admin or Editor role (their session acts as the club) | gate links (a door's phone) |
| a co-hosting club | kiosks |
| a platform admin | club members with the **Door** role |

The console learns it from `GET /gate/context` → `permissions.let_in_again`.

**Endpoints.** All go through `service.scan(..., again=True)`, which calls `let_in_again`.
- **The console's button:** `POST /events/{id}/gate/check-in/{registration_id}` `{door, again: true, client_ref?}`. `client_ref` is new and optional. Without it each press is a new re-entry.
- `POST /events/{id}/gate/scan` `{…, again: true}` works the same way.
- `POST /events/{id}/gate/scan-batch`: each scan may carry `again: true`.
  - The offline queue follows the same rule, though a batch can't answer 403 for one scan. So a volunteer's queued `again` answers `ALREADY_CHECKED_IN`, `again: false`, with `error` saying only an organiser can. An organiser's is recorded.
  - A re-entry made offline keeps the device's time, as an admission does (up to 24 hours back).

**Further rules:**
- The door must be open. A closed door answers `EVENT_NOT_OPEN`.
- Idempotent on `client_ref`: one row per `(event, client_ref)`. A retry answers `replayed: true` and counts once.
- A replay of the **first** admission's `client_ref` is still the first admission's replay, not a re-entry.
- Undoing the check-in (organiser only, as before) deletes its re-entries (FK cascade).
- The phone app's automatic card print does not fire on a re-entry.

**Stored.**
- **Table `check_in_reentries`**, one row per re-entry:
  - keys: `event_id`, `check_in_id`, `registration_id`;
  - which door: `door_id`, `door_label`;
  - who: `let_in_by`;
  - how and when: `via`, `client_ref`, `let_in_at`, `created_at`.
- **On the check-in:** `check_ins.reentry_count` and `last_reentry_at`, so the log needs no second read.

**Read.**
- **The check-in log** (`GET /events/{id}/check-ins`):
  - each row has `again` (bool), `re_entries` and `last_again_at`. `again` is what the club redesign's `checkInRowSchema.again` reads: "Already in — let in again", on the warn tint.
  - `facets.re_entries` and `facets.re_entered_guests`.
- **The door figures** (`analytics.figures`: the live door page and the frozen report):
  - `re_entries` in total, and `by_door[].re_entries`;
  - **`by_door[].scanners`** `[{id, name, admits}]`: who admitted people at each door, the owner included, most first. Only people are listed: a gate link or a kiosk has nobody. It is one grouped read joined to users.
  - a door where guests were only let in again is listed with 0 admits;
  - `total_admitted` still counts people, not entries.
  - The new fields are optional, so reports frozen earlier read as before.

**Test mode (batch 14).**
- A test scan of a guest already in answers `ALREADY_CHECKED_IN` with `test: {would_admit: false, door_open, refused: "ALREADY_IN"}`. The console shows "Would be refused: already in".
- An organiser's test with `again: true` answers `CHECKED_IN`, `again: true` and `test: {would_admit, door_open, let_in_again: true}`. The console shows "Would be let in again".
- A volunteer's test with `again: true` gets the same 403.
- Nothing is written either way.
- **A bug fixed on the way:** a test scan of a guest already admitted by a signed-in person raised `MissingGreenlet`, because the admitter was lazy-loaded. It now loads the check-in with its admitter (`service.check_in_of`).

**Not changed:**
- The volunteer app's own check-in (`events/volunteer`) and the kiosk: volunteers and kiosks are never organisers, so they answer "already in" as before.
- The Integrations API's `ALREADY_CHECKED_IN` 409 is unchanged.

### 2. Cloudflare Turnstile before `login-code`

- **The body:** `POST /auth/email/login-code` `{email, turnstile_token?}`.
- **The check:** `app/core/turnstile.py` posts the token to `https://challenges.cloudflare.com/turnstile/v0/siteverify` with `secret`, `response` and `remoteip` (the caller's IP as `app.core.net` reads it). The timeout is 5 s.

| Case | Answer |
|---|---|
| `APP_TURNSTILE_SECRET_KEY` empty | No check. Logged once per process: "Turnstile is off". 204 as before. |
| No token | 400 `CAPTCHA_REQUIRED` |
| Cloudflare says no | 400 `CAPTCHA_FAILED` |
| Cloudflare says yes | 204, as before (whatever the address) |
| Cloudflare unreachable (timeout, 5xx, a broken body) | Let through and logged, so an outage doesn't stop every sign-in. The per-address and per-caller limits still hold. |

- The 400 says only that the captcha failed, never anything about the address.
- The captcha runs before anything else, so a refused request sends no mail.

**Owner steps (not done by me):**
1. Cloudflare dashboard → **Turnstile** → **Add widget**.
   - Name: "MyOtherApp sign-in".
   - Hostnames: `myotherapp.in` (add `www.myotherapp.in` and any staging host the site runs on).
   - Mode: **Managed**.
   - Cloudflare shows a **Site key** (public) and a **Secret key**.
2. **Server:** put the secret in the backend's `.env` on the box as `APP_TURNSTILE_SECRET_KEY=…`, then restart the backend container.
   - Until then the check is off.
   - `ops/server/env/backend.env.example` now lists the variable.
3. **Website:** put the site key in the website's env as `NEXT_PUBLIC_TURNSTILE_SITE_KEY=…` (listed in `ops/server/env/website.env.example`). It is read at build, so rebuild the site.
   - The W11.1 sign-in screen renders the widget and sends its token as `turnstile_token`.
   - **Order:** ship the website's widget first, then set the server secret. Once the secret is set, a site without the widget gets `CAPTCHA_REQUIRED` on every code request.

### 3. N5: the suspended author's email

After **Suspend author**, the job that writes the in-app notes (`reports.outcome_notice`) also emails the author. They can't sign in to read the note.

```
Subject: Your MyOtherApp account was suspended

Hi Asha,
We suspended your MyOtherApp account.
Your comment broke our rule on harassment. While the account is suspended you can't sign in or use the app.
If you think this is a mistake, reply to this email or write to support@myotherapp.in, and a person will look at it again.

You're getting this because your MyOtherApp account was suspended.
```

- **Sending:**
  - Reply-To: `SUPPORT_FROM_ADDRESS`.
  - Provider idempotency key `report-suspended:{user}:{resolved_at}`, so a retried job sends once.
  - Sent after the notes commit. A failed send is logged, and never fails or repeats the job.
- **Scope:**
  - The admin's note is never in it.
  - **Remove** (no suspension) sends no email; the in-app note stays as in batch 20.
  - "Your account broke our rule" is used when the reported thing is the account itself.

## Part 2: the club redesign's asks (the owner's priority)

| Ask | State | Where |
|---|---|---|
| G79: WhatsApp + email on **live updates** | Already built in batch 13 (`live/update_channels.py`: `channels: ["push","whatsapp","email"]`, each person on their fastest channel, template `event_update`). No change. | — |
| G79: WhatsApp on **event messages** | **New.** | `app/api/emails/whatsapp_channel.py`, `emails/router.py`, `schemas.py`, `service.audience_query(for_email=)` |
| G83: "Food & breaks" update kind | Already built in batch 13 (`kind: "food"`). No change. | — |
| "Not in yet" audience | Already built: updates `audience: "not_checked_in"` (batch 13); messages `audience.who: "NOT_CHECKED_IN"`. No change. | — |
| G82: read % on updates | Was `read.rate_pct` (batch 13). **New:** `read_pct` at the top of each update, for the list. | `live/service.club_update_out`, `ClubUpdateOut` |
| Daily push limit, 10 per event a day | **New.** | `live/service.update_pushes`, `_within_push_limit`; `UpdatesPage`, `ReachOut`; setting `LIVE_UPDATE_PUSHES_PER_DAY` |
| F8.5 "Came": checked in per ticket type | **New:** `types[].checked_in` and `totals.checked_in` on `GET /events/{id}/ticketing/sales` (the ticket-type figures the tickets page reads). The door figures' `by_type[]` (by role) already had `checked_in`. | `ticketing/views.sales`, `TypeSales` |

### WhatsApp on an event message (G79)

**Sending.**
- `POST /events/{id}/messages` takes `channels: ["email"]` (the default) or `["email", "whatsapp"]`.
- Email always goes; the message is an email.
- `whatsapp` adds a WhatsApp copy for the people of the same audience who can take one:
  - opted in to WhatsApp (`whatsapp_opt_in`);
  - a number that reads as one;
  - not known to bounce.
- Their email address doesn't matter for this copy.

**Owner step: none.** It uses the platform sender and the **already-approved `event_update` template**, the one live updates use: "Hi {name}, {club} has an update about {event}: {update}".
- `update` is "Subject: words", as plain text, cut at 500 characters:
  - markup is stripped;
  - `{{first_name}}`/`{{name}}` become the guest's first name;
  - other tokens are left out.
- A message that needs links or a ticket stays an email. A free-form WhatsApp (no template) is impossible outside the 24-hour window, so no new Meta template is needed unless you want the WhatsApp to carry its own button.

**Refused:**

| Case | Answer |
|---|---|
| The platform sender is not set up | 422 `WHATSAPP_NOT_SET_UP` |
| Audience "waiting for review" (requests have no registration to message) | 422 `WHATSAPP_NOT_FOR_REQUESTS` |

**How it runs.**
- From a job (`emails.message_whatsapp`, NORMAL, 2 at a time) after the message commits.
- 500 guests a page, keyset on the registration id.
- Each person once: a `guest_notices` row `message:{id}` (channel `whatsapp`) is claimed before the send.
- Metered as `update` (utility, the event's own guests).

**Read.**
- `POST /events/{id}/emails/audience` adds `whatsapp` (how many the copy would reach; 0 while the sender is not set up) and `whatsappAvailable`.
- The message list's items sent with WhatsApp carry `whatsapp: {sent, failed, skipped}`, from one grouped read; `channels` is `["email","whatsapp"]`.

### The daily push limit (F4.3/F4.7 "7 of 10 pushes left today")

- **What counts:** each **sent** live update (a typed one, a sent draft, a schedule shift's notice). A saved draft doesn't count.
- **The window:** midnight to midnight in India. The limit is `LIVE_UPDATE_PUSHES_PER_DAY`, default 10.
- **The one past it:** **429 `PUSH_LIMIT_REACHED`**, "This event has sent its 10 updates for today. More can go after midnight.", with `errors: {pushes_limit, resets_at}`.
- **Races:** two sends at once queue on a transaction lock on the event, so both can't take the last one.
- **Read:**
  - `GET /events/{id}/live/updates` → `pushes_left_today`, `pushes_limit`;
  - `GET …/updates/reach` → the same.
  - The old `pushes` object (the go-live ping's own limit) is unchanged.
- **Cost:** one count on the event's updates since midnight (`live_updates.event_id` index).
- **A side effect:** a schedule shift past the limit is refused whole (its notice is an update). See the owner questions.

### The caller's own rating on past tickets (app T5)

- `GET /events/list` rows carry `user_rating`: the signed-in caller's stars for that event, 1–5, or null when they haven't rated it. Signed out, it is absent/null.
- **Cost:** one read per page for the page's event ids, on `ix_event_ratings_user`.
- Test: `test_past_tickets_carry_the_callers_own_rating` (tests/test_batch21_club.py).

## Part 3: the rest of batch 20 (admin), group A

Read-only fields from rows that already exist; no migration. Each is one keyed or grouped read per page.

| Item | Where | What's new |
|---|---|---|
| S2 audit | `GET /admin/audit-log` | `since=YYYY-MM-DD` (from midnight India); `days` [{day, count}] with `since` (one grouped count); each row's `entity_label` ("Club · Kochi Devs", "Payment #101"): one keyed read per kind on the page |
| S3 jobs | `GET /admin/jobs/items`, `GET /admin/health` | each job's `title`, `context`, `queue_label` (app/api/admin_ops/job_labels.py); the jobs tile's `stuck_for_seconds`, `retried_ok_today` (range on `ix_jobs_finished_at`), each queue's `label` |
| N2 my day | `GET /admin/teamwork/my-day` | follow-ups: `done`, `overdue`, `lead`/`case`/`club` objects, `context` ("Proposal stage · ₹54,000 a year"); cases: `requester_name`, `channel`, `reply_due_at`, `due_at` |
| N3 mail | `GET /admin/mail/threads[/{id}]` | `from_org` (the sender's lead/club match, one read per page); leads also carry `owner_name`, `last_contact_at` |
| N5 reports | `GET /admin/reports` | `target_created_at`, `thread_title` (the post's first line), `reasons[]` (distinct, one grouped read), `author_joined_at` |
| CLL1 clubs | admin clubs list | `draft_events_count` (one grouped count); `plan.cycle` |
| K1 search | `GET /admin/search` | clubs `city`, `followers_count`, `plan`, `open_cases`, `owed` (rupees due in payouts); people `created_at`; payments `label` |
| M1 payouts | `GET /admin/payouts/summary` | `record_over`: **null**. The run pays any club owed above zero; there is no minimum to show. See owner question 4. |

Already there, nothing to build: S1 `total`/`by_role`, M4 `payouts_this_month`/`fees_this_month`/`run_cadence`, N1 `counts.overdue`, M2 `for_label`/`club`/`kind`/`refund_to`, WhatsApp and mail `to-case`.

Tests: `tests/test_batch21_admin.py` (4). Run: that file with `test_admin_console`, `test_reports`, `test_batch20`, `test_batch16_admin_fields`, `test_support_desk` (77 passed); `test_platform_mail`, `test_leads`, `test_jobs`, `test_health`, `test_health_endpoints`, `test_audit_and_impersonation`, `test_audit_search`, `test_admin_ops_payouts`, `test_batch7_payouts`, `test_org_search`, `test_admin_list_filters` (206 passed).

Seen, not caused here:
- `tests/test_admin_ops_jobs.py` fails 3 on a clean tree too: its `support` admin now gets 403 "Your admin role cannot open Sales or System".
- `test_batch16_admin_fields.py::test_the_support_list_counts_overdue_cases_and_filters_by_channel` errors in setup (`admin_teams` row missing) only after other files in the same run; alone it passes.

## Migration `b21_door_reentries`

| Change | Notes |
|---|---|
| `check_ins.reentry_count integer NOT NULL DEFAULT 0` | A constant default: a catalogue change only (PostgreSQL 11+), no rewrite. |
| `check_ins.last_reentry_at timestamptz` | Nullable, no default. |
| Table `check_in_reentries` | Unique `uq_check_in_reentries_event_ref (event_id, client_ref)`; `ix_check_in_reentries_event_at (event_id, let_in_at)`; `ix_check_in_reentries_check_in (check_in_id)`. A new table, so its indexes are built with it. |
| 5 FKs | events, check_ins, registrations (cascade); doors, users (set null). Added NOT VALID, then validated outside the transaction. `lock_timeout` 3 s. |

**Proven on a scratch DB** (`moa_b21_scratch`):
1. Base → `b19_follower_digest`. Seeded a check-in row (FKs off for the seed).
2. → `b21_door_reentries`:
   - the old row read `reentry_count 0` and `last_reentry_at` null;
   - all 5 FKs validated, and the 3 indexes there;
   - an unknown event was refused by `fk_check_in_reentries_event`.
3. Down to `b19`: the table and both columns were gone, and the check-in was kept.
4. Up again.

`scripts/check_migrations.py`: no new findings (the 2 it lists are from older migrations).

## Tests (part 2)
- **New: `tests/test_batch21_club.py` (5 tests):**
  - the push limit (2 for the test): two go, the third and a draft's send get 429, and the page and reach say 0 left;
  - a message with WhatsApp goes to the opted-in guest only, with the template, the guest's name and plain words; a second run sends nobody again; the list shows `whatsapp` counts; the audience count says 1;
  - WhatsApp refused when the sender is not set up;
  - the plain-text rules;
  - `checked_in` per ticket type and in total.
- **Updated:**
  - `test_jobs.py`: the new job;
  - `test_emails.py`: the audience count is compared on its two old keys.
- **Run, one process at a time:**
  - `test_batch21_club`, `test_jobs`, `test_batch13_update_channels`, `test_live`, `test_ticketing`, `test_emails`, `test_batch17_club_messages`, `test_announcements_page`: all passed after the `test_emails` update (116 + 25);
  - `test_cohost_routes`, `test_hot_reads`, `test_live_fair`, `test_approval_stats` (912 passed).

## Cost
- **A scan of a guest already in:** unchanged (the count is on the check-in row it already reads).
- **A re-entry:** one insert (ON CONFLICT), one keyed update, one keyed read.
- **The log:** one more aggregate over the event's check-ins (`ix_check_ins_event_checked_in_at`).
- **The figures:** one grouped count on `ix_check_in_reentries_event_at`.
- **login-code:** one HTTPS call to Cloudflare once the key is set.

## Tests run (targeted, one process at a time)
- **New: `tests/test_batch21.py` (8 tests).**
  - Door:
    - a volunteer gets "Already in" (`again: false`, `may_let_in_again: false`). Their `again: true` gets 403 `ORGANISER_ONLY` by scan and by hand. In the offline batch it answers "already in" with an error. Nothing is written.
    - An organiser lets a guest in again by scan, by hand and offline:
      - `again: true` and `reentries` 1, 2, 3; a retry counts once;
      - the rows record who and which door;
      - the log row has `again`/`re_entries`, with the facets;
      - the figures count 3 re-entries and 1 admitted, and `by_door[].scanners` names the volunteer;
      - an undo removes the re-entries.
    - Test mode: `refused: "ALREADY_IN"` for a volunteer; `CHECKED_IN`/`again: true`/`would_admit` for an organiser's override; nothing written.
    - Door-role members, gate links and kiosks are not organisers.
  - Turnstile:
    - no key: 204;
    - with a key: `CAPTCHA_REQUIRED`, `CAPTCHA_FAILED` (no code requested), then 204 with a good token;
    - an outage lets the request through.
  - The suspension email's wording.
- **Added to `tests/test_batch20.py`:** a suspension emails the author once, with the rule, without the admin's note and with the idempotency key; a removal emails nobody.
- **Updated:** `tests/test_checkins.py`, where the gate link's `permissions` now has `let_in_again: false`.
- **Run, one process at a time:**
  - `test_batch21` (8 passed);
  - `test_batch20`, `test_checkins`, `test_cov_checkins`, `test_batch13_door_devices`, `test_batch13_door_tickets`, `test_batch14_door_test_mode`, `test_door_privacy`, `test_kiosk`, `test_volunteer_checkin_codes`, `test_event_analytics`, `test_console_analytics`, `test_partner_api` (120 passed);
  - earlier, `test_reports`, `test_batch19`, `test_jobs` with the door tests (113 passed).

## Deploy notes
- Deploy with **`migrate=true`** (`b21_door_reentries`, after `b19_follower_digest`). requirements.txt is unchanged.
- **The door console** (club redesign, F5.2): its `letInAgain`, `again`/`reentries` and `scanners` already match. It may also read `may_let_in_again` (or `permissions.let_in_again`) to show the button.
- **Club composer (F4.2/F4.3/F4.7):**
  - send `channels: ["email","whatsapp"]` on a message once `whatsappAvailable`;
  - read `pushes_left_today`/`pushes_limit` and handle `PUSH_LIMIT_REACHED`;
  - read `read_pct`, and `types[].checked_in` on the sales.
- **The website (W11.1):** render the Turnstile widget and send `turnstile_token`. See the owner steps for the order.

## Owner questions
1. **Editors.** I counted Admin and Editor members as organisers (both run events) and only Door members as door staff. Should Editors be refused "Let in again" too?
2. **Turnstile outage.** When Cloudflare doesn't answer, I let the request through (the rate limits still hold). Would you rather refuse?
3. **Schedule shifts at the limit.** A "shift the schedule" sends an update. Past 10 that day, the shift is refused too. Should a shift's notice be exempt from the limit instead?
4. **`record_over` (admin M1).** The screen says "Clubs owed over ₹X". There is no minimum payout today, so it is null and the screen shows its fallback line. Do you want a minimum (for example ₹10,000, as the design shows), below which a club's money waits for the next run?
5. **Reports `reply_to`.** Comments have no parent comment, so there is nothing to fill it with. Drop it from the design, or should replies become threaded first?
