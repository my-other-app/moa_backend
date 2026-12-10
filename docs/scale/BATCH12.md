# Batch 12: feedback benchmark, certificate sample preview, what the frontends still wait on

Branch `feat/scale-clubs-v2`, after batch 11 (BATCH11.md, head `b45f8dca`, migration `b10_cert_unlock`). The rules are the same as before:
- backward compatible: new fields are optional and old routes answer as before;
- targeted pytest only;
- one commit per item;
- no migration unless proven up/down/up on a scratch Postgres.

Nothing was pushed or deployed. Prod was not touched.

## Items

| # | Change | Migration | Tests | Commit |
|---|---|---|---|---|
| 1 | **Feedback response-rate benchmark** (Figma F9.5) | none | test_batch12_feedback_benchmark | c570de97 |
| 2 | **Certificate sample preview** (Figma F9.3) | none | test_batch12_certificate_sample | 08c652a2 |
| 3 | **What batches 8–11 still owe the frontends**: four small fields built, the rest listed | none | test_batch12_frontend_gaps | 7903831a |

### Item 1: "121 of 288 · good for a free event"

**Where:** `GET /events/{id}/live/feedback` gains `benchmark` (`app/api/live/feedback_benchmark.py`).

```
benchmark: {median_pct, kind: "free"|"paid", verdict: "good"|"average"|"low"|null, sample, rate_pct} | null
```

- `rate_pct` is this event's rate: responses over guests checked in, as the results card counts them. It is capped at 100.
- `median_pct` is the platform median for events of the same `kind` (`has_fee` off is free, on is paid) whose survey **closed in the last 12 months**.
  - A survey closes 7 days after `sent_at`, the same window as batch 10's certificate lock.
  - Only surveys that went out to at least one checked-in guest count.
- **Verdict:**
  - `good` at or above the median;
  - `average` from 75 % of the median up to it;
  - `low` below that;
  - **null** when `sample` < 20 events, or when the event has nobody checked in.
- `benchmark` is null until the first daily count has run.

**Precomputed daily, never per request.** The feedback sweep already runs every minute under its singleton lock (`live.service.sweep_loop`). It now calls `feedback_benchmark.refresh`, which counts again only when the kept numbers are over 24 hours old.
- The count is one grouped query: `percentile_cont(0.5)` over per-survey `responses / check-ins`.
- It is kept in the existing `discover_stats` table (one row per number), so no migration:
  - `fb_bench.{free,paid}.median`, in tenths of a percent;
  - `fb_bench.{free,paid}.sample`.
- A request reads those four rows by primary key.

### Item 2: certificate sample preview

**Route:** `GET /events/{id}/certificates/sample-preview` (club and co-hosts, as `issue-preview` is) answers:

```
{image_url, made_at, design_version, serial, sample_name, guests, guests_basis: "attended"|"registered",
 estimate: {minutes, per_minute, text}, cached}
```

**What is drawn.** The event's default certificate design (event, then club, then system), drawn by the same engine that prints real certificates:
- a designer design (preset) or a v2 layout: through the render service, **moa-render** (Gotenberg Chromium, `core/doc_designs/render.py` via `doc_presets.engine.pdf`);
- a v1 canvas: the layout renderer;
- the HTML template: wkhtmltoimage.

