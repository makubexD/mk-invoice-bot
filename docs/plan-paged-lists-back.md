# Plan: "Volver" on every later list page, and the Gastos "¿Qué es?" question (R-K45, E-D780)

Owner, 2026-12-20: "Every option MUST have an easy way to go back to the previous menu." This plan builds the two
narrow parts. Every other screen without "Volver" is only listed, in `docs/mockups-back-button.md`.

## Rules for every step

- **Page 2 and later of a paged list carries "Volver"**, which opens the first page of the same list. Lists that
  already send a "Volver" on every page keep their target. Nothing saved is undone.
- A button that answers the question ("Listo", "Ninguno", "Dejarlas", "Va al puerto", "Otro proveedor") is not a
  way back: such a list gets "Volver" too. "Cancelar" leaves without saving, so admin's option and pair lists,
  which have it, stay as they are.
- A list message has at most 10 rows, "Más" and "Volver" included. Shrink the page where a full page would not
  fit. A list that shows all its rows without "Más" may still use them all.
- The helper of step 1 builds the two rows. Each module uses its own "Volver" text (`CA-305`, `VE-139`,
  `CP-112`, `BZ-104`, `GA-112`, `EM-117`, `RS-105`, `AD-104`; receipts gets a new one).
- Each step's test proves for each list it names: page 2 has "Volver", pressing it shows the first page again, and
  no page is over 10 rows. Test docstrings start with `R-K45`. Update tests that assert an old page size; never
  delete or weaken one.

## Step 1: the shared helper `[worker]`

Files: `src/invoicebot/kernel/screens.py`, new `tests/unit/test_kernel_page_turns.py`.

Add `page_turns(start: int, has_more: bool, more: Button, back: Button) -> tuple[Button, ...]`: `more` when
`has_more`, then `back` when `start > 0`; docstring cites R-K45. Tests: the four combinations.

Test: `uv run pytest -q tests/unit/test_kernel_page_turns.py`

## Step 2: GA-003 asks for a category `[worker]`

Files: `modules/expenses/screens_new.py`, `screens_actions.py`, `texts_es.py`, `tests/integration/test_expenses_new_channels.py`.

- `GA-003` becomes `Transferencia de {amount} a {payee}. ¿En qué categoría?`.
- `_ask_category`: with a last category, as now (it, then "Otra categoría"). Without one, the rows are
  `category_page(ctx, 0, draft["ask"], "cat", "cats")` directly, for GA-003 and GA-007.
- `category_page`: `_PAGE` 9 → 8, rows via `page_turns`; "Volver" is `choice(more, 0, token, <GA-112>)`, so
  `cats` and `recats` both get it.
- Also fix the tests that assert "¿Qué es?" (`test_live_run_expenses.py`) or empty GA-007 buttons
  (`tests/unit/test_expenses_edge_e3_1215.py`). `GA-580` and `BA-060` keep their words.
- New tests: a new payee gets the category list at once; a payee with history gets two buttons; typed text at the
  question asks again with the same list.

Test: `uv run pytest -q tests/integration/test_expenses_new_channels.py tests/integration/test_live_run_expenses.py tests/unit/test_expenses_edge_e3_1215.py`

## Step 3: Gastos pending, search, invoice and month lists `[worker]`

Files: `modules/expenses/screens_card.py`, `invoices.py`, `month_message.py`, `tests/integration/test_expenses_queries.py`.

GA-034 pending and search (9 → 8 rows, also the matching limit in `queries.py` if the page is read with it),
GA-020 (8 → 7 rows; the 3-mail page stays), GA-037 month pages. "Volver" opens offset 0 of the same list. Keep
`invmore` and `check` ids parsing.

Test: `uv run pytest -q tests/integration/test_expenses_queries.py tests/integration/test_expenses_invoice_pick.py`

## Step 4: receipts category list `[worker]`

Files: `modules/receipts/approval.py`, `texts_es.py`, `tests/integration/test_receipts_flow.py`.

RC-015 (9 → 8 rows); "Volver" reopens page 0 of the claim's categories. New text "Volver" with the next free RC
id, registered like `RC-039` (same dicts, same label validation).

Test: `uv run pytest -q tests/integration/test_receipts_flow.py`

## Step 5: results containers and admin people lists `[worker]`

