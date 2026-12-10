# Batch 19: transactional announcements, email-code sign-in, the follower digest, the online count

Branch `feat/scale-clubs-v2`, on top of batch 18. Owner decisions of 11 Dec.

**Migration `b19_follower_digest`** (revises `b18_club_optouts`). It is the new head. Nothing was pushed or deployed, and prod was not touched.

| # | What | Where |
|---|---|---|
| 1 | Announcements to registrants are transactional again | `app/api/club_optouts/service.py`, `app/api/emails/service.py` |
| 2 | Email-code sign-in (passwordless) | `app/api/auth/login_code.py`, `app/api/auth/router.py`, `schemas.py`, `app/api/users/service.py` (`passwordless`), `app/api/security/` |
| 3 | The daily follower digest | `app/api/follower_digest/` (models, service), `app/api/club_optouts/router.py` (`/unsubscribe/digest`), `app/api/emails/service.py` (the sweep calls it) |
| 4 | `stats.online_upcoming` on the website home | `app/api/discover/service.py` (`online_upcoming`), `schemas.py` (`Stats`) |

## 1. Announcements to registrants stay transactional

**The rule now: the audience decides, not the kind of message.**
- **To an event's registrants or guests, or its review queue:** logistics. Always delivered, no unsubscribe link, no opt-out check. That covers every event message: a typed announcement (BROADCAST), a designed CUSTOM email, the ticket, the journey emails, the review emails, receipts and test sends.
- **To a club's followers** (people who follow the club and are not registrants of the event): marketing. Today that is only the follower digest (item 3).

**The switch.** `club_optouts.service`:
- `MARKETING_AUDIENCES = {FOLLOWERS}`;
- `MARKETING_MESSAGE_KINDS` is now empty (batch 18 had `BROADCAST`);
- `is_marketing(kind, audience=...)`. The message send passes `audience=REGISTRANTS`, so no event message is marketing.

The batch 18 plumbing (the footer line, the headers, the per-send opt-out check) is kept for a future follower send.

The other batch 18 decisions stand, unchanged:
- a club that switched off the event reminder gets no online reminder (email or push);
- our 60-minute online wording;
- no reminder for people who register in the last hour;
- the hand-payout email lists unpaid events;
- the payout email goes to the owner, the contact address and team admins.

**After-the-event page.** `unsubscribedBy.email` still counts opt-outs carrying that event's id. Announcements no longer carry a link, so this will stay near 0. Digest opt-outs carry no event.

## 2. Email-code sign-in

### Endpoints

**`POST /auth/email/login-code`** `{email}` → **204**, always, at once.
- The answer is the same for a known address, an unknown one and a malformed one, so addresses can't be enumerated.
- The work happens after the response, so the timing says nothing either.
- Every valid address gets a real code, because an unknown one may sign up with it.

**`POST /auth/email/login`** `{email, code, full_name?, totp_code?}` → **the same `Token` response and cookies as `/auth/token`**.

| Case | Answer |
|---|---|
| Right code, account exists | signed in |
| Right code, no app account | account made (see below), signed in |
| Wrong code | 400 `CODE_INVALID`, `errors.attempts_left` |
| 5th wrong try, or any try after it | 400 `CODE_LOCKED` (the code is dead) |
| Expired, used or replaced code | 400 `CODE_EXPIRED` |
| No live code for the address | 400 `CODE_INVALID` (same as wrong, account or not) |
| Two-factor on | 401 `TOTP_REQUIRED` / `TOTP_INVALID`, as `/auth/token` |
| Suspended | 403 `ACCOUNT_SUSPENDED` |
| Too many wrong tries from this caller on the address | 429 `LOGIN_LOCKED` (the password lockout, now counting `wrong_code`) |

### The code
It reuses the forgotten-password machinery (`password_reset.py`) and its table, `password_reset_codes`.
- **Its own key namespace:** an HMAC of the address with an `email-login` prefix. So a sign-in code never resets a password, and the two lanes' limits are separate.
- **Stored:** only keyed hashes of the address and the code.
- **Six digits, valid for 10 minutes.** A new code replaces any earlier one.
- **5 wrong tries,** then the code dies.

