# Plan: E8 results

Spec `specs/erp/results/spec.md` (R-W1 to R-W19, E-D460 to E-D465), screens `docs/mockups-e8-results.md`.
Branch `erp/results`. `src/invoicebot/modules/exports/` is not touched. The module stays off.

`erp/exports-b` holds an unmerged migration 0043: this one is 0044 on 0042. The branch that merges second rechains.

## Step 1: spec and plan `[inline: spec wording]`

Files: `specs/erp/results/spec.md`, `docs/plan-erp-results.md`.

Requirements, decisions and limits. Each later step adds its own text rows.

Test: `git diff --stat main -- specs docs`

## Step 2: migration `[inline: no DeepSeek worker]`

Files: `migrations/versions/0044_results.py`, `tests/integration/test_schema.py`.

`expenses_expenses` gets `container_id bigint` and `container_number text`, both null or both set. New table
`results_rates(quote_id bigint primary key references sales_quotes, rate numeric(10,4) not null check (rate > 0),
set_by text not null, set_at timestamptz not null default now())`. Categories Transporte, Pallets, Fumigación and
Agencia de carga are added to the expenses group, unless one of that name exists.

Test: `uv run pytest -q tests/integration/test_schema.py`

## Step 3: the link in Gastos `[inline: no DeepSeek worker]`

Files: `src/invoicebot/modules/expenses/containers.py`, `src/invoicebot/modules/expenses/api.py`,
`tests/integration/test_expenses_containers.py`.

`link(conn, expense_id, container_id, number)`, `unlink(conn, expense_id, container_id)`, and readers: the costs of a
container (expense id, number, name, category, net paid per currency, invoice missing), recent unlinked gastos, the
unlinked payments of a month by category and currency, and the count of gastos with no invoice. Cancelled gastos are
out of every reader. Readers that must skip supplier gastos take the ids to skip.

Cases: linked then costs lists it with out less refunds; a second link moves nothing (one container, R-W4); unlink of
another container does nothing; cancelled is absent; skipped ids are absent from every list.

Test: `uv run pytest -q tests/integration/test_expenses_containers.py`

## Step 4: a set picked in /admin `[inline: user-facing screen]`

Files: `src/invoicebot/kernel/live_settings.py`, `src/invoicebot/modules/admin/settings_picks.py`,
`settings_screens.py`, `texts_es.py`, `specs/erp/admin/spec.md`, `tests/integration/test_admin_settings_picks.py`.

`PicksKind(options)`: `options(conn)` gives `(id, name)`. The setting's value is a list of ids or null (the module's
default). The screen lists the options with "✓"; a press adds or removes one, audited like any setting.

Cases: unset shows the default marked; a press adds and removes; an option that vanished is ignored; "restore" returns
to unset.

Test: `uv run pytest -q tests/integration/test_admin_settings_picks.py`

## Step 5: the question after a gasto `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/screens_container.py`, `screens_new.py`, `module.py`,
`src/invoicebot/modules/__init__.py`, `config/erp.example.yaml`, expenses spec and texts,
`tests/integration/test_expenses_container_question.py`.

`expenses.build` takes `containers`, a reader of `(quote_id, number)` newest first, injected from `sales.api` in
`AVAILABLE`. Setting `expenses.container_categories` (PicksKind). After `_create`, when `results` and `sales` are on,
the category is marked and there is a container, one more message asks, with up to 8 numbers and "De ninguno". The
button carries the expense and the container; a press checks the person may see the expense, the container is still
offered and the expense has none.

Cases: marked category asks; unmarked, `results` off or no container does not; pick links; "De ninguno" does not; a
second press and another person's expense are refused; no amount in the message (R-W6).

Test: `uv run pytest -q tests/integration/test_expenses_container_question.py`

## Step 6: what Ventas and Compras tell `[inline: no DeepSeek worker]`

Files: `src/invoicebot/modules/sales/api.py`, `sales/figures.py`, `src/invoicebot/modules/purchases/api.py`,
`purchases/figures.py`, `tests/integration/test_results_figures.py`.

Sales: per accepted quotation, number, customer, currency, agreed total, agreed rate, received, closed-with-note gap;
and the total to collect per currency. Purchases: per sale number, each request not cancelled with currency, net,
gross, invoice doc and whether invoiced (R-W11 arithmetic), the ids of every gasto Compras opened, and the total to
pay per currency.

Cases: rate null; closed gap; invoice in the order's proportion; credit note lowers it; no invoice uses the order;
cancelled request is absent.

Test: `uv run pytest -q tests/integration/test_results_figures.py`

