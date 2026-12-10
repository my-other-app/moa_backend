# Batch 15: the "Needs approval" register card, and "Price includes taxes."

Branch `feat/scale-clubs-v2`, from 9f9b93b8 (head `b14_ticket_transfer`). Scope: the three lines of the event website's "Needs approval" register card (Figma), and a code check of the website's "Price includes taxes." line on paid tickets. Nothing was pushed or deployed, and prod was not touched.

## Items

| # | Item | Commit |
|---|------|--------|
| 1 | `decide_by`, `team_max` and `questions_count` on the public event payloads; `events.decide_by` set by the club | 6c3304fd |
| 2 | Tax check: checkout charges the listed price, nothing on top (no code change) | — |

### 1. The register card's lines (`app/api/events/register_card.py`)

| Field | Type | Card line | Where it comes from |
|---|---|---|---|
| `decide_by` | datetime (ISO) or null | "You'll hear by Mon 25 Jan" | New column `events.decide_by`, set by the club. Null when none is set. |
| `team_max` | int or null | "team of up to 4" | `competitions.team_max` while the event's competition is **enabled**; null with no competition or one switched off. |
| `questions_count` | int | "3 short questions" | Counted from `events.additional_details` (below). |

**Existing data looked at first**
- Team size: there is no team size on events or ticket types. The only one is `competitions.team_min/team_max` (the competitions add-on, where teams form from tickets). So `team_max` is that, and only while the competition is enabled.
- Questions: counted, not stored.
- Decide-by date: nothing existing fits (`reg_enddate` closes registration; it does not say when people hear back), so a new nullable column.

**The `questions_count` rule:** the questions an applicant sees when the form opens, with nothing answered. This uses the form's own visibility (`questions.visibility(form, {})`, the same algorithm as the dashboards, website and app). A question with `show_if` is hidden until its parent is answered a certain way, so it is never counted, and nor are its children. Every question without `show_if` counts, whatever its type and whether or not it is required. A form sent the wire way (`required_when_shown`) counts the same. No questions: 0.

**Where the fields go out**
- `GET /api/v1/events/info/{id}` (`EventDetailResponse`): the app, the website's register form, and the dashboards' edit form. All three fields.
- `GET /api/v1/discover/events/{ref}` (`PageEvent`, under `event`): the website's event page. All three fields; `decide_by` as an ISO string, like the page's other times.
- `POST /events/create` and `PUT /events/update/{id}` (`EventCreateUpdateResponse`): `decide_by` only, for the edit form.

The fields go out on every event, not only those with `requires_approval`; the card decides when to show them.

**Setting `decide_by`:** a form field `decide_by` (ISO datetime) on `POST /events/create` and `PUT /events/update/{id}`.
- Create: omitted means none.
- Update: omitted leaves it as it is (as the batch 5 venue fields); `clear_fields=decide_by` empties it.
- A naive datetime is read as IST, like every `TZAwareDateTime` column.
- Not validated against the event's date: a club may set it after registration closes or after the event, and an old form re-sent after the date has passed must still save.
- Not copied by "Duplicate event" (`duplicate.SETTINGS`): it is a date for one event.

**Cost:** `/events/info` and the discover page each gain one read by a unique key (`competitions.event_id`). The hot-read budget for a signed-in `/events/info` view goes from 24 to 25 statements. `questions_count` reads the row already loaded.

## Migration

| Migration | Revises | Does |
|---|---|---|
| `b15_event_decide_by` | `b14_ticket_transfer` | `ALTER TABLE events ADD COLUMN IF NOT EXISTS decide_by timestamptz` (nullable, no default), with `lock_timeout = 3s`. Down drops it. |

- New head: **`b15_event_decide_by`**.
- Nullable with no default: a catalogue change only, no rewrite and no backfill.
- Proved up/down/up on a scratch Postgres database (`moa_b15_scratch`), then dropped it:
  1. `alembic upgrade b14_ticket_transfer` from empty; seeded one event row.
  2. Up to `b15_event_decide_by`: the column is `timestamp with time zone`, nullable, no default; the seeded row has `decide_by IS NULL`; `pg_relation_filenode('events')` unchanged (19843637 before and after), so the table was not rewritten.
  3. Set a value, then down to `b14_ticket_transfer`: the column is gone, the row is kept, `alembic_version` is `b14_ticket_transfer`.
  4. Up to head again: the column is back, version `b15_event_decide_by`.