**Rate limits:**
- **Per address:** one a minute and ten a day. Past that, nothing is sent (silently: still 204).
- **Per caller IP:** `login-code` 5/minute and 30/hour; `login` 10/minute and 60/hour.
- **Per (address, IP):** the password lockout (5 failures in 15 minutes), which now counts `wrong_code`.

### Accounts: the same rules as Google sign-in
- **Found as Google finds it:** the live app account at the address, case aside.
- **None:** one is made.
  - provider `email`, no password;
  - `email_verified_at` is now (the code proved the mailbox);
  - the name is `full_name` if sent, else the part of the address before the @.
  - A guest account at the address is not used as the account: guests are folded in (next point).
- **Guests under the address are folded in** (`merge_guest_into_user`), as after Google: their tickets, requests, orders and so on move to the account. The account is verified, so `merges_into` allows it.
- **An existing password account nobody verified:** the code proves the mailbox the way Google does. So `claim_for_provider` takes it back:
  - the password, the second factor and every session go;
  - "reclaimed" is recorded on the Security page.
- **Two-factor accounts** still need their authenticator code.
- A code-made account can add a password later through "forgot password", since it is an email-provider account.

### Audit
- **Every sign-in try** is in `sign_in_attempts` (the Security page), with method `email_code`:
  - `signed_in`;
  - `wrong_code` (also for a try on a dead code);
  - `blocked`, `totp_*`, `reclaimed`, as on the other doors.
- **A sign-up through a code** writes an audit log entry `auth.email_code_signup` (entity: the user).
- The new-device email goes as after any sign-in.

### Mail copy
- **Subject:** `123456 is your MyOtherApp sign-in code`
- **Body** (the plain branded wrapper):
  ```
  Hi Asha,                          (or "Hi," with no account)
  Your MyOtherApp sign-in code is:
  123456
  Type it where you asked for it to sign in. It expires in 10 minutes.
     (no account yet: "… sign in. We'll make your MyOtherApp account with this address. It expires in 10 minutes.")
  If this wasn't you, ignore this email: nobody can sign in without this code.
  ```

### The website's contract
`moa_events_wt/event-page-redesign/docs/WEBSITE_PIXEL.md` Q41 recommends `POST /auth/email/login-code` and `POST /auth/email/login`, "reusing the verification-code machinery: 6 digits, 10 minutes, once a minute, ten a day". That matches.

No client code exists yet on any website branch: W11.1 is unbuilt. So these are things for the site to know, not conflicts:
- **`login-code` answers 204 with no body.** The site must not parse JSON from it.
- **Optional extras on `login`:** `full_name` (the new account's name) and `totp_code`.
- **A cooldown inside the minute is silent.** The site should show its own 60-second resend timer.

## 3. The follower digest

### What and when
Once a day, from **09:00 in India**, each person who follows a club gets **one email** listing the newly published public events of every club they follow, since their last digest.

**Planning.** The email sweep's minute calls `follower_digest.plan_if_due`, under the sweep's lock. A `scheduled_runs` row (`follower_digest`) makes it once a day.

**The run's window** is (the last run's end, now]. The first run looks back a day, and no digest ever looks back more than 7 days.

### Which events
A person's events must all be true of:
- **published** after their own last digest's `window_end`, or the run's start if they have none;
- **public:**
  - published or live, not deleted, not hidden from discovery, not a test event;
  - its club listed (verified, not deleted, not blocked).
- **not yet started** at the run.
- **not one they are registered for.** Followers who are registrants of an event aren't sent it: they're its guests.

Which clubs count:
- clubs they **follow**;
- **not muted or hidden** by them;
- **not unsubscribed** from (`club_email_optouts`).

Limits: at most 10 clubs and 5 events per club. The rest of a club's events show as "…and N more from {club}".

### Who is skipped
- no email;
- an **unverified address** (a password account that never typed its code back; Google, Apple and code sign-ins are verified);
- a **suppressed address** (bounced, complained);
- **suspended, deleted or guest** accounts;
- **nothing new:** no row is written and no email goes.

### Idempotent, through the send queue
1. **`follower_digest.plan`** (a LOW job):
   - finds the clubs with an event in the window (`ix_events_shown_published`);
   - pages each club's followers by user id (`ix_club_users_link_following`, new), 200 a page;
   - queues one `follower_digest.send` job per page, each with a dedupe key;
   - after 50 pages, hands the rest to a fresh plan job.
