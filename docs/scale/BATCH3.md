# Batch 3: admin redesign features that need backend (not blocked by owner decisions)

Branch `feat/scale-clubs-v2`, after batch 2 (BATCH2.md). Spec: moa_web `feat/admin-redesign` docs/admin-redesign/PARITY.md (G#/D#).
Tests: one file at a time on a private DB (`moa_backend_test_b3`). Access: batch-2 roles on every route (AdminAuth = any admin with a role).

| # | Change | Endpoints / fields | Migration | Tests | Status |
|---|---|---|---|---|---|
| 1 | G1/D4/D5 what needs you | `GET /admin/needs-you` (any admin; cached 30 s, hot_reads) → {total, counts{key:n}, queues:[{key,label,count,oldest_at\|due_at, extras}], generated_at, cache_seconds}. Keys: support (+late), club_applications, flagged_content, disputes (+due_at, due_soon 48 h), refunds_failed, mail_unanswered, whatsapp_unanswered, jobs_stuck (+dead_today), duplicate_speakers. One SQL statement of partial-index counts. "Failed payouts": payouts are manual records with no failed state, so failed club refunds stand in | `b3_queue_ix`: 2 partial indexes CONCURRENTLY | test_admin_console.py | done |

## Migrations

Chain after `admin_password_resets`: `b3_queue_ix` → …

## Frontend notes

- Sidebar "Needs you N" = `total`; each Home row reads `queues[]`.

## Notes / risks
