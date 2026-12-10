# Batch 18: the online reminder, the payout email, and unsubscribing from club updates

Branch `feat/scale-clubs-v2`, on top of batch 17. These are the owner's decisions of 10 Dec.

**Migration `b18_club_optouts`** (revises `b16_admin_ix`; batch 17 had none). It is the new head. Nothing was pushed or deployed, and prod was not touched.

| # | What | Where |
|---|---|---|
| 1 | Online events: an email and a push 1 hour before, in place of the 30-minute "doors are open" reminder | `app/api/events/online_reminder.py`, `app/core/mail/starters.py` (`online_reminder`), `app/api/emails/service.py` |
| 2 | The payout email to the club, and `notify` | `app/api/admin_ops/payout_notice.py`, `payouts.py`, `club_balance/router.py` and `service.py` |
| 3 | One-click unsubscribe from a club's marketing-style emails | `app/api/club_optouts/` (models, service, router), `app/core/mail/render.py`, `app/api/emails/service.py`, `figures.py` |

## 1. The online reminder, 1 hour before

**What goes.** For an online event (`events.is_online`), each guest with a valid ticket gets two things, 1 hour before the start:
- an email, worded for an online event (copy below);
- a push (`event_reminder`, a type the app already knows) to the app users among them.

**The venue reminder is replaced for online events only.**
- The minute sweep (`emails.service.sweep`) no longer queues the REMINDER journey email (30 minutes before, "Doors are open") for an online event.
- A venue event keeps its own reminder, unchanged.
- The 24-hour pre-event email and the WhatsApp reminder stay as they were for both kinds of event.

**How it is queued.** `online_reminder.sweep` runs on the same minute loop as the timed emails, under the same advisory lock.
- It finds online events starting within the next hour that are published or live and not deleted. This is a range read on `ix_events_shown_start`.
- For each event, it writes the email as a scheduled message of the event's REMINDER template: frozen design, one pending delivery per guest, and the send job. The push's inbox rows and its push job go in the same transaction.

**Idempotent: one send per registration, safe on retries and restarts.** It uses the same send queue and dedupe as the other starters:
- **Once per event.** A message is queued only when the event's REMINDER template has no scheduled message yet. This is the same check the timed journey emails use, so a second sweep, or a restart, queues nothing.
- **Once per guest.**
  - Deliveries are unique per (message, registration, channel).
  - Each delivery is claimed before it is sent, and carries the provider idempotency key `message-{delivery id}`.
  - A job that runs twice, or a send cut off by a deploy, mails nobody twice. The resumer finishes what was left.
- **The push** writes one inbox row per person and event (`once=True`, with ids derived from a fixed key). There is one push job per (type, event) (`push:event_reminder:{event}`).

**Who gets it.**
- The email goes to the CONFIRMED audience: registrations that are not cancelled and are paid, or the event is free; with an address that has not bounced and is not suppressed.
- As each email goes, the ticket is checked again (`_ticket_problem`). The delivery is skipped, with the reason on the row, when:
  - the ticket was revoked or cancelled;
  - it is unpaid on a paid event;
  - the event was cancelled or deleted after the reminder was queued.
- The push goes to account holders (not guest accounts) with a ticket that is not revoked and is paid, or the event is free.
- A guest who registers inside the last hour gets no reminder. The message froze its audience when it was queued, and they have just had their ticket email.

**When.** From 1 hour before until the start.
- An event switched to online, or found late, inside that hour is still reminded.
- Once the event has started, nothing goes.

**Switched off.** If the club switched the event's reminder email off, neither the email nor the push goes. See the owner questions.

**Why the email links to the ticket page and not to the meeting.** The button opens the guest's own ticket page on the website: `https://myotherapp.in/tickets/{ticket}?s={signature}`. That is the same signature as the ticket PDF link. The page reads `GET /events/tickets/{ticket}/join` (batch 17). It is the safer choice because:
- **The ticket is checked when the link is used, not when the email went.** A revoked or cancelled ticket, an unpaid one, or a cancelled event gets no link. A meeting URL pasted into an email works forever for anyone holding the email.
- **Forwarding leaks less.** The guest is told not to forward it. Even if they do, the meeting link is never in a mailbox as plain text, so it can't be found by search or copied into group chats from a forward. The club can still revoke that one ticket.
- **The link is always current.** If the club changes the joining link after the reminder went, the page shows the new one.
- **It matches batch 17.** The joining link is not in any public payload, and the page gives it only from 15 minutes before the start until the end.

