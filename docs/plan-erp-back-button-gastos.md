# "Volver" phase 1: the shared mechanism and Gastos (R-K46)

Roadmap and mechanism: `docs/plan-erp-back-button.md`. Screens: `docs/mockups-back-button.md`. All new tests have an
`R-K46` docstring. `expenses/` below is `src/invoicebot/modules/expenses/`; test files are in `tests/integration/`.

## Step 1: the trail in the kernel `[worker]`

Files: `src/invoicebot/kernel/screens.py`, `tests/unit/test_kernel_screens.py`, `specs/erp/mvp0/spec.md`.

Two pure functions in `kernel/screens.py`, taking plain values (no import of `Focus`):

- `with_trail(current: tuple[str, Mapping[str, Any]] | None, step: str, state: Mapping[str, Any]) -> dict[str, Any]`:
  `current` is the open focus's `(step, state)`. Returns a copy of `state` with `"trail"` set, ignoring any `"trail"`
  already in `state`. A "question" is `(step, state.get("field"))`.
  - `current` None, or its state's `ask` is None or differs from `state.get("ask")`: trail `[]`.
  - same question as current: current's trail unchanged.
  - the question is already in current's trail: that trail cut just before that entry.
  - else: current's trail plus `[current step, current state]`.
  - An entry's state never holds `"trail"` nor `K_FILE` (from `kernel/registry.py`): the trail must not nest, and
    going back must not bring an older pending file back (R-G26).
- `step_back(state: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None`: None for an empty or missing trail; else
  `(step, {**entry_state, "trail": trail[:-1]})` of the last entry.

Trail entries are lists (they come back from JSON). Spec: add R-K46 to `specs/erp/mvp0/spec.md` after R-K45, same
table: "A screen inside a flow carries "Volver", which asks the question before again and drops the answers after it;
on the first question it opens the record's card, or the module's menu. A later page of a list keeps R-K45's "Volver"
to the first page. Nothing saved is undone."

Tests: no current focus → `[]`; other `ask` → `[]`; a second question → one entry without `trail` or `k_file`; same
step and `field` → unchanged; same step, other `field` → pushed; a question already in the trail → cut before it;
`step_back` of a state without trail → None; `step_back` returns the last entry with the shorter trail.

Test: `uv run pytest -q tests/unit/test_kernel_screens.py`

## Step 2: "Volver" in "Nuevo gasto" `[worker]`

Files: `expenses/screens.py`, `expenses/screens_proof.py`, `expenses/screens_new.py`,
`tests/integration/test_expenses_new_channels.py`.

- `screens.py`: `async def ask_at(ctx, step, state)` = `ctx.set_focus(step, with_trail(current, step, state))` with
  `current` from `ctx.focus` (None without a focus). `back_row(ctx) -> Button` =
  `choice("back", len(ctx.focus.state.get("trail", [])), ctx.focus.state["ask"], ctx.texts[PIECES["back"]])`.
- `screens_proof.py`: `@screen("back")`: `stale` unless there is a focus, `chosen(arg, ctx.focus.state.get("ask"))`
  is not None and equals `str(len(trail))`, so a second press of the same "Volver" goes back once (R-C22). Then
  `previous = step_back(ctx.focus.state)`: if there is one, `await ctx.set_focus(step, state)` and
  `await REASK[step](ctx, seams, state)`; if none, the `card` screen with `str(expense_id)` when the state has
  `expense_id`, else `SCREENS["home"]`.
- Every question of the flow sets its focus through `ask_at` and sends `back_row(ctx)`: GA-002 (also when re-asked;
  the focus is already set then), GA-004, GA-005, GA-029, GA-006/048/049, GA-028, GA-003, GA-007. GA-036 is only a
  notice. GA-002 after an expired proof starts again with an empty trail.
- A WhatsApp list holds 10 rows: `_ACCOUNT_ROWS` becomes 9 and `_PAYEE_SHOWN` 8.
- `category_page` gains `root: Button | None = None`, added only when `start == 0` (later pages already have "Volver"
  to page 1). `screens_new` passes `back_row(ctx)`. `screens_actions.py` is outside this step.

Tests (new cases; update the button lists the new rows change):

- "Nuevo gasto" shows "Volver"; pressing it shows GA-001.
- a proof with no amount → GA-004; type it → the next question; "Volver" → GA-004 for the amount again.
- typed payee → GA-006 → "Sin RUC" → GA-028; "Volver" → GA-006; "Volver" → GA-002.
- category question of an unpaid expense → "Volver" → the question before.
- pressing the same "Volver" twice goes back once.

Test: `uv run pytest -q tests/integration/test_expenses_new_channels.py`