## Step 7: what Embarques holds `[inline: no DeepSeek worker]`

Files: `src/invoicebot/kernel/embarque_lookup.py`, `tests/integration/test_kernel_embarque_lookup.py`.

Read only (E-D463): per quotation id, load date and invoices less credit notes (null when no invoice amount is read);
and the quotation ids loaded in a month. Cancelled operations are absent.

Test: `uv run pytest -q tests/integration/test_kernel_embarque_lookup.py`

## Step 8: the arithmetic `[inline: money rules]`

Files: `src/invoicebot/modules/results/__init__.py`, `results/amounts.py`, `tests/unit/test_results_amounts.py`.

Pure functions over frozen dataclasses: one container's result (R-W9 to R-W15) and the month's sum (R-W17).

Cases: the numbers of RS-001 (5,400.00 and 10.3 %), RS-002 (provisional) and RS-007 (2,292.00); invoices replace the
proforma; no rate with a dollar amount gives "rate needed"; soles sale with soles costs needs none; zero sale has no
margin; the month leaves out and names a container with no rate.

Test: `uv run pytest -q tests/unit/test_results_amounts.py`

## Step 9: the module and one container `[inline: user-facing copy]`

Files: `src/invoicebot/modules/results/` (`ids.py`, `module.py`, `rates.py`, `gather.py`, `screens.py`,
`texts_es.py`), `modules/__init__.py`, `kernel/readers.py`, `.importlinter`, `config/erp.example.yaml`, the spec's
text table, `tests/integration/test_results_screens.py`, `tests/unit/test_results_texts.py`, the all-modules skip
tuples.

`/resultados` (area admin, owner only) opens the newest container's result (RS-001, RS-002, RS-007). With a rate
needed it asks (RS-003) and keeps the typed one: a decimal above 0 and under 100, at most 4 decimals.

Cases: another admin is refused; module off answers nothing; the rate is asked once; a bad rate asks again; the
quotation is not written.

Test: `uv run pytest -q tests/integration/test_results_screens.py tests/unit/test_results_texts.py tests/unit/test_admin_setting_ids.py`

## Step 10: costs, add and take off `[inline: user-facing copy]`

Files: `results/screens_costs.py`, texts, spec table, `tests/integration/test_results_costs.py`.

RS-004 and RS-005: the goods lines and the linked gastos; "Añadir gasto" pages through recent unlinked ones, "Quitar
gasto" through the linked. Each change is audited.

Cases: a supplier gasto is never offered (R-W8); add and take off change the result; a stale press changes nothing.

Test: `uv run pytest -q tests/integration/test_results_costs.py`

## Step 11: the list `[inline: user-facing copy]`

Files: `results/screens_list.py`, texts, spec table, `tests/integration/test_results_list.py`.

RS-010, newest first, 6 per page; each opens its card.

Test: `uv run pytest -q tests/integration/test_results_list.py`

## Step 12: the month `[inline: user-facing copy]`

Files: `results/screens_month.py`, texts, spec table, `tests/integration/test_results_month.py`.

RS-020 and RS-021 with "Mes anterior".

Cases: only containers loaded that month; unlinked gastos by category; dollar gastos named and not subtracted; to
collect, to pay and missing invoices as of today; an empty month.

Test: `uv run pytest -q tests/integration/test_results_month.py`

## Step 13: a mailed file into capture `[inline: touches intake]`

Files: `src/invoicebot/api/register_invoice.py`, `src/invoicebot/kernel/wiring.py`, the composition that builds the
module deps, `tests/integration/test_register_invoice.py`.

A function over capture's public intake: in the caller's transaction it records a message of that profile with one PDF,
stores the file under the data directory and queues `extract`, so `download` finds the file and does nothing (E-D465).
The size is capped by capture's media limit and the bytes must start as a PDF. `pipeline/` is not edited.

Cases: one invoice, one file row, one extract job; the same file twice is capture's duplicate answer; too big and not
a PDF are refused with nothing written; a person who cannot capture gets no button.

Test: `uv run pytest -q tests/integration/test_register_invoice.py`

## Step 14: the button `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/screens_register.py`, `invoices.py`, `module.py`, expenses texts and spec,
`tests/integration/test_expenses_register.py`.

After a mailed invoice is filed and `results` is on, RS-030's question follows. "Registrar" reads the filed PDF back
from Drive and hands it to the seam of step 13, once. "No" closes it.

Cases: asked only for a mail candidate; a second press registers nothing; another person is refused; Drive failing
says so and the button still works.

Test: `uv run pytest -q tests/integration/test_expenses_register.py`
