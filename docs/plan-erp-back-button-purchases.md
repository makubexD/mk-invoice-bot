# "Volver" phase 3: Purchases (R-K46)

Roadmap and mechanism: `docs/plan-erp-back-button.md`. Screens: `docs/mockups-back-button.md`, section "Purchases"
(approved by the owner 2026-12-20). The kernel helpers (`with_trail`, `step_back`, `rewind`) and Gastos are done (phase 1,
`docs/plan-erp-back-button-gastos.md`): read its Steps 1 and 2, `modules/expenses/screens.py` and
`expenses/screens_proof.py` (`_back`, `stale`, `REASK`) first. Phase 2 (Sales) is another lane's; do not touch
`kernel/`, `expenses/` or `sales/`. All new tests have an `R-K46` docstring. `purchases/` below is
`src/invoicebot/modules/purchases/`; tests are in `tests/integration/`, using `purchases_chat.py`. A step's Files
line is what it may change; if an existing purchases test fails only because a row was added (a count, a last
button, an exact title), the step updates that test too and says so in its commit message.

**Design (differs from Gastos where Purchases differs).**

- A question opens with `ask_at(ctx, step, state)` and sends `back_row(ctx)` last. A question is told apart by
  `(step, state["field"])`: a step that repeats (one question per product line, per unclear line, the category list
  and the supplier list that share one step) sets `field` to the line's index or to a name (`"category"`,
  `"supplier"`), so "Volver" goes to the question before and not to the start of the repeats.
- `REASK[step]` is an async function `(ctx, seams, msg, state)`. It re-reads and re-checks what the question needs
  (the request, the rights, the open state: the same helpers the typed step uses, which may show the card when
  access is refused) and then asks again. It does not take `request`, `account` or `code` arguments.
