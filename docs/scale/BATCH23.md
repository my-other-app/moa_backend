# Batch 23 — app, admin and website asks

Branch feat/scale-clubs-v2. Migration head **b23_saved_searches** (after b22_admin_asks).

## Done

### App
- **`is_following` on /discover/clubs cards.** Signed in: true/false, from one batched read per page. Signed out: null.
- **Several topics on /discover/events.** Use `topic=a,b` or repeat `topic=a&topic=b`, up to 8. They are ORed, and a single value works as before. A comma list is answered by Postgres, not the search engine.
- **Saved-search alerts** (`app/api/saved_searches`, table `saved_searches`):
  - `GET /saved-searches` lists the signed-in user's saved searches.
  - `POST /saved-searches` takes `{q?, topics?: [slug], interest?, category?, when?, price?, type?, lat?, lng?, radius_km? (≤100, default 25), place?}`.
    - It needs a topic, an interest or a place: lat/lng. Otherwise it returns 422 TOPIC_OR_PLACE_REQUIRED, or UNKNOWN_TOPIC / UNKNOWN_INTEREST.
    - Each user can keep at most 10. The 11th returns 409 TOO_MANY_SAVED_SEARCHES.
    - Rate limit: 30 per hour.
  - `DELETE /saved-searches/{id}` returns 204, or 404 SAVED_SEARCH_NOT_FOUND.
  - **Matching:**
    - When a public event is published (created published, draft→published, or through MCP), the job `saved_searches.match` runs, deduped per event.
    - Candidates come from an index: a GIN index on the topics, plus a lat band on the place. The remaining filters are checked in memory.
    - Each search is claimed with `UPDATE … RETURNING`, so it alerts at most once per search per day.
    - An alert is one push plus one inbox item of type `saved_search`, and the job is idempotent.

### Website check: online reminder
Built in batch 18 (`app/api/events/online_reminder.py`, LEAD = 1 hour).
- The email's button goes to the guest's ticket page (`{{join_page_url}}`). It does not include the raw joining URL, because GET /events/tickets/{id}/join only opens 15 minutes before the start. The email says this.
- If the owner wants the raw link inside the email, the link would have to be handed out 60 minutes early. That needs an owner decision.

## Done in the remainder pass (commit 8a5748ca, migration `b23_remainder`)

**Migration `b23_remainder`** (after `b23_saved_searches`): `speaker_profiles.pronoun` varchar(5) + `ck_speaker_profiles_pronoun` (NOT VALID, then validated); `user_profiles.study_year` smallint; `organizations.lat`, `organizations.lng` double; `ix_notification_settings_platform_off (updated_at) WHERE platform = false` CONCURRENTLY. All nullable. **Not yet proven up/down/up on a scratch DB** (stopped by the owner): do that before deploying.

