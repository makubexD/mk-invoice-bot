# "Volver" phase 1: the shared mechanism and Gastos (R-K46)

Roadmap and mechanism: `docs/plan-erp-back-button.md`. Screens: `docs/mockups-back-button.md`. All new tests have an
`R-K46` docstring. `expenses/` below is `src/invoicebot/modules/expenses/`; test files are in `tests/integration/`.

## Step 1: the trail in the kernel `[worker]`

Files: `src/invoicebot/kernel/screens.py`, `tests/unit/test_kernel_screens.py`, `specs/erp/mvp0/spec.md`.

Three pure functions in `kernel/screens.py`, taking plain values (no import of `Focus`). A "question" is the tuple
`(step, state.get("field"))`. Trail entries are two-item lists (they come back from JSON); compare them as
`(entry[0], entry[1].get("field"))`.

- `with_trail(current: tuple[str, Mapping[str, Any]] | None, step: str, state: Mapping[str, Any]) -> dict[str, Any]`:
  `current` is the open focus's `(step, state)`. Returns a copy of `state` with `"trail"` set, ignoring any `"trail"`
  already in `state`. The first rule that applies wins:
  - `current` None, or its state's `ask` is None or differs from `state.get("ask")`: trail `[]`.
  - same question as current: current's trail unchanged.
  - the question is already in current's trail: that trail cut just before that entry.
  - else: current's trail plus `[current step, current state]`.
  - An entry's state never holds `"trail"` nor `K_FILE` (from `kernel/registry.py`): the trail must not nest, and
    going back must not bring an older pending file back (R-G26).
- `step_back(state: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None`: None for an empty or missing trail; else
  `(step, {**entry_state, "trail": trail[:-1]})` of the last entry.
- `rewind(current: tuple[str, Mapping[str, Any]], steps: Collection[str]) -> tuple[str, dict[str, Any]] | None`: over
  the trail's entries followed by `current`, return the one just before the first whose step is in `steps`, as
  `(step, {**its_state, "trail": entries_before_it})`. None of them in `steps`: return current's `(step, state)`.
  The first one already in `steps`: None.

Spec: add R-K46 to `specs/erp/mvp0/spec.md` after R-K45, same table: "A screen inside a flow carries "Volver", which
asks the question before again and drops the answers after it; on the first question it opens the record's card, or
the module's menu. A later page of a list keeps R-K45's "Volver" to the first page. Nothing saved is undone."

Tests: no current focus → `[]`; other `ask` → `[]`; a second question → one entry without `trail` or `k_file`; same
step and `field` → unchanged; same step, other `field` → pushed; a question already in the trail → cut before it;
`step_back` of a state without trail → None; `step_back` returns the last entry with the shorter trail; `rewind`
with no step listed → current; with entries `a, b, c` and current `b2`, `steps={"b"}` → `a` with trail `[]`;
`steps={"a"}` → None.

Test: `uv run pytest -q tests/unit/test_kernel_screens.py`

## Step 2: "Volver" on the proof and account questions of "Nuevo gasto" `[worker]`

Files: `expenses/screens.py`, `expenses/screens_proof.py`, `expenses/screens_new.py`,
`tests/integration/test_expenses_new_channels.py`.

- `screens.py`: `async def ask_at(ctx, step_name, state)` = `await ctx.set_focus(step_name, with_trail(current,
step_name, state))`, `current` being `(ctx.focus.step, ctx.focus.state)` or None without a focus.
  `back_row(ctx) -> Button` = `choice("back", f"{len(trail)}.{ctx.focus.step}", ctx.focus.state["ask"],
ctx.texts[PIECES["back"]])`, `trail` being `ctx.focus.state.get("trail", [])`. It reads the focus, so it is called
  after `ask_at`.
- `screens_proof.py`: `@screen("back")`. `stale` unless there is a focus and `chosen(arg, ctx.focus.state.get("ask"))`
  equals `f"{len(trail)}.{ctx.focus.step}"`, so a second press of the same "Volver" goes back once (R-C22). Then
  `previous = step_back(ctx.focus.state)`. If there is one: `stale` when `REASK.get(previous step)` is None, else
  `await ctx.set_focus(*previous)` and call that re-ask with `draft_of(ctx)` as it then is. If there is none: the
  `card` screen with `str(expense_id)` when the state has `expense_id`, else `SCREENS["home"]`. `set_focus` updates
  `ctx.focus`.
