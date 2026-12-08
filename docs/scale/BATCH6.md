# Batch 6: publish time, reschedule mail, admin gaps, review/guest-list extras, club teams

Branch `feat/scale-clubs-v2`, after batch 5 (BATCH5.md, head `da2a7b52`, migration `b5_reschedule`). Admin gaps are the D/G/N rows of the admin redesign's PARITY.md (moa_web_wt/admin-redesign docs/admin-redesign/PARITY.md). Same rules: backward compatible (new fields optional, new query params default to the old behaviour), indexes CONCURRENTLY, foreign keys NOT VALID then validated, keyset paging and an index behind every new list or search, targeted pytest only, a commit per item. Nothing pushed or deployed.

Owner decisions applied: "Ask an owner" stays tied to support cases; the manual badge reason is required. **Payout items D18 / D20 were skipped.** Clubs collect into their own Razorpay, so there are no platform payouts. PARITY.md drops those tiles as an approved difference.

| # | Change | Endpoints / fields | Migration | Tests | Status |
|---|---|---|---|---|---|
| A1 | Publish time on events | `events.published_at` is set by a trigger (`trg_events_published_at`) the first time an event leaves draft. Old rows are backfilled from `created_at` in batches of 5,000. Event cards (`/discover/events`, rails, club pages) gain `published_at`, which falls back to `created_at`. `sort=newest` orders by `published_at, id`, in both SQL and Meilisearch (DOC_VERSION 2, so the index is rebuilt). Event alerts (search and club_next) and the Following feed key on it, so a draft that is published today counts as new today. | `b6_published_at`: adds the column and trigger, backfills, builds `ix_events_club_published` and `ix_events_shown_published` CONCURRENTLY, then drops `ix_events_club_created` | test_following_feed (+ draft published today), test_discover_bounds, test_event_page | done |
| A2 | Mail confirmed guests when an event moves | `/events/update` queues the job `events.reschedule_mail` (NORMAL priority, concurrency 1) when `note_reschedule` reports a move. It is deduped per event and new start, and sent once per change through the existing message queue to the CONFIRMED audience, with `client_ref` = uuid5(event, start). It is skipped if the event has moved again, is gone, is a draft or cancelled, or has started. | none | test_batch5_event_page::test_confirmed_guests_are_mailed_once_per_move | done |
| A3 | Duplicate copies the FAQ | `POST` duplicate → the reply's `copied.faq` count | none | test_club_branding, FAQ test | done |
| B GM1 | Games overview: server paging + search | `GET /admin/games/overview` gains `q` (words of 3+ letters; 422 QUERY_TOO_SHORT otherwise), `limit` (1–100) and `after`. The keyset is (event_datetime desc, id desc). The reply adds `q`, `limit` and `next_cursor`. `totals` are computed in SQL over the whole range. With no paging params the reply is unpaged, as before. | none | test_games_access | done |
| B MS1 | Payout statement: server paging + find | `GET /admin/payouts/clubs/{club_id}` gains `limit` (default and max 500), `after` (cursor `payout-statement`) and `q` (an exact `pay_…` id, or words from the event name matched on `events.search_text`). `payments_total` covers the whole filtered period. Adds `payments_next_cursor`. | none | test_admin_ops_payouts | done |
| C N3/N4 (+D9, D10, D35) | Thread → case/lead, lead ↔ org | `POST /admin/mail/threads/{id}/to-lead` (support team; makes the case, then the lead; audited). `GET /admin/mail/threads/{id}/lead-match` finds existing leads by contact email, then by domain. Lead `linked.organisations` matches orgs by name trigram or domain, with `via` saying which. WhatsApp inbox `?opted_out=true` is the "Wrote STOP" tab; each conversation gains `opted_out_at` and `window_expires_at`. | `b6_wa_stop_ix` | test_batch6_admin | done |
| C D1 | Today's money split | `/admin/overview` `today.collected_split {tickets, store, plans, credit_packs}` | none | test_batch6_admin | done |
| C D21 | Admin last active + 2FA due | `GET /admin/admins` rows gain `last_active_at`, `two_factor_due_by` and `two_factor_blocked` | none | test_batch6_admin | done |
| C D31 | Blocked addresses | `GET /admin/mail/suppressions` rows gain `provider_message`; `reason=domain` works; the address search is indexed | `b6_suppressions_trgm` (trigram index on email, CONCURRENTLY) | test_batch6_admin | done |
| C D11 | Club told about reports; club's action shown | When a report is made, the club gets a `content_reported` alert (once per target). When the club's moderators remove a comment or post, the report records it. `ReportOut` gains `club_told_at`, `club_action`, `club_action_at` and `club_action_by`. | `b6_report_club_side` (4 columns; FK NOT VALID → VALIDATE) | test_reports | done |
| C D12 | Club application "why" + team | The create-club form gains `application_reason` (≤1000) and `team_emails` (≤10). Admin checks gain `application {why, team}`. | `b6_club_application` | test_batch6_admin | done |
| C D15 | Sign-ups per day, refunds this week | `GET /events/admin/{event_id}/signups-by-day?days=1..180` (India days) and `GET /events/admin/refunds-this-week` (cached 60 s) | `b6_refund_created_ix` (2 indexes CONCURRENTLY) | test_batch6_admin | done |
| C D16 | Org students | `GET /orgs/admin/{id}/analytics` gains `students`, `students_with_college_email` and `college_domain` | none | test_batch6_admin | done |
| C D23 | Trash: deleted by | `GET /admin/trash/deleted-by?kind=club\|event\|org&ids=…` → `deleted_by` and `deleted_at`, read from the audit log. `removed_for_good_at` is always null because nothing purges on a timer. | none | test_batch6_admin | done |
| C D24 | Backups: nightly status, pins | `GET /admin/backups` gains `nightly {state: ok\|failed\|late\|never, last_run_at, last_ok_at, size_bytes, last_ok_size_bytes, error}`, written by scripts/backup.py after each run to `BACKUP_DIR/.last-nightly.json`. "late" means no good run in 26 h. Items gain `pinned`. `POST`/`DELETE /admin/backups/{name}/pin` pins and unpins (audited). A pinned dump is skipped by the nightly prune, and `DELETE` refuses it (409 BACKUP_PINNED). **Bug fix:** create, download and delete passed a removed `target=` argument to `audit.record`, so all three failed with a TypeError after the work was done. | none | test_backups | done |
| C D26 | Topic followers; old topic address | `GET /interests/admin/topic-followers` (ContentAuth) → `[{topic_id, followers}]`, counting distinct people with any live interest in the topic. Changing a topic's slug now keeps the old one: `slug_aliases` gains kind `topic`. `GET /interests/topics/{old}` returns the topic with its new slug; `discover ?topic=` and search also accept the old slug. | `b6_topic_alias` (check constraint swapped NOT VALID → VALIDATE) | test_topics_api | done |
| C D27 | Badges: recent counts, reason | `GET /badges/admin` rows gain `given_last_7_days` and `given_last_30_days`. A manual award needs `reason` (422 REASON_REQUIRED). `/badges/me` items show `reason` to the holder; public lists do not. | none | test_badge_admin | done |
| C D29 | Speaker reach + rating | `GET /admin/speakers/{id}` gains `people_reached` (distinct people checked in at their talks' events), `rating` (average rating of those events; there are no per-talk ratings) and `ratings_count`. Each talk gains `people_reached`. | none | test_speakers | done |
| C D33 | Saved-reply usage | `GET /admin/support/saved-replies` items gain `used_this_month` (India month) and `used_total` | `b6_saved_reply_ix` (CONCURRENTLY) | test_support_desk | done |
| C D35, G16 | — | D35 ships with N3/N4 above. G16 (avatar hide, order and usage) already shipped in batch 3. | — | — | already there |
| D | Old failing tests | Job priorities declared (6 newer handlers + `events.reschedule_mail`); 11 older co-host routes classified; the push lock is declared in `lock_keys`. Viewer and Support are refused Sales/System, as the owner decided on 8 Dec, so the tests now read as roles that have access, and the refusals are asserted. Sync tests placed before async ones were made async (session-loop fix). No security assertion was weakened. | none | test_jobs, test_cohost_routes, test_lock_keys, test_admin_ops_settings, test_support_desk, test_cov_notifications, test_security, test_backups, test_auth_hardening, test_permission_hardening, test_leads | done |
| E1 | Review: decided, not sent | `GET /events/registration/{id}/requests?decided=any\|approve\|decline`: pending requests with a decision kept, walked on `ix_registration_requests_unsent`. `decline` covers both kinds of decline. `counts.unsent_by_outcome {confirmed, declined, declined_quietly}`. | none | test_approvals | done |
| E2 | Private team note (G71) | `PUT /events/registration/{id}/requests/{request_id}/note {note ≤1000}`; empty clears it. Review items gain `team_note`, `team_note_at` and `team_note_by_name`. The note never appears on the guest's status page and is never sent. Each change is audited as `registration_request.team_note`, with before and after. Door staff cannot write it (policy). Classified ALLOW for co-hosts. | `b6_review_team_note` | test_approvals | done |
| E3 | Registration source line | The register body gains `utm {source, medium, campaign, content}` (each ≤80). Tags are stored only when no tracking link matched, and are copied from the request to the registration on confirm. Guest list (`/registration/{id}/list`) and Review items gain `source`: the link's name and tags, else the UTM tags, else "Walk-up at the door", else null. | `b6_registration_utm` (json on both tables) | test_tracking_links, test_approvals | done |
| E4 | Walk-ups + message outcomes | `/registration/{id}/counts` gains `walk_ups`; `/registration/{id}/list?walk_up=true\|false`. The new `walk_up` flag is set by the door's walk-up form; older walk-ups are still found by their placeholder address. The event message list (`GET /events/{id}/messages`) items gain `deliveredCount` (delivered or read) and `bouncedCount` (bounced or complained). | `b6_walk_up` (boolean, constant default) | test_checkins, test_emails | done |
| E5 | Short link (O25) | `GET /e/{slug}` on the API host (beside `/l/{code}`) → **301** to `{PUBLIC_SITE_URL}/events/{slug}`. An old slug follows its alias; an unknown slug gets a 302 to the page as given. `/events/info` gains `short_url`. | none | test_tracking_links | done |
| E6 | Named teams in a club (O26) | `GET /clubs/access/teams?q&limit≤100&after` (keyset by lower(name), id; everyone at the club) → `{items:[{id, name, members, has_owner}], next}`. `POST /clubs/access/teams {name}` (201; TEAM_NAME_TAKEN, case ignored; at most 50 teams), `PATCH /clubs/access/teams/{id}`, and `DELETE /clubs/access/teams/{id}` (members are left on no team). `PUT /clubs/access/teams/assign {member_id\|null = owner, team_id\|null}` (one team per person, owner included). Writes are for owners and admins (`policy._TEAMS`). Access list rows gain `team_id` and `team_name`, plus `owner_team`. `/clubs/access/me` gains `team_name` and `role_line` ("Owner · Core team"). Teams carry no permissions. | `b6_club_teams` (new table; member FK NOT VALID → VALIDATE; index CONCURRENTLY) | test_club_access | done |
| + | Paid self-cancel on /events/info | `paid_self_cancel` and `paid_self_cancel_until` (null unless the switch is on) | none | test_ticket_self_cancel | done |

## Migrations

Chain after `b5_reschedule`: `b6_published_at` → `b6_wa_stop_ix` → `b6_suppressions_trgm` → `b6_report_club_side` → `b6_club_application` → `b6_refund_created_ix` → `b6_topic_alias` → `b6_saved_reply_ix` → `b6_review_team_note` → `b6_registration_utm` → `b6_walk_up` → `b6_club_teams` (head).

**Proven on a scratch DB (local Postgres, 8 Dec).** On a fresh `moa_b6_chain`, ran `upgrade b5_reschedule` from empty, then `upgrade head` (12 steps), `downgrade b5_reschedule`, and `upgrade head` again. Results:
- No errors.
- 0 indexes with `indisvalid = false`; 0 constraints with `convalidated = false`.
- The 10 new indexes and 3 new or swapped constraints are all valid.
- `ix_events_club_created` is gone and `trg_events_published_at` is present.

EXPLAIN with seqscan off shows these index scans:
- `ix_events_club_published` and `ix_events_shown_published`: index-only, backward.
- `ix_support_messages_saved_reply`
- `uq_club_teams_club_name`: the teams keyset.
- `ix_club_members_team`
- `ix_club_refunds_created`
- `ix_registration_requests_unsent`: the E1 split.

The scratch DB and the test DB were dropped afterwards.

Lock notes:
- Every ALTER runs under `SET LOCAL lock_timeout = '3s'`.
- Column adds are nullable or use a constant default, so they change only the catalogue.
- The `published_at` backfill updates in batches of 5,000 ids.
- `club_teams` is a new, empty table, so its indexes are created together with it.

## Frontend notes

- **Website**
  - Event page and list: show `published_at` where it says "new" or "just announced". `sort=newest` now means newest published.
  - Topic pages: when `GET /interests/topics/{slug}` returns a different `slug`, redirect (308) to `/topics/{new}`.
  - Register form: send `utm` from the page's `utm_*` query params, alongside `ref`.
  - O25: share buttons may use `short_url`. Optionally add a site-side `/e/[slug]` → `/events/[slug]` redirect, so short links work on the site's own domain; the API one works now.
- **Club dashboard**
  - Review list: a "Decided, not sent" filter (`decided=any`) and three counts from `counts.unsent_by_outcome`.
  - Each Review row: a team note box (`PUT …/note`) and a source line (`source`).
  - Guest list: a "Walk-ups" chip (`counts.walk_ups`, `?walk_up=true`) and a source line per guest.
  - Messages list: "delivered · bounced" from `deliveredCount` and `bouncedCount`.
  - Settings → Team: a Teams section (list, add, rename, delete, assign). Under the signed-in name, show `me.role_line`.
- **Admin**
  - Lead page "Already an organisation" uses `linked.organisations`. A mail thread offers "Make a lead" (`to-lead`) and "Already a lead" (`lead-match`).
  - WhatsApp "Wrote STOP" tab: `opted_out=true`.
  - Overview money split: `collected_split`.
  - Admins list: last active and 2FA due.
  - Suppressions: provider message and domain filter.
  - Report rows: club told / club action.
  - Club application: why + team.
  - Event page charts: `signups-by-day` and `refunds-this-week`.
  - Org page: students.
  - Trash: deleted by (`deleted-by`).
  - Backups: nightly card, plus pin/unpin. A delete of a pinned dump returns 409.
  - Topics: followers per topic (`topic-followers`), and an old address that keeps working.
  - Badges: 7/30-day counts; "Why" is required when giving a badge by hand.
  - Speaker page: people reached and rating.
  - Team settings: saved-reply usage.
  - Games overview and payout statement: pass `limit` / `after` / `q` to page on the server.
- **App**
  - The ticket sheet reads `paid_self_cancel` and `paid_self_cancel_until` from `/events/info`.
  - `/badges/me` items carry `reason`.
  - Following feed order is unchanged in shape; it is now by publish time.

## Notes / risks

- Meilisearch DOC_VERSION 2 rebuilds the events index on the next deploy, so search sorting by newest is incomplete until that finishes.
- The reschedule mail goes to confirmed guests only, not to pending requests or the waitlist. Moves made by MCP or partner edits do not trigger it (same limit as batch 5's `rescheduled`).
- `support.ask_owner_mail` stays at NORMAL priority; it is declared in test_jobs.
- The backup audit bug (D24) means taking, downloading or deleting a snapshot from the admin has been failing on prod after the dump or delete itself was done. The file side worked; the API answered 500. Fixed here.
- The nightly status needs the new scripts/backup.py on the box. It reads "never" until the first run with this version.
- D26 aliases cover topics renamed from now on; renames made before this deploy have no alias.
- D27: a client that awards a badge by hand without `reason` now gets 422 (owner decision). The admin form must send it.
- D29 "rating" is the events' average rating, not a per-speaker rating (none is collected).
- E1: there is no "waitlisted" decision in decide-then-send. An approve on a full type holds a place when it is sent, so the split is confirmed / declined / declined quietly.
- E3: only new registrations carry `utm`. Older rows show a source only when they had a tracking link, or were walk-ups.
- E4: walk-ups made before this deploy with a real email address are not marked as walk-ups; only the placeholder-address ones are found.
- E5: the 301 is cached by browsers for 1 h (`max-age=3600`). An event whose slug changes later still resolves through the alias.
- E6: `role_line` uses the role's label from `policy.ROLE_INFO`. Teams are labels only; nothing checks them for permissions.
- Not run: the full suite (about 1 hour). Targeted suites for every touched area are green, including test_approvals, test_cohost_routes and test_permission_hardening (880), test_club_access, test_tracking_links, test_emails, test_checkins, test_support_desk, test_speakers, test_badge_admin, test_topics_api and test_backups.
- Nothing pushed or deployed.
