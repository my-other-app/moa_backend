# Batch 20: the redesigns' optional fields (partial)

Branch `feat/scale-clubs-v2`, on top of batch 19. **No migration.** The head stays `b19_follower_digest`. Nothing was pushed or deployed, and prod was not touched.

This batch is **partial**. It has N5, the club door's lost tickets and opening time, and my-alerts `total`. Everything else on the list is under "Left", with the reason for each. Context ran short, so I stopped at a clean commit rather than half-build more.

## Done

| # | Screen | Endpoint | Added |
|---|---|---|---|
| 1 | Admin N5 Reports | `POST /admin/reports/{id}/resolve` | The author is told which rule it broke; the reporters get a "thanks, we acted" note |
| 2 | Club F5.2 Doors open | the door figures (`analytics.figures`: the live door page and the frozen report) | `by_door[].lost_tickets`, `timing.door_opened_at` |
| 3 | Admin NT1/NT2 bell | `GET /admin/my-alerts` | `total` ("All" count), on the first page |

### 1. N5: telling the author and the reporters
After an admin's **Remove** or **Suspend author**, a job (`reports.outcome_notice`) writes in-app notifications after the commit. A **Dismiss** tells nobody.

**The author** (type `report_outcome_author`):
- Removed: `We removed your {comment|post|profile}`: `It broke our rule on {spam|harassment|hate speech|sexual content|violence|misinformation|our community guidelines}. Write to support if you think this is a mistake.`
- Suspended: `Your account was suspended`: `Your {thing} broke our rule on {rule}. Write to support if you think this is a mistake.`
- For a reported user or club, the author gets a note only on a suspension.

**Each reporter** of the reports this decision resolved (type `report_outcome_reporter`): `Thanks, we acted on your report`: `The {thing} you reported broke our rule on {rule}, and we {removed the {thing} | suspended its author's account}. Thank you for telling us.`

What the notes leave out or skip:
- The admin's note is never shown: it is internal.
- The author is not thanked as a reporter, if they reported their own thing.
- The rule is the reason of the report the admin opened.

`data`: `{target_type, rule, action}`.

The notes are in-app only; no push and no email. See the owner questions.

### 2. The door
- **`by_door[].lost_tickets`:** admissions at that door made by hand at the desk (`via = desk`, the "let in by hand" path), i.e. no ticket was scanned. It is in the same grouped read as the door's other figures, so there is no extra query.
- **`timing.door_opened_at`:**
  - for an **automatic** door, its opening time (start − `open_before_minutes`), once that has passed;
  - **none** for a door the club opens and shuts by hand.
- Both are optional in the schemas (`DoorFigures`, `Timing`), so reports frozen before this read as before.

### 3. `total` on my-alerts
The count of this view's alerts in the bell's 30-day window: same filters, `kind`, muted kinds. It is one count, on the first page only (no `before`).

## Left (not built)

**Club door: `again` on the check-in row.** **Closed in batch 21** (owner: organiser override only; see BATCH21.md). The notes below are kept as they were.
- A registration has one check-in (unique `registration_id`), and a second scan answers `ALREADY_CHECKED_IN` without storing anything.
- "Let in again" needs a re-entry record: a new table, or rows in the log. That needs an owner decision (question 3).

**Admin, the first list:**
- **K1 search extras:** clubs `city`, `followers_count`, `plan`, `open_cases`, `owed`; people `created_at`; payments `label`, `created_at`. **Closed in batch 21.**
- **Alerts:** new kinds `job_stuck`, `webhook_failing`, `daily_takings`. Each needs an emitter: a sweep for stuck jobs, a webhook failure-rate check, and a daily takings job.
- **Follow-ups:** `context`, `club`. **Closed in batch 21.**
- **Cases:** `requester_name`, `channel`, `reply_due_at`, `due_at`. **Closed in batch 21.**
- **Mail thread:** `from_org`. **Closed in batch 21.**
- **Lead:** `owner_name`, `last_contact_at`. **Closed in batch 21.**
- **WhatsApp:**
  - `user_id`, `support_case_id`, `support_case_number`, `opted_out_conversations`;
  - `POST /inbox/{id}/to-case`.
- **Reports:**
  - `q` filter, `target_created_at`, `thread_title`, `reply_to`, `reasons[]`, `author_joined_at`. **Batch 21 closed `target_created_at`, `thread_title`, `reasons[]`, `author_joined_at`; `q` and `reply_to` are left.**