### Admin
- Speakers: `pronoun` (`her|his|their`, null reads "their") on the profile (`sp.summary`, so detail, lists and duplicates); set by `PATCH /admin/speakers/{id}` or the speaker's own `PATCH /speakers/me` (`""` clears; anything else 422). Detail `talks_this_term`: talks at events in this term (Jan–Jun / Jul–Dec India), upcoming included. Duplicates: each side's `claimed_email` (the claiming account's address).
- Avatars: `GET /user/avatar/list` items now carry `hidden`, `sort_order`, `created_at`, `users_count` (admins only, else null). `?include_hidden=true` is admins only (403 otherwise) and answers `{items, people_using, profiles_total}` (counts kept 10 min). `POST /user/avatar/{id}/hide`, `/unhide`, `POST /user/avatar/reorder {ids}`: Content/Owner, audited (`avatar.hide|show|reorder`), same as the /admin/avatars routes.
- Push summary (`GET /admin/push`): `checked_at` (when the reach and turn-offs were counted, kept 5 min), `turned_off_month` (people with platform pushes off who changed the switch this India month), `service` (ok/down/off).
- Delivery health: `endpoints_total` (enabled club endpoints), `templates_rejected` (null until the templates page was read), `last_error` per failing webhook (its latest delivery error).
- Sent notifications (`GET /admin/notifications`): `q` (club name, title or message), `reported` (clubs with open reports now: true/false); `summary` on the first page only (kept 1 min): `clubs`, `reached`, `reached_change_pct` (vs the same days before; null with nothing before), `opened_median_pct`, `clubs_at_limit` (at their plan's monthly cap now; first 200 clubs), `limit_per_day` **always null** (club announcements have a monthly plan limit, no daily one).

### Website
- Cancel preview: `ticket_label` (stored label, else the type's name); `refund.method` = Razorpay's method of the latest payment (`upi`, `card`, `netbanking`, `wallet`, `emi`; null when unknown). The site should word it ("UPI").
- Request answers: `answers_url` (`{site}/requests/{token}/answers`) on the request views while it is pending, no decision kept, the event not over/cancelled and the form has questions. New routes:
  - `GET|PUT /registration-requests/{token}/answers` (the status link's token is the credential);
  - `GET|PUT /registration-requests/mine/{request_id}/answers` (signed in, guest included; 404 for others).
  - PUT `{answers}` replaces every answer, checked like the form (400 naming problems); 409 `REQUEST_NOT_EDITABLE` with `errors.reason` = `not_pending|decided|no_questions|event_closed`. Answer: `{request_id, status, editable, reason, event, questions, answers, status_url}`. Open missing-answer asks are re-checked after a save.
  - The website needs the `/requests/{token}/answers` page.

### App asks (coordinator, 11 Dec)
- Profile `year`: `POST /user/profile/update` takes `year` (1–10, `0` clears, left out unchanged); `GET /user/profile/me` returns `profile.year`.
- `events_attended` on `GET /user/profile/me` (registrations not removed, checked in).
- Organisations `city` (already existed), `lat`, `lng`: set by admins with `PATCH /orgs/admin/{id}/details` (send both or clear both; 422 `LAT_LNG_PAIR`); returned on org detail and on the profile's `org`. Nothing backfilled.
- Door today: `GET /events/volunteer/door-today` → `{items: [{event_id, name, slug, starts_at, ends_at, club}]}`: events running today (India day) where they are an approved volunteer (event or club-wide, co-hosts included), door-openable, at most 20.

### Coordinator decisions (11 Dec)
- Trash `removed_for_good_at` = when an owner deleted it for good; no timed purge.
- Dispute `payer_says` = Razorpay's reason description: OK.
- `retry_at` stays null; the frontends hide it.
- `ended_at` keeps the last-admission rule.
- Saved searches need a topic, interest or place; a text-only `q` stays 422 TOPIC_OR_PLACE_REQUIRED (already so).
- The online reminder keeps the ticket-page button, not the raw link.

### Tests
New `tests/test_batch23_rest.py` (7) plus a `refund.method` check in `test_batch10_ticket_cancel.py`. Run one process at a time, all passing: batch23_rest; admin_console, admin_ops_push, batch10_ticket_cancel, batch8/9 speakers, cov_avatar_catalogue, cov_notifications, delivery_health_actions, media_cdn, speakers, ticket_self_cancel, user_avatar, volunteer_events, org_admin, push_opens_line, audit_and_impersonation (285); approvals, approvals_admin_read, missing_answers(+asks), profiles, people_profile, org_search, volunteer_ownership, volunteer_checkin_codes (205); admin_announcements, batch20_b, batch6_admin, batch9_admin, billing_alerts, cov_apple_signin, email_verification, etags, guest_merge, hot_reads, networking, reports (182).

## Earlier list (all of it now done above, except batch 24)

### Admin
- Speakers: speaker `pronoun` and `talks_this_term`, and `claimed_email` on duplicates.
- Avatars:
  - `?include_hidden=true`;
  - per avatar: `hidden`, `users_count`, `created_at`, `sort_order`;
  - list level: `people_using`, `profiles_total`;
  - POST /user/avatar/{id}/hide, /user/avatar/{id}/unhide, /user/avatar/reorder {ids}.
- Push summary: `checked_at`, `turned_off_month`.
- Delivery health: `endpoints_total`, `templates_rejected`, and `last_error` on each failing webhook.
- Sent notifications: `q` and `reported` filters, plus `summary` {clubs, reached, reached_change_pct, opened_median_pct, clubs_at_limit, limit_per_day}.

### Website
- Cancel preview: `ticket_label` and `refund.method`.
- Application: `answers_url`, plus a route for the applicant to edit a pending application's answers (signed in, or the email link's `s`).

### Batch 24
- Referrals: **started, not committed** (owner stopped the work). See BATCH24_REFERRALS.md "Status".

## Owner questions
- Saved searches need a topic, an interest or a place. Should a text-only (`q`) search be allowed? It can't be matched from an index.
- Should the online reminder include the raw joining link, which would make it open 60 minutes early?
- Payouts: no minimum (decided). `record_over` stays null and nothing changed.
