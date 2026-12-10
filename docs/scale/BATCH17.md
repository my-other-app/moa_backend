# Batch 17: the club dashboard redesign's message figures, and the online event card

Branch `feat/scale-clubs-v2`, on top of batch 16 (head `b16_admin_ix`). Scope:
- the optional fields the club dashboard redesign (moa_web `feat/clubs-redesign`, `apps/clubs`) reads on the messages pages (F4.1, F4.4) and the door team (F5.1);
- what the backend does with an event's `duration`;
- two batch 16 follow-ups;
- the event website's online-event card.

Shapes come from the redesign's `src/features/emails/schemas.ts` (`messageSchema`, `messagePageSchema`), `src/features/doors/schemas.ts` (`teamVolunteerSchema`) and `src/dc/preview/fixtures.ts` (`sentMessages`).

**No migration.** The head stays `b16_admin_ix`. Nothing was pushed or deployed, and prod was not touched.

## Items

| # | Screen | Endpoint | Added |
|---|---|---|---|
| 1 | F4.1 Messages | `GET /events/{id}/messages` | `stage`, `triggerMode` on each item; page `summary` |
| 2 | F4.1 "This month" | same | page `thisMonth` |
| 3 | F4.4 After the event | `GET /events/{id}/messages/after` (new) | thank-you, drafts, replies, recommend score, unsubscribes |
| 4 | F5.1 Door team | `GET /events/{id}/team`, `GET /events/volunteer/list/{id}` | `invited_at` |
| 5 | — | — | `duration`: what is stored (no change) |
| 6a | Event form | `POST /events/create`, `PUT /events/update/{id}` | `decide_by` after the start is a 422 |
| 6b | Admin M2 | `GET /payments/admin/list` | `for_label` names the store pieces |
| 7 | Website online card | `/discover/events/{ref}`, `/events/info/{id}` | `online_platform`; the link no longer public |
| 8 | Website ticket | `GET /events/tickets/{ticket}/join` (new); `GET /events/tickets/{ticket}` | the join link, from 15 minutes before the start |
| 9 | — | — | Reminder for online events: report only |

The messages endpoints are camelCase on the wire (`Wire`); the others are snake_case, as before. The rules are in `app/api/emails/figures.py` and `app/api/events/online.py`.

### 1. Messages list (`app/api/emails/figures.py`, `router.py`, `schemas.py`)

On each item, and on `GET /events/{id}/messages/{message_id}`'s `message`:

| Field | Type | Source |
|---|---|---|
| `stage` | string or null | `email_templates.stage` of the template it was sent from: INVITE, PRE_EVENT, REMINDER, POST_EVENT, CUSTOM, REQUEST_*. Null for a message typed in the composer (BROADCAST) or one whose template was deleted. |
| `triggerMode` | string or null | That template's `trigger.mode`: MANUAL, ON_TICKETS, BEFORE_START or AFTER_END (MANUAL when the template has none). Null when `stage` is. |

Both come from one read of the page's templates by primary key.

`summary` (object): the event's totals over **every** message, not just this page. Test sends are left out. The `kind` filter is ignored.

| Field | Type | Rule |
|---|---|---|
| `messages` | int | Messages sent |
| `sends` | int | Sum of their `recipients` |
| `guests` | int | Distinct people among their deliveries (a registration, or a request under review) |
| `deliveredPct` | int | Delivered or read, out of what providers reported on (delivered + bounced/complained/undelivered). While no provider has reported, sent of sends. 0 when nothing went. This is the Emails page's `delivery_rate` rule. |
| `readPct` | int or null | App and WhatsApp, read of reached (see below). Null when neither channel was used. |
| `failed` | int | "Did not arrive": deliveries that failed or were given up on, or that the provider bounced, marked as spam or could not deliver |
| `reads` | object | Extra: the counts behind `readPct`. `{app: {reached, read}, whatsapp: {reached, read}, email: {delivered, opened}}` |

