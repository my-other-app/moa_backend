# Batch 23 — app, admin and website asks

Branch feat/scale-clubs-v2. Migration head **b23_saved_searches** (after b22_admin_asks).

## Done

### App
- **`is_following` on /discover/clubs cards.** Signed in: true/false, from one batched read per page. Signed out: null.
- **Several topics on /discover/events.** Use `topic=a,b` or repeat `topic=a&topic=b`, up to 8. They are ORed, and a single value works as before. A comma list is answered by Postgres, not the search engine.
- **Saved-search alerts** (`app/api/saved_searches`, table `saved_searches`):
  - `GET /saved-searches` lists the signed-in user's saved searches.
  - `POST /saved-searches` takes `{q?, topics?: [slug], interest?, category?, when?, price?, type?, lat?, lng?, radius_km? (≤100, default 25), place?}`.
    - It needs a topic, an interest or a place: lat/lng. Otherwise it returns 422 TOPIC_OR_PLACE_REQUIRED, or UNKNOWN_TOPIC / UNKNOWN_INTEREST.
    - Each user can keep at most 10. The 11th returns 409 TOO_MANY_SAVED_SEARCHES.
    - Rate limit: 30 per hour.
  - `DELETE /saved-searches/{id}` returns 204, or 404 SAVED_SEARCH_NOT_FOUND.
  - **Matching:**
    - When a public event is published (created published, draft→published, or through MCP), the job `saved_searches.match` runs, deduped per event.
    - Candidates come from an index: a GIN index on the topics, plus a lat band on the place. The remaining filters are checked in memory.
    - Each search is claimed with `UPDATE … RETURNING`, so it alerts at most once per search per day.
    - An alert is one push plus one inbox item of type `saved_search`, and the job is idempotent.

### Website check: online reminder
Built in batch 18 (`app/api/events/online_reminder.py`, LEAD = 1 hour).
- The email's button goes to the guest's ticket page (`{{join_page_url}}`). It does not include the raw joining URL, because GET /events/tickets/{id}/join only opens 15 minutes before the start. The email says this.
- If the owner wants the raw link inside the email, the link would have to be handed out 60 minutes early. That needs an owner decision.

## Not built yet (left for the next pass)

### Admin
- Speakers: speaker `pronoun` and `talks_this_term`, and `claimed_email` on duplicates.
- Avatars:
  - `?include_hidden=true`;
  - per avatar: `hidden`, `users_count`, `created_at`, `sort_order`;
  - list level: `people_using`, `profiles_total`;
  - POST /user/avatar/{id}/hide, /user/avatar/{id}/unhide, /user/avatar/reorder {ids}.
- Push summary: `checked_at`, `turned_off_month`.
- Delivery health: `endpoints_total`, `templates_rejected`, and `last_error` on each failing webhook.
- Sent notifications: `q` and `reported` filters, plus `summary` {clubs, reached, reached_change_pct, opened_median_pct, clubs_at_limit, limit_per_day}.

### Website
- Cancel preview: `ticket_label` and `refund.method`.
- Application: `answers_url`, plus a route for the applicant to edit a pending application's answers (signed in, or the email link's `s`).

### Batch 24
- Referrals: the contract is in docs/scale/BATCH24_REFERRALS.md. Not implemented yet.

## Owner questions
- Saved searches need a topic, an interest or a place. Should a text-only (`q`) search be allowed? It can't be matched from an index.
- Should the online reminder include the raw joining link, which would make it open 60 minutes early?
- Payouts: no minimum (decided). `record_over` stays null and nothing changed.
