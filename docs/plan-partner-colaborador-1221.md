# Plan: partner desk build 1, the colaborador guest area (R-PD1 to R-PD3, R-PD12 to R-PD14)

Spec: `specs/erp/partner/spec.md`; mock-ups `docs/mockups-partner-desk.md` (owner approved 2026-12-21). Slice 1 of 3:
the area, the companies and their addresses, the operations (assigned by the owner), the partner menu (PD-010,
PD-011), the scope guard, the read-only catalog. Quotation start, markup, approval and mail are slices 2 and 3.
The module `partner` ships off. Every name, address and number in code and tests is invented.

Brief vs spec: the brief says "grant and invite", the spec (R-PD1, test table) says `colaborador` is never in
`INVITE_AREAS` and an invite is "not offered". The spec wins: this slice has no invite and no `k_invites` change; a
collaborator is given by the owner in Permisos. Migration number: PR #663 holds `0083`; if it merges first, rename to
`0084` and rechain before the PR.

Rules for every step: failing test first; tests carry the requirement ID at the start of the docstring; own tests plus
ruff, mypy and lint-imports, never the full suite locally; no real RUC, name or address.

## Step 1: Migration, tables and area checks `[worker]`

Files: `migrations/versions/0083_partner.py`, `tests/integration/test_partner_schema.py`.

Plain SQL through `op.execute`, expand only. Create `partner_companies(id, name, active)`,
`partner_emails(company_id, address)` (address unique, stored lower case), `partner_operations(id, number, company_id,
customer_id, thread_id null, folder_id null, closed)` with `number` `OP-YYYY-NNN` made by the database (a sequence per
year or a counter table; two inserts never share a number). Add `people.partner_company_id` (null) and
`sales_quotes.operation_id` (null, foreign key). Widen `k_grants_area_check` (not the invites check) to
accept `colaborador`, as `0042_exports.py` `_set_area_checks` did (read the latest lists first: grep
`k_grants_area_check` in `migrations/versions`; downgrade deletes rows of that area first).
Tests (model `test_schema.py::test_contenedor_is_accepted_as_an_area`): a `colaborador` grant inserts; two
operations get OP-YYYY-001 and OP-YYYY-002; an address is unique ignoring case; a quotation row can carry an
`operation_id`.
Test: `uv run pytest -q tests/integration/test_partner_schema.py`.

## Step 2: The area in the registry `[worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/access.py`, `tests/unit/test_kernel_registry.py`,
`tests/unit/test_kernel_access.py`.

Add `"colaborador"` to `AREAS`, a `PARTNER_AREA` constant, `GUEST_AREAS`, `AREA_TITLES["colaborador"] = "Colaborador"`.
It is never in `COVER_AREAS` (derived) and never in `INVITE_AREAS` (remove it from the derived tuple: R-PD1, an
invite is not offered). `areas_for` leaves `colaborador` out for the
owner and config admins (unlike `contenedor`): the owner and admins never hold it. `may_revoke` unaffected.
Tests (R-PD1, model `test_contenedor_is_given_like_receipts_but_never_covered`): in `GUEST_AREAS`, not in
`COVER_AREAS` or `INVITE_AREAS`; `areas_for("owner")` and `areas_for("admin")` lack it; a plain person's grants keep it.
Test: `uv run pytest -q tests/unit/test_kernel_registry.py tests/unit/test_kernel_access.py`.

## Step 3: Partner store and scope guard `[worker]`

Files: `src/invoicebot/modules/partner/__init__.py`, `ids.py`, `store.py`, `tests/integration/test_partner_store.py`.

