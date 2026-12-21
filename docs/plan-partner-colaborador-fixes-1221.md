# Plan: review fixes for the colaborador area (PR #664)

Fixes from the security audit and the code review of `docs/plan-partner-colaborador-1221.md`. Own tests plus ruff,
mypy, lint-imports only.

## Step 1: Operation numbers test survives a shared database `[worker]`

Files: `tests/integration/test_partner_schema.py`.

`test_two_operations_get_consecutive_numbers_for_the_year` asserts `-001` and `-002`, but the year counter row is
shared with other tests. Read the counter (`partner_operation_counters`, current year; no row means 0) inside the same
transaction before the inserts, and assert the two numbers are `last+1` and `last+2`, zero-padded to 3 digits.
Test: `uv run pytest -q tests/integration/test_partner_schema.py`.

## Step 2: Covers cannot combine with colaborador `[worker]`

Files: `src/invoicebot/modules/admin/handler.py`, `tests/integration/test_admin_partner.py`.

(a) `_holders` skips people whose own areas include `PARTNER_AREA` (use `await self._held(...)`), so a collaborator is
never offered as holder of a cover; `_pick_holder` already uses `_holders`. (b) `_refuse_partner_grant` also refuses
(`texts.PARTNER_HAS_AREAS`) when the person holds a cover now (`store.covers_of(ctx.conn, person.profile_id, ctx.now)`
non-empty). (c) `_give_partner` for a person who already holds colaborador: do not change the company; reply the card
with `PARTNER_ONLY_AREA` instead of AD-005.
Tests: a collaborator is not in the holder list; a person holding a cover is refused colaborador; giving colaborador
again to a collaborator keeps the company and shows PARTNER_ONLY_AREA.
Test: `uv run pytest -q tests/integration/test_admin_partner.py`.

## Step 3: Owner screens stop stale and repeated presses `[worker]`

Files: `src/invoicebot/modules/partner/screens_owner.py`, `tests/integration/test_partner_owner.py`.

(a) `customer`: act only when the focus is `STEP_SEARCH`, its `company_id` equals the button's company and the customer
id is a key of `state["customers"]`; otherwise `_refuse` and create nothing (a repeated press after the focus closed
creates no second operation). (b) `_show_card` of an inactive company shows only the addresses and the back button (no
add, remove, rename, assign, deactivate). (c) The remove-address button carries a short hash of the address
(`sha1(address)` first 10 hex chars) instead of the list index; `remove_email` removes the address whose hash matches
and shows the picker when none does.
Tests: second press of one customer button makes one operation; a customer not in the search results is refused;
an inactive company card has no assign button; removing by a stale button after the list changed removes nothing wrong.
Test: `uv run pytest -q tests/integration/test_partner_owner.py`.