The cost: the email arrives 1 hour before, but the page shows the link only from 15 minutes before. The copy says so. The website's ticket page has to read `?s=` and call `/join` (batch 17's deploy note). The email also never contains the meeting URL, even for a signed-in app user.

`join_page_url` is now an email token (Links group: "Link to their ticket page, to join online"). It is empty unless the event is online and the ticket is not revoked. A club can use it in its own emails.

### Email copy: the online reminder

The theme (colours, logo, footer) is the event's own REMINDER email's theme, so it matches the club's other emails. `{{…}}` are filled per guest. The platform name is written in when the reminder is queued, from the joining link's host (batch 17's `platform_of`: Google Meet, Zoom, Microsoft Teams, YouTube, or none).

- **Subject:** `Starting in an hour: {{event_name}}`
- **Heading:** `See you online in an hour, {{first_name}}.`
- **Paragraph 1:**
  - `**{{event_name}}** starts at {{event_time}}, online on Zoom.`
  - With no known platform, it ends `…, online.`
- **Paragraph 2:**
  - When the club has set a joining link: `Your joining link is on your ticket page. It opens 15 minutes before the start: use the button below then, or keep the page open and join from there.`
  - When the club has not set one yet: `The organisers will put the joining link on your ticket page before the start. It shows there from 15 minutes before; use the button below to open it.`
- **Button:** `Open your ticket to join on Zoom` (or `Open your ticket to join`), linking to `{{join_page_url}}`.
- **Small print:** `The button opens your own ticket, so please don't forward this email.`
- **Small print:** `Questions? Reply to this email or write to {{organiser_email}}.`
- **Footer (the theme's):**
  - `{{org_name}} · {{organiser_email}}`
  - `You are receiving this because you are on the guest list for {{event_name}}.`
- No unsubscribe link: it is transactional.

### Push copy
- **Title:** `Starting in an hour`
- **Body:** `{event name} starts at {7:30 PM}, online on Zoom. Open your ticket for the joining link.` (without a platform: `…, online. …`)
- **Data:** `{type: "event_reminder", event_id, notification_id}`. The app opens the event, as it does for its other event pushes.

## 2. The payout email

**When it is sent.** An admin records a payout in one of two ways:
- `POST /admin/payouts/clubs/{club_id}`: a payout recorded by hand;
- `POST /admin/payouts/{payout_id}/sent`: a run's due payout marked paid.

Either way, a job (`admin_ops.payout_notice`, one per payout by dedupe key) emails the club after the commit. The admin's answer doesn't wait for the mail provider.

**To whom.** One email each, deduplicated, to:
- the club owner account's address;
- the club's contact address;
- active team members with the admin role (the role that sees money).

Each email carries the provider idempotency key `payout-notice:{payout}:{address}`.

**What it says:**
- the amount;
- the reference number;
- the date paid;
- the events covered. Per event: sales, Razorpay fee, MyOtherApp commission (when any), refunds (chargebacks included) and net;
- the totals, including what was taken off: Razorpay fees, commission and refunds;
- the admin's note, if any;
- a link to the dashboard's Finance page.

**Which events.**
- **A run's payout:** its own lines (`club_balance.service.payout_lines`), the same as the club's Payouts page. Carried-over adjustments get one line: payouts by hand, returned payouts and fee corrections.
- **A payout recorded by hand:** this pays toward the club's balance, not toward particular sales. So the email lists the events whose money was not yet in a payout when it was recorded (the open ledger lines), headed "Events with sales not yet paid out when this payout was recorded". The next run nets the hand payout off them.
- **No ledger lines for the club** (not backfilled): the email gives the amount, reference and date only.
- At most 25 events are listed. The rest go on one "…and N more" line.

**`notify`:**
- **The payout row:** `notify = "email"` and `notified_at` are set once at least one email went. They are new columns, nullable.
  - They show on the admin statement's `payouts[]`, `/admin/payouts/records` and `/records/{id}`, and the club's own payouts list.
  - They stay null when there was nobody to write to.
  - If every address failed, the job is retried (4 tries).
- **The overview row** (`GET /admin/payouts` `items[].notify`, which the Record dialog reads before anything is recorded): `"email"` when the notice has somewhere to go (the club has an owner account or a contact address, and is not deleted), else null. Batch 16 had it always null.
- **Void, failed and returned:** they send nothing, as before. A payout voided before its job runs is not emailed. A notice already sent is never sent again.

### Email copy: the payout notice

Plain, branded wrapper (`app/core/email/plain.py`). Amounts are in Indian grouping (₹1,23,456.78), and deductions show as negatives (−₹11.80).

**Subject:** `₹{amount} paid to {club} · ref {reference}`

```
Hi {club},

MyOtherApp has paid ₹{amount} to your bank account for your ticket and store sales.

Reference: {reference}
Paid on: {11 Dec 2026}

Events covered                      ← hand payouts: "Events with sales not yet paid out when this payout was recorded"
{Event}: sales ₹500.00, Razorpay fee −₹11.80, commission −₹24.41, refunds −₹100.00, net ₹363.79
…and 3 more event(s): net ₹1,200.00            ← past 25 events
In all: sales ₹…; taken off: Razorpay fees −₹…, MyOtherApp commission −₹…, refunds −₹…; net ₹….
Adjustments from earlier payouts (payouts by hand, returned payouts, fee corrections): −₹….   ← run payouts, when any

Note from MyOtherApp: {note}                    ← when the admin wrote one

You'll find every payout, line by line, in your dashboard under Finance → Payouts. Questions? Reply to this email.

[See your payouts] → {PUBLIC_WEB_URL}/finance
```

The commission and refunds parts are left out when they are zero.

## 3. Unsubscribe from club updates

**Which emails are marketing-style.**
- **Today: an announcement.** That is a message an event's team types in the composer and sends (`Messages.kind = BROADCAST`, the quota's "announcement"), to registrants or to the review queue.
- **No email goes to followers today.** Nothing sends newsletters or club-wide email broadcasts, and custom emails go only to an event's registrants. So, by the owner's rule ("custom event emails sent to followers rather than registrants"), a designed CUSTOM email to registrants stays transactional.
- **One switch.** The list is `club_optouts.service.MARKETING_MESSAGE_KINDS`. A follower or newsletter send added later calls the same `url` / `headers` / `opted_out` helpers.
- **Transactional, no link, always sent:**
  - the ticket (invite);
  - the journey emails: the day before, the reminder, the online reminder, the thank-you;
  - the registration review emails;
  - receipts;
  - test sends.

**What a marketing-style email carries:**
- `List-Unsubscribe: <https://api…/api/v1/unsubscribe/club?c&h&e&m&t>`;
- `List-Unsubscribe-Post: List-Unsubscribe=One-Click` (RFC 8058);
- a footer line under the theme's footer: "Don't want {club}'s updates? [Unsubscribe]." The text version has the same line, with the link.

**The link.**
- **Parameters:**
  - `c`: the club;
  - `h`: SHA-256 of the person's address, trimmed and lower-cased;
  - `e`: the event;
  - `m`: the message;
  - `t`: an HMAC over all four, with the email links' key list (`app.core.mail.links`, so key rotation works).
- **The address is never in the link.** The logs already filter `t`.
- **Pages:**
  - `GET` shows a page with an Unsubscribe button and changes nothing, so a link scanner is harmless.
  - `POST` unsubscribes. The mail app's one-click button POSTs `List-Unsubscribe=One-Click`, recorded as source `one_click`; the page's button is recorded as `link`.
  - The confirmation page has an Undo button (`POST …/club/undo`).
  - A bad or altered link gets a "This link doesn't work" page, never an error.
  - All three are rate-limited by IP.

**Storage.** Table `club_email_optouts` holds one row per person per club. Its columns:
- `club_id`;
- `email_hash`;
- `event_id` and `message_id`: where the link came from;
- `source`;
- `created_at`.

The constraints:
- Unique `(club_id, email_hash)`, so a second click keeps the first row.
- Foreign keys on clubs (cascade) and events (set null).
- The address is kept only as its hash.

**Respected on every later send.** The send worker checks the person's row (one keyed read) before each marketing-style email. If there is a row, the delivery is skipped with the reason `unsubscribed from this club's updates`. This shows in the message's skipped count and its delivery log. Transactional emails never check it.

**Counted on the After-the-event page.** `GET /events/{id}/messages/after`:
- `unsubscribedBy.email` (new) counts opt-outs made from this event's emails since `unsubscribedSince`, read on `ix_club_email_optouts_event`;
- `unsubscribed` is now `whatsapp + emailComplaints + email`.

### Copy: footer line and pages
- **Footer (HTML and text):** `Don't want {club}'s updates? Unsubscribe.`
- **Page (GET):**
  - Title: `Stop emails from {club}?`
  - Body: `You won't get {club}'s announcements and updates by email any more. Your tickets, reminders and receipts still come.`
  - Button: `Unsubscribe`
- **Done (POST):**
  - Title: `You're unsubscribed`
  - Body: `{club} won't send you announcements and updates by email any more. Your tickets, reminders and receipts still come.`
  - Button: `Undo`, with the note `Unsubscribed by mistake? Undo it here.`
- **Undone:**
  - Title: `You're subscribed again`
  - Body: `You'll get {club}'s announcements and updates by email again.`
- **Bad link:**
  - Title: `This link doesn't work`
  - Body: `It may have been copied only in part. Use the link at the foot of the club's latest email.`

## Migration `b18_club_optouts`

| Change | Notes |
|---|---|
| `club_payouts.notify varchar(8)`, `notified_at timestamptz` | Nullable, no default: no rewrite. |
| Table `club_email_optouts` | Unique `uq_club_email_optouts_person (club_id, email_hash)`; `ix_club_email_optouts_event (event_id, created_at) WHERE event_id IS NOT NULL`. A new table, so its indexes are built with it; nothing needs CONCURRENTLY. Two FKs added NOT VALID, then validated outside the transaction. `lock_timeout` 3 s. |

**Proven on a scratch Postgres DB** (dropped afterwards):
1. Upgraded from base to `b16_admin_ix`, then seeded a user, a club and a payout.
2. Upgraded to `b18_club_optouts`:
   - the payout row was kept, with null `notify` and `notified_at`;
   - both FKs were validated;
   - both indexes were there;
   - a duplicate (club, hash) was refused by `uq_club_email_optouts_person`;
   - an unknown event was refused by `fk_club_email_optouts_event`.
3. Downgraded to `b16_admin_ix`: the table and both columns were gone, and the payout row was kept.
4. Upgraded to head again.

`scripts/check_migrations.py` reports no new findings. The two it lists come from earlier migrations.

## Cost
- **Online sweep:** each minute, one range read of `ix_events_shown_start` over the next hour. Per due event, once: the templates read, one count, one `INSERT … SELECT` for the inbox rows and one for the deliveries.
- **Online reminder send:** no extra read per guest. The ticket check uses the registration and event already loaded.
- **Announcement send:** one keyed read per guest on `uq_club_email_optouts_person`.
- **Payout notice:** a few small reads in a job: the payout, the club, its addresses, and one grouped read of the payout's lines (or the club's open lines).
- **`/admin/payouts`:** no extra read (`notify` comes from the club rows already loaded).
- **`/messages/after`:** one count on `ix_club_email_optouts_event`.

