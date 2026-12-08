# Batch 8: payouts go-live rules, anonymous ratings, speakers, app gaps, admin fixes

Branch `feat/scale-clubs-v2`, after batch 7 (BATCH7.md, head `9fe80f3e`, migration `b7_overview_ix`). Same rules: backward compatible (new fields optional, old routes answer as before), indexes CONCURRENTLY, foreign keys and checks NOT VALID then validated, keyset paging with an index behind every new list, targeted pytest only, a commit per item. Money is in integer paise, keyed so that it is idempotent, and audited. Nothing was pushed or deployed. Prod and the real Razorpay were not touched.

Owner decisions applied: MASTER_PLAN "Payouts detail (8 Dec)" and "App (8 Dec, owner)": ratings anonymous, speaker Message, per-speaker rating. The coordinator's follow-ups 8–12 are covered too.

## Items

| # | Change | Endpoints / fields | Migration | Tests | Commit |
|---|---|---|---|---|---|
| 1 | **Payout runs default OFF, first run review** | See "Item 1" below. | none | test_batch8_payouts, test_batch7_payouts (now turns runs on itself) | e584645f |
| 2 | **Commission per club plan** | See "Item 2" below. | `b8_commission` | test_batch8_payouts | b5de00c5 |
| 3 | **Negative balance: carried, flagged after 30 days** | See "Item 3" below. | `b8_negative_balance` | test_batch8_payouts | d630c4a5 |
| 4 | **Razorpay fee comes off the payout** | Confirmed, no change. Batch 7 posts a `fee` entry (−) per sale: the fee Razorpay reports, else estimated at 2.36% and marked `estimated`, with `fee_adjust` once the real fee is read. The old statement does the same (`net = gross − fee − …`). Commission is worked out on the amount left after that fee. | none | test_batch7_payouts | — |
| 5 | **Ratings and feedback anonymous to clubs** | See "Item 5" below. | `b8_rating_privacy` | test_batch8_privacy, test_live, test_people_profile, test_admin_pictures | 49349749 |
| 6 | **Speakers: Message + rating** | See "Item 6" below. | `b8_speaker_message` | test_batch8_speakers | bb3ee075, 2275a3cf |
| 7 | **App backend gaps D9 / D11 / E15–E18** | See "Item 7" below. | `b8_rating_chips` | test_batch8_app, test_cohost_routes | a4c8a580, d49113a7 |
| 8 | **Batch 6 fixes** | See "Item 8" below. | none | test_reports, test_games_access, test_batch8_payouts | 943856fc |
| 9 | **Admin data for Figma copy** | See "Item 9" below. | `b8_org_short_city` | test_batch8_admin | 2e43e475 |
| 10 | **`short_url` on the site host** | `/events/info.short_url` is now `{PUBLIC_SITE_URL}/e/{slug}`. The website already 301s `/e/{slug}` to the event. The API's own `/e/{slug}` still answers for links already shared. | none | test_tracking_links | 5009e7f0 |
| 11 | **`published_at` on `/events/info`** | When the event was first published. Null for a draft. | none | test_batch8_app | 4626a2b1 |
| 12 | **Open door's name in season figures** | `/clubs/events/figures` `attention.doors_open[]` gains `door` (the first active door by its order, or null) and `doors` (every active door's name). One query over the doors of events with the door open. | none | test_batch8_app, test_events_list | fbe36277 |

### Item 1: payout runs default OFF, first run review

- The `payout_runs` runtime switch now defaults to **off**. Its help text says to do the review first. While runs are off, `run_if_due` makes nothing and `next_payout_run_at` / `next_payout` are null. The ledger sync keeps running.
- `GET /admin/payouts/first-run?limit≤200&after` (any admin) lists, per club with ledger entries (keyset on club_id, `ix_club_balance_entries_club`):
  - `breakdown_paise`: every kind of entry summed, with payouts split into made by hand (`payout_by_hand`) and made by the run;
  - `balance`: held, available, owed and paid out this month;
  - `would_pay_paise`: what the first run would make due;
  - `payments_to`;
  - also `totals` across all clubs.