`ids.py`: `NAME = "partner"`, `AREA = "colaborador"`, `COMMAND`, `PREFIX`. `store.py`, functions on the caller's
connection, no commit, time from `now()`: `create_company`, `rename_company`, `deactivate_company`, `add_email`
(takes a `taken_elsewhere: Callable[[conn, str], Awaitable[bool]]` passed in by the caller, DIP; the composition in
step 6 builds it from the customer-card emails and `exports.forwarder_emails`; `add_email` itself refuses an address on
another company and returns a reason, never raises for that), `remove_email`, `company_of(profile_id)` (None when the person or
company is deactivated: R-PD12), `set_person_company`, `create_operation(company_id, customer_id)` (returns the
number), `operations_of(company_id, limit, offset)`, `operation_in_company(operation_id, company_id)`,
`quote_in_company(quote_id, company_id)` (true only when the quote's `operation_id` belongs to the company).
Tests (R-PD1, R-PD2, R-PD12, real Postgres): a duplicate address is refused for another company, and for an address the injected checker says is taken; a person of a deactivated company has no company; company A cannot see company B's operation or
quotation (`operation_in_company`, `quote_in_company` false); `operations_of` lists only the company's, newest first.
Test: `uv run pytest -q tests/integration/test_partner_store.py`.

## Step 4: Read-only catalog for the area `[inline: capability map across catalog and kernel]`

Files: `src/invoicebot/modules/catalog/api.py` (its capability map), `tests/integration/test_catalog_api_partner.py`.

The catalog `require(areas, ...)` has no path for a new area. Give `colaborador` the read capabilities
`view_products` and `view_prices` (cost prices included, R-PD3) and nothing that writes. Test (R-PD3, model
`test_catalog_api_exports.py`): with `{"colaborador"}` `search`, `get_product`, `latest_prices`, `cost_prices`
answer; every write function raises `CatalogDenied`.
Test: `uv run pytest -q tests/integration/test_catalog_api_partner.py`.

## Step 5: The kernel opens a desk for a guest area `[inline: kernel front door]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/front_door.py`,
`tests/integration/test_kernel_partner_desk.py`, existing `tests/integration/test_kernel_contenedor.py` (unchanged).

Today `GuestAccess` lets a guest press named buttons only: `front_door.py` drops `GUEST_AREAS` from the menu, a typed
command is answered as no area, and `contenedor` has no desk. Extend `GuestAccess` with an optional `desk: bool`
(default false, `contenedor` unchanged): a module whose guest area has a desk gets its command and menu entry for a
person holding that area (the area check of `_open` accepts the area for the desk's own command), and a typed command
of any other module answers the module's own refusal text (PD-070 for `colaborador`, via a `refusal` text id on
`GuestAccess`). A person whose `may_press` is false (no active company) is answered as a person with no area
(K-006). `test_kernel_contenedor.py` must pass without edits.
Tests (R-PD3, R-PD12): holder sees the desk command; any other command answers the refusal id; no active company
answers K-006; `contenedor` holders still get no command and no list.
Test: `uv run pytest -q tests/integration/test_kernel_partner_desk.py tests/integration/test_kernel_contenedor.py tests/unit/test_kernel_registry.py`.

## Step 6: Texts, screens and the module `[inline: user-facing copy and module composition]`

Files: `src/invoicebot/modules/partner/texts_es.py`, `screens.py`, `module.py`, `src/invoicebot/modules/__init__.py`,
`config/erp.example.yaml`.

`Catalog("PD-", ...)` with PD-001 (area label), PD-010, PD-011, PD-012 (catalog list, read-only, five per page, with
Volver), PD-070 (the exact text of the mock-up), PD-090 (companies) and the buttons they name; texts verbatim from the
mock-ups. `screens.py`: `ScreenTable` with `menu` (PD-010: Operaciones and Catálogo only; the quotation buttons come
in slices 2 and 3), `operations` (PD-011, five per page, Volver, own company only), `catalog` (PD-012 over the
step 4 read API), any other button or typed command answers PD-070. `module.py`: `build` raising `ModuleOff` when
`catalog` is off, `guest=GuestAccess(area, prefixes, text_ids, may_press)` where `may_press` is true only for a person
with an active company; register `partner.NAME: partner.build` in `AVAILABLE`; commented `partner` line in
`config/erp.example.yaml`; not in any default `enabled` list. Every foreign record press checks `operation_in_company`
first and answers PD-070.
The `.importlinter` contract for any import of `exports` or `catalog` goes in this step. Its own tests are step 7's;
step 7 is written first (failing), then this step makes them pass.

## Step 7: Screens and front-door tests, written before step 6's code `[worker]`

Files: `tests/integration/test_partner_screens.py`, `tests/integration/test_partner_front_door.py`.

Cases listed with their IDs (R-PD2, R-PD3, R-PD12; model `test_kernel_contenedor.py`): a collaborator's menu shows
PD-010 with Operaciones and Catálogo and no bank, settings or inbox entry; Operaciones lists only the own company's
operations; a stale button naming another company's operation answers PD-070 and shows nothing; a typed
`/admin`-style command answers PD-070; the catalog list shows cost prices and offers no add or edit; a person
whose company is deactivated is answered as a person with no area (K-006) on the next tap; the owner and a config admin
never see the partner menu.
Test: `uv run pytest -q tests/integration/test_partner_screens.py tests/integration/test_partner_front_door.py`.

## Step 8: Permisos, give and combine `[inline: admin copy and refusal rules]`

Files: `src/invoicebot/modules/admin/handler.py`, `texts_es.py`, `tests/integration/test_admin_partner.py`.

In `_change` (giving): `colaborador` needs a company (the owner picks one from the active
companies, PD-090 list), is refused for the owner and config admins, is refused combined with any other area in
either direction, and a collaborator cannot give it (the area is not among the areas a non-owner may grant). No invite
(the invite list lacks it, step 2).
Removing it (`Quitar colaborador`, PD-080) leaves drafts and pending approvals in place and clears
`people.partner_company_id`. Audit row on give and remove (existing `history.record`). New AD- texts in the admin
catalog.
Test: `uv run pytest -q tests/integration/test_admin_partner.py`.

## Step 9: Companies from Permisos and owner assigns an operation `[inline: owner screens and copy]`

Files: `src/invoicebot/modules/partner/screens_owner.py`, `texts_es.py`, `tests/integration/test_partner_owner.py`.

R-PD14: PD-090 screen for the owner only: create, rename, add or remove an address (refusals of step 3 shown),
deactivate (ends access at once). R-PD2: `Asignar operación` for the owner: pick company, then customer, then the number
from the database is shown. Owner-only: a collaborator pressing any of these answers PD-070.
Test: `uv run pytest -q tests/integration/test_partner_owner.py`.

## Step 10: Gates and finish `[inline: review and PR]`

`uv run ruff check src tests scripts migrations && uv run ruff format --check src tests scripts migrations`,
`uv run mypy src && uv run lint-imports` (add an import contract in `.importlinter` if `partner` reads `exports`
or `catalog`, as the layering of the other modules does). Then `py-code-reviewer` (Opus) and, as the area gates
every read of another company's data, `py-security-auditor` on the whole diff; PR; merge on `pr-ready` 0. The
coordinator deploys.