## Step 3: "Volver" from the card's payment and category `[worker]`

Files: `expenses/screens_actions.py`, `tests/integration/test_expenses_actions_channels.py`.

- Payment (`pay`): PAY_STEP's GA-011 (start, wrong file, expired proof, re-ask) carries
  `button(f"card_{expense_id}", ctx.texts[PIECES["back"]])`. Its GA-004/GA-005 come from `screens_proof`, so "Volver"
  there returns to GA-011.
- "Cambiar categoría": pass `root=button(f"card_{expense_id}", ...)` to `category_page` in all three calls.

Tests: GA-011 of "Registrar pago" has "Volver" that shows the card; the account question's "Volver" asks GA-011 again;
GA-007 of "Cambiar categoría" has "Volver" to the card on page 1, and page 2 keeps "Volver" to page 1.

Test: `uv run pytest -q tests/integration/test_expenses_actions_channels.py`

## Step 4: "Volver" on the pending list and the file waits `[worker]`

Files: `expenses/screens_card.py`, `expenses/screens_attach.py`,
`tests/integration/test_expenses_card_channels.py`, `tests/integration/test_expenses_attach_channels.py`.

- `screens_card._list`: page 1 also carries `_back(ctx.texts)` (the menu); later pages keep their R-K45 row. A list
  is at most 10 rows, "Más" and "Volver" included.
- `screens_attach`: GA-011 (`_ask_file`), GA-012 and GA-013 carry `button(f"card_{expense_id}", ...)`.

Tests: GA-034 page 1 has "Volver" to GA-001, page 2 one "Volver" to page 1; GA-011, GA-012 and GA-013 have "Volver"
that shows the card and files nothing.

Test: `uv run pytest -q tests/integration/test_expenses_card_channels.py tests/integration/test_expenses_attach_channels.py`

## Step 5: "Después" on the container question `[worker]`

Files: `expenses/texts_es.py`, `expenses/container_question.py`, `specs/erp/mvp4a/spec.md`,
`tests/integration/test_expenses_container_question.py`.

- New text `GA-601`: "Queda para después. Los botones de arriba siguen sirviendo.", with its spec row beside GA-600
  and the kind its neighbours use.
- `container_question.py`: `@screen("later")` replies GA-601 and touches no focus and no record. GA-041 gets a last
  button `button("later", ctx.texts[PIECES["later"]])`; with it the list still has at most 10 rows.

Tests: GA-041 ends with "Después"; pressing it answers GA-601, sets no container, keeps an open focus; a container
button of the same message still works after it; a full list has 10 rows.

Test: `uv run pytest -q tests/integration/test_expenses_container_question.py`

## Step 6: "Después" on the invoice, book row and register questions `[worker]`

Files: `expenses/invoices.py`, `expenses/after.py`, `expenses/screens_register.py`,
`tests/integration/test_expenses_invoices.py`.

GA-020, GA-022 and GA-044 get a last button `later` (step 5's screen; id `gas_later`, title `PIECES["later"]`). Where
a list would pass 10 rows, show one row button fewer. Only tests of other files that assert these button lists change
besides this: `test_expenses_after.py`, `test_expenses_register.py`, `test_expenses_invoice_pick.py`.

Tests: each of the three questions ends with "Después"; a full GA-020 list has at most 10 rows.

Test: `uv run pytest -q tests/integration/test_expenses_invoices.py tests/integration/test_expenses_invoice_pick.py tests/integration/test_expenses_after.py tests/integration/test_expenses_register.py`

## Step 7: a way out of the bank line questions `[worker]`

Files: `expenses/reconcile.py`, `expenses/unknown.py`, `expenses/screens_unknown.py`,
`tests/integration/test_expenses_unknown_answers.py`.

- GA-581 (remembered answer) and GA-589 ("¿Entre tus cuentas?") get the last button
  `unknown.button_id("later", key)` titled "Después": the answer the plain question GA-580 already has, so one line
  has one "Después".
- The typed questions GA-592 and GA-593 get one button "Volver", `unknown.button_id("ask", key)`, which asks the
  plain question again.
- GA-566 (a difference) gets the last button `gas_later` of step 5; the difference stays in the pending list.

Tests: each question has its button; "Después" on GA-581/GA-589 stores `later` (GA-597); "Volver" on GA-592 shows the
plain question and a typed text after it is no longer taken as a name. Also update button lists in
`test_expenses_unknown.py` and `test_expenses_difference.py`.

Test: `uv run pytest -q tests/integration/test_expenses_unknown.py tests/integration/test_expenses_unknown_answers.py tests/integration/test_expenses_difference.py`
