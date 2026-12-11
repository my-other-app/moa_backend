# Batch 24: referrals (the website's W12.4 "Tell your friends") — CONTRACT

Status: **partly built, NOT committed** (owner stopped the work, 11 Dec). The work in progress is in `git stash` on feat/scale-clubs-v2: "WIP batch24 referrals (models/service/wallet/hooks; no router, migration or tests yet)". The website lane can build against these shapes; every field is new and optional to read until the backend lands. Migration will be `b24_referrals` (after `b23_saved_searches`).

## What the frame promises (Figma W12.4, `e2e/figma-refs/W12.4-*.png`, WEBSITE_PIXEL.md Q52)

> TELL YOUR FRIENDS — "Share your poster — anyone who signs up from it is credited to you. Top 3 sharers get a hoodie."
> Poster link `myo.app/e/gemini-hack/meera`; chips WhatsApp status / Instagram story / LinkedIn / Copy link / Download; "Your photo is only used on this poster and deleted after the event."

So the promise is **attribution plus a top-N prize**: no rupee amount and no threshold. "Credited to you" means the sign-up counts towards *your* total. Money credit (a wallet) is **not** in the frame. It is in this contract as an optional, off-by-default part, so the owner can turn it on per event (owner question 1).

## Built on what exists

- Every guest already has a **personal share link**: the "I'm attending" poster's tracking link (`tracking_links.kind = 'poster_guest'`, `guest_posters.links`). Opening `/l/<code>` counts the click and lands on the event page with `ref=<code>`. A registration made with it is attributed (`registrations.tracking_link_id`, `links.service.attribute_registration`).
- Batch 24 adds the **referral programme on top**: the rules for what counts, the leaderboard, the prize, the optional credit, and anti-abuse. It adds no second link system.
- The link text in the frame (`myo.app/e/{event-slug}/{handle}`) needs a short domain we don't have. We print `https://myotherapp.in/l/<code>`, the same address the posters and ticket short links use (BATCH22 §5). See owner question 4.

## Rules

| Rule | |
|---|---|
| Who gets a link | Any guest with a ticket (registration not cancelled) on an event whose programme is on. Made the first time the guest opens W12.4 (or the poster), one per registration. |
| Attribution | **First touch:** the first referral `ref` the new guest arrived with, kept 30 days in the site's cookie and sent at registration. A later link never overwrites it. |
| Not counted | Self-referral: the same account, the same email (case- and dot-insensitive for gmail), or the same phone as the referrer. Also not counted: a registration from the referrer's own device fingerprint (the site's `device_id` cookie, hashed), and guests the club marks as staff, speaker or volunteer. |
| Counts when | The referred ticket is **confirmed**: free and registered, or paid and captured; for an approval event, confirmed by the club. A pending payment or a pending request is `pending`. |
| Reversed when | The referred ticket is cancelled, refunded in full, or the registration deleted: the referral becomes `reversed`, its credit (if any) is taken back, and the leaderboard drops it. A partial refund doesn't reverse. |
| Leaderboard | Confirmed referrals per referrer, ties broken by who reached the count first. Frozen when the event ends (`ended_at`, BATCH22); the top N at that moment win. |
| Prize | Top N (default 3) get the club's reward, e.g. "a hoodie", optionally tied to a **merch item** (`merch_items.id`). Winners get a reward row the club hands out at the swag desk / door like any merch pickup ("collected" tick), and an email + in-app line. |
| Credit (optional, off by default) | `credit_paise` per confirmed referral, capped at `credit_cap_paise` per referrer per event. It goes to a per-person **wallet** that can be spent only on **tickets of the same club's** future events, at checkout, before payment, up to the ticket price. It never becomes cash, can't be transferred, and expires after 12 months. A reversed referral removes its credit; if the credit was already spent, the wallet goes negative and the next credit pays that off first. |

## Anti-abuse

- A referral is attributed at most once per referred account and once per referred email per event.
- No more than 50 referrals a day are credited to one referrer per event; the rest stay `pending_review` for the club.
- `/l/<code>` stays rate-limited as it is now (1,200/min per address). Registrations with a `ref` are limited to 20 an hour per address, on top of the register limits.
- Suspicious clusters go to `pending_review`: the same device hash, or 5+ sign-ups from one IP in 10 minutes. The club confirms or rejects them on its Referrals page.
- An admin can void a referral, and that is audited.

## Club settings (per event)

`PUT /events/{id}/referrals/settings` (club: owner/admin/editor)
```json
{"enabled": true, "reward_text": "a MyOtherApp hoodie", "top_n": 3, "merch_item_id": 41,
 "credit_paise": 0, "credit_cap_paise": 0, "ends_at": null}
```
- `ends_at`: when the board freezes. Null: the event's `ended_at`.
- `GET` the same path answers with the settings plus `{"winners_frozen_at": null}`.

