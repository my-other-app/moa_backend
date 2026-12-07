# Clubs /v2 — backend scale fixes (P3)

Spec: moa_web `feat/clubs-redesign` docs/clubs-redesign/QUALITY_BAR_SCALE.md, Part C (B1–B19).
Branch: `feat/scale-clubs-v2` from origin/master d74236f (newest ref on 2026-12-08). Alembic head at start: `platform_wa_inbox`.
Rules: response shapes stay backward compatible; new params are additive; tests use create_all.

| # | Change | Endpoint | New params / fields | Migration | Test | Status |
|---|---|---|---|---|---|---|
| B1 | followers list + insights in SQL (WHERE/ORDER/LIMIT, keyset newest/oldest, count FILTER per segment cached 30 s, insights as GROUP BY aggregates) | GET /clubs/followers/list, /clubs/followers/insights | list: `after` param; `next_after` field. `limit` now = rows asked (was asked+1) | none: ix_club_users_followers already exists (discover_integrity). Rollup table not built: aggregates suffice for now | tests/test_followers_page.py | done |
| B2 | followers export streamed (cursor → temp file → FileResponse) | GET /clubs/followers/export.csv (csv + xlsx) | — | — | tests/test_followers_page.py, tests/test_csv_safe.py | done |
| B3 | home overview: upcoming/reach/attention as LIMIT queries (ix_events_club_start), attention total a COUNT, per-event counts only for shown events, repeat rate counted in SQL | GET /clubs/overview | — (same shape) | — | tests/test_club_overview.py | done |
| B4 | event payments: totals as one SQL aggregate; items paged/filtered in SQL when `limit` given (no `limit` = every row, old clients) | GET /events/{id}/payments | `limit` (≤200), `offset`, `status` (all · refunded · a payment status), `search`; new fields `total`, `limit`, `offset` | none: path already indexed (registrations event → receipt → orders.receipt → logs.order_id); payment_logs has no event_id | tests/test_club_refunds.py | done |
| B5 | delivery log: keyset cursor on (sent_at DESC NULLS LAST, created_at, id) — no deep OFFSET; total still cached 3 s (hot_reads); search escapes % and _ | GET /events/{id}/deliveries | `after` param; `next_after` field (page still works) | `scale_delivery_log_ix`: ix_deliveries_event_log + ix_message_deliveries_log, CONCURRENTLY | tests/test_deliveries.py | done |
| B6 | ticket bundle.zip: registrations read in keyset batches of 200 and released, each PDF written straight into a zip on disk, sent with FileResponse and removed. Memory bounded; still rendered inside the request (a background job is the next step for 10k+ events) | GET /events/{id}/tickets/bundle.zip | — | — | tests/test_deliveries.py | done (memory); open (time: background job) |
| B7 | requests CSV: written from the existing cursor to a temp file (csv_export.write_csv, no BOM, same cells) and sent with FileResponse | GET /events/registration/{id}/requests/export | — (same bytes) | — | tests/test_approval_stats.py (-k export), tests/test_csv_export.py | done |
| B8 | missing answers: each registration stores `missing_keys` + the form fingerprint `missing_form`; a trigger clears it when answers change; filled by a one-off batched backfill (`scripts/backfill_missing_keys.py`, 1000 rows a batch, SKIP LOCKED, commit per batch); the GET is read-only: rows not stored yet (or stale) are streamed and checked in the read, never written; the guest-list Missing filter/count is a SQL condition, not an id IN list. `summary()` (per-question states) still scans the event: open | GET /events/registration/{id}/list?missing= | — | `scale_missing_keys`: 2 nullable columns, trigger + function, ix_registrations_event_missing CONCURRENTLY; backfill after deploy (see Post-deploy) | tests/test_missing_answers.py | done (filter); open (summary) |
| B9 | feedback results: one SQL pass (count, AVG/COUNT FILTER per rating, NPS counts) + the latest 12 texts per text question by LIMIT; no response row loaded. New paged texts endpoint | GET /events/{id}/feedback (same shape); new GET /events/{id}/feedback/texts | `/feedback/texts?key&limit≤200&offset` → {key,total,limit,offset,items:[{text,submitted_at}]} | none (ix on survey_id exists) | tests/test_live.py | done |
| B10 | live Q&A: counts by status as one GROUP BY (rejected only counted, never loaded), each list a query with optional LIMIT. Polls left whole (few per event). SSE for the board: open (FE + stream work) | GET /events/{id}/questions | `limit` (≤200, caps each list); new field `counts` | — | tests/test_live.py | done (paging); open (SSE, polls) |
| B11 | card jobs: limit/offset/source/failed in SQL; new summary aggregate | GET /events/{id}/idcards/jobs; new GET /events/{id}/idcards/jobs/summary | jobs: `limit` (≤200, default 50), `offset`, `source`, `failed`; summary → {jobs, cards, failed, overrode, by_source{src:{jobs,cards}}} | `scale_print_jobs_ix`: ix_print_jobs_event_created CONCURRENTLY | tests/test_idcards.py | done |
| B12 | print queue: offset + total + per-status counts (one GROUP BY) | GET /events/{id}/idcards/print-requests | `offset`; new fields `total`, `limit`, `offset`, `counts` {open,done,failed,all}. FE must send `status` instead of `all` | — (ix_card_print_requests_event_status exists) | tests/test_print_stations.py | done |
| B13 | messages: optional `kind` filter; (event_id, created_at) index. NB the server ALREADY left TEST rows out: the FE's client filter is redundant, not a bug | GET /events/{id}/messages | `kind` = BROADCAST · TEMPLATE | `scale_messages_ix`: ix_messages_event_created WHERE kind <> 'TEST', CONCURRENTLY | tests/test_emails.py | done |
| B14 | check-ins CSV export streamed from a cursor (same filters as the log; EXPORT_DATA for admins; door staff refused by the /export path rule). Also: search escapes % and _ | new GET /events/{id}/check-ins/export.csv | `q`, `door_id`, `via`, `by`, `order` (as the log) | — (ix_check_ins_event_checked_in_at exists) | tests/test_checkins.py | done |
| B15 | pg_trgm GIN on registration full_name + email (partial NOT is_deleted) for every event-scoped ILIKE search (guests, check-ins, deliveries, waitlist). Meilisearch for club-wide search: open (infra) | guest list, check-ins, deliveries, waitlist search | — | `scale_search_trgm`: CREATE EXTENSION IF NOT EXISTS pg_trgm + 2 GIN CONCURRENTLY | create_all builds them (tests/test_missing_answers.py smoke) | done (trgm); open (Meili) |
| B16 | guest-list counts in one endpoint: count FILTER pass + role GROUP BY + missing + not-reached counts, cached 10 s per event. The list's own exact COUNT is unchanged (clients read `total`) | new GET /events/registration/{id}/counts | → {total, attended, not_attended, paid, unpaid, roles{role:n}, missing_answers, not_delivered}. FE: replace the 4 limit=1 list calls | — | tests/test_missing_answers.py | done |
| B17 | past guests: groups kept 60 s per club (hot_reads), `with_groups=false` skips them on later pages, new paged groups endpoint; (club_id, event_id) index + trigram name/email for the search. Meilisearch: open | GET /clubs/contacts; new GET /clubs/contacts/groups | contacts: `with_groups` (default true); groups: `limit` (≤200), `offset` | `scale_contacts_ix`: 1 btree + 2 GIN, CONCURRENTLY | tests/test_club_tools_misc.py | done |
| B18 | mailbox `waiting` filter in SQL + `waiting_threads`/`archive_threads` in the counts; bell `offset` + `has_more`. Events search: ix_events_name_trgm ALREADY exists (no change) | GET /clubs/mailbox/threads, /clubs/mailbox/summary, /clubs/alerts | threads: `waiting`; counts/summary: `waiting_threads`, `archive_threads`; alerts: `offset`, fields `offset`, `has_more` | — | tests/test_club_mailbox.py | done |
| B19 | volunteers / expenses paging | GET /events/volunteer/list/{id}, /clubs/finance/expenses | — | — | — | open (low priority: small bounded lists, per the spec) |

