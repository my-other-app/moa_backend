# Batch 4: owner decisions on batch 3's open items, and the app redesign's backend

Branch `feat/scale-clubs-v2`, after batch 3 (BATCH3.md). Same rules: additive, CONCURRENTLY indexes, every migration up/down/up on a scratch DB, targeted tests, no push or deploy.

| # | Change | Endpoints / fields | Migration | Tests | Status |
|---|---|---|---|---|---|
| 1 | "Waiting for review" is sendable | `POST /events/{id}/messages` with `who: "WAITING_FOR_REVIEW"` now sends: one delivery per pending request with an address (`message_deliveries.request_id`), personalised with the request's name; no ticket parts (no QR of theirs, no files). 422 REVIEW_AUDIENCE_NOT_SENDABLE is gone, and saved/timed templates may use it too. `GET /events/{id}/messages/{mid}` deliveries: `registrationId` now nullable, new `requestId`, `ticketId` nullable | `b4_review_deliveries`: registration_id nullable, request_id + FK (NOT VALID → VALIDATE), check exactly one set (NOT VALID → VALIDATE), unique (message_id, request_id, channel) partial CONCURRENTLY | test_emails.py, test_email_integrity, test_announcements_page, test_deliveries, test_approvals_races | done |

## Migrations

Chain after `b3_clubs_org_ix`: `b4_review_deliveries` → …

## Frontend notes

## Notes / risks