- `POST /admin/payouts/clubs/{id}` (records a payment made by hand; MANAGE_MONEY; audited `payout.record`) is now **idempotent by bank reference**:
  - the same club, reference and amount returns the first record;
  - the same reference with a different amount gives 409 `PAYOUT_REFERENCE_USED`.
  - As before, the payment comes off the balance at once.
- `POST /admin/payouts/runs {on, reviewed, note?}` turns runs on or off.
  - Owner only (MANAGE_ADMINS).
  - Turning runs on needs `reviewed: true`, else 422 `FIRST_RUN_NOT_REVIEWED`.
  - Audited as `payout.runs_on` / `payout.runs_off`, with `at_switch` (the money figures at that moment).
  - Sending the same value again does nothing.
  - The settings page's `PUT /admin/settings/payout_runs` still works and is audited as `platform_setting.update`.

### Item 2: commission per club plan

- `PUT /admin/plans/{id}/commission {commission_bps 0..5000, note?}` sets the rate.
  - MANAGE_MONEY; audited as `plan.commission` with from and to. Sending the same rate again writes nothing.
  - `plans.commission_bps` defaults to 0. It is on the plan reads (`PlanOut.commission_bps`).
- **Only new sales are affected.** When an order is created on the platform's Razorpay for a club's event, the rate of the club's current plan is copied onto the order (`payment_orders.commission_bps`, from `resolve_entitlements(club).plan`). Older orders have null, which means no commission.
- **Taken at sale time.** The sync posts a `commission` entry (−) with each sale: `round_half_up(bps × (gross − fee) / 10000)`, where fee is the fee posted with the sale.
  - Platform-gateway sales only. A club's own-key orders never enter the ledger.
  - It is not refunded when the ticket is refunded.
  - It is not worked out again when the real fee replaces the estimate.
- **Shown in these places:**
  - The run's payout lines (admin `/admin/payouts/records/{id}` and the club's `/clubs/finance/payouts/{id}`) carry `commission_paise` / `commission_amount` per event, and it counts in `net`.
  - The old statement (`/admin/payouts`, `/admin/payouts/clubs/{id}`, CSV/XLSX) has a `commission` figure and column, and a `commission` line in the file. `net` and `outstanding` subtract it.
  - In `/admin/payouts/summary`, `commission` is `{plans:[{id,key,name,commission_bps}]}`, or null when no plan has one.

### Item 3: negative balance carried, flagged after 30 days

- A negative balance still carries forward. No payout is made while it is negative.
- `club_balance_negative` (club_id, since, amount_paise) is kept by the 5-minute sync:
  - one grouped read of the released open entries;
  - `since` is kept for as long as the club stays negative;
  - the row is deleted once the club is back at zero or above.
- Admin `/admin/needs-you` has a new queue, `negative_balances` ("Clubs negative 30+ days"), with `count`, `oldest_at` and `amount_paise`/`amount`. It uses `ix_club_balance_negative_since`.
- `GET /admin/payouts/negative?days=30&limit≤200&after` lists the clubs, longest negative first (keyset on (since, club_id)). Each row has the club, amount, `negative_since` and `days`.

### Item 5: ratings and feedback anonymous to clubs

The rater is still stored (`event_ratings_link.user_id`, `feedback_responses.registration_id`) for abuse checks and moderation, and only admins can see it. Each club-side path was found by grepping for rating, review, feedback and quote, and changed as follows:

