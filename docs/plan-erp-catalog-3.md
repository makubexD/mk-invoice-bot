# Plan: ERP phase E3a · erp-catalog, part 3: cleanup tools

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp2a/spec.md`. Parts 1 and 2: `docs/plan-erp-catalog.md`,
`docs/plan-erp-catalog-2.md` (merged, PRs #105 and #106).

The E3b first load brings in everything as it is today; people then clean it up from the chat. This part adds the tools
that cleanup needs and that are missing: edit and remove contacts and branches, show a hidden category, undo a merge,
and remove or split a name. It also makes the rights checks uniform, which the edit levels need first, and takes
branch anexos from the live config. It comes before E3b. It needs no migration.

## Owner decisions this plan rests on (2026-12-01)

- The first load keeps similar products apart (only exact keys join); a person merges later.
- A branch matches an anexo of the company's own Ficha RUC, entered once in the live config. "Sin anexo aún" stays.
  Supplier anexos are not saved.
- Hiding a category asks first, and a hidden one can be shown again.
- E3b reads the company Drive and also the company mailbox, and keeps suppliers it cannot verify.

## Not in this plan

- **Edit levels (Ver, Registrar, Limpiar): proposed, not approved, and they need a kernel change.** The kernel refuses
  anyone who lacks a module's area (`kernel/front_door.py`, `_open`), the catalog's one area is `admin`, and `k_grants`
  allows four fixed areas. Letting a person clean up without full admin therefore needs a coordinator change to
  `kernel/` (and a change to R-C1 if the catalog gets its own Menú entry). Until then only the admin reaches these
  tools, so every cleanup action below keeps an admin-only right (`merge`, `hide`, `categories`), and editing a contact
  or branch uses `edit_supplier`.
- **Part 4, deferred review findings** (its plan is written when this one is done): old choice buttons without a record
  id, unbounded page numbers in button ids, an old "Más tarde" that continues the review, full bank account and contact
  data in `k_focus` and the audit detail, `create_product` accepting a hidden category, the CA-190 list cut at 900
  characters, and the smaller part 1 and part 2 leftovers.
- **With the E2a adapter plan:** SUNAT called inside the message transaction, no port deadline, `build_port` running
  with ERP off.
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

1. R-C9: a contact or branch can be edited (Compras and admin, as an edit of the supplier) and removed (admin only,
   asks first, soft hide). Adding or editing a branch lists the anexos in `modules.catalog.company_anexos` (at most 9)
   plus "Sin anexo aún"; with none configured the branch is saved without one. SUNAT is not called.
2. R-C11 and R-C16: hiding a category asks first and says what uses it; "Ocultas" lists hidden categories and shows
   one again; a hidden one keeps its name taken. A merge can be undone from the kept product ("Otros nombres"): the
   separated product comes back with its own names and its own price rows, the name copies the merge added are
   removed, and the pair is recorded as distinct. Prices added and doubts moved after the merge stay with the kept
   product. A name that is neither the product's own nor a merge copy can be removed, or made into its own product,
   recorded as distinct from the one it came from. Removing alone does not stop the matcher joining it again.
3. R-C14: in the first load only an exact key joins; a score of 0.7 or more makes a new product and a doubt. Typed
   text is unchanged. R-C15, R-C18: the new actions are admin only; every screen declares its right.
4. R-C23: the load also reads the company mailbox (the E3b spike says how, and names the option); a supplier it cannot
   verify is kept `unverified`. No address or account name goes in the spec.
5. E-D022: remove "so the daily recheck (R-C21) adds its address and anexos"; it adds the address. Suppliers keep no
   anexos.
6. Add the dated decisions to the decisions table.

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

Files: `screens_suppliers.py`, `tests/unit/test_catalog_screen_rights.py`.

1. `add_supplier`: `newsupplier`, `sup_ruc`, `sup_pick_ruc`, `suppick`, `sup_flagged`, `supkeep`, `supdrop`,
   `supname`, `supother`, `sup_name`, `supcat`, `sup_categories` (the last two also edit; every area that adds a
   supplier also edits one). `view_suppliers`: `supplier`, `sup_card`. `view_prices`: `supprices`. `edit_supplier`:
   `sup_edit_name`, `sup_email`, `supcur`, `sup_currency`, `sup_terms`, `sup_bank_name`, `sup_bank_account`,
   `supbankcur`, `sup_bank_currency`, `supcats`, and every registration made by `_asks`.
2. Any name in the file not listed above: stop and report it.
3. Test: the Step 2 cases, extended to these names.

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

## Step 8: The company's anexos are a setting `[worker]`

Files: `settings.py`, `config/erp.example.yaml`, `tests/unit/test_catalog_settings_ruc.py`.

1. `CompanyAnexo(code: str, address: str)`, frozen pydantic, `extra="forbid"`: `code` is exactly 4 ASCII digits,
   `address` 1 to 200 characters. `CatalogSettings.company_anexos: tuple[CompanyAnexo, ...] = ()`, at most 9, codes
   unique.
2. `erp.example.yaml`: a commented `company_anexos` block under `catalog` with the synthetic `code: "0001"`,
   `address: "Av. Ejemplo 123, Lima"`. Say that the real ones go only in the live config.
3. Test cases: none configured → `()`; two valid → both, in order; code `"1"`, `"000A"`, `"00001"` → error; empty or
   201-character address → error; a repeated code → error; 10 entries → error; an unknown key → error.

Test: `uv run pytest -q tests/unit/test_catalog_settings_ruc.py`

## Step 9: A branch picks from the configured anexos `[worker]`

Files: `screens_contacts.py`, `texts_es.py`, `tests/integration/test_catalog_contacts_branches_channels.py`.

1. `_ask_anexo` reads `ctx.catalog.settings.company_anexos`; none → save without anexo. No SUNAT call: remove the
   `SunatPortError` import and CA-142. The draft still keeps `[code, address]` pairs; `_ANEXO_ROWS` becomes 9.
2. Test cases: two configured → CA-141 lists both plus "Sin anexo aún", and picking the second stores its code;
   "Sin anexo aún" stores none; none configured → CA-143 right after "Listo", no CA-141; nine → 10 rows; the fake
   SUNAT receives no lookup. Replace the tests of the SUNAT picker and CA-142: their behaviour is removed.

Test: `uv run pytest -q tests/integration/test_catalog_contacts_branches_channels.py tests/unit/test_catalog_texts.py`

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
that changes the anexo to "Sin anexo aún".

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

## Step 18: The runbook `[worker]`

File: `docs/runbook.md`.

1. Runbook, ERP catalog section: `modules.catalog.company_anexos` (real values only in the live config, up to 9,
   restart or reload as the other `erp.yaml` keys need), and one short paragraph per cleanup tool: contacts and
   branches, "Ocultas", "Otros nombres" (separate, make a product, remove) and what each leaves behind.

Test: `uv run pytest -q tests/unit/test_catalog_texts.py`

## Finish

- The checks of `CLAUDE.md`, then the full suite with coverage once.
- Reviewers on the whole diff: the usual review and `py-code-reviewer`. `py-security-auditor` too: the diff changes
  who may do what, and reads a new config key.
- Handoff to the coordinator: the pull request's merge sha; the E3a row of `docs/plan-erp.md` still says part 2 is not
  done; the edit levels need the kernel change described above.
- The owner adds `company_anexos` to the live config at deploy.