| A1 | my certificates in one query: issued and not revoked, search over event/club/category name (ILIKE, trigram-indexed names), sort newest·oldest·name·club, keyset cursor per sort; items are the /events/list row + registration_id, certificate_issued_at | new GET /me/certificates | `q`, `sort`, `limit` (≤100, default 30), `after` → {items, next_cursor} | `scale_my_certificates_ix`: ix_registrations_user_certificates (partial) CONCURRENTLY | tests/test_my_certificates.py | done |
| A2 | org search: ALREADY on origin/master — GET /orgs/search (public, rate-limited) over a normalised search_text with GIN trigram ix_organizations_search_trgm, substring words + typo fallback; returns a bare list of {id,name,type,address,…} (the app's _listFrom reads a bare list). /orgs/list untouched. Nothing to build | GET /orgs/search | `q`, `type`, `limit` | none (index exists) | tests/test_org_search.py (28 pass) | done (pre-existing) |
| A3 | events feed keyset: cursor on (event_datetime, id) in the list's own direction (ended: newest first; else soonest first); offset still works; `next` on a cursor page carries the cursor. No cursor with `search` (relevance order) | GET /events/list | `after` param; `next_cursor` field (new response model EventListPage = PaginatedResponse + next_cursor) | none: ix_registrations_user + ix_events_club_start/ends_at exist | tests/test_events_list.py | done |
| A4 | guest merge on /events/list: CHECKED — it is NOT a write per page: merge_guest_into_user is one indexed LIMIT 1 probe when nothing waits, and writes only when a guest under the address exists. It now runs only on a registered list's FIRST page (offset 0, no cursor), not on each deeper page. Not moved to login: that would delay a website ticket bought mid-session until the next sign-in (a behaviour change) | GET /events/list?is_registered=true | — | — | tests/test_events_list.py, tests/test_guest_merge.py | done |

App needs spec: moa_app_wt/app-scale/docs/app-scale/BACKEND_NEEDS.md

## Frontend must adopt

Club dashboard (/v2):
- People → followers: send `segment`, `sort`, `search`; page with `after` = `next_after` (newest/oldest). `limit` now means rows returned (was asked+1).
- Guests: `GET /events/registration/{id}/counts` replaces the four `limit=1` list calls.
- Guests money: `GET /events/{id}/payments?status=refunded&limit=&offset=` only on the Refunded tab; read `total`; totals are always whole-event.
- Delivery log: page with `after` = `next_after`; export = plain link to `/events/{id}/deliveries/export.csv?<filters>`.
- Door: export = plain link to `/events/{id}/check-ins/export.csv?<log filters>` (stop walking pages).
- ID cards: print queue sends `status` (not `all`) + `offset`, reads `total`/`counts`; card jobs page with `limit`/`offset` (+ `source`, `failed`), stats from `/idcards/jobs/summary`.
- Messages: `kind=BROADCAST|TEMPLATE` if needed; the client-side TEST filter can go (server already excludes TEST).
- Feedback: "all answers" via `/events/{id}/feedback/texts?key&limit&offset`.
- Live Q&A: `/questions?limit=` + `counts`.
- Inbox: mail Waiting = `/clubs/mailbox/threads?waiting=true`; counts from `counts.waiting_threads` / `archive_threads` (also in `/summary`).
- Bell: "see all" with `/clubs/alerts?offset=&limit=`, `has_more`.
- Past guests: `with_groups=false` after the first page; groups paged at `/clubs/contacts/groups`.

App:
- Certificates: `GET /me/certificates?q&sort&limit&after` → `{items, next_cursor}`.
- Events feed: follow `next_cursor` with `after=` (offset/`next` still work).
- Org search: `/orgs/search` already existed on master (bare list).

## Migrations

Chain (each one revision, on `platform_wa_inbox`):
`scale_delivery_log_ix` → `scale_missing_keys` → `scale_print_jobs_ix` → `scale_messages_ix` → `scale_search_trgm` → `scale_contacts_ix` → `scale_my_certificates_ix` (head).

All indexes `CREATE INDEX CONCURRENTLY` in `autocommit_block`, an INVALID leftover rebuilt; `pg_trgm` via `CREATE EXTENSION IF NOT EXISTS`; every downgrade written.

**Proven on a scratch DB (local Postgres 16, 2026-12-08):** `alembic upgrade platform_wa_inbox` from empty, then `upgrade head` → `downgrade platform_wa_inbox` → `upgrade head`, all clean; all 11 new indexes `indisvalid = true`; trigger present; autogenerate compare shows no diff touching the new objects (70 older drifts exist, none ours). Scratch DB dropped. Not run against any real database.

Deploy needs `migrate=true`. No new requirements. `scale_missing_keys` adds two nullable columns (catalogue-only, no rewrite) and a trigger on event_registrations_link (lock_timeout 3 s).

## Notes / risks

- **B8 missing_keys**: a trigger on the biggest table. The GET never writes (test_the_missing_filter_never_writes); until the backfill runs, or after a form edit, Missing views cost what they did before this branch (stale rows streamed and checked in Python), and they get fast once the backfill has run.
- Followers/home counts and insights are cached (hot_reads) 30 s; contact groups 60 s; guest counts 10 s — numbers can lag that long.
- Followers insights `interests` now count every interest a follower picked (was their first four, in arbitrary order).
- `/events/list`: the guest merge now runs on the first page only (it was a read probe per page, writing only when a guest exists). Not moved to login: that would hide a website ticket bought mid-session until the next sign-in.
- Payments with no `limit` still return every row (old clients); only /v2 with `limit` is bounded.
- Ticket bundle: memory now bounded, but 10k+ tickets still render inside the request (timeout risk) → background job is open.
- Open: B19 (low), B10 SSE + polls, B8 `summary()` scan, Meilisearch for club-wide search, followers rollup table (aggregates suffice for now).

## Post-deploy

1. After the migrate deploy (head `scale_my_certificates_ix`), fill the stored missing answers once:
   `$DC exec -T backend python -m scripts.backfill_missing_keys` (dry run: events + rows), then the same with `--apply` (`--event N` and `--batch N` are optional).
   It works in batches of 1000 and commits between them, skips rows that are locked, and is safe to rerun. Prints one JSON line.
2. Optional: schedule it nightly. It touches only stale rows (a form edit makes that event's rows stale), so it keeps them tidy.