- These questions set their focus through `ask_at` and send `back_row(ctx)`:
  GA-004 (`advance`), GA-005 (`_ask_account`), and every GA-002 in `screens_new.py`: `_start`, `_reask_proof`, both
  re-sends in `_proof`, and the expired-proof branch of `_create` (`ask_at(ctx, PROOF_STEP, new_draft("new"))`,
  whose new `ask` gives an empty trail). GA-036 is only a notice.
- A WhatsApp list holds 10 rows: `_ACCOUNT_ROWS` becomes 9.

Tests (new cases; update the button lists the new rows change): "Nuevo gasto" shows "Volver" and pressing it shows
GA-001; a proof with no amount → GA-004; type it → the next question; "Volver" → GA-004 for the amount again;
pressing the same "Volver" twice goes back once.

Test: `uv run pytest -q tests/integration/test_expenses_new_channels.py`

## Step 3: "Volver" on the payee, RUC, name and category questions `[worker]`

Files: `expenses/screens_new.py`, `tests/integration/test_expenses_new_channels.py`,
`tests/unit/test_expenses_edge_e3_1215.py`.

- GA-029 (`PAYEE_STEP`), GA-006/048/049 (`_ask_ruc`), GA-028 (`_ask_name` and the re-send in `_typed_name`) and
  GA-003/GA-007 (`_ask_category`) set their focus through `ask_at` and send `back_row(ctx)`.
- Category rows carry "Volver" in all three places: the two-button row (last category, "Otra categoría") gets
  `back_row(ctx)` appended; both `category_page` calls (`_ask_category` and `_category_list`) pass
  `root=back_row(ctx)`.
- `category_page` gains `root: Button | None = None`, appended only when `start == 0` (later pages already have
  "Volver" to page 1).
- "Volver" to GA-029 must only re-show the list, never take a party. Split the list out of `_find_payee` into a
  function that sends GA-029 for the hits of `draft["payee"]`, and register a re-ask that only searches and lists
  (no auto-take) as `REASK[PAYEE_STEP]`; with no hits
  it calls `_offer_new` (GA-006, which saves nothing). `_another_name`, `FLOWS["new"]` keep `_find_payee`.
- A saved vendor must not be asked for again (it would be saved twice). In `_add_vendor`, on
  `VendorCreated`/`VendorExisting` and before `_take_party`: when `ctx.focus` is not None (mypy is strict: no `assert`, no
  `type: ignore`), `kept = rewind((ctx.focus.step, ctx.focus.state), {_RUC_STEP, _NAME_STEP})`, and
  `if kept is not None: await ctx.set_focus(*kept)`.
- `_PAYEE_SHOWN` becomes 8 (10 rows with "Ninguno" and "Volver"); fix its comment in `_find_payee` ("show nine").

Tests: typed payee → GA-006 → "Sin RUC" → GA-028; "Volver" → GA-006; "Volver" → GA-002. A name typed at GA-028, then
"Volver" on the category question → GA-002, and there is still one vendor. A GA-029 list, "Ninguno" → GA-006,
"Volver" → GA-029 again. Category question of an unpaid expense → "Volver" → GA-002. In the unit test, the fake of
`category_page` takes the new `root` keyword.

Test: `uv run pytest -q tests/integration/test_expenses_new_channels.py tests/unit/test_expenses_edge_e3_1215.py`

## Step 4: "Volver" from the card's payment and category `[worker]`

Files: `expenses/screens_actions.py`, `tests/integration/test_expenses_actions_channels.py`.

- Payment (`pay`): PAY_STEP's GA-011 (start, wrong file, expired proof, re-ask) carries
  `button(f"card_{expense_id}", ctx.texts[PIECES["back"]])`. Its GA-004/GA-005 come from `screens_proof`, so "Volver"
  there returns to GA-011: its focus must be set through `ask_at` for that.
- "Cambiar categoría": pass `root=button(f"card_{expense_id}", ...)` to `category_page` in all three calls.

Tests: GA-011 of "Registrar pago" has "Volver" that shows the card; the account question's "Volver" asks GA-011 again;
GA-007 of "Cambiar categoría" has "Volver" to the card on page 1, and page 2 keeps "Volver" to page 1.

Test: `uv run pytest -q tests/integration/test_expenses_actions_channels.py`

## Step 5: "Volver" on the pending list, the file waits and the invoice total `[worker]`

Files: `expenses/screens_card.py`, `expenses/screens_attach.py`, `expenses/handler.py`,
`tests/integration/test_expenses_card_channels.py`, `tests/integration/test_expenses_attach_channels.py`,
`tests/integration/test_expenses_daily.py`, `tests/integration/test_expenses_invoices.py`.

- `screens_card._list`: page 1 also carries `_back(ctx.texts)` (the menu); later pages keep their R-K45 row. A list
  is at most 10 rows, "Más" and "Volver" included.