2. **`follower_digest.send`** (a LOW job, 2 at a time per runner):
   - reads the whole page in one keyed read per table, about 8 in all: users, today's rows, last digests, follows, events, opt-outs, registrations, suppressions;
   - writes **one `follower_digests` row per person per day** (unique `(user_id, day)`).
   - So a person on two clubs' pages, a retried job or a restart writes nothing more.
3. **Each row is sent once:**
   - it is claimed (`pending` → `sending`), then sent with the provider idempotency key `follower-digest:{user}:{day}`;
   - a row left in `sending` by a stopped process is taken again after 10 minutes;
   - a failed send goes back to `pending`, and the job retries (4 tries).

### Marketing: unsubscribing
- **Each club's section** ends with that club's batch 18 link: `Don't want {club}'s updates? Unsubscribe.`
- **One-click headers:** `List-Unsubscribe` and `List-Unsubscribe-Post: List-Unsubscribe=One-Click` point at a new digest link, `/api/v1/unsubscribe/digest?d={digest}&h={hash}&t={sig}`.
  - It unsubscribes from **every club that digest listed**, because a mail app's button has to mean "stop these emails".
  - The signature covers the digest id and the address hash; the address is never in the link.
- **Pages:**
  - `GET` shows a page and changes nothing;
  - `POST` unsubscribes from each club (source `one_click` from a mail app, `link` from the page);
  - `POST …/undo` subscribes again to each.
  - A bad or altered link gets the "This link doesn't work" page.

### Email copy
**Subject:**
- one event: `New from {Club}: {Event}`
- one club: `{n} new events from {Club}`
- several clubs: `{n} new events from clubs you follow`

**Body** (branded wrapper, 520 px):
```
MyOtherApp

Hi {first name},                       ("Hi," without a name)

New from the clubs you follow:

{Club name}                            → links to /clubs/{slug}
  {Event name}                         → links to /events/{slug}
  Sat 20 Dec, 7:30 PM · {venue or city, or "Online"}
  … up to 5 events
  …and 3 more from {Club name}         → /clubs/{slug}
  Don't want {Club name}'s updates? Unsubscribe.      (small, grey; that club's link)

{next club …}

You're getting this because you follow these clubs on MyOtherApp. At most one
email a day, and only when there's something new. Your tickets, reminders and
receipts always come.
```
The text version has the same lines, with each URL under its event.

