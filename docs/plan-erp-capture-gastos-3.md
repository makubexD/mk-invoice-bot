# A captured company receipt opens its expense, phase 3: cash, and the expense that already waits

Roadmap: `docs/plan-erp-capture-gastos.md`. Needs phase 2 (`docs/plan-erp-capture-gastos-2.md`) merged. After this
phase a receipt paid in cash gets its expense with one tap, and a receipt of a vendor whose expense already waits
for its invoice puts its PDF on that expense: alone when nothing is in doubt, else after one tap.

## Design notes

- **Cash is always a person's word.** No bank line can prove it, so it is never assumed. The button is on the texts
  a receipt with no payment gets: GA-623 (statement not in yet), GA-615 (statements in, nothing fits) and GA-627
  (the book has a row that could be it). The payment written is the receipt's total, on the receipt's date, from
  `settings.account_of(env.settings, CASH_CODE, currency)`, with no proof file: the receipt is the evidence. A tip
  paid in cash is not known and not written.
- **A button on a waiting text holds nothing.** The row stays `waiting`, with no line and no person, and the
  minute task keeps looking for a bank line. The intent "cash" lives in the person's draft while the category and
  a new vendor's name are asked; only `ready` rows carry it in the database (`cash`). So these texts do not take
  the "one open question per person" slot of R-G60.
- **`cash` is read only on a row with no line.** `capture_store.save` writes it true only with `ready`, `opened`
  or `done`. A previous image does not know the column: it sets a cash row back to `waiting` and may later give it
  a line, and then the line wins. No database check names `cash`, so a rolled-back image never fails on one.
- **No "which account" answer.** With the statements in and no line that fits, an account answer would write a
  book row that no bank line pays. A payment of another amount or day is phase 4's list of lines; another
  currency is phase 5. Before the statements are in, the receipt waits for them, as the owner answered (roadmap,
  question 8).
- **The waiting expense reuses R-G20's filing.** `invoices.file_candidate` already locks the expense, checks the
  number, files the PDF, rewrites the book rows and sends GA-019. The capture flow gives it a candidate built from
  its own row and Gastos's own copy of the PDF, which has the total and, when read, the currency. Capture's
  invoices carry no currency, so the daily search (`invoices.run`) can never file them alone and asks for the
  total; it now leaves to the capture flow every document that flow holds, so nobody is asked twice.
- **Certain** is `invoices.certain` (today `_certain`): not mailed, not declined, the only waiting expense of the
  vendor, and paid exactly the total, now after the expense's tip is taken off. Anything else is asked (GA-631).
  When it cannot be filed by a button (no PDF copy, or no currency known and nothing paid), GA-616 stays as it
  is: attach by hand.
- **"No, es otro gasto"** is kept on the receipt (`refused_expenses`). That expense no longer holds the receipt
  back, here and at the opening.
- **Locks.** `file_candidate` and `open_ready` take `env.lock` themselves, so both run after the decide phase
  releases it, as `open_ready` does today. A crash between the filing and the row's `done` is closed by the next
  run: `in_gastos` finds the number and the row becomes `known`.
- **Left out, from phase 2's notes.** An expense written with `/gastos` for the same payment during an opening's
  Drive call is still not seen: both stand and both show; it needs two people on the same receipt in the same
  seconds. A tip is not set on an expense that already exists (question 4 below).

## Texts (proposals: the owner reads them before step 1)