- The button id is `com_back_<n>.<step>_<token>` (`n` = trail length); no request id. "Volver" on a **press that
  does not match** the open question (no focus, another module's focus, another token) is stale: if the focus is
  this module's, ask its question again with `REASK`; else open the module's home. It never goes back twice.
- "Volver" with an empty trail: when the state has `request`, `ctx.close_focus()` and then open that request's card
  (the card does not close a focus, so without this the flow stays open and the next typed number continues it);
  otherwise open the module's home (its focus is reset). Nothing saved is undone.
- After a payment, a new request or an invoice is saved the focus is closed or moved on, so a "Volver" pressed on
  the old question is stale and opens the home. It saves nothing and does not duplicate anything.
- A page of a list: the "Volver" row (R-K46) is on page 1 only, as the fixed row; page 2 and later keep R-K45's own
  "Volver" to page 1 (`paged()`'s `own_back` check goes by that title, so the new row is not passed to it as a fixed
  row on later pages). A list holds `ROWS` (10) rows: the new row takes one of page 1's, so a full first page still
  sends 10. Every list below has a test with a full first page and one with page 2.
- Text id for the button: `CP-112` ("Volver"); never `CP-122` ("Esperar").
- A result screen after something saved (kind **W**) gets a "Volver" to the request card where it has no button to
  it already; a pushed notice (kind **N**) gets none. Where a screen has 3 buttons on WhatsApp the channel's own
  buttons-to-list rule applies; do not change the channel.
- A state rebuilt from picked keys either keeps `ask` and `trail` (the same flow asks again) or drops both (the flow
  ended and a new one starts); each step names its sites.

## Step 1: the trail in Purchases `[worker]`

Files: `purchases/screens.py`, `purchases/screens_back.py` (new), `purchases/handler.py`,
`tests/integration/test_purchases_back.py` (new).

- `shortcut:` Gastos and Sales each keep their own copy of these helpers, so Purchases gets a third. A later phase
  lifts the copies into the kernel once the lanes have merged. Write `new_token()` here (a random positive int, the
  same three lines as `expenses/screens_proof.new_token`).
- `screens.py`: `choice(name, value, token, title)` and `chosen(arg, token)` as in `expenses/screens.py` (button id
  `com_<name>_<value>_<token>`); `REASK`; `ask_at(ctx, step, state)` = `set_focus(step, with_trail(current, step,
{**state, "ask": state.get("ask") or new_token()}))`, `current` None unless the focus is this module's;
  `back_row(ctx)` = `choice("back", f"{len(trail)}.{step}", state["ask"], ctx.texts["CP-112"])`.
- `screens_back.py`: `@screen("back")` as in the Design above (stale: re-ask the open question or open the home;
  empty trail with `request`: `close_focus`, then the card; empty trail otherwise: the home; else `step_back`,
  `set_focus(*previous)`, `REASK[previous step](ctx, seams, msg, state)`; no `REASK` entry for the previous step:
  stale). Import it in `handler.py` like the other screen modules.
- Tests in `test_purchases_back.py`, no flow needed: `choice`/`chosen` round trip and a foreign token returns None;
  `back_row` has the title of `CP-112` and an id ending in the focus's `ask`; `back` with no focus opens the home;
  with another module's focus opens the home; with this module's focus and another token asks the open question again
  (register a test `REASK` entry and restore it); an empty trail with `request` closes the focus and opens the card,
  and a number typed next does not continue the flow.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_home.py`

## Step 2: "Volver" on the pay and refund questions `[worker]`

Files: `purchases/screens_pay.py`, `purchases/screens_refund.py`, `tests/integration/test_purchases_back.py`,
`tests/integration/test_purchases_pay_ask.py`.

Questions `start` (`_AMOUNT`, CP-049), `_ACCOUNT` (CP-050/059 and the `payother` pages), `_CONVERTED` (CP-081),
`_PROOF` (CP-051/052), for the payment and the refund (CP-068, 069, 071, 072 are the refund's questions of the same
flows). Back targets: amount to the card; account to amount; converted to account; proof to converted, or to account
when none was asked. (The mockup sends CP-068/069 to the card; they follow this flow instead: the question before.
Say so in the PR body.) Each `set_focus` becomes `ask_at`; each `_ask_*` gets a `REASK` wrapper. `_pick_again`
(account turned off meanwhile) keeps `ask` and `trail`. "Another refund was saved" ends the flow: fresh state at the
amount, no `ask`, no `trail`. `payother`: page 1 carries the new row, pages 2+ keep their own "Volver".
`test_purchases_pay_ask.py:100` presses the last button of the first `payother` page: update it.

Tests, for "Pagar" and a refund: amount, "Volver" opens the card, closes the flow and a typed number then does not
continue it; amount, account, "Volver" asks the amount and a typed amount asks the account; amount, account,
converted, "Volver" asks the account, again the amount; proof, "Volver" asks the question before; the same button
pressed twice goes back once; "Volver" on an old message after the payment was saved opens the home and writes
nothing; a full first page of accounts sends 10 rows and page 2 keeps its own "Volver".

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_pay.py tests/integration/test_purchases_pay_ask.py tests/integration/test_purchases_refunds.py`

## Step 3: "Volver" on the price and offer questions `[worker]`

Files: `purchases/screens_prices.py`, `tests/integration/test_purchases_back.py`,
`tests/integration/test_purchases_prices.py`.

Questions `_IGV` (CP-015), `_LINE` (CP-016: set `field` to the line's index, so each line is its own question),
`_OTHER` (CP-022/024 the product search; the unknown-product CP-023 is in `screens_new.py`, Step 4), `_VALID`,
`_DATE` (CP-025). The first question goes back to the card; each other to the question before; line 2 goes back to
line 1, line 1 to the IGV question. The candidate list of `_OTHER` has no R-K45 "Volver"; it takes the new row on
page 1. The `state` rebuilds at `screens_prices.py:79, 97, 107, 156, 183` keep `ask` and `trail`.

Tests: igv "Volver" opens the card and closes the flow; line 2, "Volver" asks line 1 with its typed price kept out
(dropped) and the earlier line's price saved in the draft as before; line 1, "Volver" asks igv; other, "Volver" asks
the line; valid, date, "Volver" asks valid; a full candidate page sends 10 rows; a stale press asks the open question.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_prices.py`

## Step 4: "Volver" on the new request: product, category and lines `[worker]`

Files: `purchases/screens_new.py`, `tests/integration/test_purchases_back.py`,
`tests/integration/test_purchases_new.py`.

Questions `PRODUCT` (CP-094), `CATEGORY` (CP-096 the categories: `field` `"category"`; CP-097 the suppliers of the
chosen category: `field` `"supplier"`, back to the categories), `LINES` and `WHICH` (CP-095, 021, 023, 164, 100; one
`WHICH` per unclear line: `field` is the line's index), `PREVIOUS` (CP-098). First questions go to the Purchases
menu (the flow has no request yet): CP-094, 096, 098. `LINES` goes to the product or category step it came from.
Rebuild sites that keep `ask`/`trail`: `_ask_lines` (`:124`), the re-ask at `:167`, the `kept` dict at `:169`, the
category pick (`:99`). The "typed lines live in the next state" rule: going back drops lines typed after the
question being returned to. `test_purchases_new.py:211, 232, 256` assert counts and a last title: update them.

Tests: product list, "Volver" opens the menu; category, supplier list (CP-097), "Volver" shows CP-096; lines,
"Volver" asks the product again; two unclear lines, "Volver" on the second asks the first; full first page of each
list sends 10 rows and page 2 keeps its "Volver"; a stale press asks the open question.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_new.py`

## Step 5: "Volver" on the supplier questions `[worker]`

Files: `purchases/screens_supplier.py`, `tests/integration/test_purchases_back.py`,
`tests/integration/test_purchases_supplier.py`.

Questions `SEARCH` (CP-002/003) and `CHOOSE` (CP-005), also started from a sale (`api.py` hand-over; its first
question goes to the Purchases menu, not to Sales: say so in the PR body). Back: CP-002 to the lines question it
came from, or the menu when started from a sale; CP-005 to CP-002. The rebuilds at `:45, :51, :57, :96, :159, :177`
keep `ask` and `trail`, except `start`, which begins a flow. The existing `supback` button is kept where it works
and is not duplicated. `test_purchases_supplier.py:140, 215, 242, 278, 279` assert exact titles and rows (including
`"Volver" not in` page 1 of CP-005): update them to the new first page.

Tests: CP-002 "Volver" asks the lines; CP-005 "Volver" asks CP-002; from a sale the first question "Volver" opens the
menu; full first pages of CP-003 and CP-005 send 10 rows and page 2 keeps its "Volver".

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_supplier.py`

## Step 6: "Volver" on the place and date questions and the Compras list `[worker]`

Files: `purchases/screens_place.py`, `purchases/screens_card.py`, `tests/integration/test_purchases_back.py`,
`tests/integration/test_purchases_place.py`.

Questions `PLACE` (CP-006, 166, `plcall`), `DATE` (CP-007, 008, 167): back to the question before; `PLACE`, when it
is the first of its flow, to the card. The rebuilds at `screens_place.py:51, 99, 101, 111, 146` keep `ask` and
`trail`; `SAVING` (`:123`, `:160`) ends the flow (no `ask`). The Compras list (`screens_card.py:40`, CP-089/090): page
1 gets "Volver" to the home; later pages keep R-K45's.

Tests: place "Volver" asks the question before; date "Volver" asks the place; `plcall` full first page sends 10 rows;
the Compras list page 1 has "Volver" to the home and page 2 keeps its own; a stale "Volver" after the request was
saved opens the home and makes no second request.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_place.py tests/integration/test_purchases_card.py`

## Step 7: "Volver" on the invoice questions `[worker]`

Files: `purchases/screens_invoice.py`, `tests/integration/test_purchases_back.py`,
`tests/integration/test_purchases_invoice.py`.

Questions `_FILE` (CP-075, 175), `_DOC` (CP-178), `_TOTAL`, with `_SUNAT` (`invsunat`) and `_NOTE` (`merma`) as
separate one-question flows. `_FILE` goes to the card; `_DOC` to the file; `_TOTAL` to the doc; `_SUNAT` and `_NOTE`
to the card. The state rebuilds at `:112, :150, :180, :203, :223, :510, :600` keep `ask`/`trail`, except the ones that
start a flow (`:112, :203, :223, :510, :600`). Purchases keeps a pending file as `channel`/`attachment` (`keep_file`),
not as `K_FILE`: going back to `_FILE` drops what came after it, and the file is asked again.
Scenario to test: file, doc, "Volver" (doc question), "Volver" (file question), a different file, doc, total: the
saved invoice uses the second file. `_READY`'s caller at `:461` is not changed.

Tests: that scenario; each first question "Volver" opens the card and closes the flow; `merma` and `invsunat`
"Volver" open the card; a stale press asks the open question.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_invoice.py`

## Step 8: "Volver" on the credit note questions `[worker]`

Files: `purchases/screens_credit.py`, `tests/integration/test_purchases_back.py`,
`tests/integration/test_purchases_credit_notes.py`.

Questions `_FILE` (CP-076, 214), `_DOC`, `_AMOUNT` of the credit note. `_FILE` to the card; `_DOC` to the file;
`_AMOUNT` to the doc. Rebuilds at `:71, :114, :136`: `:71` starts a flow; the others keep `ask`/`trail`.

Tests: the Step 7 walk for a credit note (the saved note uses the second file), first question to the card, stale
press asks the open question.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_credit_notes.py`

## Step 9: "Volver" on the short questions `[worker]`

Files: `purchases/changes.py`, `purchases/screens_cancel.py`, `purchases/send.py`,
`tests/integration/test_purchases_back.py`.

One-question flows, each back to the request card: the change text `_TEXT` (changes.py), the cancel note `_NOTE`
(CP-082, 186 are in `screens_cancel.py`), and the address `ADDRESS` (send.py), whose "ready to ask" CP-009/012 and
mail CP-013/014 are kind **W** (a "Volver" to the card where there is none). `_READY` of `confirm_send.py` is the
follow-up mail confirm and is not in the mockup: leave it. Tests of the existing files are updated if a count
changes (`test_purchases_changes.py`, `test_purchases_cancel.py`, `test_purchases_send.py`).

Tests: each question "Volver" opens the card and closes the flow; CP-009/012 and CP-013/014 carry a "Volver" to the
card; a stale press asks the open question.

Test: `uv run pytest -q tests/integration/test_purchases_back.py tests/integration/test_purchases_changes.py tests/integration/test_purchases_cancel.py tests/integration/test_purchases_send.py`

## Step 10: "Volver" on the result screens of orders and quotations `[worker]`

Files: `purchases/order.py`, `purchases/replies.py`, `purchases/compare.py`, `purchases/screens_versions.py`.

Kind **W** rows of the mockup sent from these files: CP-010 (`order.py:230`, `replies.py:53`), CP-027, 033, 036, 037,
038 (`compare.py:63`), 040, 048, 063, 039, 041, 042 (`screens_versions.py:41`, already three buttons: the channel's
rule applies). "Más tarde" stays on 036/037. A "Volver" opens the request card where the screen has no button to it.
No new test file: update the existing tests (`test_purchases_order.py`, `test_purchases_replies.py`,
`test_purchases_compare.py`, `test_purchases_versions.py`) for the added button, and add to each one case that the
button opens the card.

Test: `uv run pytest -q tests/integration/test_purchases_order.py tests/integration/test_purchases_replies.py tests/integration/test_purchases_compare.py tests/integration/test_purchases_versions.py`

## Step 11: "Volver" on the result screens of payments and invoices, then the manual `[worker]`

Files: `purchases/screens_pay.py`, `purchases/screens_invoice.py`, `purchases/screens_credit.py`,
`docs/manual/erp-modules.md`.

Kind **W**: CP-053..056, 070 (payment or refund saved), CP-170/171 (payment saved with no thread; missing from the
mockup, add them), CP-060..062, 077, 216 (after the invoice or credit note): a "Volver" to the card on those with
none; kind **N**/**Q** (CP-019, 020, 217, 085, 194, 192, 536, 541, 046, 047) get nothing. Then `grep` every id of
the mockup's Purchases table: each has a "Volver", has its own way back, or is **N**/**Q**; list any that is none
in the PR body. Manual: one line under Purchases that every question carries "Volver". Update the existing tests
that assert these screens' buttons (`test_purchases_pay.py`, `test_purchases_payments.py`,
`test_purchases_invoice.py`, `test_purchases_credit_notes.py`) and add one case per screen kind.

Test: `uv run pytest -q tests/integration/test_purchases_pay.py tests/integration/test_purchases_payments.py tests/integration/test_purchases_invoice.py tests/integration/test_purchases_credit_notes.py tests/integration/test_purchases_refunds.py`
