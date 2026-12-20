# "Volver" phase 4: Catalog (R-K46)

Roadmap and mechanism: `docs/plan-erp-back-button.md`. Screens: `docs/mockups-back-button.md`, section "Catalog"
(approved by the owner 2026-12-20). Pattern: the merged Purchases phase, `docs/plan-erp-back-button-purchases.md`
(read its Design section first). Kernel helpers `with_trail`, `step_back`, `rewind` are in `kernel/screens.py`; do
not touch `kernel/`, `expenses/`, `sales/` or `purchases/`. `catalog/` below is `src/invoicebot/modules/catalog/`;
tests are in `tests/integration/`, using `catalog_chat.py`. All new tests have an `R-K46` docstring. A step's Files
line is what it may change; if an existing catalog test fails only because a row was added (a count, a last
button, an exact title), the step updates that test too and says so in its commit message.

**What Catalog has already (audit 2026-12-20).** Lists and cards send a fixed "Volver" through `view.back(ctx, target)`.
CA-013 (`screens_home`), CA-141, CA-191, the price screens CA-183 to 187 and CA-234 already carry one. What has none are
the typed questions: CA-104, the supplier RUC chain and edits, contacts and branches, the customer fields, the product
fields, rename, merge search and the category name. A question has no `trail`, so "Volver" cannot reach the question
before. CA-020 and CA-031 are kind Q ("Más tarde" stays the way out): no change.

**Design (differs from Purchases where Catalog differs).**

- Catalog's focus state is `{"screen", "page", "record", "draft"}` (`handler.focus_state`) and its flow token is
  `draft["ask"]` (`choices.stamped`). The kernel helpers read `ask` and `field` at the top of the state. So a Catalog
  question is saved with `ask_at(ctx, step, state)`: it sets the focus with `with_trail(current, step, {**state,
"ask": draft["ask"], "field": step})`, where `current` is the focus of this module only. `trail` is a top-level
  key next to `draft`; `focus_state` gets an optional `trail` argument and nothing else about it changes.
- `back_row(ctx)` = a button `cat_back_<n>.<step>_<ask>` (`n` = trail length) titled by the existing `texts_es.BACK`
  (never a new text id), appended last. A question with no `draft` yet gets one with `stamped`.
- `REASK[step]` is an async function `(ctx, msg, state)`: it re-reads the record, re-checks the rights and the open
  state with the helpers the typed step uses (`question_at`, `supplier_of`, ...), and asks again with `ask_at`. A
  step with no entry is stale.
- "Volver" on a press that does not match the open question (no focus, another module's focus, another token) is
  stale: with this module's focus it asks the open question again with `REASK`, else it opens the home. It never goes
  back twice. With an empty trail it goes to the question's own target (the card, the list or the menu; the table in
  `mockups-back-button.md`) and closes the focus. Nothing saved is undone.
- **The flow token is minted once, at the opener** (`_new_supplier`, `_asks.open_question`, and the contact, customer
  and product openers) with `stamped`. `ask_at` takes `ask` from the current Catalog focus whenever the state passed
  in has none, and keeps `trail` too. A typed step or a retry (`_typed_ruc`, CA-003/004/005/007/241) never builds a
  fresh `focus_state` that drops them: it calls `ask_at` with the same `field`, which collapses onto its own trail
  entry. So "Volver" on a retry goes where "Volver" on the first RUC question goes (the suppliers list), not to a
  question that was never asked. `field` is the question's name (its focus step, or a field name where one step
  asks many); one rule everywhere.
- `shortcut:` Gastos, Sales and Purchases each keep a copy of `ask_at`, `back_row` and `REASK`; Catalog is the fourth.
  The brief forbids touching `kernel/`; a later phase lifts the copies there.
- A page of a list keeps R-K45's own "Volver"; the new row is on page 1 and takes one of its `ROWS`.
- A result after something saved (kind **W**: CA-011, CA-156) gets a "Volver" to the record's card where it has
  none; a pushed notice gets none.

## Step 1: the trail in Catalog `[worker]`

Files: `catalog/back.py` (new), `catalog/handler.py`, `tests/integration/test_catalog_back.py` (new).

- `back.py`: `REASK`, `ask_at`, `back_row`, and `@screen("back")` as in the Design above. Import it in `handler.py`
  like the other screen modules. `handler.focus_state` takes `trail`.
