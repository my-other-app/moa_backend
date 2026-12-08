# Batch 2: redesign backend (owner decisions of 8 Dec)

Branch `feat/scale-clubs-v2`, after batch 1 (CLUBS_V2_SCALE.md). Tests run one file at a time on a private DB (`moa_backend_test_b2`).

| # | Change | Endpoints / fields | Migration | Tests | Status |
|---|---|---|---|---|---|
| 1 | Admin O1: Finance + Content roles; no role = no access | roles `finance` (view, money, disputes), `content` (view, moderate, catalogue). Disputes need new `handle_disputes` (support, finance, owner). Role-less admin: 403 `ADMIN_ROLE_REQUIRED` on every admin/club route; `/auth/me`, 2FA setup and `/admin/ops/me` (`role: null`) stay open. Removing an admin sets the role to null. `/admin/admins` items `role` may be null | `admin_roles_finance_content` | test_admin_roles_finance_content.py | done |
| 2 | Admin O4: trust this computer 30 days | `trust_device` (form field on `/auth/token`, body field on `/auth/google/dashboard`) with a correct `totp_code`. Cookie `moa_trusted_device` (httpOnly, Secure in prod, SameSite=Strict, path `/api/v1/auth`, 30 days). `GET /auth/security/trusted-devices` → {items:[{id, device, kind, user_agent, ip_address, created_at, last_used_at, expires_at, this_device}], trust_days}; `DELETE /auth/security/trusted-devices/{id}`; `DELETE /auth/security/trusted-devices` | `admin_trusted_devices` | test_trusted_devices.py | done |
| 3 | Club O2: per-row status | `/clubs/events/list` rows: `hint` {kind, at, count, of, missing} or null. kinds: doors_open, requests_waiting, closing_soon, full, starts_soon, draft_missing (missing: venue/poster/description/price), draft_ready, attendance_unmarked. `/clubs/events/figures` attention: closing_soon +registered,places; doors_open +checked_in,registered; unmarked +registered; stale_drafts +missing | none (computed from the page query) | test_events_list.py | done |
| 4 | Club O5: to-dos | `/events/{id}/summary`: `volunteers` {needed, confirmed} (event's door volunteers; null if none), `reminder` {scheduled_at} (next unsent timed email before the start; null if none). `POST/DELETE /events/volunteer/confirm/{event_id}` (the volunteer themself; 404 NOT_A_VOLUNTEER). Volunteer lists gain `confirmed_at` | `volunteers_confirmed_at` | test_club_todos.py | done |

## Migrations

Chain after `scale_my_certificates_ix`: `admin_roles_finance_content` → `admin_trusted_devices` → `volunteers_confirmed_at` → (more below).

### Role migration: lockout safety

1. Adds `finance`, `content` to the `adminroles` type (autocommit block).
2. Gives every admin with a NULL role an explicit `owner`, the access they had before. On prod this should touch 0 rows (the column was NOT NULL, default owner): every current admin keeps the role they have now.
3. Only then makes the column nullable with no default.

After deploy, a new admin is role-less only if made outside the invite flow (a script or SQL). Downgrade maps finance→viewer, content→support, NULL→owner.

## Notes / risks

- Trusted cookie is SameSite=Strict on path /api/v1/auth. If the admin portal signs in through a server-side proxy (BFF), the proxy must pass Set-Cookie and Cookie through on /auth/token.
- Trust skips the code step only after the password (or Google) passes for that same account. A password or two-factor change by any code path ends it: a keyed stamp of the credentials is checked at each use.
- test_security.py fails 4 of 5 on this branch before batch 2 too (an asyncpg "different loop" error in the test setup). Not touched.
