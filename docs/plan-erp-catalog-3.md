# Plan: ERP phase E3a · erp-catalog, part 3: cleanup tools

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp2a/spec.md`. Parts 1 and 2: `docs/plan-erp-catalog.md`,
`docs/plan-erp-catalog-2.md` (merged, PRs #105 and #106).

The E3b first load brings in everything as it is today; people then clean it up from the chat. This part adds the tools
that cleanup needs and that are missing: edit and remove contacts and branches, show a hidden category, undo a merge,
and remove or split a name. It makes the rights checks uniform and adds the area `catalogo`, so that a person who is
not an admin can do the cleanup. It comes before E3b. Its one migration (Step 8) widens a CHECK.

## Owner decisions this plan rests on (2026-12-01)

- The first load keeps similar products apart (only exact keys join); a person merges later.
- Cleanup permissions exist before E3b. The clerk who cleans up is never an admin. Everything must work by the
  pre-prod check with real information.
- **Proposed in place of the Ver / Registrar / Limpiar ladder (awaiting the owner's OK):** one area, `catalogo`,
  titled "Catálogo", which is the Limpiar level. No named person needs Ver. Registrar stays `compras` and `ventas`
  (R-C18 gives them different sets, which one ladder cannot express) and reaches the screens in E5. `catalogo` holds
  every catalog action except the supplier's bank account. People and permissions stay `admin`. The catalog's
  headings change from "Admin" to "Catálogo". `catalogo` is granted only from "Permisos", never by an invite link,
  because the link works for whoever opens it. A cover ("a cargo") passes it on like any business area, and a cover
  for the owner or an admin passes it too.
- Hiding a category asks first, and a hidden one can be shown again.
- E3b reads the company Drive and also the company mailbox, and keeps suppliers it cannot verify.

## Not in this plan

- **Part 4** (its plan is written when this one is done; it must be merged before real data is loaded):
  - Branch anexos from the live config: the owner's decision is a list `modules.catalog.company_anexos` of the
    company's own Ficha RUC anexos (real values only in the live config), "Sin anexo aún" kept, no SUNAT call, and
    supplier anexos not saved (changes R-C9 and E-D022). Moved here to keep this plan within 20 steps.
  - Deferred review findings: old choice buttons without a record
  id, unbounded page numbers in button ids, an old "Más tarde" that continues the review, full bank account and contact
  data in `k_focus` and the audit detail, `create_product` accepting a hidden category, the CA-190 list cut at 900
  characters, and the smaller part 1 and part 2 leftovers.
- **With the E2a adapter plan:** SUNAT called inside the message transaction, no port deadline, `build_port` running
  with ERP off. **The adapter also blocks real data:** the fake port answers "unknown RUC" for every supplier it does
  not list, and R-C6 then saves nothing, whatever the padrón holds.
- **The matcher does not change for typed text.** Two descriptions that differ only in one word can still score 0.9 or
  more and join silently as a name. "Hacer producto" (Steps 16 and 17) is the way back.
- E3b's CLI. Step 1 only records its changed rules.

## Lane setup

- Worktree `~/WorkspaceMaku/Development/invoice-bot-wt/catalog`, branch `erp/catalog-3` from `main`.
- `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_catalog_test` before integration
  tests.
- Never touch the live bot, its database, its secrets or a deploy script. No test reaches the network.
- The finance lane (E4a, `docs/plan-erp-expenses.md`) also edits the catalog: `parties.py`, `api.py`, `rights.py`,
  `search.py` and `tests/integration/catalog_db.py` (a `vendor` kind and the "Gastos operativos" categories). Steps
  10 to 13 and 15 share files with it. Rebase on `main` before each of those and before the pull request. If `main`
  has gained a `@screen` or `@step` registration, it needs a right too (Step 7).
- **E4a collision:** its plan rewrites `k_grants_area_check` with a fixed list that has `gastos` and not `catalogo`.
  Whichever of the two migrations merges second must list **both** new areas (otherwise it drops one, and fails once a
  grant of that area exists). Take the next free revision number on `main` before Step 8 and again before the pull
  request.
- Tests use synthetic data only, from `tests/integration/catalog_db.py` and `catalog_chat.py`.

## Shapes several steps share

- Channel limits (R-K16, R-C4, R-C22): up to 3 options are buttons, more are a list of at most 10 rows; a title is at
  most 20 characters (`row_title`); a text with buttons is at most 1024. A list of records shows what its action rows
  leave of the 10, plus "Más".
- New texts start at CA-210 in `texts_es.py`; button titles and pieces live there too.
- A button that changes or removes something names the record's id. The change happens only if the question on screen
  is about that record (as `screens_hidden._confirming` does); an older button asks again.
- A new screens module must be imported where the other `screens_*` modules are.
- Every screen change is proved on Telegram and WhatsApp payloads with `CatalogChat` (R-C22).

## Step 1: The spec says what we decided `[inline: spec wording is judgment]`

File: `specs/erp/mvp2a/spec.md`.

1. R-C9: a contact or branch can be edited (as an edit of the supplier) and removed (asks first, soft hide; the chat
   has no way back, so it is added again if removed by mistake).
2. R-C11 and R-C16: hiding a category asks first and says what uses it; "Ocultas" lists hidden categories and shows
   one again; a hidden one keeps its name taken. A merge can be undone from the kept product ("Otros nombres"): the
   separated product comes back with its own names and its own price rows, the name copies the merge added are
   removed, and the pair is recorded as distinct. Prices added and doubts moved after the merge stay with the kept
   product. A name that is neither the product's own nor a merge copy can be removed, or made into its own product,
   recorded as distinct from the one it came from. Removing alone does not stop the matcher joining it again.
3. R-C14: in the first load only an exact key joins; a score of 0.7 or more makes a new product and a doubt. Typed
   text is unchanged. R-C1, R-C3, R-C18: the area is `catalogo`, with the Menú command `catalogo`; it joins R-K11's areas as a
   business area that invites do not offer. `catalogo` and `admin` hold every action, except that only `admin` edits
   a supplier's bank account (`compras` loses that too). Every screen declares its right.
4. R-C23: the load also reads the company mailbox (the E3b spike says how, and names the option); a supplier it cannot
   verify is kept `unverified`. No address or account name goes in the spec.
5. Add the dated decisions to the decisions table.

Test: `uv run pytest -q tests/unit/test_catalog_texts.py` (unchanged, still green).

## Step 2: A screen declares its right; contacts first `[worker]`

Files: `src/invoicebot/modules/catalog/handler.py`, `screens_contacts.py`,
`tests/unit/test_catalog_screen_rights.py` (new).

1. `screen(name, needs: Action | None = None)` and `step(name, needs: Action | None = None)`. With `needs`, the stored
   **and returned** function calls `require(ctx.areas, needs)` before anything else, so `ctx.open`, `ctx.take` and a
   direct call in the module are all checked. `handler.NEEDS: dict[tuple[str, str], Action]` records `(kind, name)`
   for each registration that has one, `kind` being `"screen"` or `"step"`. Stacked decorators keep working.
2. Contacts: `contacts`, `branches` → `view_suppliers`; `newcontact`, `con_name`, `conrole`, `con_role`,
   `con_role_typed`, `con_reach` → `add_contact`; `newbranch`, `br_name`, `br_address`, `brsvc`, `br_services`,
   `branexo`, `br_anexo` → `add_branch`.
3. Test cases (no database: a context stub that only has `areas`):
   - each name above is in `NEEDS` with the right above;
   - calling each with `areas=frozenset()` raises `CatalogDenied` with that action;
   - `newcontact` with `frozenset({"ventas"})` raises `CatalogDenied`.

Test: `uv run pytest -q tests/unit/test_catalog_screen_rights.py tests/integration/test_catalog_contacts_branches_channels.py`

## Step 3: Supplier screens declare their right `[worker]`

Files: `rights.py`, `screens_suppliers.py`, `tests/unit/test_catalog_screen_rights.py`.

1. `add_supplier`: `newsupplier`, `sup_ruc`, `sup_pick_ruc`, `suppick`, `sup_flagged`, `supkeep`, `supdrop`,
   `supname`, `supother`, `sup_name`, `supcat`, `sup_categories` (the last two also edit; every area that adds a
   supplier also edits one). `view_suppliers`: `supplier`, `sup_card`. `view_prices`: `supprices`. `edit_supplier`:
   `sup_edit_name`, `sup_email`, `supcur`, `sup_currency`, `sup_terms`, `sup_bank_name`, `sup_bank_account`,
   `supcats`, and every registration made by `_asks` except `supbank`.
   New action `edit_bank` in `rights.py`, held by `admin` only: `supbank`, `sup_bank_name`, `sup_bank_account`,
   `supbankcur`, `sup_bank_currency`. `_asks` takes the right as an argument. The supplier card leaves out the bank
   row without `edit_bank`; the bank line (last digits) stays visible.
2. Any name in the file not listed above: stop and report it.
3. Test: the Step 2 cases, extended to these names; `compras` is refused `edit_bank` and `admin` is allowed it.

Test: `uv run pytest -q tests/unit/test_catalog_screen_rights.py tests/integration/test_catalog_supplier_new_channels.py tests/integration/test_catalog_supplier_card_channels.py`

## Step 4: Customer and home screens declare their right `[worker]`

Files: `screens_customers.py`, `screens_home.py`, `tests/unit/test_catalog_screen_rights.py`.

1. Customers, `view_customers`: `customer`, `cus_card`. `edit_customer`: `cusedit`, `cus_edit`, `cusfield`,
   `cusemails`, `cusaddemail`, `cusreps`, `cusrep`, `cus_reps`. `add_customer`: every other registration in the file,
   including the ones editing shares (every area that adds a customer also edits one).
2. Home: screen and step `suppliers` → `view_suppliers`, `customers` → `view_customers`, `products` →
   `view_products`. The home (`ids.HOME`, screen and step) and `similar` declare none: `api.search` filters by right.
3. Test: as before; also the home screen and `similar` have no entry in `NEEDS`.

Test: `uv run pytest -q tests/unit/test_catalog_screen_rights.py tests/integration/test_catalog_customers_channels.py tests/integration/test_catalog_home_channels.py`

## Step 5: Product and price screens declare their right `[worker]`

Files: `screens_products.py`, `screens_prices.py`, `tests/unit/test_catalog_screen_rights.py`.

1. Products, `view_products`: `product`, `prod_card`. `edit_product`: `prodrename`, `prod_rename`, `produnits`,
   `prodcategory`. `merge`: `prodmerge`, `prod_merge_search`, `prodfound`, `prodother`, `prod_merge_confirm`,
   `produnite`. `add_product`: every other registration. Remove a body `require` only where the decorator now checks
   the same action. Keep the `edit_product` checks inside the unit and category steps that adding shares with editing.
2. Prices: the screen named by `_SCREEN` and `price_list` → `view_prices`; every other registration → `add_price`.
3. Test: as before; also `prodbuy` is allowed to `{"ventas"}` by the decorator and `prodrename` is not.

Test: `uv run pytest -q tests/unit/test_catalog_screen_rights.py tests/integration/test_catalog_product_card_channels.py tests/integration/test_catalog_prices_channels.py`

## Step 6: Doubt, category and hidden screens declare their right `[worker]`

Files: `screens_doubts.py`, `screens_categories.py`, `screens_hidden.py`, `tests/unit/test_catalog_screen_rights.py`.

1. Every registration in the three files declares: doubts → `doubts`, categories → `categories`, hidden → `hide`.
   Remove the body `require` calls the decorators replace.
2. Test: as before.

Test: `uv run pytest -q tests/unit/test_catalog_screen_rights.py tests/integration/test_catalog_categories_channels.py tests/integration/test_catalog_hidden_channels.py tests/integration/test_catalog_doubts_channels.py`

## Step 7: The right can no longer be left out `[worker]`

Files: `handler.py`, `screens_home.py`, `tests/unit/test_catalog_screen_rights.py`.

1. `needs` has no default. A screen that checks inside passes `INSIDE: Final = None`, defined in `handler.py` with a
   comment saying who checks. The home and `similar` pass it.
2. Test cases (the test imports `invoicebot.modules.catalog.api`, which registers every screens module):
   - every key of `SCREENS` and `STEPS` is in `NEEDS` or in exactly this set: home screen, home step, `similar`;
   - `screen("x")` without `needs` raises `TypeError`.

Test: `uv run pytest -q tests/unit/test_catalog_screen_rights.py` and `uv run mypy src`

## Step 8: The kernel gains the area `catalogo` `[inline: shared kernel and existing admin tests]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/modules/admin/handler.py`,
`migrations/versions/0026_catalog_area.py` (new), `tests/integration/test_catalog_area.py` (new), and only those
existing tests that list every area.

1. `AREAS` gains `catalogo`; `AREA_TITLES["catalogo"] = "Catálogo"`. New `INVITE_AREAS`: the business areas without
   `catalogo`. The invite's area choice (`_area_choices`, `_choose_area`) uses it; "Permisos" and covers keep `AREAS`
   and `BUSINESS_AREAS`. `k_invites_areas_check` does not change.
2. Migration: replace `k_grants_area_check` with one that also allows `catalogo` (name read from `pg_constraint`).
   Widening only, so the previous image still runs.
3. Tests: a `catalogo` grant inserts and an unknown area does not; "Permisos" offers "Dar Catálogo" and then "Quitar
   Catálogo" (rows at most 10); the invite does not offer it and a forged choice of it changes nothing; the grant
   writes its audit row; a cover passes it on and ends it.

Test: `uv run pytest -q tests/integration/test_catalog_area.py tests/unit/test_admin_handler.py tests/integration/test_kernel_invites.py tests/integration/test_kernel_store.py`

## Step 9: The catalog belongs to `catalogo` `[inline: user-facing headings, entry and exit]`

Files: `api.py`, `rights.py`, `ids.py`, `screens_home.py`, `screens_prices.py`, `texts_es.py`,
`tests/unit/test_catalog_screen_rights.py`, and the catalog tests that expect the "Admin" heading.

1. The module's area is `catalogo`, with the Menú command `catalogo` ("Catálogo de proveedores, clientes y
   productos"). `rights.py`: `catalogo` holds every action except `edit_bank`.
2. Every heading built from "admin" (`api._AREA`, the module title, `heading("admin", ...)` in prices) uses
   `catalogo`.
3. `open_catalog` returns the button only to a holder of `catalogo`. The owner and config admins hold it by role; an
   admin granted from "Permisos" needs "Catálogo" granted too.
4. The home's last row is "Volver" (to Admin) for an `admin` holder; for anyone else it is "Salir", which ends the
   focus and says so. `/admin` stays closed to them.
5. Check where the daily recheck's CA-009 and the other notices go: they stay with the owner.
6. Tests: the rights table for `catalogo`; Step 7's list of screens without a right includes the exit screen.

Test: every `tests/integration/test_catalog_*` file and `tests/unit/test_catalog_screen_rights.py`.

## Step 10: Store: edit and remove contacts and branches `[worker]`

Files: `parties.py`, `tests/integration/test_catalog_parties.py`.

1. `update_contact(conn, party_id, contact_id, contact: NewContact, *, actor, now) -> None`,
   `hide_contact(conn, party_id, contact_id, *, actor, now) -> None`, and `update_branch` / `hide_branch` with
   `NewBranch`. Each changes only a visible row of that party and otherwise raises `LookupError`. Audit actions
   `contact_edited`, `contact_removed`, `branch_edited`, `branch_removed` on the party's subject; the detail holds the
   row id and, for an edit, the **names** of the changed fields, never their values (a contact's email and phone
   stay out of the new audit rows; the older `contact_added` detail is part 4).
2. Test cases, for both kinds: an edit changes the row and audits, with no email or phone in the detail; a removed row is no longer listed but is still in
   the table with `hidden_at = now`; another party's id → `LookupError`, nothing written; editing or removing a
   removed row → `LookupError`.

Test: `uv run pytest -q tests/integration/test_catalog_parties.py`

## Step 11: Chat: edit and remove a contact `[inline: new user-facing screens and copy]`

Files: `screens_contact_edit.py` (new), `api.py` (its registration import), `screens_contacts.py`, `texts_es.py`,
`tests/integration/test_catalog_contacts_branches_channels.py`.

1. The contacts sub-list has up to 3 buttons: add, "Editar o quitar" (only with a contact), "Volver".
2. "Editar o quitar" lists the contacts (paged) → one contact's line with "Editar" (`edit_supplier`), "Quitar"
   (`hide`) and "Volver".
3. "Editar" asks name, role and email/phone again through the add flow; the draft carries the contact id and the last
   answer updates that row. "Quitar" confirms ("Quitar" / "Cancelar"), then shows the sub-list.
4. Tests, both channels: edit; remove with confirm; cancel keeps it; an old "Quitar" confirm after another question
   asks again; a contact removed meanwhile → the sub-list, no error; an edit leaves the row count unchanged.

Test: `uv run pytest -q tests/integration/test_catalog_contacts_branches_channels.py tests/unit/test_catalog_screen_rights.py tests/unit/test_catalog_texts.py`

## Step 12: Chat: edit and remove a branch `[inline: new user-facing screens and copy]`

Files: `screens_branch_edit.py` (new), `api.py` (its registration import), `screens_contacts.py`, `texts_es.py`,
`tests/integration/test_catalog_contacts_branches_channels.py`.

Same as Step 11 for branches: name, address, services (the current ones start marked) and anexo again. What Steps 11
and 12 share is extracted only if it changes for the same reason. Tests: Step 11's cases for branches, and an edit
that changes the anexo to "Sin anexo aún". If the anexo list cannot be read, the edit keeps the stored anexo (`_ask_anexo`
today saves none, which would erase it); test that too.

Test: as Step 11.

## Step 13: Chat: hiding a category asks, and "Ocultas" shows it again `[inline: user-facing copy]`

Files: `screens_categories.py`, `parties.py`, `texts_es.py`,
`tests/integration/test_catalog_categories_channels.py`.

1. Picking a category to hide asks first: its name, how many visible products and suppliers use it, that they keep
   it, and that the name stays taken in its group until it is shown again ("Ocultar" / "Cancelar").
2. The categories screen gains "Ocultas": the hidden categories as "name (group)", paged; pressing one shows it again
   and says so. With none, say so. Store: `parties.hidden_categories(conn)` (catalog groups only) and the supplier
   count.
3. CA-193 (name taken) says the other one is hidden when it is.
4. Tests, both channels: confirm hides; cancel does not; an old confirm for another category asks again; the counts;
   "Ocultas" shows it again and it is listed; an empty "Ocultas"; a name taken by a hidden one.

Test: `uv run pytest -q tests/integration/test_catalog_categories_channels.py tests/unit/test_catalog_screen_rights.py tests/unit/test_catalog_texts.py`

## Step 14: Store: undo a merge `[worker]`

Files: `products.py`, `doubts.py`, `tests/integration/test_catalog_products.py`.

1. `doubts.record_distinct(conn, a, b, *, actor, now)`: the pair (lower id first) ends in state `distinct` with who
   and when, whether or not it was stored (new row: score 1, reason `similar`).
2. `products.merged_members(conn, product_id) -> list[Product]`: the products merged **directly** into it, by name.
3. `products.unmerge_product(conn, other, kept_name_key, *, actor, now) -> int` returns the kept id.
   `kept_name_key` is the merge key of the kept product's current name, which the caller normalises. `merge_products` copies names,
   it does not move them, so in order: lock `other` and the product it points at (id order); `ValueError` when `other`
   is not merged, or when the kept one is itself merged (that merge is undone first); set `merged_into = NULL`; delete
   the kept product's aliases that have `source = 'merge'`, whose `merge_key` is one of `other`'s own, whose key is
   not `kept_name_key`, and whose key no *other* product still merged directly into the kept one holds;
   `record_distinct`; audit `product_unmerged` on the kept product with `{"other": other}`. Prices and doubts are not
   moved.
4. Test cases: merge then unmerge → each product's aliases are what they were; a name both had before the merge stays
   on both; B and C with the same key both merged into A, unmerge B → A keeps the copy, then unmerge C → gone; C
   merged into B, B into A: unmerging C first raises `ValueError`, unmerging B leaves C in B; after the merge the kept product is renamed to a text with the key of one of the copies
   → that row stays, although its `raw` is the other product's text; an unmerged id →
   `ValueError`; an unknown id → `LookupError`; the pair is `distinct` and `add_doubts` leaves it so; each product's
   `prices_for` returns its own rows; a price of `other` corrected after the merge (the correction lives on the kept
   one) does not return as `other`'s latest price; a new product alias added to the kept one after the merge stays.

Test: `uv run pytest -q tests/integration/test_catalog_products.py tests/integration/test_catalog_prices_doubts.py`

## Step 15: Chat: "Otros nombres" and "Separar" `[inline: new user-facing screens and copy]`

Files: `screens_names.py` (new), `api.py` (its registration import), `screens_products.py`, `texts_es.py`,
`tests/integration/test_catalog_product_card_channels.py`.

1. The product card gains one row, "Otros nombres" (`merge`): with it the card has at most 8 rows.
2. It lists the products merged directly into this one, marked as merged (paged). Picking one says what comes back
   and what stays (prices added and doubts moved since the merge stay here) with "Separar" / "Cancelar". Then it
   shows the card.
3. With nothing to list, say so.
4. Tests, both channels: merge, then separate from the chat → both in the product list; cancel; an old "Separar"
   asks again; a pressed id that is no longer merged → the card; the empty case.

Test: `uv run pytest -q tests/integration/test_catalog_product_card_channels.py tests/unit/test_catalog_screen_rights.py tests/unit/test_catalog_texts.py`

## Step 16: Store: remove a name or make it a product `[worker]`

Files: `products.py`, `tests/integration/test_catalog_products.py`.

1. `removable_aliases(conn, product_id, name_key) -> list[Alias]`: the product's **own** rows (not the family's) with
   `source != 'merge'`, `merge_key != name_key` and `raw` other than the product's name. `name_key` is the merge key
   of the current name, which the caller normalises.
2. `remove_alias(conn, product_id, alias_id, name_key, *, actor, now) -> None`: deletes one removable row, else
   `LookupError`. Locks the product (`_lock_unmerged`). Audit `alias_removed` with `raw` and `merge_key`.
3. `split_alias(conn, product_id, alias_id, name_key, *, actor, now) -> Product`: the same checks and removal, then
   `add_product` named `raw`, with the origin's category, units and factor, the alias's `merge_key`, `party_id` and
   source (`rename` becomes `typed`), then `doubts.record_distinct` between the two.
4. Test cases: the name's row, a row with the name's key, a `merge` row, another product's row and a merged member's
   row are neither listed nor removable; removing deletes only that row and audits it; splitting returns a product
   with the origin's category and units, one alias, and a `distinct` pair; `adding.find` of the split text then
   matches the new product as `exact`; a second removal of the same id → `LookupError`; a hidden origin works.

Test: `uv run pytest -q tests/integration/test_catalog_products.py`

## Step 17: Chat: "Quitar" and "Hacer producto" `[inline: new user-facing screens and copy]`

Files: `screens_names.py`, `texts_es.py`, `tests/integration/test_catalog_product_card_channels.py`.

1. "Otros nombres" also lists the removable names with where each came from (`ALIAS_SOURCES`). Merged products and
   names share the paging; the full text is in the message when a row cuts it.
2. Picking a name offers "Hacer producto", "Quitar" and "Cancelar". The message says that removing it alone lets a
   similar text join again, that making it a product prevents that, and that prices already recorded under that name
   stay with this product (price rows are never moved).
3. After either, say what happened and show the card (of the origin; the new product's name is in the message).
4. Tests, both channels: each of the three buttons; an old button after another question asks again; a name removed
   meanwhile → the list; a long name; merged rows and names on two pages.

Test: as Step 15.

## Step 18: A cleanup-only person, end to end `[worker]`

File: `tests/integration/test_catalog_cleanup_role_channels.py` (new).

1. A database person `p-<n>` holding only `catalogo`, on Telegram and on WhatsApp payloads, through `CatalogChat`.
2. Cases, with expected results: `/catalogo` → the home, headed "Catálogo", last row "Salir"; "Salir" → the focus
   ends; `/admin` and a pressed `ad_menu` → K-002, nothing written; the supplier card has no bank row, and a pressed
   bank id → no change to the account; merge, separate, make a name a product, hide and show a product and a category,
   answer a doubt, edit and remove a contact → each succeeds with one audit row whose actor is `p-<n>`; after
   "Quitar Catálogo", an old catalog button → K-002 and nothing written; the same grant held through a cover ends on
   its date; the owner's home still ends in "Volver" and offers the bank row.

Test: `uv run pytest -q tests/integration/test_catalog_cleanup_role_channels.py`

## Step 19: The runbook `[worker]`

File: `docs/runbook.md`.

1. Runbook, ERP catalog section: how to give and remove "Catálogo" (a person who also sends invoices stays a config
   profile **without** `admin: true`, which would give every area), the pre-prod checklist below, a read-only query of
   `k_audit` for one person's changes, and one short paragraph per cleanup tool: contacts and branches, "Ocultas", "Otros nombres" (separate, make a product, remove) and what each leaves behind.

Test: `uv run pytest -q tests/unit/test_catalog_texts.py`

## Finish

- The checks of `CLAUDE.md`, then the full suite with coverage once.
- Reviewers on the whole diff: the usual review and `py-code-reviewer`. `py-security-auditor` too: the diff changes
  who may do what.
- Handoff to the coordinator: the pull request's merge sha; the E3a row of `docs/plan-erp.md` still says part 2 is not
  done; this part adds the area `catalogo`, and the E4a collision in Lane setup.

## Before real data (pre-prod gate)

All must hold before the E3b load or any real information:

1. Part 3 and part 4 are merged, and the SUNAT adapter is in place (without it no supplier is saved).
2. A separate test bot, database and `erp.yaml`; the live bot is not touched. Real data is handled inline only and is
   never sent to the `mk-exec` worker. That database is deleted or protected like the live one.
3. The clerk's profile has no `admin: true`; the owner gives "Catálogo" from "Permisos".
4. On the clerk's own phone: Step 18's cases by hand, then a `--dry-run` of the load, the load, and one real merge
   undone.
5. The owner reads that person's `k_audit` rows with the runbook query.