- Tests, no flow needed: `back_row` has the title of `BACK` and an id ending in the focus's `ask`; `back` with no
  focus opens the home; with another module's focus opens the home; with this module's focus and another token asks
  the open question again (register a test `REASK` entry and restore it); an empty trail goes to its target, closes
  the focus, and a typed text then opens the home instead of continuing the flow; a second press of the same button
  is stale; two `ask_at` calls in a row with no draft in the second give a trail of length 1 (the token is kept);
  the id `cat_back_<n>.<step>_<ask>` parses (`ids.parse`) to the screen `back`, and its token is the last `_` part.

Test: `uv run pytest -q tests/integration/test_catalog_back.py tests/integration/test_catalog_chat.py`

## Step 2: CA-104 search words `[worker]`

Files: `catalog/screens_home.py`, `tests/integration/test_catalog_home_channels.py`.

CA-104 (kind F) gets `back_row`; its empty-trail target is the Catalog menu. `ask_at` replaces the `set_focus`. Tests:
the question shows "Volver" last, pressing it opens the menu and closes the focus, a typed word afterwards opens the
menu and does not search.

Test: `uv run pytest -q tests/integration/test_catalog_home_channels.py tests/integration/test_catalog_back.py`

## Step 3: the new supplier's RUC chain `[worker]`

Files: `catalog/screens_suppliers.py`, `tests/integration/test_catalog_chat.py`.

CA-002 (kind F, "Volver" to the suppliers list), CA-003, 004, 005, 007, 241 (back to the RUC question), CA-008 (back to
the RUC), CA-010 and the first CA-112 (back to the RUC, or to the name choice when one was offered). `_new_supplier`
mints the token; `_typed_ruc` (which now resets the focus with a fresh state: change it to keep `ask` and `trail`),
`_offer_rucs` and the retries use `ask_at` with `field` set to the step name (`sup_ruc`, `sup_pick_ruc`, ...); the
retries share `sup_ruc` so they collapse onto one entry. Each question gets a `REASK` entry. Tests: for each question "Volver"
asks the question before (RUC, then the name, then back: the RUC again); CA-002 "Volver" opens the suppliers list;
a stale press asks the open question.

Test: `uv run pytest -q tests/integration/test_catalog_chat.py tests/integration/test_catalog_back.py`

## Step 4: the new supplier's categories and the saved screen `[worker]`

Files: `catalog/screens_suppliers.py`, `tests/integration/test_catalog_chat.py`.

