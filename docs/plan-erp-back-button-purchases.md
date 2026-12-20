# "Volver" phase 3: Purchases (R-K46)

Roadmap and mechanism: `docs/plan-erp-back-button.md`. Screens: `docs/mockups-back-button.md`, section "Purchases"
(approved by the owner 2026-12-20). The kernel helpers (`with_trail`, `step_back`, `rewind`) and Gastos are done (phase 1,
`docs/plan-erp-back-button-gastos.md`): read its Steps 1 and 2 and `modules/expenses/screens.py`,
`expenses/screens_proof.py` (`_back`, `REASK`) first, and copy that pattern. Phase 2 (Sales) is another lane's. All
new tests have an `R-K46` docstring. `purchases/` below is `src/invoicebot/modules/purchases/`; tests are in
`tests/integration/`, using `purchases_chat.py`.

**Pattern, for every question below.** A question is opened with `ask_at(ctx, step, state)` (keeps the trail) and sends
`back_row(ctx)` as its last button. Its re-ask function is registered in `REASK[step]`. "Volver" reopens the question
before (answers after it dropped, nothing saved undone); the first question of a flow opens the request card
(`card_<request id>`), or the module's menu when the flow has no request yet. A typed answer still answers the question
(typed steps get the one "Volver" button). A "Volver" pressed twice, or pressed on an old message, goes back once or
shows the card (stale), never twice. Text id for the button: `CP-112` ("Volver"); do not use `CP-122` ("Esperar").
A result screen after something saved (kind **W**) gets a "Volver" to the request card where it has no button to it
already; a pushed notice (kind **N**) gets none. Where a screen already has 3 buttons on WhatsApp, the existing
buttons-to-list rule of the channel applies; do not change the channel. **Room:** a list holds `ROWS` (10) rows; every
list that gains the "Volver" row loses one row of room (see `own_back` in `screens.py`), so a full page still sends 10. Each such list gets a test with a full first page. A screen whose state is rebuilt from chosen keys (`_pick_again`,
"another refund was saved") either keeps `ask` and `trail` (the question is asked again in the same flow) or starts a
new flow without them (the old flow ended); each step names which.

## Step 1: the trail in Purchases `[worker]`

Files: `purchases/screens.py`, `purchases/screens_back.py` (new), `purchases/handler.py`,
`tests/integration/test_purchases_back.py` (new).

- `shortcut:` Sales (phase 2) and Gastos each keep their own copy of these helpers, so Purchases gets a third. Do
  not touch `kernel/` or `expenses/`: both lanes are in flight. A later step lifts the three copies into the kernel.
  `new_token()` here is the same three lines as `expenses/screens_proof.new_token` (a random positive int).
- `purchases/screens.py`: `choice(name, value, token, title)` and `chosen(arg, token)` as in `expenses/screens.py`
  (button id `com_<name>_<value>_<token>`); `REASK: dict[str, Callable]` (step name to an async function
  `(ctx, seams, state)` that sends the question again); `ask_at(ctx, step, state)` = `set_focus(step,
with_trail(current, step, {**state, "ask": state.get("ask") or new_token()}))`, `current` None unless the focus is
  this module's; `back_row(ctx)` = `choice("back", f"{len(trail)}.{step}", state["ask"], ctx.texts["CP-112"])`.
- `purchases/screens_back.py`: `@screen("back")` exactly as `expenses/screens_proof._back`: stale unless the token and
  `f"{len(trail)}.{step}"` match; `step_back(state)` then `set_focus(*previous)` and `REASK[previous step]`; no trail:
  the card when the state has `request` (call `SCREENS["card"]` with its id), else `SCREENS["home"]`. Import it in
  `handler.py` like the other screen modules.
- Tests in `test_purchases_back.py`, no flow needed: `chosen(choice("x", "v", 7, "t").id suffix, 7)` returns `"v"` and
  another token returns None; `back_row` has the title of `CP-112` and an id that ends in the focus's `ask`; the
  `back` screen with no focus, with another module's focus, and with a token that is not the focus's, answers the
  card (state has `request`) or the home and changes nothing.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_home.py`

## Step 2: "Volver" on the pay and refund questions `[worker]`

Files: `purchases/screens_pay.py`, `purchases/screens_refund.py`, `tests/integration/test_purchases_back.py`.

Questions of `start` (`_AMOUNT` CP-049), `_ACCOUNT` (CP-050/059, and the `payother` page), `_CONVERTED` (CP-081), `_PROOF`
(CP-051/052), for both the payment and the refund flow. Back targets: amount to the card; account to amount; converted
to account; proof to converted, or to account when no conversion was asked. Each `set_focus` becomes `ask_at`; each
`_ask_*` is registered in `REASK`. `_pick_again` (account turned off meanwhile) asks the account again in the same
flow: it keeps `ask` and `trail`. "Another refund was saved" ends the flow: it starts a new one (fresh `ask`, empty
trail) at the amount. `payother` pages: its own "Volver" (R-K45) replaces the new row on page 2 and later; page 1
carries the new row, so each page holds at most 10 rows.

Tests (R-K46), for "Pagar" and for a refund: amount then "Volver" opens the card; amount, account, "Volver" asks the
amount again and a typed amount then asks the account; amount, account, converted, "Volver" asks the account, "Volver"
again asks the amount; proof then "Volver" asks the question before; the same "Volver" button pressed twice goes back
once; a "Volver" after the payment was saved shows the card and writes nothing.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_pay.py tests/integration/test_purchases_refunds.py tests/integration/test_purchases_payments.py`

