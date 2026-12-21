# Plan: second review fixes for the colaborador area (PR #664)

From the Opus code review and security audit of PR #664. Own tests plus ruff, mypy, lint-imports only. Left for a
follow-up (listed in the PR body): catalog SQL through `catalog.api`, unused `quote_in_company`, forwarder helper
shared with exports, paging of the company picker, PD-070 tests for bank/settings/inbox, migration docstring and
cross-module foreign keys, `view_suppliers` right, reactivating a company.

## Step 1: The owner's partner texts reach the owner and config admins `[worker]`

Files: `src/invoicebot/kernel/readers.py`, `tests/unit/test_kernel_readers_partner.py` (new).

`areas_for` takes `colaborador` from the owner and config admins, and `Reader` puts the `PD-` prefix under
`colaborador`, so `SendCheck` drops every owner-screen reply (PD-070, PD-090 to PD-114). Add these ids to
`ADMIN_ANSWERS` (`{"PD-070"} | {f"PD-{n:03d}" for n in range(90, 115)}`; ids with no text are harmless): a holder of
`admin` may read them.
Tests (`Reader('owner', areas_for('owner', frozenset()), True, {'PD-': 'colaborador'}, {}, {})`): `may_read('PD-090', [])`
and `may_read('PD-070', [])` are True; `may_read('PD-010', [])` (a desk text) is False for the owner; a reader holding
only `colaborador` may not read PD-090.
Test: `uv run pytest -q tests/unit/test_kernel_readers_partner.py tests/unit/test_kernel_access.py`.

## Step 2: Owner actions refuse a deactivated company `[worker]`

Files: `src/invoicebot/modules/partner/screens_owner.py`, `tests/integration/test_partner_owner.py`.

`_company_or_refuse` takes `active_only: bool = True`: when the company exists but is not active, close the focus and
`_refuse` as for a missing one. The card screen (the `company` press, line ~207) calls it with `active_only=False` so a
deactivated company still shows its card (addresses and back only). Every other caller keeps the default.
Tests: on a deactivated company a stale `assign`, `addemail`, `rename`, `deactivate`, `customer` press creates and
changes nothing and answers `PD-070`; its card still opens.
Test: `uv run pytest -q tests/integration/test_partner_owner.py`.

## Step 3: R-PD1 is checked again when the cover is stored `[worker]`

Files: `src/invoicebot/modules/admin/handler.py`, `tests/integration/test_admin_partner.py`.

In `_start_cover`, after `store.lock_active(...)`, if `PARTNER_AREA` is in `await store.own_areas(ctx.conn, holder)`
(or the covered person's) call `menu(ctx)` and return, so no cover is stored for a collaborator. In `_give_partner` and
the grant of any area (`_change`), take the target's row lock before the checks (use the existing lock helper in
`admin/store.py`, as `_start_cover` does with `lock_active`) so two admins cannot pass both checks.
Test: holder is picked, then given colaborador, then "Confirmar" is pressed: no cover row exists.
Test: `uv run pytest -q tests/integration/test_admin_partner.py`.