## Tests run (targeted, one process at a time)
- **New: `tests/test_batch18.py` (8 tests).**
  - Online reminder:
    - one email and one push, not again on later sweeps;
    - the signed ticket-page link, with no meeting URL in the email and no unsubscribe header;
    - revoked skipped, cancelled not queued;
    - the venue reminder not queued for the online event;
    - venue and later events not reminded;
    - switched off: nothing;
    - after the start: nothing;
    - a paid event's unpaid ticket left out of both the email and the push;
    - the Google Meet name.
  - Unsubscribe:
    - headers and footer link, with no address in it;
    - GET changes nothing; one-click POST twice gives one row;
    - the next announcement skips the person, with the reason;
    - a journey email still goes, with no link;
    - Undo;
    - an altered link does nothing;
    - the After-the-event `email` count, with an opt-out from before the end left out.
  - Payout email:
    - recorded by hand: three recipients (an editor left out), subject and body, `notify` on the overview and the statement, not sent again, void sends nothing;
    - a run payout marked paid: "Events covered" with its event, and `notify` on the record.
- **Updated:**
  - `test_batch16_admin_fields.py`: the overview's `notify` is now `"email"` for a club with an owner account.
  - `test_batch17_club_messages.py`: `unsubscribedBy` has `email: 0`.
  - `test_jobs.py`: the new job's priority. It was already failing before this batch (checked with the changes stashed), because batch 14's two transfer emails and `live.update_channels` were never added to its list. They are added now, and it passes.