Files: `modules/results/screens_list.py`, `modules/admin/handler.py`, `tests/integration/test_results_list.py`,
`tests/integration/test_live_run_admin_people.py`.

RS-010 (fits as is). AD-003, AD-019, AD-020 (9 → 8 people per page): each gets its own first-page button id,
registered next to its "Más" id, keeping the list's focus state.

Test: `uv run pytest -q tests/integration/test_results_list.py tests/integration/test_live_run_admin_people.py`

## Step 6: exports lists `[worker]`

Files: `modules/exports/screens_home.py`, `screens_place.py`, `tests/integration/test_exports_place.py`.

EM-001 and EM-107 (fit as is) and EM-008 places (one row fewer while "Volver" shows). "Volver" opens offset 0.

Test: `uv run pytest -q tests/integration/test_exports_place.py`

## Step 7: inbox list and sales new-quote lists `[worker]`

Files: `modules/inbox/screens.py`, `modules/sales/screens_lines.py`, `screens_new.py`,
`tests/integration/test_sales_new.py` (inbox test in `test_inbox_screens.py`).

BZ-010 (fits), VE-011 categories and VE-004 customer hits (9 → 8 rows).

Test: `uv run pytest -q tests/integration/test_sales_new.py tests/integration/test_inbox_screens.py`

## Step 8: sales cancel list and catalog product category `[worker]`

Files: `modules/sales/screens_cancel.py`, `modules/catalog/screens_products.py`,
`tests/integration/test_sales_cancel.py`, `tests/integration/test_catalog_products.py`.

VE-085 purchases (one row fewer while "Volver" shows) and CA-163 product category (fits). Catalog "Volver" opens
page 0 of the same draft.

Test: `uv run pytest -q tests/integration/test_sales_cancel.py tests/integration/test_catalog_products.py`

## Step 9: catalog multi-selects `[worker]`

Files: `modules/catalog/screens_suppliers.py`, `screens_customers.py`, `tests/integration/test_catalog_suppliers.py`,
`tests/integration/test_catalog_customers_channels.py`.

CA-113 supplier categories and CA-160 representatives (8 → 7 rows: "Listo", "Más", "Volver"). "Volver" opens
page 0 and keeps the picks.

Test: `uv run pytest -q tests/integration/test_catalog_suppliers.py tests/integration/test_catalog_customers_channels.py`

## Step 10: purchases lists on `paged()` `[worker]`

Files: `modules/purchases/screens.py`, `screens_card.py`, `screens_new.py`, `screens_place.py`
(tests in `tests/integration/test_purchases_new.py`, `test_purchases_card.py`, `test_purchases_place.py`).

`paged()` adds "Volver" (`CP-112`, to offset 0) on a later page, through `page_turns`, and leaves one row less for
it. Callers that already send their own "Volver" must not get two. Lists: CP-089 Compras, CP-098, by category,
category's suppliers, all delivery places.

Test: `uv run pytest -q tests/integration/test_purchases_new.py tests/integration/test_purchases_card.py tests/integration/test_purchases_place.py`

## Step 11: purchases supplier and account lists `[worker]`

Files: `modules/purchases/screens_supplier.py`, `screens_pay.py`, `tests/integration/test_purchases_supplier.py`,
`tests/integration/test_purchases_pay.py`.

Sellers (CP-003), supplier search (CP-005) and "Otra cuenta" (CP-050). "Volver" opens offset 0.

Test: `uv run pytest -q tests/integration/test_purchases_supplier.py tests/integration/test_purchases_pay.py`

## Step 12: specs `[worker]`

Files: `specs/erp/mvp0/spec.md`, `specs/erp/mvp2a/spec.md`, `specs/erp/mvp4a/spec.md`.

- mvp0: new row `R-K45` after `R-K44` (the rule above: later page carries "Volver" to the first page; rows shrink
  to stay within 10, whatever count another rule names).
- mvp2a `R-C4` and mvp4a `R-G3`, `R-G6`: the new row counts and "(R-K45)". `R-G6`: without a last category the
  question shows the category list at once. GA-003's table row gets the new words.
- mvp4a decisions: `E-D780`, owner 2026-12-20, both changes.

Test: `uv run pytest -q tests/unit/test_kernel_page_turns.py`
