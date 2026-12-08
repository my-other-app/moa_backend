# Batch 4: owner decisions on batch 3's open items, and the app redesign's backend

Branch `feat/scale-clubs-v2`, after batch 3 (BATCH3.md). Same rules: additive, CONCURRENTLY indexes, every migration up/down/up on a scratch DB, targeted tests, no push or deploy.

| # | Change | Endpoints / fields | Migration | Tests | Status |
|---|---|---|---|---|---|
| 1 | "Waiting for review" is sendable | `POST /events/{id}/messages` with `who: "WAITING_FOR_REVIEW"` now sends: one delivery per pending request with an address (`message_deliveries.request_id`), personalised with the request's name; no ticket parts (no QR of theirs, no files). 422 REVIEW_AUDIENCE_NOT_SENDABLE is gone, and saved/timed templates may use it too. `GET /events/{id}/messages/{mid}` deliveries: `registrationId` now nullable, new `requestId`, `ticketId` nullable | `b4_review_deliveries`: registration_id nullable, request_id + FK (NOT VALID → VALIDATE), check exactly one set (NOT VALID → VALIDATE), unique (message_id, request_id, channel) partial CONCURRENTLY | test_emails.py, test_email_integrity, test_announcements_page, test_deliveries, test_approvals_races | done |
| 2 | Payments split into ticket and store parts; refund method | `GET /payments/admin/list`: new `source=ticket\|store` filter; new `sums: {amount, ticket, store}` over every row found (same filters, one aggregate with the count); items gain `ticket_amount`, `merch_amount`, `refund_method`. Parts set once when a capture is applied (picks it covered = merch, the rest incl. any overpayment = ticket). `refund_method` = auto / admin / club / razorpay (self_cancel reserved for item 4) | `b4_payment_parts`: 3 nullable columns (catalogue-only) + `ix_payment_logs_merch (created_at) WHERE merch_amount > 0` CONCURRENTLY | test_payments_admin (new split test), test_payments_per_registration, test_money_integrity, test_store, test_store_holds, test_club_store, test_club_gateway, test_ledger, 3 refund files | done |

| 3 | Settings `free_event_size`, `refund_window_days` | Admin Settings (`/admin/settings`): `free_event_size` int 0–100000, default 0 = off; `refund_window_days` int 1–365, default 30. Free plan = a club whose plan (or the default) has no monthly/yearly price. Event create (dashboard, duplicate, MCP draft, partner API) and update (dashboard, partner, MCP) → 422 FREE_EVENT_TOO_BIG (`errors.limit_value`) above the cap; a new event sent without a limit gets the cap; an update judges only a change. Admins exempt. `POST /events/{id}/payments/{pid}/refund` → 422 REFUND_WINDOW_CLOSED after event end + N days (admins acting as the club exempt; retries of an earlier refund not held) | none | test_free_event_size (new), test_club_refunds (+window), test_admin_console, test_mcp, test_plan_enforcement, test_partner_api, test_event_edit_fixes, test_organisers, test_subscriptions | done |
## Migrations

Chain after `b3_clubs_org_ix`: `b4_review_deliveries` → `b4_payment_parts` → …

## Frontend notes

- Event form (free plan): on FREE_EVENT_TOO_BIG show the message + upgrade link; the cap is `errors.limit_value`. Refund dialog: REFUND_WINDOW_CLOSED → disable with its message.

- Admin Payments: Tickets tab = `?source=ticket`, Store tab = `?source=store`; show `sums.ticket` / `sums.store` as the tab totals (add `status=captured` for money kept). A payment that bought both is in both tabs; show its `ticket_amount` / `merch_amount` per tab.

## Notes / risks

- Item 2: payments from before the split have NULL parts and read as all ticket (no backfill of a hot table). Store money from before is still right in the per-event finance figures (from store orders). A capture applied only by the repair sweep (no `payment` in hand) is not split.
- Item 1: the club deliveries log (`deliveries/service.py`, inner join on registration) does not list review-queue sends; the message's own page does.
