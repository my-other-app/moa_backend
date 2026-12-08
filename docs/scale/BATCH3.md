# Batch 3: admin redesign features that need backend (not blocked by owner decisions)

Branch `feat/scale-clubs-v2`, after batch 2 (BATCH2.md). Spec: moa_web `feat/admin-redesign` docs/admin-redesign/PARITY.md (G#/D#).
Tests: one file at a time on a private DB (`moa_backend_test_b3`). Access: batch-2 roles on every route (AdminAuth = any admin with a role).

| # | Change | Endpoints / fields | Migration | Tests | Status |
|---|---|---|---|---|---|
| 1 | G1/D4/D5 what needs you | `GET /admin/needs-you` (any admin; cached 30 s, hot_reads) → {total, counts{key:n}, queues:[{key,label,count,oldest_at\|due_at, extras}], generated_at, cache_seconds}. Keys: support (+late), club_applications, flagged_content, disputes (+due_at, due_soon 48 h), refunds_failed, mail_unanswered, whatsapp_unanswered, jobs_stuck (+dead_today), duplicate_speakers. One SQL statement of partial-index counts. "Failed payouts": payouts are manual records with no failed state, so failed club refunds stand in | `b3_queue_ix`: 2 partial indexes CONCURRENTLY | test_admin_console.py | done |
| 2 | G2/D3 platform health + G29/D22 job figures | `GET /admin/health` (any admin; cached 15 s) → {status, api{revision}, database{latency_ms}, redis, queue{waiting, running, stuck, failed_today, oldest_waiting_seconds, queues[], runners, mode}, mail{provider, last_24h{attempted, sent, failed, bounced, delivered, confirmed, delivered_pct}}, whatsapp{templates{approved,total,missing,checked_at}\|null}, push{topics}, payments{mode, disputes_open, refunds_failed}, webhooks{failing}, generated_at}; each part status ok·warn·down·off. `GET /admin/jobs-summary` (SEE_INTERNAL) → the queue figures alone. No outside call on the request path (WhatsApp from the templates cache; Firebase init is cached) | `b3_delivery_health_ix`: (created_at) INCLUDE (status, outcome) WHERE channel='email' on deliveries + message_deliveries, CONCURRENTLY | test_admin_console.py | done |
| 3 | G3 global search | `GET /admin/search?q&per_group(≤20, default 5)&groups=people,clubs,events,orgs,payments` (any admin) → {q, engine:"postgres", per_group, short_query, groups{people[{id,full_name,username,email,user_type,is_active}], clubs[{id,name,slug,is_verified}], events[{id,name,slug,club_id,event_datetime}], orgs[{id,name,type,is_blocked}], payments[{id,razorpay_payment_id,amount,status,order_id,created_at}]}}. Words ≥3 letters as LIKE on each search_text (existing GIN trigram indexes); shorter queries only match people exactly (username/id/email). Payments: exact pay_/order_/receipt/uuid only (indexed). SET LOCAL statement_timeout 3 s. `engine` names the backend so Meilisearch can replace a group later | none (indexes exist) | test_admin_console.py | done |
| 4 | G4/D6 per-admin bell | `GET /admin/my-alerts?unread&kind&before&limit(≤100)&include_muted` → {items:[alert + `read`], next_before, unread, muted_kinds} (keyset on id); `GET /admin/my-alerts/unread-count`; `POST /admin/my-alerts/{id}/read`; `POST /admin/my-alerts/read-all?kind`; `GET/PUT /admin/my-alerts/prefs` {muted_kinds} ("Choose what I get"; 422 UNKNOWN_KIND). Any admin, own state only. Read = id ≤ the admin's watermark or a row in admin_alert_reads; only the last 30 days can be unread (bounded count). Old shared `/admin/alerts` unchanged | `b3_admin_alert_reads`: 2 new tables + ix_admin_notifications_created CONCURRENTLY | test_admin_console.py | done |
| 5 | G5/D8 my week | `GET /admin/my-week` (any admin, own figures) → {from, to, this_week, last_week} each {cases_solved, first_reply_median_h, follow_ups{done, of}, leads_moved}. Week = Monday 00:00 IST. Each figure one aggregate on an index led by the admin id | `b3_my_week_ix`: 4 indexes CONCURRENTLY (support_cases ×2 partial, follow_ups, lead_activities partial) | test_admin_console.py | done |

## Migrations

Chain after `admin_password_resets`: `b3_queue_ix` → `b3_delivery_health_ix` → `b3_admin_alert_reads` → `b3_my_week_ix` → …

## Frontend notes

- Sidebar "Needs you N" = `total`; each Home row reads `queues[]`.

## Notes / risks
