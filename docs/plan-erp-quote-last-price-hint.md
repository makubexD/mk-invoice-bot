# Quote line: the last sale price as a hint (owner finding, Ventas test 2026-12-20)

Brief `1220-2030`. The catalog holds only supplier costs, so the hint is the product's LAST SALE PRICE: to the same
customer first, else to anyone, else none (the question stays VE-028, unchanged). Scope: `modules/sales` price question.
Tests in `tests/integration/test_sales_prices.py`; every docstring starts with `R-Q27`.

## Decisions made here

- **What counts as a sale.** A line of a quotation whose state is `sent`, `accepted` or `lapsed` (not a draft or a
  cancelled one), of the same product (`product_id`) and the same currency as this quotation, never this quotation
  itself. Same currency keeps the accept button safe: no conversion, no wrong-currency price. Any version of such a
  quotation counts (shortcut: the newest version of each is not singled out).
- **Order.** Same customer first, then newest `sent_at`, then highest quotation id. No hint for a line without
  `product_id` (typed, unmatched names).
- **Question.** VE-540 "¿Precio de {product} ({currency})? Último precio: {last}" replaces VE-028 only when a hint
  exists; VE-541 "Usar último" (button) sits before "Volver". The press re-reads the hint (the callback carries the
  quotation and the line token, never a price) and saves it like a typed price. A line that lost its hint meanwhile
  asks VE-028 again.
- Both texts are in `texts_es.py` (editable in /admin) and in the spec table.

## Step 1: the last sale price, read-only `[worker]`

Files: `src/invoicebot/modules/sales/records.py`, `tests/integration/test_sales_prices.py`. Add
`async def last_sale_price(conn, product_id, currency, customer_id, quote_id) -> Decimal | None` with one SQL
constant (join `sales_lines`, `sales_versions`, `sales_quotes`; filters and order as in Decisions; `price IS NOT NULL`;
`LIMIT 1`; order by `customer_id = %s` descending first). Tests (insert quotes with the existing helpers, change
`state` and `sent_at` directly with SQL): (a) a sent quote of the same customer at 8 and another customer's newer at 9
gives 8; (b) only another customer's gives 9; (c) none gives None; (d) a draft, a cancelled and a quote of another
currency are ignored; (e) the quotation itself is ignored. Run: `uv run pytest -q tests/integration/test_sales_prices.py -k last_sale`.

## Step 2: texts and spec `[inline: user-facing copy]`

Files: `src/invoicebot/modules/sales/texts_es.py`, `specs/erp/mvp2b/spec.md`. VE-540 and VE-541 as above (check they
are free), one row each in the spec text table, and a line in `docs/copy-questions.md` if it lists sales questions.

## Step 3: the hint on the price question `[worker]`

Files: `src/invoicebot/modules/sales/screens_prices.py`, `tests/integration/test_sales_prices.py`. `_ask_price` takes
the line (not its name): with a hint it replies VE-540 with `last` as `drafts.money(quote.currency, price)` and the
buttons "Usar último" (screen `hint`, arg `<quote>_<token>` as the screen `one` uses) and `_reprice_button`; without
one it replies VE-028 as today. New `@screen("hint")` finds the line by token, re-reads the hint and saves it through
`_save`; no hint now: ask VE-028. Tests, both channels: (a) a product sold before at 8 to the same customer: the price
question is VE-540 with "8.00", pressing "Usar último" prices the line at 8 and goes on (VE-026 then VE-029); (b) typing
another price still works; (c) no earlier sale: VE-028 and no "Usar último"; (d) "Volver" still goes to the price
summary. Run: `uv run pytest -q tests/integration/test_sales_prices.py`, then ruff, mypy, lint-imports.