| Id     | Text                                                                                                                                                                                                                    | Buttons        |
| ------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------- |
| GA-615 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. No encuentro en el banco un pago único que coincida. Si aparece, la registro. Si la pagaste en efectivo, toca el botón.                                         | cash           |
| GA-623 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. Si se pagó por el banco, la registro cuando llegue el estado de cuenta de esos días. Si la pagaste en efectivo, toca el botón.                                  | cash           |
| GA-627 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. El libro ya tiene una fila de {amount} del {paid} (fila {row}), así que no la registré. Si esa fila es de otro gasto y esta se pagó en efectivo, toca el botón. | cash           |
| GA-628 | Fue en efectivo                                                                                                                                                                                                         | (button title) |
| GA-629 | Efectivo en soles                                                                                                                                                                                                       | (button title) |
| GA-630 | Efectivo en dólares                                                                                                                                                                                                     | (button title) |
| GA-631 | Llegó la {kind} {doc} de {issuer}: {total}. El gasto {number} de ese proveedor espera su comprobante (pagado: {paid}). ¿Es de ese gasto?                                                                                | GA-632, GA-633 |
| GA-632 | Sí, adjuntarla                                                                                                                                                                                                          | (button title) |
| GA-633 | No, es otro gasto                                                                                                                                                                                                       | (button title) |
| GA-634 | Entendido: la {kind} {doc} no es del gasto {number}. Busco su pago en el banco.                                                                                                                                         |                |
| GA-635 | No adjunté la {kind} {doc} al gasto {number}. Si ese gasto todavía espera su comprobante, vuelve a tocar el botón en un rato.                                                                                           |                |

GA-615, GA-623 and GA-627 are reworded; the rest are new. "cash" is one button, GA-628, when the receipt's
currency is known, and two, GA-629 and GA-630, when it is not. GA-616, GA-617, GA-618 and GA-019 are used as they
are: a cash expense's GA-617 reads "Pago: Efectivo el 29/10: S/ 112.80" (the name is `expenses.cash_sheet_code`).
`{paid}` in GA-631 is money, as in GA-020, or the piece `no_payments`.

## Questions for the owner (the plan builds the defaults)

1. **The cash button on the first notice too (GA-623), before the statement arrives?** Default yes: the person
   holds the receipt and knows how they paid. Risk: a tap by mistake writes a cash row, and the bank payment later
   shows as an unknown line.
2. **Cash amount and day.** The receipt's total, on the receipt's date. A cash tip is not written. Default: accept.
3. **After "No es ese pago"** one more message follows, GA-615 with the cash button, once the statements are in.
   Today nothing follows GA-624. Default: yes.
4. **"Sí, adjuntarla" on an expense paid above the total.** The invoice is filed; the difference shows as paid
   over, and is not written as a tip. Default: not written.
5. **No "which account paid" answer** (design note above). The roadmap's line for this phase said "account or
   cash". Default: cash only.
6. **From phase 2, not asked yet.** GA-627 names a book row and GA-616 or GA-631 an expense number to a sender who
   holds `gastos` but is no admin, also when another person wrote them. Default: keep.
7. **To tell, decided in phase 2's review (E-D849):** a receipt is asked, never opened alone, while the book has a
   row that could already be its payment. A vendor that charges the same amount within 3 days is asked each time.
8. **To tell:** GA-615 sent a cash receipt to `/gastos`, which has no cash option. The new text fixes that.

## Step 1: the rules and the texts `[inline: spec wording and user-facing copy]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`,
`tests/unit/test_expenses_texts.py`.

Apply the owner's corrections to the table first. In the spec:

- R-G57, last sentence: the waiting expense holds the receipt back unless a person said it is not that expense's
  (R-G63).
- R-G61: GA-623, GA-615 and GA-627 carry the cash button of R-G62; GA-615 also follows GA-624 and GA-625 once the
  statements are in.
- New R-G62 (cash): who may tap (the sender while they hold `gastos`, or an admin), what is written (design note
  1), the category and a new vendor's name asked as in R-G60, GA-617 or GA-618 at the end; a tap on GA-623 while
  the book has a row that could be the payment answers GA-627 first.