- **Run around it, in one process:** the new file, `test_jobs.py`, `test_batch16_admin_fields.py`, `test_batch17_club_messages.py`, `test_emails.py`, `test_batch7_payouts.py`, `test_batch8_payouts.py`, `test_admin_ops_payouts.py`, `test_admin_roles_finance_content.py`, `test_event_alerts.py`, `test_guest_posters.py`, `test_cohost_routes.py`, `test_live_notify.py`, `test_redact.py`. Result: 1070 passed after the two updates.
- **A wider run, in one process:** every other test file that touches mail, messages, payouts, the balance or tokens (110 files). Result: 2582 passed, 7 failed and 4 errors. Of these:
  - **3 were this batch's:** `test_demo_seed.py` needs every table classified. `club_email_optouts` is now WIPE in `scripts/demo/reset.py`, and the file passes.
  - **1 was flaky:** `test_event_cancel.py` (a channel-failure test) passes when run alone.
  - **The rest fail the same way with this batch's changes stashed**, so they are not caused by it:
    - `test_club_whatsapp_reach.py` (1);
    - `test_permission_hardening.py` (1);
    - `test_error_tracking.py` (1 failure and 4 errors): its child process hits a circular import in `app/db/registry.py` → `admin_ops/password_reset.py`.

## Deploy notes
- Deploy with **`migrate=true`** (`b18_club_optouts`). requirements.txt is unchanged.
- **Behaviour changes:**
  - Online events no longer get the 30-minute "doors are open" email. They get the 1-hour online reminder (email and push) instead.
  - Typed announcements carry an unsubscribe link and the one-click headers, and skip people who unsubscribed from the club.
  - Recording a payout, or marking one paid, emails the club.
