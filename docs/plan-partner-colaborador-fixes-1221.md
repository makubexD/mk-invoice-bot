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