## Endpoints

**Guest (signed in, or the ticket page's `s` email link, as W12 already uses):**

`GET /referrals/tickets/{ticket_id}` — the W12.4 page.
```json
{"enabled": true, "event": {"id": 7, "slug": "gemini-hack", "name": "Build with AI: Gemini Hackathon"},
 "link": "https://myotherapp.in/l/AB12CD34", "code": "AB12CD34",
 "headline": "Share your poster — anyone who signs up from it is credited to you. Top 3 sharers get a hoodie.",
 "reward_text": "a hoodie", "top_n": 3,
 "mine": {"clicks": 41, "confirmed": 6, "pending": 1, "reversed": 0, "rank": 4, "credit_paise": 0},
 "leaders": [{"rank": 1, "name": "Arun K.", "confirmed": 11, "me": false}, {"rank": 2, "name": "Meera I.", "confirmed": 9, "me": false}, {"rank": 3, "name": "Diya M.", "confirmed": 7, "me": false}],
 "ends_at": "2026-12-20T18:00:00+05:30", "frozen": false}
```
- `enabled: false`: show the poster maker without the referral line.
- `leaders`: first name and last initial only, top N.

`GET /me/wallet` → `{"balance_paise": 15000, "by_club": [{"club": {"id": 3, "name": "GDG Kochi"}, "balance_paise": 15000, "expires_at": "…"}], "items": [{"at": "…", "kind": "referral|spent|reversed|expired", "amount_paise": 5000, "event": {...}}]}` (keyset `?before=`).

**Registration (existing endpoints, one new field):**
- `POST …/register` and the ticket checkout take an optional `ref` (the code). The site sends the first-touch cookie value. Unknown codes are ignored.
- The checkout quote gains `wallet: {"available_paise": 15000, "applied_paise": 15000}` and takes `use_wallet: true`.

**Club:**
- `GET /events/{id}/referrals` — `{totals: {links, clicks, confirmed, pending, pending_review, reversed, credit_paise}, items: [{referrer: {registration_id, name, email}, clicks, confirmed, pending, reversed, rank}], next_cursor}`, sorted by rank (keyset).
- `GET /events/{id}/referrals/review` + `POST /events/{id}/referrals/{referral_id}/confirm|reject` — the `pending_review` queue.
- `POST /events/{id}/referrals/winners/freeze` — freeze now (otherwise this happens at `ends_at`). It makes the reward rows and tells the winners.
- `GET /events/{id}/referrals/winners` → `[{rank, name, email, confirmed, reward_text, merch_item_id, collected_at}]`.
- `POST /events/{id}/referrals/winners/{registration_id}/collected` — the hand-out tick (who and when).

**Admin:**
- `GET /admin/referrals?club_id=&event_id=` — totals.
- `POST /admin/referrals/{id}/void {reason}` — audited.

## Storage (planned `b24_referrals`)

- `referral_settings` (event_id PK, enabled, reward_text, top_n, merch_item_id, credit_paise, credit_cap_paise, ends_at, winners_frozen_at).
- `referrals` (id, event_id, referrer_registration_id, referred_registration_id UNIQUE, tracking_link_id, status `pending|confirmed|pending_review|reversed|rejected|void`, credit_paise, device_hash, ip_hash, created_at, confirmed_at, reversed_at). Indexes: (event_id, referrer_registration_id, status) and (event_id, status, confirmed_at).
- `wallet_entries` (id, user_id, club_id, kind, amount_paise, referral_id, registration_id, expires_at, created_at). Balance = sum, kept on `wallets (user_id, club_id, balance_paise)` and updated in the same transaction.
- `referral_rewards` (event_id, registration_id, rank, reward_text, merch_item_id, collected_at, collected_by).
- Status changes happen in the registration/payment/refund/cancel paths through one hook, `referrals.on_registration_change(reg)`, in the writer's transaction.

## Owner questions
1. **Money credit:** the frame promises only "credited to you" and the hoodie. Should the rupee credit exist at all, and if so how much per confirmed friend (e.g. ₹50, capped at ₹500), spendable on the same club's tickets?
2. **Top 3 across what:** per event (as designed here), or per club per term?
3. **Who pays for the hoodie:** the club, through its own merch (as designed), or the platform?
4. **The short `myo.app/e/{event}/{name}` address:** buy a short domain, or keep `myotherapp.in/l/<code>`?

## Owner answers (11 Dec)
1. **Money credit:** optional, the club decides. Build the wallet, off by default; a club can turn on a per-referral credit with a cap (e.g. ₹50 capped at ₹500), spendable only on that club's tickets.
2. **Top N:** per event, frozen when the event ends.
3. **Prize:** provided by the club, optionally tied to its merch; collected at the swag desk.
4. **Links:** keep `https://myotherapp.in/l/<code>`; no short domain.

## Status (11 Dec): BUILT on feat/scale-clubs-v2, migration `b24_referrals` (after `b23_remainder`)

Proven up/down/up on a scratch DB (seeded rows kept; FKs and checks refuse bad rows; every FK validated, every index valid), then dropped. Tests: `tests/test_batch24_referrals.py` (12).

### What the frontends call (final shapes; differences from the plan above in **bold**)

**Website**
- `GET /referrals/tickets/{ticket_id}?s=&device_id=` — as planned. Holder only (signed in as the ticket's account, or the poster link's `s`): 403 `POSTER_FORBIDDEN` otherwise, 404 `TICKET_NOT_FOUND`, **409 `TICKET_CANCELLED`** for a ticket given back. `device_id` (the site's cookie, ≤128) is kept only hashed, on the guest's poster row, so a sign-up from their own device is not counted. Limited 120/min per ticket.
- `POST /events/registration/{id}/register` (body): `ref` (existed), **`device_id`** (≤128), **`use_wallet`** (bool). The answer gains **`wallet`** `{available_paise, applied_paise}` (null unless `use_wallet` on a paid event's new registration) and `pay_amount` is already net of it. Credit is spent when the registration is made and given back if it is cancelled/removed (an abandoned unpaid one included).
- **Over 20 registrations an hour from one address carrying a code, a guest referral link's code is dropped (the sign-up goes through, credited to nobody) rather than refused**; a club's own tracking links are never dropped.
- `POST /events/{id}/discount-codes/check` takes **`use_wallet`** and, signed in, answers **`wallet`** `{available_paise, applied_paise}` (what it would take off; nothing is spent).
- Poster `GET /posters/{ticket_id}` gains **`referral`** `{url, top_n, reward}` while the event's programme takes referrals; null otherwise.
- `GET /me/wallet?before=&limit=` (signed in, guests too) → `{balance_paise, by_club: [{club {id,name}, balance_paise, owed_paise, expires_at}], items: [{id, at, kind, amount_paise, club, event {id,name,slug}|null}], next_before}`. `kind`: `referral` (credit), `spent`, `returned` (a cancelled ticket's credit back), `reversed` (a referral taken back), `expired`. **Keyset is `before=<last item id>`; `owed_paise` when a taken-back credit was already spent.**

**Club dashboard** (under `/events/{event_id}`, co-hosts and team roles as every event route)
- `GET|PUT /referrals/settings` — as planned. `merch_item_id` is a **uuid** of this event's merch (422 `UNKNOWN_MERCH_ITEM`); `top_n` 1–50; `credit_cap_paise` ≥ `credit_paise` or 0 (422 `CAP_BELOW_CREDIT`). **The credit fields are money: only the host's owner/admins (403 `REFERRAL_CREDIT_FORBIDDEN` for editors and co-hosts).** 409 `REFERRALS_FROZEN` once frozen.
- `GET /referrals?cursor=&limit=` → `{totals: {links, clicks, confirmed, pending, pending_review, reversed, rejected, void, credit_paise}, items: [{referrer {registration_id, name, email}, clicks, confirmed, pending, reversed, rank}], next_cursor}` (**`rank` null for those with none confirmed**).
- `GET /referrals/review` → `{items: [{id, status, reason, referrer {name,email}, referred {name,email}, credit_paise, created_at, …}]}`; `POST /referrals/{referral_id}/confirm|reject` (409 `NOT_IN_REVIEW`). `reason`: `ip_cluster` (5+ from one address in 10 min), `device_cluster`, `daily_cap` (50 a day per referrer).
- `POST /referrals/winners/freeze` (409 `ALREADY_FROZEN`, `REFERRALS_OFF`) → `{winners_frozen_at, winners}`; `GET /referrals/winners` → `[{rank, registration_id, name, email, confirmed, reward_text, merch_item_id, collected_at}]`; `POST /referrals/winners/{registration_id}/collected[?undo=true]` (door staff may tick).
- **The board freezes by itself at `ends_at`, else the scheduled end (start + duration)**, from the waiting-list minute's sweep; winners get an email and an inbox line + push (`referral_winner`).

**Admin**
- `GET /admin/referrals?club_id=&event_id=` → the totals above plus `events_on`.
- `POST /admin/referrals/{id}/void {reason}` (moderate permission) → the referral, credit taken back; audited `referral.void`.

### Decisions taken (unchanged from the draft)
- A pending registration **request** is not a referral until the club confirms it (the referral starts with the registration).
- Not counted: same account, same email (gmail dots/+tags ignored), same phone (last 10 digits), the referrer's own device, staff/speaker roles, and volunteers of the event or club (`rejected` with `reason`).
- A fully credit-paid ticket is confirmed at nothing (booked in the ledger like a free ticket on a paid event).