- New R-G63 (the waiting expense): filed alone when certain (R-G20's conditions, the tip taken off), GA-019; else
  GA-631 once, or GA-616 when it cannot be filed by a button; "Sí, adjuntarla" files it in the person's name;
  "No, es otro gasto" frees the receipt from that expense; a tap that files nothing answers GA-635.
- R-G20: the tip is taken off the payments before they are compared; the daily search leaves out the documents
  of `expenses_captured`.
- Decisions E-D850 (cash is asked, never assumed; total and date of the receipt), E-D851 (no account answer, and
  why), E-D852 (the waiting expense: alone when certain, else asked; the daily search steps aside), E-D853 (a
  button on a waiting text holds no question slot).
- Section 4: the three reworded rows and GA-628 to GA-635. The tables' row of `expenses_captured`: `cash` and
  `refused_expenses`.

In the catalog: the same texts; `PIECES` gets `capture_cash` (GA-628), `capture_cash_pen` (GA-629),
`capture_cash_usd` (GA-630), `capture_attach` (GA-632) and `capture_other` (GA-633), kind `LABEL`. A money sample
for `GA-631.paid`. In `test_expenses_texts.py`, `CAPTURE_IDS` runs to 635.

Cases (R-G62, R-G63): each id from GA-612 to GA-635 is in the catalog and equals its spec row; each of the five
titles fits 20 characters.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/unit/test_text_style.py`

## Step 2: two columns on a captured receipt `[worker]`

Files: `migrations/versions/0091_captured_cash.py`, `src/invoicebot/modules/expenses/capture_store.py`,
`tests/integration/test_expenses_capture_store.py`, `tests/integration/test_expenses_schema.py`.

Migration `0091`, after `0090`, plain SQL: `ALTER TABLE expenses_captured ADD COLUMN cash boolean NOT NULL DEFAULT
false, ADD COLUMN refused_expenses bigint[] NOT NULL DEFAULT '{}'`. No check constraint. The downgrade drops both.

`Captured` gets `cash: bool = False` and `refused_expenses: tuple[int, ...] = ()`, read by every query that
builds one. `save` writes `refused_expenses` as given and `cash` as `row.cash and row.state in ("ready", "opened",
"done")`; its docstring says so.

Cases (R-G62, R-G63):

- a `ready` row saved with `cash=True` and no line reads back with `cash` true.
- a `waiting` row and an `asked` row saved with `cash=True` read back with `cash` false.
- `refused_expenses=(7, 9)` reads back as `(7, 9)`; a row saved without it reads back `()`.
- the schema test finds both columns, not null, with their defaults.

Test: `uv run pytest -q tests/integration/test_expenses_capture_store.py tests/integration/test_expenses_schema.py`

## Step 3: the waiting expense, by id, without the refused ones `[worker]`

Files: `src/invoicebot/modules/expenses/capture_store.py`, `src/invoicebot/modules/expenses/capture_task.py`,
`src/invoicebot/modules/expenses/capture_open.py`, `tests/integration/test_expenses_capture_store.py`.

`awaiting_invoice(conn, ruc, currency, total, ceiling, skip: Collection[int] = ())` returns
`Awaited(expense_id: int, number: str) | None` (a frozen dataclass in `capture_store.py`). `_AWAITING` also
selects `e.id` and leaves out `e.id = ANY(%(skip)s)`. Both callers pass `row.refused_expenses` and use `.number`
where they used the string: `capture_task._awaited` and `capture_open._already_there`. Nothing else changes in
this step.

Cases (R-G57, R-G63):

- two waiting expenses of the vendor, unpaid: the older one is returned, with its id and number.
- with the older id in `skip`: the newer one. With both: None.
- paid from the total to the ceiling: returned. Paid below the total, or above the ceiling: not returned.
- the existing cases of `awaiting_invoice`, GA-616 in the task and `_already_there` still pass.

Test: `uv run pytest -q tests/integration/test_expenses_capture_store.py
tests/integration/test_expenses_capture_task.py tests/integration/test_expenses_capture_open.py`

## Step 4: "certain" takes the tip off `[worker]`

Files: `src/invoicebot/modules/expenses/invoices.py`, `tests/integration/test_expenses_invoices.py`.

Rename `_certain` to `certain` (public, same signature and docstring, plus the tip). The payments compared with
the candidate are `changes.paid(conn, expense_id)` with the expense's tip (`expenses.get(...).tip`, None counts
as 0) taken off the candidate's currency: certain needs `paid == {currency: total + tip}`.

Cases (R-G20, R-G59):

- paid exactly the total, no tip: True (as today).
- paid 115.80, tip 3.00 kept on the expense, candidate total 112.80: True.
- paid 115.80, no tip kept, total 112.80: False.
- paid 112.80, tip 3.00 kept, total 112.80: False.
- mailed, declined, a second waiting expense of the vendor, no total or no currency: False (the existing cases).

Test: `uv run pytest -q tests/integration/test_expenses_invoices.py tests/integration/test_expenses_invoice_pick.py`

## Step 5: the daily search leaves the capture flow's documents alone `[worker]`

Files: `src/invoicebot/modules/expenses/capture_store.py`, `src/invoicebot/modules/expenses/invoices.py`,
`tests/integration/test_expenses_invoices.py`.

Add `async def documents(conn, ruc) -> frozenset[str]` to `capture_store.py`: the `doc` of every row of
`expenses_captured` with that `ruc`, in any state. In `invoices._found`, drop from `candidates.captured(delivered)`
the candidates whose `doc` is in it, before `candidates.merge`. Mailed candidates are not filtered.

Cases (R-G20, R-G63):

- a delivered invoice of the vendor that has a row in `expenses_captured` (`waiting`): the daily run sends no
  GA-020 for the waiting expense and files nothing.
- the same with the row `known` and with it `done`.
- a delivered invoice with no row there (it arrived before the task's start) is offered as today.
- the same number found in the mailbox is still offered, as a mailed candidate.

Test: `uv run pytest -q tests/integration/test_expenses_invoices.py`

## Step 6: open a receipt paid in cash `[worker]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `tests/integration/test_expenses_capture_open.py`.

A `ready` row with `cash` true and no line is opened without a bank line:

- `_payment` gives, for such a row: amount `row.total`, day `row.issued_on`, account
  `settings.account_of(env.settings, CASH_CODE, row.currency)`, no line key, no tip. It still needs the vendor
  and `row.category_id`, and now `row.currency`; one missing sends the row back to `waiting` with no text.
- `_create` takes the amount, day and account from that payment, `opened_at` from the day, and calls
  `bank_api.link_line` only when there is a key.
- `_tell` finds the account with `settings.account_of(env.settings, payment.account_code, payment.currency)`,
  so GA-617 and GA-618 name cash by `expenses.cash_sheet_code`.
- A row with a line opens by its line as today, whatever `cash` says.

`_already_there`, the filing of the PDF, `after.after_message` and the retry order are unchanged.

Cases (R-G62):

- `ready`, cash, PEN, known vendor, category, a PDF copy: one expense in the month of `issued_on`; one payment
  out, account `CASH`, amount the total, day `issued_on`, no proof document, no tip; one pending book row whose
  `sheet_code` is the cash name; no bank line linked; the invoice filed; GA-617 with `account` the cash name;
  the row ends `done` with `expense_id`.
- the same with no PDF copy: GA-618.
- the vendor is gone, or `category_id` or `currency` is None: `waiting`, `cash` false, no expense, no message.
- the document is already in Gastos: `known`, and GA-626 when `tapped` (as today).
- Drive fails after the opening: the next call files and tells; one expense, one row, one message.
- a row with a line and `cash` true: opened by its line, the line linked, the payment from the line's account.
- every existing case of a row with a line still passes.

Test: `uv run pytest -q tests/integration/test_expenses_capture_open.py`

## Step 7: put a receipt's PDF on the expense that waits for it `[worker]`

Files: `src/invoicebot/modules/expenses/capture_attach.py` (new),
`tests/integration/test_expenses_capture_attach.py` (new).

Module docstring: "Put a captured receipt's PDF on the expense of its vendor that waits for an invoice (R-G63)."

- `def currency_for(row: Captured, paid: Mapping[str, Decimal]) -> str | None`: `row.currency`; else the one
  currency of `paid` (`changes.paid`'s result) when it has exactly one; else None.
- `async def attach(env, task, invoice_id: int, expense_id: int, *, person: str | None) -> bool`:
  1. In a transaction: the row (no lock) and `changes.paid` of the expense. Return False unless the row is
     `waiting`, `currency_for` gives a currency, and `drive.read_captured` (through `asyncio.to_thread`) gives
     the PDF.
  2. `invoices.file_candidate(env, task, expense_id, Candidate(row.doc, row.kind, row.total, currency, data),
only_if=invoices.certain if person is None else None, person=person)`. False ends it.
  3. In a transaction, with the row locked and still `waiting`: save it `done` with `expense_id` and the currency.
     Return True.

  `StorageUnavailable` from the filing is not caught.

It takes `env.lock` through `file_candidate`: callers must not hold it.

Cases (R-G63, R-G20):

- `waiting` row, PEN, with a copy; the vendor's only waiting expense paid exactly the total; `person=None`: True.
  The expense's invoice is filed with the receipt's number, its book row's concept ends with the number, GA-019
  goes to the expense's creator and the owner, the row is `done` with `expense_id`.
- the expense paid nothing, `person=None`: False; nothing filed, the row still `waiting`.
- the expense paid nothing, `person="ana"`: True; the filing's actor is `ana` and GA-019 also goes to her.
- `row.currency` None and the expense's payments all in USD, with a person: filed in USD; the row's currency USD.
- `row.currency` None and no payment: False.
- no PDF copy: False.
- the number is already on another expense of the vendor: False.
- the row is `asked`: False.
- Drive is unavailable: `StorageUnavailable` raised, nothing recorded, the row still `waiting`.

Test: `uv run pytest -q tests/integration/test_expenses_capture_attach.py`

## Step 8: the minute task offers cash and settles the waiting expense `[worker]`

Files: `src/invoicebot/modules/expenses/capture_task.py`, `tests/integration/test_expenses_capture_task.py`.

- **Cash buttons.** `def cash_buttons(texts, row) -> tuple[Button, ...]` (public: step 9 uses it): with
  `row.currency`, one `screens.button(f"capcash_{row.invoice_id}_{row.currency}", ...)` titled GA-628; without,
  two, `_PEN` titled GA-629 and `_USD` titled GA-630. `_tell_no_payment` sends GA-623, GA-615 and GA-627 with
  them.
- **After a refused or lost line.** `_TOLD_NO_PAYMENT` is `{GA-615, GA-627}` only, so a row told GA-624 or GA-625
  gets GA-615 once the statements are in. GA-623 is also said when the last text was GA-631 or GA-634.
- **The book row's values.** Move the building of GA-627's `amount`, `paid` and `row` to one public function,
  `book_row_values(task_settings, payment, row, ceiling)`, returning None when the row has no sheet row or date;
  step 9 calls it.
- **The waiting expense.** `_awaited` takes the result of step 3. With an expense found:
  - certain (`invoices.certain` with a candidate of the row's doc, kind, total and currency, the currency known,
    and a PDF copy on disk): nothing is said; the pair `(invoice_id, expense_id)` is returned to `run`.
  - else, once (the last text is not GA-631 or GA-616): GA-631 with `screens.button(f"capexp_{invoice_id}_
{expense_id}", GA-632)` and `screens.button(f"capnoexp_{invoice_id}_{expense_id}", GA-633)` when
    `capture_attach.currency_for` gives a currency and there is a copy; else GA-616 as today. `{paid}` as GA-020
    builds it.
- **`run`.** `_decide_each` returns the receipts to open and the pairs to attach. After the lock is released,
  each pair goes to `capture_attach.attach(env, task, invoice_id, expense_id, person=None)` inside the same
  `try` as the openings: a failure is listed in `left` and ends in `TaskDegraded`.
- **Slow runs.** When the decide phase held the lock longer than `_SLOW_SECONDS = 5.0` (`time.monotonic`), one
  warning: how many receipts were decided and the seconds.

Cases (R-G61, R-G62, R-G63):

- statements not in, PEN receipt, nothing told: GA-623 with one button `capcash_<id>_PEN` titled GA-628.
- the same with the currency unknown: two buttons, `_PEN` (GA-629) and `_USD` (GA-630).
- statements in, no book row: GA-615 with the buttons, once. With a book row on the sheet: GA-627 with them.
- told GA-624, statements in, no other line: GA-615 once. Statements not in: nothing.
- told GA-634, statements not in: GA-623.
- waiting expense, certain, copy on disk: no text from the decide phase; after the run the expense has the
  invoice, GA-019 was sent, the row is `done`.
- waiting expense paid nothing, copy on disk, PEN: GA-631 once with both buttons and `{paid}` the piece
  `no_payments`; the next run says nothing.
- waiting expense, no copy on disk: GA-616 once, no buttons.
- waiting expense, currency unknown, nothing paid: GA-616.
- the waiting expense's id is in `refused_expenses`: it is not looked at; the receipt goes on to the bank lines.
- the attach raises `StorageUnavailable`: the other receipts are still opened and the run ends `TaskDegraded`.
- with `_SLOW_SECONDS` set to 0 a warning names the count; with the default there is none.
- every existing case passes, with GA-623, GA-615 and GA-627 now carrying buttons.

Test: `uv run pytest -q tests/integration/test_expenses_capture_task.py`

## Step 9: the cash button `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured.py`, `tests/integration/test_expenses_capture_flow.py`.

Screen `capcash`, arg `<invoice id>_<PEN|USD>` (a bounded pattern, as `_ARG`). With the row locked it stands
only when: the row is `waiting` with no line; its last text is GA-623, GA-615 or GA-627; the currency in the
button equals `row.currency` or the row has none; and `rights.allowed(ctx.areas, "change", person=ctx.person,
created_by=row.sender)`. Anything else is the stale screen.

- Last text GA-623 and `capture_store.book_payment` finds a row: answer GA-627 with the cash buttons
  (`capture_task.book_row_values`) and save it as the last text; a row with no sheet row yet is the stale
  screen. A tap on GA-615 or GA-627 goes on.
- Going on is `_go_on` with a draft that holds the invoice id and the cash currency in place of a line. The
  category and the name are asked as today.
- `_still_asked` learns the cash draft: it stands while the row is still `waiting` with no line and the same
  right holds; when it no longer does, the focus is closed and the home screen is shown.
- `_finish` saves a cash draft's row as `ready`, `cash=True`, `currency` the draft's, `person=ctx.person`,
  `tapped=True`, and opens it after the commit as today.
- "Después" at the category or the name closes the focus as today; the row was never `asked`, so nothing else
  changes.

Cases (R-G62):

- known vendor with a usual category, told GA-615, tap "Fue en efectivo": the expense opens with a cash
  payment; GA-617 names the cash account.
- currency unknown, tap "Efectivo en dólares": the expense and its payment are in USD.
- new vendor: the category, then the name, then the expense; the vendor is in the catalog.
- "Después" at the category: GA-601; the row is `waiting`, not cash; the button on the first text starts again.
- told GA-623 and the book has a row of that amount on the sheet: the answer is GA-627 with the button and
  nothing is opened; a second tap opens the expense.
- told GA-616, GA-631 or GA-619, or the row `asked`, `ready` or `done`: the stale screen; nothing changes.
- a `gastos` holder who is neither the sender nor an admin: the stale screen.
- a PEN receipt and a button that says USD: the stale screen.
- while the category is asked the task gives the row a line (`asked`): picking the category opens nothing and
  shows the home screen; the line's question still works.

Test: `uv run pytest -q tests/integration/test_expenses_capture_flow.py`

## Step 10: "Sí, adjuntarla" and "No, es otro gasto" `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured.py`, `tests/integration/test_expenses_capture_flow.py`.

Screens `capexp` and `capnoexp`, arg `<invoice id>_<expense id>` (bounded pattern). With the row locked both
stand only when: the row is `waiting`; its last text is GA-631; `capture_store.awaiting_invoice` with the row's
`refused_expenses` still gives that expense id; and the same right as step 9. Anything else is the stale screen.

- `capexp`: after the commit, a job runs `capture_attach.attach(env, task, invoice_id, expense_id,
person=ctx.person)`. False or `StorageUnavailable` sends that person GA-635; the row stays `waiting` and the
  button works again.
- `capnoexp`: add the id to `refused_expenses`, save GA-634 as the last text and answer GA-634.

Cases (R-G63):

- told GA-631, the expense paid nothing, tap "Sí, adjuntarla": the invoice is on the expense; GA-019 goes to
  the person, the creator and the owner; the row is `done`.
- the expense paid 115.80 for a receipt of 112.80: filed; no tip is kept on the expense.
- the expense got its invoice by hand before the tap: the stale screen.
- Drive is unavailable: GA-635; the row is `waiting`; a second tap after Drive is back files it.
- "No, es otro gasto": `refused_expenses` holds the id; the answer is GA-634; the next task run no longer
  names that expense and says GA-623 (no statement in).
- an expense id other than the one asked about, a row that is not `waiting`, a person without the right: the
  stale screen.

Test: `uv run pytest -q tests/integration/test_expenses_capture_flow.py`

## Step 11: the worked examples, end to end `[inline: the end-to-end cases]`

Files: `tests/integration/test_expenses_capture_flow.py`, `tests/integration/test_expenses_capture_channels.py`.

Cases (the roadmap's "Done when" for phase 3):

- **Cash.** A boleta of a new vendor arrives with its PDF, currency read, no statement in. The task says GA-623
  with "Fue en efectivo". The tap, a category and "Usar ese nombre" end with: expense `NN_<name>` in the
  receipt's month, a `CASH` payment of the total on the receipt's date, the PDF in the expense's folder, a book
  row on the sheet whose column A is the cash name and whose concept is `(NN_<name>) -- <doc>`, and GA-617.
- **The waiting expense, certain.** An expense written with `/gastos`, paid exactly the total, its invoice
  missing. The vendor's factura arrives: no question; GA-019; the expense has the invoice; the receipt is
  `done`. `invoices.run` afterwards sends nothing.
- **The waiting expense, asked.** The same with nothing paid: GA-631; "Sí, adjuntarla"; filed.
- **Not that expense.** "No, es otro gasto", then a statement with a line of the total: GA-612, "Registrar", and
  the receipt gets its own expense; the first expense still waits for its invoice.
- **Channels.** GA-615 with two cash buttons and GA-631 with its two are sent on Telegram and on WhatsApp with
  every button's title and id within the channel's limits.

Test: `uv run pytest -q tests/integration/test_expenses_capture_flow.py
tests/integration/test_expenses_capture_channels.py`

## Step 12: the platform map and the roadmaps `[inline: doc wording]`

Files: `docs/platform-map.md`, `docs/plan-erp-capture-gastos.md`, `docs/plan-erp.md`.

The map's Gastos flow gains the cash tap and the waiting expense (R-G62, R-G63) and says the daily invoice
search leaves captured documents to the minute task. The roadmap marks phase 3 built and carries to phase 4 what
this phase left: a payment of another amount or day, and the tip on an expense that already exists.

Test: `npx prettier --check docs/platform-map.md docs/plan-erp-capture-gastos.md docs/plan-erp.md`

## After merge (host steps)

The session operator does these. Phase 2's host steps come first if they are still open.

1. Deploy with `deploy/deploy-live.sh`. `0091` only adds two columns with defaults, so the previous image still
   works if the deploy rolls back.
2. Check the journal for one run of the `capture` task with no warning, then open `/gastos`.
3. The owner sends a receipt paid in cash. Expect GA-623 with "Fue en efectivo", and after the tap GA-617 with
   "Pago: Efectivo".
4. The owner registers an expense with `/gastos` (payment, no invoice) and then sends that vendor's receipt.
   Expect GA-019 with no question when the amounts are equal, else GA-631.