**The sample guest:**
- name: "Aisha Rahman" (the editor's sample);
- serial: the club's initials plus `-0001` ("GDG Hyderabad" gives **GH-0001**; "MO-0001" with no name);
- QR: the public verifier for that serial.

**Cached by design version.** The PNG is kept in the bucket at `samples/certificate/{event}/{design_version}-{fingerprint}.png`, with a `.json` beside it holding `made_at` and the render time.
- The fingerprint covers the whole design and every value it prints (event name, date, venue, club, duration). A design or event edit therefore draws a new picture, and asking again without a change is one small bucket read.
- `image_url` is signed for an hour.
- A failed render is never kept.

**Estimate.** `guests` is everyone checked in, or everyone registered when nobody has checked in.
- Per certificate it takes the seconds this sample took to render, clamped to 0.5–10 s.
- It assumes `RENDER_THREADS` lanes running at once.
- The text is "Takes about N minutes", or "Takes under a minute".

**Errors:**
- 503 `RENDER_UNAVAILABLE` when moa-render is down (an admin alert is raised, as the editor's preview does);
- 503 `RENDER_BUSY`;
- 503 `STORAGE_UNAVAILABLE` when the bucket write fails;
- 422 `DESIGN_INCOMPLETE`.

### Item 3: frontend contracts still owed

I grepped the four frontend docs ("waits on backend", "needs backend") and checked each ask against this branch's code.

**Built in this batch** (small, optional fields):

| Ask | Frontend | Now |
|---|---|---|
| Volunteer "Invited 2 days ago" | clubs F5.x | `GET /events/{id}/team` volunteers' `invited_at` (the row's `created_at`) |
| Q&A waiting count on the summary | clubs F1.3 | `GET /events/{id}/summary` `qa: {waiting}` (questions with status `pending`) |
| Check-ins vs the same weekday last week | admin D2 | `GET /admin/overview` `today.check_ins_same_day_last_week` (same day 7 days ago, up to the same time) |
| Support cases for one person | admin D14 | `GET /admin/support/cases?user_id=` (they raised it, or `links.user_id`); xlsx too |
| Certificate "v2 · made 17 Dec", sample holder, issue-time estimate | clubs F9.3 | item 2 (`design_version`, `made_at`, `estimate`) |
| "good for a free event" | clubs F9.5 (O18) | item 1 |

**Already provided**, the frontend docs being out of date:

| Ask | Where it is |
|---|---|
| clubs: check-ins `export.csv` + an offset pager | `GET …/check-ins/export.csv`, `?page&page_size` on `…/check-ins` |
| clubs: the door's actual open time | `…/check-ins` `facets.first_at` |
| clubs: per-door volunteer counts | `/team` volunteers' `door_id` + `check_ins` |
| clubs: survey quote author + session; chosen reviews on the club page | batch 3 item 21 |
| clubs F3.5: wait time | `summary.requests.avg_decision_hours` and `oldest_pending_at` (decisions per day is still missing, below) |
| app Q5: cancel from inside the app | `GET/POST /tickets/cancel/mine/{ticket_code}` (batch 10), instead of a `cancel_token` field |
| app Q7: Following feed | `GET /threads/feed/following` (batch 5 item 9) |
| app D11: rating chips | `POST /events/rate/{id}` `tags` (batch 8) |
| admin G1–G29, D-rows | all present (batches 2–9) |
| admin O18 | under the names `free_event_size` and `refund_window_days`, **not** `free_event_max_places`: the frontend must rename |
| admin O17 | as `?source=ticket\|store` and the row fields `ticket_amount`/`merch_amount`, **not** `parts{}` and `source=tickets\|store\|plan`: the frontend must rename |

**Still missing** (not small, or needing an owner decision):

| Ask | Frontend | Why not now |
|---|---|---|
| Cancel notice email delivered/bounced (`notice.email_delivered`, `notice.email_bounced`) | clubs F1.5 | `CancelNotice` has only `email_message_id`. It needs the message's delivery tally joined in; medium |
| `is_test` + `test_source` on the event, tests kept out of club numbers | clubs F1.6 | a product rule plus a column and filters everywhere |
| Theme label per survey text answer ("Schedule", "Queues") | clubs F1.4 | needs AI tagging or a taxonomy |
| "Door mode on N phones" on the live strip | clubs F2.x | no device presence is tracked on the gate |
| Per-ticket-type "Sell at the door" switch | clubs F8.4 | column + walk-up rule; migration |
| Excluded test scans `{count, at}` | clubs F5.4 | test scans are not recorded apart |
| Messages: read rate (app + WhatsApp), club pushes left today, update kind "Food & breaks", update audience "not in yet", update channels WhatsApp/email (F4.7), bounced per update, compose "Save draft" | clubs F4.x | live updates take kind `schedule\|room\|general` and audience `checked_in\|registered`, push only. Adding `food` sends a kind older app builds don't know. Each needs its own contract |
| Decisions per day (chart) | clubs F3.5 | approvals stats has no per-day series |
| Money overview: platform Razorpay fees total, disputed money held back | admin G19/D18 | small (sums over `PaymentFees` / open `PaymentDisputes`), but the exact definitions need the owner |
| Custom-domain problem count | admin D13 | usable today: `GET /admin/club-domains?status=failed&limit=1` → `total` |
| Ticket transfer | website W12.3 (G48) | no API; a product feature |
| "usually 20–40 before the day" | website W10.03 (Q22) | open question (add a field or drop it) |
| Sign-in-first register, pay-method step | website W11.1/W11.3 (G16/G17) | product gaps, not backend fields |

## Migrations

None. The head stays **`b10_cert_unlock`**. requirements.txt is unchanged.

## Deploy notes

- No migration.
- The first benchmark appears within a minute of the backend starting, at the feedback sweep's first pass; after that it is counted once a day.
- The sample preview needs moa-render up for preset and v2 designs; it answers 503 otherwise. Samples live under `samples/certificate/` in the bucket.

## Frontend notes

- **Clubs F9.5:**
  - with a verdict: "121 of 288 · {verdict} for a {kind} event";
  - with no verdict: the rate only;
  - with no `benchmark`: as now.
- **Clubs F9.3:**
  - show `image_url`;
  - "v{design_version} · made {made_at}";
  - show `estimate.text`.

  A 503 keeps the design card without the picture. Don't cache `image_url` past an hour; ask again.
- **Clubs:** volunteers' `invited_at`, the summary's `qa.waiting`.
- **Admin:**
  - `today.check_ins_same_day_last_week`;
  - the person page's cases through `?user_id=`;
  - rename the O17/O18 fields as listed above.

## Notes and risks

- **Benchmark population:**
  - It includes every club's events, test and demo events among them (there is no `is_test`; see Still missing).
  - Answers from guests who were not checked in can push a rate past 100; it is capped.
  - Events without a survey `sent_at` (never sent) are left out.
- **Benchmark cadence:** it runs inside the feedback sweep, so it is counted only where that loop runs. If the query fails, the sweep logs it, and the next minute's pass tries again.
- **`discover_stats` reuse:** four extra rows under the `fb_bench.` prefix. The front page's cities number reads only its own name, so the rows don't collide.
- **Sample cache growth:** every design or event edit keeps a new PNG and JSON, and nothing sweeps `samples/` (the doc cache sweep covers `docs/` only). It is small (one pair per edit), but a bucket lifecycle rule on `samples/` (for example 30 days) would bound it.
- **Estimate accuracy:** it comes from one render's time, clamped; a cached sample keeps its first measurement. It is an order of magnitude, not a promise. Real issuing also queues behind other renders.
- **QR on the sample** opens the verifier for "GH-0001", which says not found (intended for a sample).

**Tests run** (local Postgres 16, isolated DB `moa_b12_test`, dropped afterwards, one process at a time):
- test_batch12_feedback_benchmark, test_batch12_certificate_sample, test_batch12_frontend_gaps;
- test_cov_sweeps, test_feedback_channels, test_batch8_app, test_batch10_certificates, test_batch9_certificates, test_certificate_caching, test_certificates, test_cohost_routes (the new route is classified);
- test_checkins, test_approval_stats, test_admin_overview, test_support_desk, test_ask_owner.

All are green, and ruff is clean on the touched files. The full suite was not run.

## Open questions (owner)

1. **Benchmark bands:** good at or above the median, average down to 75 % of it, low below. Are these right, and is "same kind" only free versus paid (not size or topic)?
2. **Money overview** (admin D18): what counts as "fees" (Razorpay fees on captured payments this month?) and "disputed money held back" (open disputes' amounts?).
3. **Live update kind "Food & breaks"** and the WhatsApp/email update channels (clubs F4.7): build them, knowing older app builds don't know the new kind (unchecked how they show it)?
4. Earlier batches' open questions (BATCH11 1–3, BATCH10 1, BATCH9 3–4, BATCH8 3 and 6) are still open.