- `scripts/check_migrations.py`: no new findings (the 2 it lists are from earlier migrations).

## 2. "Price includes taxes." — what checkout charges

Checked in code: the buyer is charged exactly the listed ticket price (less any discount code), plus any store pieces they picked. No GST, convenience fee, platform fee or Razorpay fee is added on top. **Nothing was changed.**

The chain:
1. The listed price: `app/api/ticketing/types.py:42-53`. `price_of` is the event's `reg_fee` (one default type) or the type's own `price`. The public ticket picker sends exactly this (`app/api/ticketing/views.py:58-63`, `:140`, `:205`).
2. The quote: `app/api/ticketing/quote.py:46-48`. `amount = max(0, price - discount)`, nothing else. `Quote.apply` stores it as the registration's `actual_amount` (`quote.py:68`).
3. What is due: `app/api/payments/handlers.py:124-135`. `ticket_due = actual_amount - paid_amount`, plus `store_due` (the merch picks' total); `amount_to_pay = ticket_due + store_due`.
4. The Razorpay order: `app/api/payments/service.py:168` and `:177-182`. `order_data["amount"] = money.to_paise(amount)`, created at `:196`. No other line item. `money.to_paise` (`app/core/money.py:26-28`) is rupees x 100, rounded half up to the paisa.

Where fees and GST do appear, all on the club's side, never the buyer's:
- Razorpay's fee (GST included) is read back from the captured payment (`app/api/payments/service.py:420-424`). It is deducted from what the platform owes the club (`app/api/admin_ops/payouts.py:1-20`: `net = gross - fee - commission - refunded - chargeback`).
- The platform commission is a share of `gross - fee`, taken from the club's balance (`app/api/club_balance/service.py:122-128`). It is not added to the order.
- A paid self-cancel refunds the price less Razorpay's fee (estimated at 2% + GST, `FEE_ESTIMATE_BPS = 236`, `app/api/ticket_cancel/service.py:55-57`). That is on a refund, not at checkout.

Caveats (outside the code):
- Razorpay's "customer fee bearer" (convenience fee) is an account setting in the Razorpay dashboard. If it were on for the platform's or a club's own account, Razorpay's checkout would add its fee on top. Nothing in this code turns it on, and it can't be checked from here.
- The backend has no GST model for tickets. Whether a club's price really "includes taxes" (if the club must charge GST at all) is the club's matter. "Price includes taxes." is true only in the sense that nothing is added at checkout.

## Deploy notes
- Deploy with **`migrate=true`** (one nullable column). requirements.txt is unchanged.
- **Dashboards:** the event form needs a "Decide by" date field (`decide_by`, and `clear_fields=decide_by` to remove it).
- **Website:** the "Needs approval" card reads `event.decide_by`, `event.team_max` and `event.questions_count` from `/discover/events/{ref}` (and the same fields from `/events/info/{id}`).

## Tests run (targeted, one process at a time)
- New: `tests/test_batch15_register_card.py` (3 tests):
  - the counting rule (conditional and nested-conditional questions left out; the wire form counts the same);
  - `decide_by` set on create, shown on `/events/info` and the discover page, kept when omitted, moved, and cleared by `clear_fields`;
  - `team_max` null until the competition is enabled, then 4;
  - an event with no questions and no date sends 0 and nulls.
- Around it, in one run: `test_hot_reads.py`, `test_event_page.py`, `test_batch5_event_page.py`, `test_event_detail.py`, `test_discover.py`, `test_discover_bounds.py`, `test_conditional_questions.py`, `test_event_edit_fixes.py`, `test_etags.py`, `test_approvals.py`, `test_competitions.py`, `test_redact.py`, `test_topics_payloads.py`, `test_partner_api.py`, `test_cohost_routes.py`. 1175 passed and 2 failed. Both failures were expected, and both tests were updated:
  - `test_event_page.py::test_the_page_by_slug` pins the page's exact keys. The 3 new keys were added to `EVENT_KEYS`.
  - `test_hot_reads.py`: the statement budget for a signed-in `/events/info` view went from 24 to 25, for the one `competitions` read (`team_max`).
- Rerun after those updates, with the statement-count suites `test_discover_scale.py` and `test_discover_integrity.py` added: 81 passed.

## Open questions (owner)
- `team_max` comes only from an enabled competition. If the card means something else by "team registrations" (a group ticket, say), that does not exist yet and would need its own field.
- Should `decide_by` be refused when it is after the event starts? Left open; it is accepted as sent.