CA-113 and CA-114 (back to the short name; on a later page of the category list R-K45's own "Volver" stays) and CA-011
"supplier saved" (kind W: a "Volver" to the supplier's card, next to today's "Listo"; check that the two together
fit the channel's button rule). Tests: categories "Volver" asks the short name again and a typed name asks the
categories again; page 2 keeps its own "Volver"; CA-011 "Volver" opens the card and creates nothing.

Test: `uv run pytest -q tests/integration/test_catalog_chat.py tests/integration/test_catalog_back.py`

## Step 5: supplier edits `[worker]`

Files: `catalog/screens_suppliers.py`, `tests/integration/test_catalog_chat.py`.

CA-112 (edit), 122, 123, 124, 125, 126, 127, 128 and CA-113 on an edit. `_asks.open_question` mints the token and `ask`'s other callers (the typed steps `_new_name`, `_new_email`, ...)
keep it through `ask_at`, so call `ask` with no `draft` only where `ask_at` can take the current one; each
edit question's empty-trail target is the supplier's edit menu or card (as the table says); moneda and banco go one
question back inside their own chain. `REASK` entries re-read the supplier with `supplier_of`; a supplier hidden or
deleted meanwhile opens the suppliers list. Tests: for the email, terms (currency, then the next) and bank chains,
"Volver" asks the question before and drops the later answers; the first question opens the card; a hidden supplier
opens the list; a stale press asks the open question.

Test: `uv run pytest -q tests/integration/test_catalog_chat.py tests/integration/test_catalog_back.py`

## Step 6: contacts and branches `[worker]`

Files: `catalog/screens_contacts.py`, `tests/integration/test_catalog_contacts_branches_channels.py`.

CA-131 to 135, CA-138 to 140 (new and edit): "Volver" asks the field before; the first field goes to the contacts or
branches list (`back(...)` target, as the table says). `ask` and `_ask_reach` use `ask_at` with `field` set to the
field's name. `REASK` entries re-read the supplier and the contact. Tests: a three-field new contact, "Volver" from the
third asks the second and a typed value asks the third again; the first field's "Volver" opens the list; an edit goes
back to the edit menu; a deleted contact opens the list.

Test: `uv run pytest -q tests/integration/test_catalog_contacts_branches_channels.py tests/integration/test_catalog_back.py`

## Step 7: customers `[worker]`

Files: `catalog/screens_customers.py`, `tests/integration/test_catalog_customers_channels.py`.

CA-150 to 155 (new and edit), CA-159, CA-123 and CA-160, and CA-156 "customer saved" (kind W: "Volver" to the customer
card). `_ask` uses `ask_at` with `field` set to the `_Field`'s name; an edit's first question goes to the customer's
card, a new one's to the customers list. CA-160 keeps its choice-list "Volver" and gets the trail's one only when
the trail is not empty (no two rows to the same place). Tests: new customer, second field "Volver" asks the first
and drops the second answer; an edit's first field opens the card; CA-156 "Volver" opens the card and saves nothing.

Test: `uv run pytest -q tests/integration/test_catalog_customers_channels.py tests/integration/test_catalog_back.py`

## Step 8: new products `[worker]`

Files: `catalog/screens_products.py`, `tests/integration/test_catalog_product_new_channels.py`.

CA-161 (first question, "Volver" to the products list) and CA-163 to 168 (the field before). `_ask_name` and the
neighbouring asks use `ask_at` with `field` set to the question's name; their choice buttons keep `choice_id` and the
same token. Tests: "Volver" from each later question asks the one before; CA-161 opens the list; a stale press asks
the open question; a product saved by the last question ends the flow, so an old "Volver" opens the products list and
saves nothing.

Test: `uv run pytest -q tests/integration/test_catalog_product_new_channels.py tests/integration/test_catalog_back.py`

## Step 9: rename, merge search and category names `[worker]`

Files: `catalog/screens_products.py`, `catalog/screens_categories.py`,
`tests/integration/test_catalog_product_card_channels.py`, `tests/integration/test_catalog_categories_channels.py`.

CA-171 (product rename, merge search CA-173: "Volver" to the product card), the category rename and the new category
name (CA-171's category use, CA-191 and CA-131 group: "Volver" to the categories menu or the pick before). The
categories screens that already send a back row keep it; add the trail row only on the typed questions. Tests: rename
and merge search "Volver" open the product card and change nothing; a category name "Volver" opens the menu; a typed
text afterwards does not rename.

Test: `uv run pytest -q tests/integration/test_catalog_product_card_channels.py tests/integration/test_catalog_categories_channels.py tests/integration/test_catalog_back.py`

## Step 10: the screens that already have one, pinned `[worker]`

Files: `tests/integration/test_catalog_prices_channels.py`, `tests/integration/test_catalog_history_channels.py`.

CA-183, 184, 185, 187 (price history), CA-234 (alias names list) and CA-141 show "Volver" and it goes where the table
says. If one does not, the step lists it in its commit message and fixes only the test it adds (the fix is the
maintainer's call, so stop and say so). Tests: one per screen, pressing "Volver" opens the target.

Test: `uv run pytest -q tests/integration/test_catalog_prices_channels.py tests/integration/test_catalog_history_channels.py`

## Step 11: docs `[worker]`

Files: `docs/plan-erp-back-button.md`, `docs/mockups-back-button.md`.

Phase table row 4: `plan-erp-back-button-catalog.md`, done (date of the merge). In the mock-ups, mark any Catalog
row the build changed. Run `npx prettier --write` on both.

Also list any Catalog question found without a mock-up row (the audit left CA-008, 010, 011, 113/114, 156 and 161
unchecked): add its row to the mock-ups first and say so in the PR body.

Test: `npx prettier --check docs/plan-erp-back-button.md docs/mockups-back-button.md`

## Built

The audit marked CA-183..187 and CA-234 as having Volver, but they had none; Step 10b built them. No mock-up row was
missing (Catalog rows CA-008, 010, 011, 113/114, 156, 161 all have a row).