- **N1:** `counts.overdue` and the channel filter. **Already there (batch 16).**
- **M4:** `payouts_this_month`, `fees_this_month`, `run_cadence`. **Already there (batch 16).**
- **M2:** payment `for_label`/`club`/`kind`/`refund_to`, and the list's `since`. Check against batch 17, which added some of these. **Already there (batch 17, admin_rows).**
- **S1:** admins `total`/`by_role`. **Already there (batch 16).**

**Admin, the coordinator's addition:**
- **M3 subscriptions:**
  - totals `new_this_month`, `past_due_paise`, `needs_attention`;
  - per subscription `club.city`, `failed_attempts`, `last_attempt_at`;
  - trials `has_card`;
  - `sort=renews:asc`.
- **M5 disputes:**
  - `state` filter with per-view counts;
  - `payer_says`, `plan_name`, `charge_for`, `charged_at`, `card_last4`;
  - `club.plan_name`/`plan_since`;
  - `card_owner`, `earlier_disputes`.
- **RV1 revenue:**
  - `arr_year_ago_paise`;
  - `counts.at_risk_paise`;
  - `upcoming_renewals.next_14_days` (count plus the soonest few);
  - `mrr_last_month_paise`, `in_grace_first_ends_at`;
  - by_plan `price_paise`/`cycle`;
  - `credits_paise`.
- **GW1 gateways:** `sort=problems`, `failing_count`, `failing_since`, `disabled_by`.
- **S2 audit:** `since` filter, `entity_label`, `days` (a count per India day). **Closed in batch 21.**
- **S3 jobs:** each job's `title`/`context`; summary `stuck_for_seconds`, `retried_ok_today`; a queue label. **Closed in batch 21.**
- **Organisations:** `region`, `created_at`, `blocked_at`, `created_by_name`, `sort=clubs|name|created`, `paying_clubs`, `events_this_term`.
- **Clubs:** `plan.cycle`, `draft_events_count`. **Closed in batch 21.**
- **Club domains:** `failing_since`, `ssl_expires_at`, `sort=problems`.
- **Games:**
  - `sort=players`;
  - totals `events_in_range`, `clubs`, `clubs_both`, `checkins`;
  - cards `prizes_claimed`;
  - hunt `started`, `avg_minutes`, `connected_now`.
- **Payouts:** summary `record_over`. **Closed in batch 21 (null: no minimum exists; owner question).**

**Columns these will need.** Most of the "Left" fields read from existing rows. Some need new columns or tables, so a batch 21 migration is likely:
- organisations `region` and `created_by`;
- the domains' `failing_since` and `ssl_expires_at`;
- the gateways' `failing_since` and `disabled_by`;
- the WhatsApp opt-out record.

## Tests run (targeted, one process at a time)
- **New: `tests/test_batch20.py` (5 tests):**
  - the author and both reporters are told, with no admin note in either;
  - a dismissal tells nobody;
  - the suspension wording;
  - 2 lost tickets of 3 at the help desk, and the opening time; none for a door opened by hand;
  - my-alerts `total` on the first page and not on the next.
- **Updated:** `test_jobs.py`, for the new job's priority.
- **Run together, in one process:** `test_batch20`, `test_jobs`, `test_reports`, `test_admin_console`, `test_event_analytics`, `test_console_analytics`, `test_batch13_door_devices`, `test_checkins`, `test_profiles_admin`, `test_admin_roles_finance_content`, `test_batch19`, `test_batch18`. Result: 147 passed.

## Deploy notes
- No migration; deploys with batch 19's.
- **App:** two new notification types, `report_outcome_author` and `report_outcome_reporter`. They show as plain inbox lines, and a tap opens nothing in particular.

## Owner questions
1. **N5 channel.** *Answered 11 Dec: a suspended author is also emailed (batch 21).* The notes are in-app only. Should the author also get an email? They may not open the app, and a suspended account can't.
2. **Lost tickets.** *Answered 11 Dec: by-hand desk admissions only, as built.* I count "let in by hand at the desk" (`via = desk`) as a lost ticket. Is a phone check-in (`via = phone`) one too?
3. **"Let in again".** *Answered 11 Dec: recorded, organiser override only (batch 21).* Should a second admission be recorded (a re-entry log), and should the door then allow re-entry by default, or only by an organiser's override?
