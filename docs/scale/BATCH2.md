# Batch 2: redesign backend (owner decisions of 8 Dec)

Branch `feat/scale-clubs-v2`, after batch 1 (CLUBS_V2_SCALE.md). Tests run one file at a time on a private DB (`moa_backend_test_b2`).

| # | Change | Endpoints / fields | Migration | Tests | Status |
|---|---|---|---|---|---|
| 1 | Admin O1: Finance + Content roles; no role = no access | roles `finance` (view, money, disputes), `content` (view, moderate, catalogue). Disputes need new `handle_disputes` (support, finance, owner). Role-less admin: 403 `ADMIN_ROLE_REQUIRED` on every admin/club route; `/auth/me`, 2FA setup and `/admin/ops/me` (`role: null`) stay open. Removing an admin sets the role to null. `/admin/admins` items `role` may be null | `admin_roles_finance_content` | test_admin_roles_finance_content.py | done |
| 2 | Admin O4: trust this computer 30 days | `trust_device` (form field on `/auth/token`, body field on `/auth/google/dashboard`) with a correct `totp_code`. Cookie `moa_trusted_device` (httpOnly, Secure in prod, SameSite=Strict, path `/api/v1/auth`, 30 days). `GET /auth/security/trusted-devices` → {items:[{id, device, kind, user_agent, ip_address, created_at, last_used_at, expires_at, this_device}], trust_days}; `DELETE /auth/security/trusted-devices/{id}`; `DELETE /auth/security/trusted-devices` | `admin_trusted_devices` | test_trusted_devices.py | done |
| 3 | Club O2: per-row status | `/clubs/events/list` rows: `hint` {kind, at, count, of, missing} or null. kinds: doors_open, requests_waiting, closing_soon, full, starts_soon, draft_missing (missing: venue/poster/description/price), draft_ready, attendance_unmarked. `/clubs/events/figures` attention: closing_soon +registered,places; doors_open +checked_in,registered; unmarked +registered; stale_drafts +missing | none (computed from the page query) | test_events_list.py | done |
| 4 | Club O5: to-dos | `/events/{id}/summary`: `volunteers` {needed, confirmed} (event's door volunteers; null if none), `reminder` {scheduled_at} (next unsent timed email before the start; null if none). `POST/DELETE /events/volunteer/confirm/{event_id}` (the volunteer themself; 404 NOT_A_VOLUNTEER). Volunteer lists gain `confirmed_at` | `volunteers_confirmed_at` | test_club_todos.py | done |
| a | Admin passwords: 12+ characters | Every new or changed admin password (invite accept, change, forgot-link reset, owner sets one): 422 `WEAK_PASSWORD` under 12. Existing shorter ones still sign in. App accounts keep their rule | none | test_admin_roles_finance_content.py | done |
| b | 10 backup codes | New sets have 10; existing sets keep their 8 | none | test_two_factor.py | done |
| c | Viewer: no Sales or System | New capability `see_internal` (all roles but viewer). Server refuses a viewer on `/admin/leads`, `/admin/teamwork/reports`, `/admin/admins`, `/admin/audit-log`, `/admin/jobs`, `/admin/integrations`, `/admin/backups`, `/admin/settings` (403 `INSUFFICIENT_ADMIN_ROLE`). Exceptions: a viewer in the sales team keeps Leads; a viewer in any team keeps Team reports. Follow-ups are left open (the support desk uses them) | none | test_admin_roles_finance_content.py | done |
| d | "Lost both" (O5) | `POST /admin/admins/{id}/reset-two-factor` {reason (10–500 chars), code (the acting owner's own current TOTP)}. Owners only, never yourself (409 `CANNOT_RESET_SELF`). The acting owner must have 2FA on (`STEP_UP_REQUIRED`) and give a valid code (`STEP_UP_INVALID`). The target's 2FA is turned off, and all their sessions and trusted computers end. `totp_reset_at` blocks every admin route (`TWO_FACTOR_REQUIRED`) until they set up 2FA again; `/admin/ops/me` shows `two_factor.blocked: true`. Audit entry `admin.two_factor_reset` records the reason | `admin_security_dates` | test_admin_lost_both.py | done |
| e | Admin forgot-password | `POST /admin/password/forgot` {email}: always 202 `{sent, minutes: 30}`. The lookup, the link and the email all run in a job, so neither the reply nor its timing shows whether the address is an admin's. Link `{PUBLIC_ADMIN_URL}/reset-password?token=`. The token is signed over the account and its current password stamp; only its hash is stored. It works once, for 30 minutes; at most 3 links an hour; earlier links are revoked. `GET /admin/password/reset/check?token` → {valid, expires_at} or 410 `LINK_INVALID`. `POST /admin/password/reset` {token, password} ends sessions and trusted computers and is audit-logged. 2FA is still asked at sign-in | `admin_password_resets` | test_admin_password_reset.py | done |
| f | Invite names | `GET /admin/invites/check` gains `invited_by_name`; `POST /admin/invites/accept` takes an optional `full_name` (the invite already took `full_name`) | none | test_admin_password_reset.py | done |
| g | My security dates | `two_factor_enabled_at`, `password_changed_at` on `GET /auth/security/overview` (top level; also `two_factor.two_factor_enabled_at`) and on `GET /auth/2fa`. A DB trigger keeps them on every write path. Accounts that existed before have null dates until the next change | `admin_security_dates` | test_admin_lost_both.py | done |
| h | Joined-since filter | `/user/admin/list` and `/user/admin/export` take `joined_since` (ISO). The query is an index range on ix_users_created_id | none | test_admin_people_counts.py | done |
| i | One call for the list counts (D17) | `GET /user/admin/counts` → {all, suspended, clubs, admins, app_users, guests, joined_this_week, joined_since, generated_at}. One count-FILTER pass, kept 60 s | none | test_admin_people_counts.py | done |

## Migrations

Chain after `scale_my_certificates_ix`: `admin_roles_finance_content` → `admin_trusted_devices` → `volunteers_confirmed_at` → `admin_security_dates` → `admin_password_resets` (head, single head).

None rewrite a big table. New columns are nullable with no default, so only the catalogue changes (lock_timeout 3 s). Two tables are new and empty. One BEFORE INSERT/UPDATE OF password, totp_enabled trigger on users. No index on an existing big table, so nothing needed CONCURRENTLY. Every downgrade is written.

**Proven on a scratch DB (local Postgres, 2026-12-08):**
1. `alembic upgrade scale_my_certificates_ix` from empty, then seeded admins (owner, support, viewer, one left to the default) and an app user.
2. `upgrade head`: every admin kept their exact role, 0 admins with a NULL role, `admin_role` nullable with no default, enum `{viewer,support,owner,finance,content}`.
3. Trigger checked: an update stamps `password_changed_at`/`totp_enabled_at`, and an insert stamps `password_changed_at`.
4. `downgrade scale_my_certificates_ix`: finance→viewer, content→support, NULL→owner; NOT NULL + default restored; enum rebuilt; trigger and tables gone.
5. `upgrade head` again: clean.
6. Autogenerate compare: 70 diffs, the same older ones as batch 1, none touching batch 2.

Scratch DB dropped. Not run against any real database. Deploy needs `migrate=true`.

### Role migration: lockout safety

1. Adds `finance`, `content` to the `adminroles` type (autocommit block).
2. Gives every admin with a NULL role an explicit `owner`, the access they had before. On prod this should touch 0 rows (the column was NOT NULL, default owner): every current admin keeps the role they have now.
3. Only then makes the column nullable with no default.

After deploy, a new admin is role-less only if made outside the invite flow (a script or SQL). Downgrade maps finance→viewer, content→support, NULL→owner.

## Frontend notes

- Admin `roles.ts` differs from the server map. The server is the authority: finance = view, manage_money, handle_disputes, see_internal (no export_data); content = view, moderate, manage_content, see_internal (it does moderate: flagged content, announcements).
- A viewer now gets 403 on `/admin/admins`. X1's "Ask an owner — names" needs those names from somewhere else for a viewer (or from the 403 copy).
- Admin forgot-password page: `/reset-password?token=` (check, then reset). A0.5's "Send link" posts to `/admin/password/forgot`.
- Clubs: `hint` on list rows, the new attention fields, and summary `volunteers`/`reminder` (null = draw nothing).

## Notes / risks

- Trusted cookie is SameSite=Strict on path /api/v1/auth. If the admin portal signs in through a server-side proxy (BFF), the proxy must pass Set-Cookie and Cookie through on /auth/token.
- Trust skips the code step only after the password (or Google) passes for that same account. A password or two-factor change by any code path ends it: a keyed stamp of the credentials is checked at each use.
- test_security.py fails 4 of 5 on this branch before batch 2 too (an asyncpg "different loop" error in the test setup). Not touched.
- Viewer Sales/System rule is a path-prefix list in app/core/auth/permissions.py (SALES_PREFIXES, SYSTEM_PREFIXES): a new System route under another prefix needs adding there.
- Forgot-password: the 3-an-hour cap and the job make it quiet but not free. `/forgot` is limited to 5/minute per address.
- "Lost both" trusts the acting owner's judgement (reason + their own TOTP). Nothing checks how the owner verified the person; the reason text is the record.
- test_backups.py (4) and test_security.py (4) fail the same way before and after this batch: a test-setup "different loop" error.
- Run order after deploy: none needed beyond `migrate=true` (no backfill).