- **Website:** the ticket page `/tickets/{ticket}?s=` must accept `s` and call `/events/tickets/{ticket}/join` with it (batch 17). Until it does, the reminder's button opens the ticket page without the joining link for a guest who isn't signed in.
- **Admin (redesign):**
  - `items[].notify` on `/admin/payouts` is now `"email"`;
  - each payout row has `notify` / `notified_at`.
- **Club dashboard (redesign):**
  - F4.4 can show `unsubscribedBy.email`;
  - the email editor's token list has `join_page_url`.
- **App:** `event_reminder` pushes now arrive, 1 hour before online events.

## Owner questions
1. **Typed announcements vs designed custom emails.**
   - I read "custom event emails sent to followers rather than registrants" literally. A designed CUSTOM email to registrants (for example "Recording and slides") is transactional and has no link, while a typed announcement to the same people has one.
   - Should CUSTOM sends to registrants count as marketing too? It is a one-word change (`MARKETING_MESSAGE_KINDS`).
   - The other way round: a typed "Room changed to B2" is service information, but it is skipped for someone who unsubscribed. Is that acceptable?
2. **Reminder switched off.** A club that switches off the event's reminder email gets no online reminder: neither the email nor the push. Should the push go anyway?
3. **The club's own reminder words.** For an online event, the online reminder uses MyOtherApp's words, not the club's edited REMINDER text, and goes at 60 minutes whatever minutes the club set. Should a club's edited reminder win?
4. **Late registrants.** Someone who registers inside the last hour gets no reminder (they've just had their ticket). OK?
5. **Hand payouts' "events covered."** A hand payout pays toward the balance, so the email lists the events with money not yet paid out at that moment. Fine, or would you rather it gave only the amount, reference and date?
6. **Who gets the payout email.** The owner account, the club's contact address and team admins. Should editors with finance access be included, or should there be a separate "finance email" setting?