## Step 3: "Volver" on the price and offer questions `[worker]`

Files: `purchases/screens_prices.py`, `tests/integration/test_purchases_back.py`.

Questions `_IGV` (first, CP-015), `_LINE`, `_OTHER` (CP-022/023 product search and its offered list), `_VALID`,
`_DATE` (CP-024/025). The first goes back to the card; each other to the question before; "Otro" (`other`) lists
keep their R-K45 "Volver". Same conversions as Step 2.

Tests: igv "Volver" opens the card; igv, line, "Volver" asks igv again; line, other, "Volver" asks the line; valid,
date, "Volver" asks valid; stale press shows the card.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_prices.py`

## Step 4: "Volver" on the new request, supplier and place questions `[worker]`

Files: `purchases/screens_new.py`, `purchases/screens_supplier.py`, `purchases/screens_place.py`,
`tests/integration/test_purchases_back.py`.

Mockup rows: CP-094, 096, 098 and the Compras list page 1 (**F**, back to the menu: add a "Volver" button that opens
`SCREENS["home"]`); CP-097 suppliers of a category (to the category list); CP-095, 021, 023, 164, 100 lines (to the
product step); CP-002, 003, 005 supplier (to the lines); CP-006, 166, 007, 008, 167 place and date (to the question
before). `PRODUCT`, `CATEGORY`, `LINES`, `WHICH`, `PREVIOUS`, `SEARCH`, `CHOOSE`, `PLACE`, `DATE`. These flows have no request
yet: the trail's first question goes to the menu. Existing "Volver" buttons that already return somewhere (`supback`)
keep their target; a question with its own working button does not get a second one.

Tests: from `/compras` a new request by product: line question, "Volver" asks the product again; supplier question,
"Volver" asks the lines with the earlier answer kept; place, date, "Volver" asks the place; the first question
"Volver" opens the menu; a stale "Volver" after the request was saved shows the card and makes no second request.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_new.py tests/integration/test_purchases_place.py tests/integration/test_purchases_supplier.py`

## Step 5: "Volver" on the invoice, credit note and refund-document questions `[worker]`

Files: `purchases/screens_invoice.py`, `purchases/screens_credit.py`, `tests/integration/test_purchases_back.py`.

Questions `_FILE`, `_DOC`, `_TOTAL`, `_SUNAT`, `_NOTE` (merma) of `screens_invoice.py` and `_FILE`, `_DOC`, `_AMOUNT` of
`screens_credit.py`; the mockup rows CP-068, 069, 071, 072, 076, 214, CP-075, 175, 178 and CP-065, 082, 186. The first
question of each goes back to the request card; the others to the question before. The file question keeps R-G26's
rule: going back never brings an older pending file back (`with_trail` already drops `K_FILE`).

Tests: invoice file, doc, "Volver" asks the file; doc, total, "Volver" asks the doc and the typed doc is asked again;
the first question "Volver" opens the card; credit note the same walk; a file kept before "Volver" is not saved by
a later answer.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_invoice.py tests/integration/test_purchases_credit_notes.py`

## Step 6: "Volver" on the short questions and the result screens `[worker]`

Files: `purchases/changes.py`, `purchases/screens_cancel.py`, `purchases/send.py`, `purchases/confirm_send.py`,
`tests/integration/test_purchases_back.py`.

Questions: the change text `_TEXT` (changes.py), the cancel note `_NOTE`, the address `ADDRESS` (send.py) and the
"ready to ask" `_READY` (confirm_send.py): the first and only question of each goes back to the request card. Result
screens of kind **W** in the mockup's Purchases table (rows "CP-009, 012 … CP-013/014", "CP-027 … CP-042", "CP-053..056,
070", "CP-060..062, 077, 216"): a "Volver" button to the card on those that are sent from these four files and have
none; "Más tarde" stays on 036/037; kind **N**/**Q** screens (CP-019, 020, 217, 085, 194, 192, 536, 541, 046, 047) get
nothing. A **W** id is Step 6's when its text is sent from one of these four files, Step 7's otherwise.

Tests: each question "Volver" opens the card and saves nothing; a result screen's "Volver" opens the same card; none on
a notice.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_changes.py tests/integration/test_purchases_cancel.py tests/integration/test_purchases_send.py`

## Step 7: "Volver" on the remaining result screens, then the manual `[worker]`

Files: `purchases/screens_invoice.py`, `purchases/screens_pay.py`, `purchases/order.py`, `docs/manual/erp-modules.md`,
`tests/integration/test_purchases_back.py`.

The **W** result screens of the mockup's Purchases table (the rows Step 6 names) whose text is sent from these three
files; the ones Step 6 took are not repeated. Check with `grep` that every mockup id of the Purchases table is
either given a "Volver", already has a way back, or is kind N/Q; list in the PR body any that is none. Manual: one
line under Purchases that every question carries "Volver".

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_pay.py tests/integration/test_purchases_order.py tests/integration/test_purchases_invoice.py tests/unit/test_purchases_texts.py`