## 4. `stats.online_upcoming`
- **Where:** `GET /discover/home` (the website home's payload; `_home_shared`). `stats` gains `online_upcoming`, the count of upcoming public online events.
- **Which events:** the same visibility as the home's "Online" row: shown, listed club, not hidden, not ended.
- **How:** one count, on a new partial index `ix_events_shown_online (event_datetime, id) WHERE shown AND is_online`. The home is cached, so it runs once per fill.
- **Optional in the schema**, so old caches and other callers are fine.

## Migration `b19_follower_digest`

| Change | Notes |
|---|---|
| Table `follower_digests` | `id`, `user_id`, `day` (date, India), `window_start`, `window_end`, `clubs` (jsonb: what it listed), `status`, `error`, `claimed_at`, `sent_at`, `created_at`. Unique `uq_follower_digests_person_day (user_id, day)`. FK to users (cascade) added NOT VALID, then validated outside the transaction. `lock_timeout` 3 s. |
| `ix_club_users_link_following` | `club_users_link (club_id, user_id) WHERE is_following AND NOT is_deleted`. CONCURRENTLY; an INVALID leftover is dropped and rebuilt. |
| `ix_events_shown_online` | `events (event_datetime, id) WHERE NOT is_deleted AND status IN ('published','live') AND is_online`. CONCURRENTLY, the same way. |

**Proven on a scratch Postgres DB** (`moa_b19_scratch`, dropped afterwards):
1. Base → `b18_club_optouts`, then seeded a user.
2. → `b19_follower_digest`:
   - the FK validated, and all three indexes valid;
   - a second (user, day) row refused by `uq_follower_digests_person_day`;
   - an unknown user refused by `fk_follower_digests_user`.
3. Down to `b18`: the table and both indexes were gone, and the user was kept.
4. Up to head again.

`scripts/check_migrations.py`: no new findings. The two it lists are from older migrations.

`EXPLAIN` (seqscan off): the planner's follower page is an index-only scan on `ix_club_users_link_following`.

## Cost
- **`login-code`:** after the response, one advisory lock, one read of the address's sent times, one update, one account lookup, one insert.
- **`login`:** one keyed read of the code (with `FOR UPDATE`), then the sign-in door's usual work.
- **Digest planning:**
  - once a day, one range read of `ix_events_shown_published`;
  - then index-only pages of followers.
- **Digest page (200 people):** about 8 keyed reads in all, then one insert and one email per person with news.
- **Home:** one more count per cache fill.

## Tests run (targeted, one process at a time)
- **New: `tests/test_batch19.py` (8 tests).**
  - Sign-in:
    - an unknown address signs up: 204, the code, the tokens and cookie, a verified passwordless account, the guest's ticket moved over, the audit entry and the Security record; a code is good once.
    - The same 204 for a known address, an unknown one and a malformed one; nothing goes within the minute.
    - Five wrong codes give `attempts_left` 4…1 and then `CODE_LOCKED`; the right code after that is refused too.
    - A Google account signs in as itself; an unverified password account is taken back; no new account is made.
    - A suspended account: 403.
  - Digest:
    - nothing before 09:00;
    - one email per person across two clubs, with per-club links, the one-click header and the idempotency key;
    - left out: old, started and hidden events; muted clubs; unsubscribed clubs; unverified people; events they're registered for;
    - nothing more on a second plan the same day, or when the page's job runs again;
    - nothing the next day when nothing is new.
  - Digest one-click:
    - GET changes nothing;
    - POST unsubscribes from both clubs;
    - an altered link does nothing;
    - Undo.
  - A registrant of one event still gets the other clubs' news.
- **Updated:**
  - `test_batch18.py`: the announcement test now checks there is no link, and that the announcement still reaches someone who unsubscribed. The link pages are tested through `optouts.url`.
  - `test_discover.py`: home `stats` has `online_upcoming: 1`.
  - `test_jobs.py`: the two new jobs' priorities.
- **Run together, in one process:** `test_batch19`, `test_batch18`, `test_jobs`, `test_discover`, `test_password_reset`, `test_email_verification`, `test_guest_merge`, `test_security`, `test_signin_gaps`, `test_social_signin`, `test_venue_signin_limits`, `test_demo_seed`, `test_emails`, `test_batch17_club_messages`, `test_event_alerts`, `test_discover_cache_json`. Result: 219 passed.

## Deploy notes
- Deploy with **`migrate=true`** (`b19_follower_digest`). requirements.txt is unchanged.
- **Behaviour changes:**
  - Announcements no longer carry an unsubscribe link, and they reach everyone registered.
  - The follower digest starts at the first 09:00 IST after the deploy, covering the last day.
  - Two new auth routes.
- **Website:** W11.1 can be built against `/auth/email/login-code` (204) and `/auth/email/login`. The home's "Online" chip can read `stats.online_upcoming`.
- **App:** nothing required. The app could offer the code sign-in later.

## Owner questions
1. **Digest time.** 09:00 IST. Is a morning email right, or would you prefer the evening?
2. **The digest's one-click button** unsubscribes from every club in that email, while each section's own link stops one club. OK? The alternative is no one-click header when the email lists several clubs, but Gmail and Yahoo want one on bulk marketing mail.
3. **Muted and hidden follows** get no digest from that club. A mute today stops pushes only; I read it as "less from this club". Agree?
4. **Sign-in for club and admin accounts.** The code signs in only the **app** account at an address. A club owner on the dashboard still uses password or Google. Should the clubs dashboard get the code too (scope `club`, like `/auth/token`)?
5. **Spam to strangers.** `login-code` mails a code to any valid address, which is needed for sign-up. The limits are 1 a minute and 10 a day per address, and 5 a minute and 30 an hour per caller. Do you want a captcha on the site before it, as for the public register form?
6. **The lockout.** `wrong_code` counts toward the sign-in lockouts, as wrong passwords do:
   - 5 failures in 15 minutes locks that caller's IP for the address;
   - 20 failures in an hour from any IP locks the address, except from IPs the account has signed in from before.

   So a stranger hammering an address can lock new devices out of it for up to an hour. That is the same trade as today's password door. OK?