**Read tracking, by channel:**
- **App:** the per-person push notifications a club sends about the event (`notifications` of type `club_announcement` / `event_live_update`, the announcements page's kinds). A push counts as read when the person opened it in the app (`status = read`). Pushes sent only to a topic, with no per-person row, can't be counted.
- **WhatsApp:** the people of the club's WhatsApp broadcasts.
  - For an event, its broadcasts (`club_whatsapp_broadcasts.event_id`).
  - For the month, every broadcast person sent that month.
  - Reached means Meta took it (sent, delivered or read); read means Meta's read receipt.
  - People deleted by WhatsApp retention (12 months by default) are not counted.
- **Email:** event messages go by email only. The only open recorded is Resend's `email.opened` (SES opens are ignored). It counts only if open tracking is on in Resend, which can't be checked from here. Opens are **not** in `readPct`, because the panel says "app + WhatsApp"; they are in `reads.email.opened`.
- **Not counted:** WhatsApp tickets and reminders (`deliveries`) are not messages, so they are not counted either.

### 2. "This month" (`thisMonth` on the same page)

These are the same keys as `summary`, plus:
- `month`: `"2026-12"`;
- `startsAt` and `endsAt`: the 1st 00:00 IST, and the next 1st.

It covers the **current India calendar month** for the **signed-in club**: messages created on its events in the month (deleted events left out), pushes made in the month, and WhatsApp broadcast people sent in the month. A co-host sees its own club's month, never the host's. An admin with no club sees the host's.

### 3. After the event (F4.4): `GET /events/{id}/messages/after`

The same access as the messages list (host, co-host, admin).

| Field | Type | Rule |
|---|---|---|
| `thankYou` | `{messageId, sentAt, recipients}` or null | The first send of the event's POST_EVENT journey email |
| `checkedIn` | int | Check-ins: the "of 289 who came" |
| `drafts` | list of `{templateId, name, subject, enabled, triggerMode, dueAt, updatedAt}` | The event's own CUSTOM emails that were never sent (no non-test message from them), newest edit first, at most 50 |
| `draftsTotal` | int | Count of those drafts |
| `replies` | int | Feedback survey responses ("Feedback replies 24") |
| `recommend` | `{score, wouldRecommendPct, passivesPct, detractorsPct, answers}` or null | NPS, below |
| `unsubscribed` | int | `unsubscribedBy.whatsapp + unsubscribedBy.emailComplaints` |
| `unsubscribedSince` | datetime or null | The thank-you's send. Else the survey's `sent_at`. Else the event's end. Null while that is still ahead. |
| `unsubscribedBy` | `{whatsapp, emailComplaints}` | See "Unsubscribes" below |

**Recommend score (NPS):** computed from the feedback survey's existing answers, by the feedback page's own rule (`live.service._results`):
- It uses the survey's first `nps` question.
- An answer counts when it is a whole number.
- 9–10 are promoters and 0–6 detractors.
- `score = round(100 × (promoters − detractors) / answers)`, from −100 to +100.
- `wouldRecommendPct = round(100 × promoters / answers)`, the "67% would recommend".
- It is null with no `nps` question or no answers.
- The survey is read, never created (the feedback page's `survey_of` creates one).

**Unsubscribes:** there is no unsubscribe link on club or event emails, and the app keeps no time for a club mute or unfollow. What exists is counted:
- **WhatsApp STOPs to the club** since the thank-you: `club_whatsapp_optouts`, scope `all`. This is club-wide; it can't be tied to this event's guests without matching phone numbers.
- **Spam complaints** on this event's emails since then (`outcome = complained`).

### 4. Volunteers: `invited_at`

- `GET /events/{id}/team` already sends `invited_at` (the volunteer row's `created_at`, batch 12); now covered by a test.
- `GET /events/volunteer/list/{id}` (the older list) now sends it too.
- Club team members (`/clubs/team`) and co-host invitations already had theirs.

### 5. Event `duration`: what the backend stores

**Hours, as a float.**
- Column: `events.duration Float NOT NULL` (`app/api/events/models.py:122`).
- Forms: `duration: float` on create and update (`app/api/events/schemas.py:273`, `:413`).
- Limit: at most `MAX_EVENT_HOURS = 72` (`events/models.py:389`, `events/service.check_duration`).
- Every end time is `event_datetime + duration hours`:
  - `ends_at_sql` (`events/models.py:393-403`);
  - the email due-at trigger (`emails/models.py`, `* interval '1 hour'`);
  - `emails/service.due_at`, `clubs/events_list.py:29-33`, `discover/service.py:150`.
- Every payload sends the stored number unchanged (`duration` on `/events/info`, `duration_hours` on the discover page).

So the dashboard's `features/events/schemas.ts:233` (`duration * 60_000`, "minutes") is wrong. It should be `duration * 3_600_000`, as `event-messages.tsx:93` already does.

### 6a. `decide_by` after the start is refused

`events.service.check_decide_by`, on create and update. A `decide_by` later than the event's start (as it will be after the save) is a **422**:
- `error_code`: `DECIDE_BY_AFTER_START`
- `message`: "The “decide by” date can't be after the event starts. Pick a time on or before the start."
- `errors.decide_by`: "Must be on or before the event's start."

Details:
- At the start exactly is allowed. Naive times are read as IST on both sides.
- On update, a `decide_by` re-sent **unchanged** passes, so an old form still saves after the start moved earlier. A new date must fit.
- `clear_fields=decide_by` skips the check.
- This closes batch 15's open question.

### 6b. `for_label` names the store pieces (`app/api/payments/admin_rows.py`)

- Store only: `"Pitch Night #5 · T-shirt"`.
- Ticket and store: `"… · ticket + T-shirt"`.
- Two different pieces: `"T-shirt + Stickers"`. Three or more: `"T-shirt + 2 more"`.

The names are the registration's store order lines (`item_name`, as kept at the sale), oldest order first. Cancelled orders are used only when there are no others. "merch" stands in when no line is found.

It costs **one** extra read per page, and only when the page has a store payment: the lines of those registrations' orders, through `event_store_orders.registration_id` and `event_store_order_lines.order_id` (both indexed).

A payment is not linked to one order, so a registration that bought pieces twice lists the pieces of both orders on each of its store payments.

### 7. `online_platform` (`app/api/events/online.py`)

- It is a string or null on `/discover/events/{ref}` (`event.online_platform`) and `/events/info/{id}`.
- It is worked out on read from the joining link's host (`events.url`, the dashboard's "Joining link"):
  - meet.google.com → "Google Meet";
  - zoom.us (and subdomains, zoom.com) → "Zoom";
  - teams.microsoft.com / teams.live.com → "Microsoft Teams";
  - youtube.com / youtu.be → "YouTube";
  - anything else, no link, or not an online event → null.
- Nothing is stored, so there is no migration, and an edit shows at once.

**The link was public before this batch.** `/events/info/{id}` sent `url` (the joining link) to anyone, signed in or not. It now sends `url: null` to everyone but:
- the host's team, co-hosts and admins, who need it for the edit form;
- for an online event, `location_link: null` too (its map field may hold the meeting link, which the discover page already hid).

The app stores `url` but never shows it (`individual_event_page.dart:232`). The discover page never sent it.

### 8. The join link for ticket holders

**For the website: `GET /api/v1/events/tickets/{ticket_id}/join`.**
- Use it signed in as the holder, or with `?s=<signature>` (the same signature as the ticket's emailed PDF link, `links.file_token("ticket", code)`).
- Anyone else gets 404, the same as an unknown ticket. It is rate-limited to 30 a minute.

Answer:
- `{"online": false}` when the event is not online;
- else `{"online": true, platform, opens_at, ends_at, status, join_url}`, where `status` is one of:
  - `open`: `join_url` is the link, from 15 minutes before the start until the end;
  - `not_yet`: wait until `opens_at`;
  - `ended`;
  - `no_link`: the club set none;
  - `unavailable`: ticket revoked or removed, unpaid on a paid event, or event cancelled.

`join_url` is null unless `status` is `open`.

The existing ticket endpoint did not carry the link. `GET /events/tickets/{ticket_id}` now has the same object as `online_join`, for the signed-in holder only (null for the club or an admin viewing it).

### 9. A reminder 1 hour before an online event: **no, there is none**

What registrants get today, online or not:
- **Pre-event journey email**, 24 hours before (`app/core/mail/starters.py:211`, `BEFORE_START 24*60`), to all.
- **Reminder journey email**, 30 minutes before (`starters.py:228`), only to guests not checked in. Its words are for a venue: "Doors are open … Have your QR code ready at the door" (`starters.py:221`).
- **WhatsApp `event_reminder`**, 24 hours before (`app/api/deliveries/service.py:1120` `REMINDER_LEAD`). It is not sent in the last hour (`:1123` `REMINDER_CUTOFF`). For an online event its venue reads "online" (`deliveries/service.py:431`).

No email, push or WhatsApp carries the joining link, and nothing goes 1 hour before. Not built, as asked.

## Cost

Every new read is an aggregate or a keyed read on an existing index. No table is loaded whole.
- **Messages list:** + 1 template read for the page, then:
  - summary: 4 aggregates (messages and deliveries on `ix_messages_event_created` and the deliveries' `message_id` index; notifications on `ix_notifications_event_type_created`; WhatsApp recipients via `ix_club_whatsapp_broadcasts_event` → `ix_club_whatsapp_broadcast_recipients_due`);
  - month: 4 aggregates (the club's events on `ix_events_club_start`, then the same per-event indexes; WhatsApp on `ix_club_whatsapp_broadcast_recipients_sent (club_id, sent_at)`).
- **After:** about 8 small reads: the thank-you, the survey, one NPS aggregate, check-ins, drafts count and page, opt-outs on the club index, complaints.
- `/events/info` and the discover page: none (the platform is worked out from the row already loaded).
- `/join`: one read by `ticket_id` (unique index).

## Tests run (targeted, one process at a time)
- New: `tests/test_batch17_club_messages.py` (11 tests):
  - stage/triggerMode, summary (test send left out, delivered rule, failed, app + WhatsApp read %), thisMonth with a last-month message left out;
  - zeros with nothing sent;
  - India month bounds;
  - after: drafts, NPS, unsubscribes (WhatsApp before the thank-you and marketing-only left out; a complaint before it left out), another club 403, nothing yet;
  - volunteers' `invited_at` on both lists;
  - `decide_by` refused, at the start allowed, unchanged re-send allowed, naive IST;
  - store piece names;
  - platform from host;
  - public payloads without the link, the team still with it, holder/signature/stranger, 15-minute window, revoked.
- Around it, in one run: the new file plus `test_batch15_register_card.py`, `test_batch16_admin_fields.py`, `test_event_page.py`, `test_hot_reads.py`, `test_emails.py`, `test_etags.py`, `test_event_detail.py`, `test_discover.py`, `test_batch5_event_page.py`, `test_event_edit_fixes.py`, `test_payments_admin.py`, `test_batch10_ticket_cancel.py`, `test_batch14_ticket_transfer.py`, `test_checkins.py`, `test_volunteer_ownership.py`, `test_club_access.py`, `test_cohost_routes.py`, `test_cohosts.py`, `test_batch12_frontend_gaps.py`, `test_partner_api.py`, `test_redact.py`, `test_discover_scale.py`, `test_discover_integrity.py`, `test_store.py`. Result: 1295 passed, 1 failed (below).
- Updated:
  - `test_cohost_routes.py`: the new route `GET …/messages/after` classified ALLOW. This was the failure; rerun with `test_emails.py` and the new file: 898 passed.
  - `test_event_page.py`: `online_platform` added to the pinned keys.
  - `test_batch15_register_card.py`: its `decide_by` (a fixed 25 Jan 2027) was after its event's start (20 days from now), which is now refused. It now uses 5 days before the start.

## Deploy notes
- No migration. requirements.txt is unchanged.
- **Behaviour change:** `/events/info/{id}` no longer gives the joining link (`url`), or an online event's `location_link`, to anyone outside the club's team, its co-hosts and admins.
- **Dashboard (clubs-redesign):**
  - it already reads `stage`, `triggerMode` and `summary`;
  - `thisMonth` has the same shape as `summary`, for the "This month" panel;
  - F4.4 reads `/messages/after`;
  - `features/events/schemas.ts:233` should read `duration` as hours.
- **Website:** the online card reads `event.online_platform`; the ticket page asks `/events/tickets/{ticket}/join` (signed in, or with the ticket link's `s`).

## Open questions (owner)
- **Read %:** should email opens count too? They are left out because the panel says "app + WhatsApp", and Resend open tracking may be off.
- **Unsubscribes:** club and event emails have no unsubscribe link, and app mutes and unfollows have no time. The count is WhatsApp STOPs to the club (club-wide) plus spam complaints. Add a real unsubscribe link to club emails?
- **Drafts:** read as "the event's custom emails never sent". Should a journey email switched off count too?
- **Join link window:** it is hidden after the event's end. Keep it open afterwards (a recording on the same link)?
- **No online reminder:** nothing goes 1 hour before an online event, nothing carries the joining link, and the 30-minute reminder's words are for a venue. Build an online variant?
- **`for_label`:** a registration with two store orders shows both orders' pieces on each payment.