| Path | Before | Now |
|---|---|---|
| `GET /events/ratings/{id}` (club / co-host) | `user` (id, email, name, photo, org) | `user: null` for clubs; admins (`as_admin`) still get `user`. `name` is "Meera N." only if the rater ticked show-my-name; `name_shown`; `tags`. |
| Live feedback `results.quotes` (and `previous`) | `name` | `name` only when opted in ("Sneha J."), else null; `name_shown`. The session is still shown. **This replaces batch 3's O18 "name + session under each quote".** |
| `GET …/live/feedback/texts` | `name` | Same rule as the quotes. |
| `GET …/live/feedback/export.csv` / xlsx | Name + Email columns | No email column. A "Name (if shared)" column is filled only for guests who opted in. |
| Public `GET /clubs/{id}/reviews` | "Asha K." | "A guest" unless the guest opted in. |
| Clubs MCP `list_feedback` | `by` = first name | `by` is null unless the guest opted in. |
| Guest profile timeline `GET /events/{id}/people/{ref}` | "Gave feedback" and "Rated the event 4.5" rows, with the review text | Both rows are removed, and the rating and responses are no longer read for this view. "Asked for feedback" stays. |

- **Opt-in "show my name"** defaults to off. It is `show_name` on `POST /events/rate/{id}`, on the link survey's POST and on the app survey POST. It is stored in `feedback_responses.show_name` and `event_ratings_link.show_name`.
- **Checked and unchanged** (nothing in them identifies a rater):
  - webhooks_out: has no rating or feedback event;
  - the partner API, data_exports, reports, closeout, `clubs/service` rating averages, `speakers/admin`;
  - AI `/feedback-summary`: answers only, with contacts scrubbed.
- **Not covered:** live polls are not ratings. A poll's name shows only when the club turned the poll's `anonymous` setting off (it defaults to on).

### Item 6: speakers

- `POST /speakers/{slug}/message {message 5..4000, subject?, event_id?}` sends a message to a speaker:
  - **Who may send:** signed-in app users only. It is rate-limited to 5 per hour and 20 per day per account (`account_or_address`).
  - **Which club gets it:** the club of the event named, which must be one of the speaker's public talks (otherwise 404 `SPEAKER_NOT_ON_EVENT`). Without an event, the speaker's latest talk decides the club.
  - **How it arrives:** it is kept as an inbound thread in that club's inbox (`club_mail_threads`, folder inbox), tagged with `speaker_profile_id`. The message comes from the user's address, with reply-to set to that address. Its `verdicts` record the source.
  - **Notifications:** the club's bell rings (`speaker_message`, linking to `/mail?speaker_id=`), and the inbox alert sync runs.
  - The speaker's own address is never used.
- `GET /clubs/mail/threads` gains `?speaker_id=` (uses `ix_club_mail_threads_speaker`). Threads now carry `speaker_profile_id`.
- **Per-speaker rating:** `GET /speakers/{slug}` gains `rating {average, count, source}` and `can_message`.
  - **Sessions first:** the rating is the average of the 1–5 answers to feedback questions tied to the speaker's sessions. A session is an agenda item of one of their past public events whose `speaker` text matches the profile's name or one of the event's own name copies (case and spaces ignored).
  - **Event ratings as fallback:** when none of their sessions has been rated, the average star rating of those events is used.
  - **Hidden below 3:** `rating` is null when the count is under 3.

### Item 7: app backend gaps

- **D9 recap:** `/events/info` gains `recap` for the signed-in guest's own registration once the event is over:
  - `{attended, checked_in_at, team {id,name}, show_ups, winners[{position, team, track, yours}], position}`;
  - `show_ups` is the event's check-ins (`ix_check_ins_event_checked_in_at`);
  - winners are the competition's placings, named by team only, never by person.
