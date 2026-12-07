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
| B8 | missing answers: each registration stores `missing_keys` + the form fingerprint `missing_form`; a trigger clears it when answers change; stale rows are worked out in locked (SKIP LOCKED) batches of 1000 and committed; the guest-list Missing filter/count is a SQL condition, not an id IN list. `summary()` (per-question states) still scans the event: open | GET /events/registration/{id}/list?missing= | — | `scale_missing_keys`: 2 nullable columns, trigger + function, ix_registrations_event_missing CONCURRENTLY; no eager backfill (lazy per event) | tests/test_missing_answers.py | done (filter); open (summary) |
| B9 | feedback results: one SQL pass (count, AVG/COUNT FILTER per rating, NPS counts) + the latest 12 texts per text question by LIMIT; no response row loaded. New paged texts endpoint | GET /events/{id}/feedback (same shape); new GET /events/{id}/feedback/texts | `/feedback/texts?key&limit≤200&offset` → {key,total,limit,offset,items:[{text,submitted_at}]} | none (ix on survey_id exists) | tests/test_live.py | done |
| B10 | live Q&A: counts by status as one GROUP BY (rejected only counted, never loaded), each list a query with optional LIMIT. Polls left whole (few per event). SSE for the board: open (FE + stream work) | GET /events/{id}/questions | `limit` (≤200, caps each list); new field `counts` | — | tests/test_live.py | done (paging); open (SSE, polls) |
| B11 | card jobs: limit/offset/source/failed in SQL; new summary aggregate | GET /events/{id}/idcards/jobs; new GET /events/{id}/idcards/jobs/summary | jobs: `limit` (≤200, default 50), `offset`, `source`, `failed`; summary → {jobs, cards, failed, overrode, by_source{src:{jobs,cards}}} | `scale_print_jobs_ix`: ix_print_jobs_event_created CONCURRENTLY | tests/test_idcards.py | done |
| B12 | print queue: offset + total + per-status counts (one GROUP BY) | GET /events/{id}/idcards/print-requests | `offset`; new fields `total`, `limit`, `offset`, `counts` {open,done,failed,all}. FE must send `status` instead of `all` | — (ix_card_print_requests_event_status exists) | tests/test_print_stations.py | done |
| B13 | messages: optional `kind` filter; (event_id, created_at) index. NB the server ALREADY left TEST rows out: the FE's client filter is redundant, not a bug | GET /events/{id}/messages | `kind` = BROADCAST · TEMPLATE | `scale_messages_ix`: ix_messages_event_created WHERE kind <> 'TEST', CONCURRENTLY | tests/test_emails.py | done |
| B14 | check-ins CSV export streamed from a cursor (same filters as the log; EXPORT_DATA for admins; door staff refused by the /export path rule). Also: search escapes % and _ | new GET /events/{id}/check-ins/export.csv | `q`, `door_id`, `via`, `by`, `order` (as the log) | — (ix_check_ins_event_checked_in_at exists) | tests/test_checkins.py | done |
| B15 | pg_trgm GIN on registration full_name + email (partial NOT is_deleted) for every event-scoped ILIKE search (guests, check-ins, deliveries, waitlist). Meilisearch for club-wide search: open (infra) | guest list, check-ins, deliveries, waitlist search | — | `scale_search_trgm`: CREATE EXTENSION IF NOT EXISTS pg_trgm + 2 GIN CONCURRENTLY | create_all builds them (tests/test_missing_answers.py smoke) | done (trgm); open (Meili) |
| B16 | guest-list counts in one endpoint: count FILTER pass + role GROUP BY + missing + not-reached counts, cached 10 s per event. The list's own exact COUNT is unchanged (clients read `total`) | new GET /events/registration/{id}/counts | → {total, attended, not_attended, paid, unpaid, roles{role:n}, missing_answers, not_delivered}. FE: replace the 4 limit=1 list calls | — | tests/test_missing_answers.py | done |
| B17 | past guests: groups kept 60 s per club (hot_reads), `with_groups=false` skips them on later pages, new paged groups endpoint; (club_id, event_id) index + trigram name/email for the search. Meilisearch: open | GET /clubs/contacts; new GET /clubs/contacts/groups | contacts: `with_groups` (default true); groups: `limit` (≤200), `offset` | `scale_contacts_ix`: 1 btree + 2 GIN, CONCURRENTLY | tests/test_club_tools_misc.py | done |
| B18 | mailbox waiting filter, alerts offset, events trgm | | | | | open |
| B19 | volunteers/expenses paged (low) | | | — | | open |

| A1 | app: the signed-in user's certificates, paged, server search + sort | new GET /me/certificates | | | | open |
| A2 | app: org search with a pg_trgm index (/orgs/list unchanged) | GET /orgs/search | | | | open |
| A3 | app: keyset paging on the events feed | GET /events/list | `after` param, `next_cursor` field; offset kept | | | open |
| A4 | app: /events/list guest-merge write on every page read — check; move to once per session/login | GET /events/list | | | | open |

App needs spec: moa_app_wt/app-scale/docs/app-scale/BACKEND_NEEDS.md

## Frontend must adopt

## Migrations

## Notes / risks