- `screens_attach`: GA-011 (`_ask_file`), GA-012 and GA-013 carry `button(f"card_{expense_id}", ...)`.
- `handler.py`: both sends of GA-013 (step `invtotal`) carry `button(f"card_{expense.id}", ...)`.

Tests: GA-034 page 1 has "Volver" to GA-001, page 2 one "Volver" to page 1; GA-011, GA-012 and both GA-013 have
"Volver" that shows the card and files nothing. `test_expenses_daily.py` expects the new GA-034 row.

Test: `uv run pytest -q tests/integration/test_expenses_card_channels.py tests/integration/test_expenses_attach_channels.py tests/integration/test_expenses_daily.py tests/integration/test_expenses_invoices.py`

## Step 6: "Después" on the container question `[worker]`

Files: `expenses/texts_es.py`, `expenses/handler.py`, `expenses/container_question.py`, `specs/erp/mvp4a/spec.md`,
`tests/integration/test_expenses_container_question.py`, `tests/integration/test_receipts_flow.py`.

- New text `GA-601`: "Queda para después. Los botones de arriba siguen sirviendo." It is a whole message: no entry in
  the `kinds` table. Spec row after GA-600.
- `handler.py`, beside its other no-focus screens: `@screen("later")` replies GA-601 and touches no focus and no
  record.
- `container_question.py`: GA-041 gets a last button `button("later", ctx.texts[PIECES["later"]])`; with it the list
  still has at most 10 rows.

Tests: GA-041 ends with "Después"; pressing it answers GA-601, sets no container, keeps an open focus; a container
button of the same message still works after it; a full list has 10 rows. `test_receipts_flow.py` expects the new
button.

Test: `uv run pytest -q tests/integration/test_expenses_container_question.py tests/integration/test_receipts_flow.py`

## Step 7: "Después" on the invoice, book row and register questions `[worker]`

Files: `expenses/invoices.py`, `expenses/after.py`, `expenses/screens_register.py`,
`tests/integration/test_expenses_invoices.py`, `tests/integration/test_expenses_invoice_pick.py`,
`tests/integration/test_expenses_after.py`, `tests/integration/test_expenses_register.py`.

- GA-020, GA-022 and GA-044 get a last button `later` (step 6's screen; id `gas_later`, title `PIECES["later"]`).
- GA-020: `_PAGE` goes from 7 to 6 (`_MAIL_PAGE` stays 3); append `later` in `rows()` after "Ninguno", so the next
  page gets it too. Never just cut the list: a candidate would be skipped. Where GA-022 or GA-044 would pass 10
  rows, its page size shrinks the same way.

Tests: each of the three questions ends with "Después"; a full GA-020 list, on page 1 and on a middle page, has at
most 10 rows and every candidate appears on some page.

Test: `uv run pytest -q tests/integration/test_expenses_invoices.py tests/integration/test_expenses_invoice_pick.py tests/integration/test_expenses_after.py tests/integration/test_expenses_register.py`

## Step 8: a way out of the bank line questions `[worker]`

Files: `expenses/reconcile.py`, `expenses/unknown.py`, `expenses/screens_unknown.py`,
`tests/integration/test_expenses_unknown.py`, `tests/integration/test_expenses_unknown_answers.py`,
`tests/integration/test_expenses_difference.py`, `tests/integration/test_expenses_reconcile.py`,
`tests/integration/test_expenses_pending_lines.py`.

- GA-581 (remembered answer) and GA-589 ("¿Entre tus cuentas?") get the last button
  `unknown.button_id("later", key)` titled "Después": the answer the plain question GA-580 already has, so one line
  has one "Después".
- The typed questions GA-592 and GA-593 get one button "Volver", `unknown.button_id("ask", key)`, which asks the
  plain question again.
- The difference message (GA-037, header text GA-566) gets the last button `gas_later` of step 6, in
  `reconcile._question_buttons` only; the difference stays in the pending list.
- `reconcile._question_buttons`, `difference_question` and `unknown._remembered_buttons` are annotated as two-button
  tuples: change them to `tuple[Button, ...]`.

Tests: each question has its button; "Después" on GA-581/GA-589 stores `later` (GA-597); "Volver" on GA-592 shows the
plain question and a typed text after it is no longer taken as a name. The other listed files expect the new buttons.

Test: `uv run pytest -q tests/integration/test_expenses_unknown.py tests/integration/test_expenses_unknown_answers.py tests/integration/test_expenses_difference.py tests/integration/test_expenses_reconcile.py tests/integration/test_expenses_pending_lines.py`