- **D11 chips:** nothing like this existed before.
  - `/events/info` gains `rating_chips` once the event is over: a fixed list per kind of event (competition, online, workshop by category name, or default). The lists are in `app/api/events/rating_chips.py`.
  - `POST /events/rate/{id}` takes `tags` (at most 5, each from the event's list, else 422 `UNKNOWN_CHIP` / `TOO_MANY_CHIPS`). They are stored in `event_ratings_link.tags`.
  - Clubs see only counts: `GET /events/ratings/{id}/chips` (co-hosts allowed).
- **E15–E18, the native feedback form:** today the app can only open the link-token form (`feedback_url`). There are now JWT routes:
  - `GET /events/{id}/my-feedback` returns event and club name, `registration_id`, `questions` (rating 1–5, nps 0–10, text, and choice with `options`/`multiple`), `sessions` (id → title), `submitted`, `answers` (to edit) and `show_name`.
  - `POST /events/{id}/my-feedback {answers, show_name}` saves the answers, rate-limited to 20 per hour per account.
  - **Who may use them:** only someone holding a checked-in registration for the event, while the survey is open. These are the same rules as `feedback_url`; anyone else gets 404 `NO_FEEDBACK_FORM`.
  - **Validation:** the same as the link form (`save_answers`). Choice options not in the list are dropped.
  - **Not built:** the "certificate unlock" mentioned in the parity doc. Submitting still only touches quests.

### Item 8: batch 6 fixes

- **(a) Moderator name:** content reports gain `club_action_by_user {id, name}`. `club_action_by` stays the id, for older readers.
- **(b) Games search:** the overview's `q` now also matches the club's name. Each word must appear in the event's `search_text` OR belong to a club found through `ix_clubs_search_trgm` (a subquery of club ids, so no join).
- **(c) Statement cursor:** the payout statement's cursor now encodes a `created_at` column, the one it orders and compares on. `paid_at` was the same column under another label. A test pages across three payments made at the same instant with limit 1 and sees each exactly once.
- **(d) Badge reason:** the old (non-v2) admin badge page is in the moa_web repo, not here. **Frontend note:** the old badge award dialog must send `reason`, or it gets 422 `REASON_REQUIRED` after this deploy. The backend keeps the owner's rule that a reason is required.

### Item 9: admin data for Figma copy

- `GET /clubs/admin/list` rows gain `owner_name`. So do the Trash's rows.
- `GET /admin/clubs/{id}/checks` and `/admin/clubs/checks` gain:
  - `email_confirmed_at`;
  - `organisation.short_name` (the organisation's own, else initials such as "CET"; `short_name_set` says which) and `organisation.city`;
  - for each `similar_clubs[]`, `organisation {id,name}` and `followers_count`.
- `organizations.short_name` and `city` are new columns, editable via the existing `/organizations/create` and `/organizations/update/{id}` form fields.
- `GET /clubs/admin/{id}` gains `requested_plan_trial_days` (the trial days of the plan picked on sign-up).

## Migrations

Chain after `b7_overview_ix`: `b8_commission` → `b8_negative_balance` → `b8_rating_privacy` → `b8_speaker_message` → `b8_rating_chips` → `b8_org_short_city` (head).

| Migration | Changes |
|---|---|
| `b8_commission` | `plans.commission_bps` int NOT NULL DEFAULT 0 (a constant default, so only the catalogue changes). `payment_orders.commission_bps` int NULL. `ck_plans_commission_range` and `ck_payment_orders_commission_range` added NOT VALID, then validated. |
| `b8_negative_balance` | New table `club_balance_negative`, with `ix_club_balance_negative_since` (since, club_id). |
| `b8_rating_privacy` | `show_name` boolean NOT NULL DEFAULT false on `feedback_responses` and on `event_ratings_link`. |
| `b8_speaker_message` | `club_mail_threads.speaker_profile_id` int NULL. `fk_club_mail_threads_speaker` → speaker_profiles ON DELETE SET NULL, NOT VALID then validated. `ix_club_mail_threads_speaker` (club_id, speaker_profile_id, last_message_at DESC NULLS LAST, id DESC) WHERE speaker_profile_id IS NOT NULL, built CONCURRENTLY (an INVALID leftover is rebuilt). |
| `b8_rating_chips` | `event_ratings_link.tags` json NULL. |
| `b8_org_short_city` | `organizations.short_name` varchar(30) and `city` varchar(80), both NULL. |

Every step runs under `SET LOCAL lock_timeout = '3s'`. All column adds are catalogue-only. requirements.txt is unchanged. Deploy needs `migrate=true`.

**Proven on a scratch DB (local Postgres 16, 8 Dec).** On a fresh `moa_b8_chain` I ran, in order:
1. `upgrade b7_overview_ix` from empty;
2. `upgrade head` (6 steps);
3. `downgrade b7_overview_ix`, after which every new column and `club_balance_negative` were gone;
4. `upgrade head`;
5. after the index-order fix, `downgrade b7_overview_ix` and `upgrade head` again.

Results:
- There were no errors, and there is one head.
- 0 indexes have `indisvalid = false` and 0 constraints have `convalidated = false`.
- All 8 new columns, 3 constraints and 3 indexes are present.

EXPLAIN with seqscan off:
- the negative list uses `ix_club_balance_negative_since`;
- the speaker inbox uses `ix_club_mail_threads_speaker`, with no sort after the NULLS LAST fix;
- the first-run page uses `ix_club_balance_entries_club`;
- show-ups use an index-only scan of `ix_check_ins_event_checked_in_at`.

The club search subquery uses `ix_clubs_search_trgm` (present). On an empty table the planner picked another index.

The scratch DB was dropped, and so was the isolated test DB (`moa_b8_test`).

## Deploy order (owner decision: runs OFF until the review)

1. **Before deploying,** open Settings and check that `payout_runs` is not stored as on. Batch 7 defaulted it on: a stored row overrides the new default. If a row exists, use "Put back", which removes it.
2. **Deploy with `migrate=true`.** Runs are off. Within minutes, the 5-minute balance sync starts backfilling every platform-gateway sale, fee and refund (up to 20,000 rows per source per pass, so a long history takes a few passes). No payout is made.
3. **Commission:** if wanted, set it per plan (`PUT /admin/plans/{id}/commission`). It applies only to orders created after that.
4. **First run review:** `GET /admin/payouts/first-run`. For each club, compare `would_pay` with the bank records.
5. **Record past payments:** record each payment already made by hand with its bank reference (`POST /admin/payouts/clubs/{id}`, idempotent). `would_pay` drops by that amount.
6. **Turn runs on:** the owner calls `POST /admin/payouts/runs {on: true, reviewed: true}` (audited with the money snapshot). The next run after 06:00 IST makes due payouts.
7. **Pay and mark:** pay each due payout and mark it sent with the UTR (batch 7 flow).

## Frontend notes

- **Admin**
  - **Payouts:**
    - a "First run review" screen (`/first-run`) with a per-club breakdown and a "Record a past payment" action;
    - a "Turn on payout runs" button that needs a confirm tick (`reviewed`);
    - a commission % field per plan (bps ÷ 100);
    - a commission column and line on MS1 and the statement.
  - **Needs you:** the `negative_balances` queue, linking to `/admin/payouts/negative`.
  - **Reports:** show `club_action_by_user.name`.
  - **Clubs:** `owner_name` on rows; on checks, `email_confirmed_at`, `organisation.short_name` / `city`, and each similar club's org and followers; `requested_plan_trial_days` on the club page.
  - **Organisations:** short name and city fields in the edit form.
  - **Old badge page** must send `reason` (item 8d).
- **Club dashboard**
  - **Money / Payouts:** a commission line per event, from `/clubs/finance/payouts/{id}`.
  - **Feedback:**
    - quotes show the session only, plus a name when `name_shown`;
    - the reviews list and the export no longer have names or emails;
    - the guest profile no longer shows the rated / gave-feedback rows.
    - The O18 "name under quote" design is replaced by this.
  - **Ratings:** chip counts from `/events/ratings/{id}/chips`.
  - **Mail:** a speaker filter (`speaker_id`) and a speaker tag on threads.
  - **Season figures:** `doors_open[].door`.
  - **Short link:** `short_url` is now on the site host.
- **App**
  - **Rating sheet:** chips from `rating_chips`, sent as `tags`, plus a "Show my name" tick (off by default).
  - **Native feedback form:** `/events/{id}/my-feedback` (GET and POST), with the same tick.
  - **Recap card:** from `recap`.
  - **Speaker page:** a `rating` (hidden when null), and a Message sheet when `can_message`. On 429, say "Try again later".
- **Website**
  - **Club page reviews:** show "A guest" unless the guest opted in.
  - **Feedback link form:** can send `show_name`.

## Notes and risks

- **Commission is kept on refunds.** A refunded ticket gives the guest the full price back. The club still bears the fee and the commission on it, the same as for the fee in batch 7. See the open questions.
- **Commission covers the whole payment.** Store and merch picks on the same payment are included: the ledger has no per-line split yet. "Per ticket" is read as per payment for event tickets. See the open questions.
- **Commission uses the fee as first posted.** With an estimated fee, the commission is not recomputed when the real fee arrives (the difference is small: bps × fee difference).
- **A stored `payout_runs` row overrides the new default.** See deploy step 1.
- **Speaker messages to clubs without Mail.** Messages are stored in `club_mail_threads` even when the club has no Mail plan yet. Such a club sees the bell notice but can read the thread only once Mail is on. Nothing is lost.
- **Speaker rating matches by name.** Sessions are matched to a speaker by the agenda item's free-text `speaker`, case-insensitively. Agenda items naming two people ("A & B") do not match either of them. There is no agenda-to-profile foreign key yet.
- **Rating cost per page view.** The speaker rating is computed on each page read: a few small queries over the speaker's past events and their surveys. That is fine at today's sizes; a cache is a later option.
- **Recap winners are team placings only.** Individual winners are not named. The viewer's own `position` stays in the payload.
- **Not run:** the full suite. Targeted suites are green:
  - test_batch8_* (payouts, privacy, speakers, app, admin);
  - test_batch7_payouts / test_batch7_admin;
  - test_admin_ops_payouts, test_payments, test_club_gateway, test_club_refunds;
  - test_club_plans, test_subscriptions;
  - test_live, test_people_profile, test_admin_pictures, test_mcp, test_ai_assist;
  - test_cov_events, test_event_feedback_link, test_feedback_channels;
  - test_speakers, test_event_speakers, test_club_mailbox;
  - test_reports, test_games_access;
  - test_admin_console, test_batch6_admin, test_admin_club_list_fields, test_admin_analytics_accuracy;
  - test_org_admin, test_org_search;
  - test_tracking_links, test_event_detail, test_event_page, test_event_winners, test_events_list, test_console_analytics;
  - test_club_access, test_cohost_routes, test_permission_hardening, test_admin_roles_finance_content;
  - test_cov_sweeps, test_lock_keys, test_jobs, test_admin_ops_settings;
  - test_accounts_integrity, test_discover_integrity, test_middlewares.

## Open questions (owner)

1. **Commission on refunds:** should the platform give its commission back when a ticket is refunded? Today it keeps it, as it does Razorpay's fee.
2. **Commission on merch:** should commission apply to store and merch picks paid together with a ticket? Today it applies to the whole payment.
3. **Negative balance after 30 days:** it is flagged in Needs you. What should the admin do then: invoice the club, or pause its paid events?
4. **Speaker messages to clubs without Mail:** should they also be emailed to the club owner, since such clubs cannot read the inbox yet?
5. **Organisation short names:** should admins fill `short_name` and `city` for organisations now? Until then, initials are derived from the name ("CET").
6. **D11 chip lists:** are the lists right? They are in `rating_chips.py`: competition, online, workshop and default.
