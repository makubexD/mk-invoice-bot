# A captured company receipt opens its expense, phase 6: "No es un gasto"

Roadmap: `docs/plan-erp-capture-gastos.md`. Needs phase 5 (`docs/plan-erp-capture-gastos-5.md`) merged. It is the
roadmap's last phase. After it a person can say, with one tap on any message about a captured receipt, that the
receipt is not a company expense: nothing is registered and it is never asked about again. An admin can then say
the same for every receipt of that vendor, and take it back.

## Design notes

- **One button, "No es un gasto" (GA-653), on every text about a receipt that has no expense yet.** The roadmap
  calls it "No es un gasto de la empresa"; a button title holds 20 characters, so the button is the short form
  and the answer says the whole sentence. It is the last button of GA-612, GA-613, GA-615, GA-647, GA-623,
  GA-627, GA-616 (which had none), GA-631 and the lists GA-636 and GA-637. The texts a tap leads to do not carry
  it, because the text they come from has it: the pages of "Elegir el pago" (GA-640, GA-641, GA-649, GA-650), its
  confirmations (GA-642, GA-651), the category and name questions, and the GA-616 that answers a tap
  (`capture_open._back_to_waiting`): that person had just asked to register the receipt.
- **What that does to the button counts.** WhatsApp shows up to three reply buttons and turns four or more into a
  list of up to ten rows (`channels/whatsapp/transport.py`). The first question (GA-612, GA-613) had three
  buttons, the last one "Después". A fourth would make it a list on WhatsApp, where "Registrar" would take two
  taps, so "Después" leaves the first question: there it only answered GA-601 ("Queda para después"), and not
  answering does the same. It stays on the category and name questions, where it ends them, and the `caplater`
  screen still answers the button of a message sent before. GA-615 for a receipt of unknown currency has four
  buttons ("Elegir el pago", two cash buttons, this one), so it is a list on WhatsApp. A list of eight lines
  (`capture_pick.LIST_MAX`), "Ninguno de esos" and this button is ten rows, WhatsApp's most. Every other text
  stays at three or fewer. Telegram shows them all as buttons.
- **The tap is read against the row as it is now.** The button carries only the receipt's id. It stands while
  the receipt is `waiting` or `asked`, whatever text was told last, so the button of an older message still
  works after GA-624, GA-625, GA-634, GA-646 or GA-619, which carry no button of their own. A receipt that is
  `ready`, `opened`, `done`, `known` or already dropped answers as an old button: its expense exists or is being
  opened.
- **A receipt Gastos has by then is not dropped.** A filing on the expense that waited commits before its row
  becomes `done` (`capture_attach.attach` uses two transactions, with the sheet and the notice between them), and
  a person may have written the expense with `/gastos` since the last run. In both the row is still `waiting`.
  So the tap asks `capture_store.in_gastos` first, as `capture_open._already_there` does: when it says yes the
  row becomes `known` and the answer is GA-626 ("ya está en Gastos"), never "no la registro".
- **Who may tap.** The receipt's sender while they hold `gastos`, or an admin: the right the cash button has
  (`rights.allowed(..., "change", created_by=row.sender)`). Whoever is asked a question is one of the two (the
  sender when they hold `gastos`, else the owner).
- **A new state, `dropped`.** Not `known`: that state says Gastos already has the document, and `release_document`
  frees `known` copies. A dropped row keeps its document, so the same document sent again in another photo is
  `known` at once and nothing is said (`capture_store.same_document` reads every state). The row loses its bank
  line and `tapped`. A line it held is free again: another receipt may take it, and the bank's own
  unregistered-payment question asks about it as about any other. The PDF copy goes at the next run
  (`drive.sweep_captured` keeps the copies of open receipts only). No expense, book row or Drive file is written
  or removed. The row keeps who dropped it in `person`: nobody else is told, so the row is the only trace.
- **The daily search (R-G20) and a dropped receipt.** Today it leaves out a document while its receipt waits for
  the answer to GA-631 about that expense (`capture_store._ASKED_DOCS`). A dropped row would free it: the search
  would file it on that expense, or ask GA-020 about it, the day after the person said it is no expense. So
  `_ASKED_DOCS` reads `dropped` rows too. GA-616 never held a document back, and the search files a certain one
  with no question (GA-019), so a dropped receipt told GA-616 is held back as well: GA-616 now names its expense
  on the row (`asked_expense`), and only for a `dropped` row does the search look at it. It stays tied to that
  expense: for any other expense of the vendor the search finds the document as before, which is how an expense
  written later with `/gastos` (GA-654's advice) gets its PDF.
- **A dropped receipt goes with its capture invoice**, as a `known` one does, and releases nothing: a `known` copy
  of its document stays `known`, so forgetting the invoice does not bring the question back.
- **No confirmation.** One tap drops. Nothing is written to the book, and the answer (GA-654) says how a mistake
  is fixed: the expense is written with `/gastos`.
- **The vendor is an admin's word (GA-656, "Ninguno es un gasto").** An admin's drop is answered with GA-655,
  GA-654 plus that button. The tap keeps the vendor's RUC in a table of its own, `expenses_captured_dropped`, and
  drops the receipts of that RUC that are `waiting` or `asked` at that moment, in one statement. From then on
  `capture_take` saves a new receipt of that RUC as `dropped`, with no PDF copy, no currency read and no message,
  also when R-G60 would have opened it with no question. The document check comes first, so a document Gastos
  already has is still `known`. `capture_take` reads the PDF with no transaction open, so it looks at the table
  again when it saves: a receipt whose PDF was being read during the tap is not asked. `drop_open` does not ask
  whether Gastos has a document by then: such a row ends `dropped` where the next run would have made it
  `known`, and both are final and silent.
- **The vendor is keyed by RUC, not by a catalog entry.** A receipt's issuer may not be in the catalog, and the
  catalog entry keeps working: `/gastos` for that vendor is as before.
- **"Deshacer" (GA-608, the shared piece `offer_undo`).** GA-657, the answer to the vendor tap, carries it. It
  removes the RUC from the table and answers GA-658. Only later receipts are asked again: the ones already
  dropped stay dropped. Its button carries the RUC (11 digits), not a receipt's id, so it still works when that
  receipt's row is gone. After it the "Ninguno es un gasto" of the older GA-655 works again.
- **Drafts and jobs that were under way.** The dropper's own category or name question about that receipt is
  closed (`screens_captured.close_flow`, today `_close_flow`). Any other draft ends at its next answer with the
  home, another person's and, after "Ninguno es un gasto", the admin's own about another receipt of the vendor:
  `_still_asked_line` would answer GA-626 ("ya está en Gastos") for a dropped row, which is false, so it
  shows the home for one; the cash and pick drafts already do (`waits_for` is false). A "Sí, adjuntarla" filing
  under way files nothing (`capture_attach` requires `waiting`), and `_why_not_filed` says nothing for a dropped
  row, where today it would say GA-635.
- **Migration `0093`.** It widens the state CHECK of `expenses_captured` (as `0084` widened `k_grants`) and
  creates the table. The previous image runs against it: it names its columns, never writes `dropped`, and passes
  over rows in a state it does not list (`open_rows`, `_forget_gone` and `_decide` name their states). It does
  not read the new table, so during a rollback a receipt of a remembered vendor is asked as before. If another
  lane takes `0093` first, the number is the next free one.
- **Still left out.** Everything the roadmap carries from phases 2, 4 and 5 stays as it is and is written into the
  roadmap as "Still open after phase 6" (step 9). Two of those notes change: a receipt told GA-616 now has a
  button, though only this one; and a receipt that waits for nothing (GA-627's row is its own purchase typed by
  hand, or a hand row in the other currency cites it) still waits with no further message. Tapping "No es un
  gasto" closes such a receipt too, though the words do not fit it. The owner is not told when another person
  drops a receipt. There is no screen that lists the remembered vendors: "Deshacer" on GA-657 is the only door.
  New with this phase: a receipt told or asked before the deploy has no button, because each text is said once
  (host step 3 has them told again); a "Sí, adjuntarla"
  that fails on Drive while the receipt is being dropped still says GA-635 after GA-654.

## Texts (proposals, built as written; the owner may overrule any)

| Id     | Text                                                                                                                                                                                                          | Buttons               |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------- |
| GA-653 | No es un gasto                                                                                                                                                                                                | (button title)        |
| GA-654 | Entendido: la {kind} {doc} de {issuer} no es un gasto de la empresa. No la registro ni pregunto más por ella. Si lo es, regístrala con /gastos.                                                               |                       |
| GA-655 | Entendido: la {kind} {doc} de {issuer} no es un gasto de la empresa. No la registro ni pregunto más por ella. Si lo es, regístrala con /gastos. Si ningún comprobante de {issuer} es un gasto, toca el botón. | "Ninguno es un gasto" |
| GA-656 | Ninguno es un gasto                                                                                                                                                                                           | (button title)        |
| GA-657 | Listo: no registro ni pregunto por los comprobantes de {issuer}, tampoco por los que esperaban. Si alguno es un gasto, regístralo con /gastos.                                                                | "Deshacer" (GA-608)   |
| GA-658 | Listo: vuelvo a preguntar por los comprobantes de {issuer} que lleguen. Los que dejé de lado siguen así: si alguno es un gasto, regístralo con /gastos.                                                       |                       |

GA-653 is 14 characters and GA-656 is 19; a button title holds 20. Every text from GA-612 to GA-652 is used as it
is: only their buttons change.

## Questions for the owner (the plan builds the defaults)

The owner asked on 2026-12-25 for the recommended answer to be taken for a plan's questions. Each default below is
built; the last step records them in the roadmap, and the final message lists them so one can be overruled.

1. **The button's words.** "No es un gasto": the roadmap's "No es un gasto de la empresa" does not fit a button
   (20 characters). The answer says the whole sentence. Default: yes.
2. **Where it is.** On every message about a receipt that has no expense yet, as the last button. On the first
   question (GA-612, GA-613) it takes the place of "Después", which only answered "Queda para después" there:
   not answering does the same. The other way: keep "Después" and have four buttons, which WhatsApp shows as a
   list, so "Registrar" would take two taps there. Default: three buttons, no "Después" on the first question (it
   stays on the category and name questions).
3. **Who may tap.** The receipt's sender while they hold `gastos`, or an admin. The owner is not told when another
   person drops a receipt they sent; the receipt's row keeps who did. Default: yes.
4. **No confirmation.** One tap drops the receipt; nothing was written, and a mistake is fixed with `/gastos`.
   Default: yes.
5. **For good.** A dropped receipt is not asked about again, also when the same document is sent again. A bank
   payment that fit it is free again: the bank's own question asks about it as about any unregistered payment.
   Default: yes.
6. **The vendor.** Only an admin is offered "Ninguno es un gasto", on the answer to their own drop. It also drops
   the receipts of that vendor that wait now, and later ones are taken with no message at all. What it costs: a
   real expense of that vendor is then never proposed; only the bank's question about its payment and the monthly
   check show it. And an expense of that vendor written by hand gets its invoice only through the daily search
   (R-G20), not the minute the receipt arrives. Default: yes.
7. **"Deshacer"** on the answer to "Ninguno es un gasto" takes the vendor back for the receipts that arrive
   later; the ones already dropped stay dropped. There is no list of remembered vendors. Default: yes.
8. **To tell:** the vendor is remembered by its RUC. Its catalog entry and `/gastos` work as before.
9. **To tell:** what stays open after this last phase (the design note "Still left out").
10. **To tell:** the receipts that wait when this is deployed were told before the button existed. Host step 3
    counts them and, with the owner's GO, has them told again.

## Step 1: the rules and the texts `[inline: spec wording and user-facing copy]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`,
`tests/unit/test_expenses_texts.py`.

In the spec:

- The section's opening lines: phase 6 adds R-G68.
- R-G20's last sentence: the daily search also leaves out, for an expense, the document of a receipt dropped
  after GA-631 asked about that expense or GA-616 named it (R-G68). Section 3: `asked_expense` is the expense
  GA-631 last asked about or GA-616 last named.
- R-G57: the receipts left without a message gain "a receipt of a vendor an admin said has no expenses (R-G68)",
  and the list says that this is looked at after "already in Gastos".
- R-G60: the first message's buttons are "Registrar" or "Sí, con propina", "No es ese pago" and "No es un gasto"
  (GA-653, R-G68). "Después" is on the category and the name only, where it ends them as before; its button on a
  first message sent before still answers GA-601.
- R-G61: GA-623, GA-615, GA-647 and GA-627 carry "No es un gasto" last; the PDF copy is kept "until the receipt is
  done, dropped (R-G68) or its invoice is forgotten".
- R-G63: GA-631 and GA-616 carry "No es un gasto", but not the GA-616 that answers a tap; a filing under way for
  a receipt dropped meanwhile files nothing and says nothing.
- R-G64: the list's last row is "No es un gasto", after "Ninguno de esos"; with eight lines that is ten rows.
- R-G67's last sentence: a receipt without its PDF copy is told GA-616, "which carries only 'No es un gasto'
  (R-G68)" in place of "which has no button".
- New R-G68 (not an expense): which texts carry GA-653 and where; the tap stands while the receipt is `waiting`
  or `asked`, whatever was told last, for the sender while they hold `gastos` or an admin, and is an old button
  otherwise; a receipt whose document Gastos has by then (R-G57) becomes `known` and the answer is GA-626; else
  the receipt becomes `dropped`, keeps who said it, loses its line and is never looked at again; nothing is
  written to the book or to Drive; a line it held is free (R-G58, R-G45); its PDF copy is removed; the same
  document under another invoice is `known` (R-G57); the daily search still leaves its document out for the
  expense GA-631 asked about or GA-616 named (R-G20) and finds it for any other; a category or name being asked
  ends (the
  dropper's about that receipt at once, any other at its next answer, with the home); the answer is GA-654, or
  GA-655 with "Ninguno es un gasto" (GA-656) for an admin; that tap stands for an admin while the receipt is
  `dropped` and the vendor is not remembered, keeps the RUC, drops that vendor's `waiting` and `asked` receipts
  and answers GA-657 with "Deshacer" (GA-608); a later receipt of a remembered RUC is saved `dropped` with no
  copy and no message, after the "already in Gastos" check; "Deshacer" stands for an admin while the RUC is
  remembered, removes it and answers GA-658, and the receipts already dropped stay dropped; a dropped receipt is
  deleted with its capture invoice and releases no `known` copy.
- New decision E-D860, dated 2026-12-26: the design notes "The tap is read against the row as it is now", "A
  receipt Gastos has by then is not dropped", "A new state, `dropped`", "The vendor is keyed by RUC", "No
  confirmation" and why "Después" left the first question, each in a sentence.
- Section 3: `expenses_captured.state` gains `dropped`, and `person` is, on a `dropped` row, who dropped it (null
  when the vendor was remembered before the receipt came); new row `expenses_captured_dropped`: `ruc` (primary
  key), `issuer_name`, `person` (who said it), `said_at` (the database's clock). The notes under the table: the
  state and the table come with migration `0093`; `invoice forget` and `reset` leave the rows of
  `expenses_captured_dropped`.
- Section 4: GA-653 to GA-658.

In the catalog: the same six texts; `PIECES` gets `capture_drop` (GA-653) and `capture_drop_vendor` (GA-656), and
both ids join the ids given `LABEL` beside GA-638, GA-639, GA-644 and GA-648. In `test_expenses_texts.py`,
`CAPTURE_IDS` runs to 658 and `CAPTURE_TITLES` gets the two pieces. `test_text_style.py` is run, not changed.

Cases (R-G68): each id from GA-612 to GA-658 is in the catalog and equals its spec row; `capture_drop` and
`capture_drop_vendor` fit 20 characters.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/unit/test_text_style.py`

## Step 2: the state and the table `[worker]`

Files: `migrations/versions/0093_captured_dropped.py` (new), `tests/integration/test_expenses_schema.py`,
`tests/integration/test_schema.py`, `tests/integration/expenses_db.py`.

- Migration `0093`, revises `0092`, plain SQL through `op.execute`. Upgrade: drop the state CHECK of
  `expenses_captured` and add it again with `'dropped'` as a seventh state (the constraint is the unnamed column
  CHECK of `0090`; read its name from `pg_constraint` on the dev database before writing it, expected
  `expenses_captured_state_check`, and keep that name); then
  `CREATE TABLE expenses_captured_dropped (ruc text PRIMARY KEY, issuer_name text NOT NULL, person text NOT NULL,
said_at timestamptz NOT NULL DEFAULT now())`. Downgrade: drop the table, set `dropped` rows to `known`, put the
  six-state CHECK back. The module docstring says why it is expand-only (the design note "Migration `0093`").
- `tests/integration/test_schema.py`: `EXPECTED_TABLES` gains `expenses_captured_dropped`, beside
  `expenses_captured`.
- `tests/integration/expenses_db.py`: `_EXPENSES_TABLES` gains it, so `clear_expenses` empties it and a
  remembered RUC does not reach the next test. It has no foreign key, so its place in the tuple is free.
- `tests/integration/test_expenses_schema.py`: the test that counts the module's tables empty (today
  `[0] * 11`) counts twelve.

Cases (R-G68), in `test_expenses_schema.py`:

- a row of `expenses_captured` with state `dropped` is accepted and one with state `gone` is refused.
- `expenses_captured_dropped`: a second row of the same RUC is refused; `said_at` is set by the database, within
  a minute of `now()`; a row with no `issuer_name` or no `person` is refused.
- the test that counts the module's tables empty inserts a row of `expenses_captured_dropped` before
  `clear_expenses` and counts it among the twelve.

Test: `uv run pytest -q tests/integration/test_expenses_schema.py tests/integration/test_schema.py`

## Step 3: the store `[worker]`

Files: `src/invoicebot/modules/expenses/capture_store.py`, `tests/integration/test_expenses_capture_store.py`,
`tests/integration/test_expenses_invoices.py`.

- Four functions, none commits:
  - `async def vendor_dropped(conn, ruc: str) -> bool`: whether the RUC is in `expenses_captured_dropped`.
  - `async def drop_vendor(conn, ruc: str, issuer_name: str, person: str) -> None`: insert the row,
    `ON CONFLICT (ruc) DO NOTHING`.
  - `async def undrop_vendor(conn, ruc: str) -> str | None`: `DELETE ... RETURNING issuer_name`; None when the RUC
    was not there.
  - `async def drop_open(conn, ruc: str, person: str) -> None`: one `UPDATE` that sets `state = 'dropped'`,
    `person` to that person, the four line columns to NULL and `tapped = false` on the rows of that RUC whose
    state is `waiting` or `asked`.
- `_ASKED_DOCS`: beside the `waiting` branch, which is not changed, a branch for
  `state = 'dropped' AND told IN (GA-631, GA-616) AND asked_expense = <the expense>` (GA-616's id as a constant
  beside `EXPENSE_QUESTION`). `asked_docs`'s docstring and the constant's comment say that a dropped receipt
  keeps its document out for the expense that held it (R-G68).
- The module docstring and `Captured`'s name the `dropped` state and what `person` is on such a row (R-G68).
  `open_rows`, `held_lines`, `listed_lines` and `same_document` are not changed.

Cases (R-G68), in `test_expenses_capture_store.py` unless said:

- `vendor_dropped` is False for an unknown RUC and True after `drop_vendor`.
- `drop_vendor` twice with another name and person keeps the first row.
- `undrop_vendor` returns the saved name, after which `vendor_dropped` is False; for an unknown RUC it returns
  None.
- `drop_open`: a `waiting` row and an `asked` row with a line, both of the RUC, become `dropped` with no line,
  `tapped` false and `person` the one passed; rows of that RUC that are `ready`, `opened`, `done` and `known`,
  and a `waiting` row of another RUC, are unchanged, their `person` too.
- after it `held_lines` no longer has the asked row's line, `open_rows` returns neither row, and `same_document`
  is True for a dropped row's document.
- `save` then `get` of a row with state `dropped` returns it unchanged.
- `asked_docs` for expense 7: it holds the document of a `dropped` row told GA-631 with `asked_expense` 7; it
  does not hold that of a `dropped` row told GA-631 about expense 8, nor that of a `dropped` row told GA-615;
  it holds that of a `dropped` row told GA-616 with `asked_expense` 7, and not that of a `waiting` row told
  GA-616 about 7 (the search files that one as today); a `waiting` row told GA-631 about 7 and a row that
  refused 7 are held as before.
- in `test_expenses_invoices.py`, also: a receipt told GA-616 about the waiting expense and then set `dropped`
  is not filed on it (today's `("waiting", "GA-616")` case still files); the docstring that says only a waiting
  receipt told GA-631 holds the document back is reworded.
- in `test_expenses_invoices.py`, beside the test that a `known` or `done` row frees its document: a receipt
  asked GA-631 about the waiting expense and then set `dropped`: the daily search files nothing on that expense
  and sends no GA-020 about that document.

Test: `uv run pytest -q tests/integration/test_expenses_capture_store.py
tests/integration/test_expenses_invoices.py`

## Step 4: a remembered vendor's receipt is taken as dropped `[worker]`

Files: `src/invoicebot/modules/expenses/capture_take.py`, `tests/integration/test_expenses_capture_take.py`.

- `_take_one`: in the first transaction, after `_has_document` says no, `capture_store.vendor_dropped(conn,
receipt.issuer_ruc)` saves `_row(receipt, "dropped", receipt.currency)` and returns. No copy is kept and the
  PDF is not read. In the second transaction, after the copy and the read, `vendor_dropped` is asked again: when
  an admin remembered the vendor meanwhile the row is saved `dropped` with the currency read, and the next run
  sweeps its copy.
- `_FORGOTTEN_WITH_ITS_INVOICE` gains `dropped`, and `_forget_gone` releases the document only for a state that
  is neither `known` nor `dropped`.
- The module docstring and the two functions' name the third outcome (R-G68).

Cases (R-G68):

- a receipt of a remembered RUC is saved `dropped`; no copy is on disk and the reader was not called.
- a receipt of a remembered RUC whose document an expense already has is saved `known`.
- a receipt of another RUC is saved `waiting` with its copy, as before.
- a `dropped` row whose capture invoice was deleted is deleted; a `known` row of the same document, whose own
  invoice is still there, stays `known`.
- a second receipt of a dropped row's document, from a RUC that is not remembered, is saved `known`.
- a row set to `dropped` after its copy was kept: the next `take` removes the copy.
- the vendor is remembered while the PDF is read (the test's reader inserts the RUC when it is called): the
  receipt is saved `dropped`, and the next `take` removes its copy.

Test: `uv run pytest -q tests/integration/test_expenses_capture_take.py`

## Step 5: the button on every text about a waiting receipt `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/capture_task.py`, `src/invoicebot/modules/expenses/screens_captured.py`,
`tests/integration/test_expenses_capture_task.py`, and the capture tests that assert a message's exact buttons
(`tests/integration/test_expenses_capture_flow.py`, `test_expenses_capture_pick_flow.py`,
`test_expenses_capture_other_flow.py`, `test_expenses_capture_channels.py`): each such assertion gains the
button; on GA-612 and GA-613 it takes the place of "Después". None is loosened. Also
`src/invoicebot/modules/expenses/capture_open.py` and `tests/integration/test_expenses_capture_open.py`, for the
expense GA-616 names.

- `capture_task.drop_button(texts, row) -> Button`, beside `cash_buttons`:
  `screens.button("capdrop", texts[PIECES["capture_drop"]], str(row.invoice_id))`, with a docstring (R-G68).
- `capture_task._say` sends `(*buttons, drop_button(task.texts, receipt))`: every waiting text it says (GA-616,
  GA-623, GA-615, GA-647, GA-627, GA-631, GA-636, GA-637) ends with the button. Its docstring says so.
- `capture_task._ask`: the button takes the place of `later_button`, which leaves the first question.
  `later_button` stays on the category and the name, and its docstring says so; the `caplater` screen is not
  changed.
- `screens_captured.book_row_first`: GA-627's buttons are `(*cash_buttons, drop_button)`.
- GA-616 names its expense on the row (the design note "The daily search"): `capture_task._settle_awaited` saves
  `asked_expense` with the awaited expense's id when it says GA-616, and `capture_open._back_to_waiting` takes
  that id and saves it with its GA-616. Every reader of `asked_expense` also asks for GA-631, so nothing else
  changes. `_back_to_waiting`'s GA-616 gets no button (the design note "One button").
- The comment above `caplater` ("on any message of the question") and the one in
  `test_expenses_capture_channels.py` about the first message's "Después" are reworded.
- The screen itself is step 6's. The module docstrings of both files name the button.
- A test that taps "Después" on a first message taps it from now on as the button of a message sent before
  (`caplater`, built with `later_button`): the case stays, with the same result.

Cases (R-G68), in `test_expenses_capture_task.py` unless said:

- a receipt told GA-616 by the task has `asked_expense` that expense's id; in `test_expenses_capture_open.py`,
  one sent back to waiting with GA-616 after a tap has it too.
- GA-612: "Registrar", "No es ese pago", "No es un gasto", in that order and no "Después"; the third's id ends
  with the receipt's id alone. GA-613 the same with "Sí, con propina".
- in `test_expenses_capture_flow.py`: a first message's "Después" from before still answers GA-601 and leaves
  the receipt asked; the category question still carries "Después".
- GA-615 to an admin, currency known: "Elegir el pago", "Fue en efectivo", "No es un gasto". Currency unknown:
  "Elegir el pago", "Efectivo en soles", "Efectivo en dólares", "No es un gasto".
- GA-647, GA-623 and GA-627: the cash button, then "No es un gasto".
- GA-616: "No es un gasto" alone.
- GA-631: "Sí, adjuntarla", "No, es otro gasto", "No es un gasto".
- GA-636 with eight lines that fit: eight rows, "Ninguno de esos", "No es un gasto" (ten); GA-637 with two: four
  rows.
- in `test_expenses_capture_flow.py`: a cash tap answered with GA-627 (`book_row_first`) carries the cash button
  and "No es un gasto".

Test: `uv run pytest -q tests/integration/test_expenses_capture_task.py
tests/integration/test_expenses_capture_open.py
tests/integration/test_expenses_capture_flow.py tests/integration/test_expenses_capture_pick_flow.py
tests/integration/test_expenses_capture_other_flow.py tests/integration/test_expenses_capture_channels.py`

## Step 6: the tap drops the receipt `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured_drop.py` (new),
`src/invoicebot/modules/expenses/screens_captured.py`, `src/invoicebot/modules/expenses/handler.py`,
`tests/integration/test_expenses_capture_drop_flow.py` (new).

- `screens_captured.py`: `_close_flow` becomes `close_flow` (no module here imports another's underscore name);
  `_still_asked_line` shows the home, as it does for a question now asked to someone else, when the row is
  `dropped`; `_why_not_filed` returns None when the held row is `dropped`. Their docstrings say so (R-G68).
- New module `screens_captured_drop.py`, imported by `handler.py` as `screens_captured_tip` is. Its docstring: a
  person's word that a captured receipt, or every receipt of its vendor, is not a company expense (R-G68).
- Screen `capdrop`, arg `<invoice id>` (`[0-9]{1,18}`, bounded as `screens_captured.ARG`'s id is). The row is
  read locked. It stands when the row is `waiting` or `asked` and
  `rights.allowed(ctx.areas, "change", person=ctx.person, created_by=row.sender)`; else the stale screen
  (`screens_proof.stale`). Then, when `capture_store.in_gastos` says Gastos has the document (called with the
  ceiling `capture_open._already_there` uses): save `replace(row, state="known", line=None, tapped=False)`,
  `screens_captured.close_flow(ctx, row.invoice_id)` and answer GA-626. Else: save
  `replace(row, state="dropped", person=ctx.person, line=None, tapped=False)`;
  `screens_captured.close_flow(ctx, row.invoice_id)`; answer with the receipt's `kind`, `doc` and `issuer`
  (`capture_task.receipt_values`): GA-655 with the button `capnever` (`PIECES["capture_drop_vendor"]`, arg the
  receipt's id) when the person holds every area of `rights.OWNER_AREAS`, else GA-654 with no button. The
  `capnever` screen is step 7's.

Cases (R-G68), a factura of a known vendor, S/ 112.80, sent by a person who holds `gastos`:

- told GA-615, the sender taps: the row is `dropped` with the sender as `person`, the answer is GA-654 with no
  button, no expense, payment or book row exists.
- an admin drops a receipt another person sent: `person` is the admin.
- the receipt waits (told GA-631) and its document was filed on that expense, the row not yet `done`: the tap
  saves `known` and answers GA-626; no GA-654 or GA-655 is said.
- the receipt waits (told GA-615) and a person wrote the expense with that number since: the same.
- asked GA-612 to an admin about a bank line, the admin taps: `dropped` with no line, GA-655 with "Ninguno es un
  gasto"; `held_lines` is empty; the next run of the task says nothing and the row is unchanged.
- a tap on GA-623, on GA-627, on GA-616, on GA-631 and on a list (GA-636): each drops the receipt.
- the receipt was answered "No es ese pago" (told GA-624, `waiting`): the button of the first message drops it.
- a receipt told GA-619: the button of its first message drops it.
- the row is `ready`, `opened`, `done`, `known` or `dropped`: the stale screen, the row unchanged.
- a person who holds `gastos` and did not send the receipt; the sender after losing `gastos`; an arg that is not
  a number; an id with no row: the stale screen.
- the person tapped "Registrar" and is asked the category, then taps "No es un gasto" on the first message:
  `dropped`, the focus is closed, a category tap after it is the stale screen and text written next is not read
  as a name.
- an admin drops the receipt while the sender is asked the category: the sender's category tap shows the home,
  not GA-626, and nothing is registered.
- "Sí, adjuntarla" was tapped and the receipt is dropped before the filing runs: nothing is filed and no GA-635
  is said.
- after a drop the older messages' "Fue en efectivo", "Elegir el pago", a list row, "Ninguno de esos" and "Sí,
  adjuntarla" are the stale screen.
- after a drop the next `take` removes the PDF copy, and the same document under a new capture invoice is saved
  `known` with nothing said.

Test: `uv run pytest -q tests/integration/test_expenses_capture_drop_flow.py
tests/integration/test_expenses_capture_flow.py`

## Step 7: "Ninguno es un gasto" and "Deshacer" `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured_drop.py`,
`tests/integration/test_expenses_capture_drop_flow.py`.

- Screen `capnever`, arg `<invoice id>` as `capdrop`'s. The row is read locked. It stands when the row is
  `dropped`, the person holds every area of `rights.OWNER_AREAS` and `capture_store.vendor_dropped` is False;
  else the stale screen. Then `capture_store.drop_vendor(conn, row.ruc, row.issuer_name or row.ruc, ctx.person)`
  and `capture_store.drop_open(conn, row.ruc, ctx.person)`; answer GA-657 with `issuer` and the button `capundo`
  (`PIECES["offer_undo"]`, arg the RUC). No focus is closed here (the design note "Drafts and jobs").
- Screen `capundo`, arg a RUC (`[0-9]{11}`). It stands when the person holds every area of `rights.OWNER_AREAS`
  and `capture_store.undrop_vendor` returns a name; else the stale screen. Answer GA-658 with that name as
  `issuer`.

Cases (R-G68), the admin has dropped a factura of vendor A and was answered GA-655:

- "Ninguno es un gasto": `expenses_captured_dropped` has A's RUC with the name and the admin; another receipt of
  A told GA-615 and one asked GA-612 are `dropped` with no line and the admin as `person`; a receipt of A that
  is `ready` and a `waiting` receipt of vendor B are unchanged; the answer is GA-657 with "Deshacer".
- the admin tapped "Registrar" on another receipt of A and is asked its category, then taps "Ninguno es un
  gasto": that receipt is `dropped`, and the category tap after it shows the home with nothing registered.
- then a new factura of A arrives with a bank line of its exact total, A in the catalog with a usual category
  (R-G60 would open it alone): a run of the task saves it `dropped`, says nothing, opens nothing and keeps no
  copy.
- a second tap on "Ninguno es un gasto": the stale screen, one row in the table.
- `capnever` by a person who holds `gastos` and not `admin`, and on a row that is `waiting` or `known`: the stale
  screen, nothing saved.
- "Deshacer": the table is empty, the answer is GA-658 naming A; the receipts dropped before stay `dropped`; the
  next factura of A is saved `waiting` and told as usual.
- a second tap on "Deshacer"; a tap by a person who is not an admin; an arg of ten digits or with a letter: the
  stale screen.
- after "Deshacer" the "Ninguno es un gasto" of the first answer remembers A again.

Test: `uv run pytest -q tests/integration/test_expenses_capture_drop_flow.py`

## Step 8: the worked examples, end to end `[inline: the end-to-end cases]`

Files: `tests/integration/test_expenses_capture_drop_flow.py`,
`tests/integration/test_expenses_capture_channels.py`.

Cases (the roadmap's "Done when" for phase 6):

- **A dropped receipt is never asked again.** A factura of a known vendor arrives and the statement has its
  payment: GA-612 with three buttons. "No es un gasto": GA-655. Three more runs of the task say nothing about it.
  The bank line is held by no receipt. The same document sent again under a new capture invoice is `known` and
  nothing is said. No expense, no book row and no file in the order folder exist, and the PDF copy is gone.
- **The vendor.** "Ninguno es un gasto": GA-657. The vendor's next factura, with its payment in the statement,
  is taken, nothing is said and nothing opens.
- **Taken back.** "Deshacer": GA-658. The factura after that is asked with GA-612.
- **Channels.** GA-612 is sent on both channels as three buttons, not a list; GA-615 for a receipt of unknown
  currency is sent on Telegram as four buttons and on WhatsApp as a list of four rows; GA-636 with eight lines
  has ten rows; GA-616, GA-631, GA-655 and GA-657 are sent on both with every title, id and description within
  the channel's limits.

Test: `uv run pytest -q tests/integration/test_expenses_capture_drop_flow.py
tests/integration/test_expenses_capture_channels.py`

## Step 9: the platform map and the roadmaps `[inline: doc wording]`

Files: `docs/platform-map.md`, `docs/plan-erp-capture-gastos.md`, `docs/plan-erp.md`.

The map's captured-receipts flow gains the drop and the remembered vendor (R-G68), and names
`screens_captured_drop.py` and `expenses_captured_dropped`. The roadmap's spec line runs to R-G68, E-D860 and
GA-658; it marks phase 6 built, records the ten questions under "Questions the owner answered" as "the owner
asked for the recommended answer", and replaces "For phase 6's plan" and "Left by phase 5" with one list, "Still
open after phase 6": the notes of phases 2, 4 and 5 as they stand, with the two this phase changes (the design
note "Still left out") and its own, each as that note writes it. `docs/plan-erp.md`'s E4f row runs to R-G68.

Test: `npx prettier --check docs/platform-map.md docs/plan-erp-capture-gastos.md docs/plan-erp.md`

## After merge (host steps)

The session operator does these, with the owner's GO. The host steps of phases 2 to 5 come first if they are
still open.

1. Deploy with `deploy/deploy-live.sh`. It runs migration `0093`, which widens a CHECK and adds a table. If the
   deploy rolls back, the previous image leaves dropped receipts alone and asks about a remembered vendor's new
   receipts as before, until the new image is back.
2. Check the journal for one run of the `capture` task with no warning, then open `/gastos`.
3. The receipts told before this deploy have no "No es un gasto", and each text is said once. Count them:
   `SELECT state, told, count(*) FROM expenses_captured WHERE state IN ('waiting', 'asked') GROUP BY 1, 2`. With
   the owner's GO, set `told = NULL` on the `waiting` and `asked` rows told GA-615, GA-647, GA-623, GA-627,
   GA-616, GA-631, GA-636 or GA-637 (nothing reads `told` while a row is `asked`, and a row that loses its line
   keeps it): the next run tells each waiting one again, with the button. Run it just after a `sync` run and away
   from the daily task's hour, or with the bot stopped: until the next `capture` run a list's lines and a
   document GA-631 asked about are not held back. Leave the rows told GA-619 (their question is closed) and
   GA-624, GA-625, GA-634 or GA-646 (their next text comes by itself). An `asked` row keeps its old question:
   name those to the owner.
4. When the owner next gets a question about a receipt that is not an expense, expect "No es un gasto" on it,
   GA-655 after the tap, and no further message about that receipt. Until then the test suite's worked example
   stands in.

## Changed by the finish review

Full tier, `py-code-reviewer` and `py-security-auditor` on the whole diff: no Critical, no High, 1 Medium, 2 Low
and 1 Nit fixed in one round; no new decision. The re-review of the fixes found nothing to fix.

- Fixed (Medium): the daily search (R-G20) left a dropped receipt's document out for the expense that held it only
  while the receipt's last text was GA-631 or GA-616. A receipt asked about an expense, told GA-615 after a part
  payment and then dropped was offered for that expense again. The document now stays out whatever was told since.
  This replaces step 3's case "a dropped row told GA-615 is not held": the spec (R-G20, R-G68) has no such
  condition.
- Fixed (Low): a receipt of a remembered vendor could stay `waiting` or `asked`, when it was taken while "Ninguno
  es un gasto" was tapped or set waiting again after it. The task now drops it when it decides it, with nobody as
  its person.
- Fixed (Low, Nit): the `Captured` docstring says who writes and reads `asked_expense`; the platform map says a
  purge or a reset leaves `expenses_captured_dropped`.

Left as built, for the owner to overrule:

- A `gastos` holder drops their own receipt and only they are told (question 3); no screen lists dropped receipts.
- The sender's old "No es un gasto" can end a GA-631 question that was put to the owner about the owner's expense.
- GA-655 and GA-657 name the vendor, not the RUC it is remembered by.
- A receipt dropped by itself for a remembered vendor has no person, and "Deshacer" deletes who remembered it.
- GA-623, GA-627 and GA-647 say "toca el botón" and now carry two buttons ("Fue en efectivo", "No es un gasto").
- A receipt keeps one expense, the last that GA-631 asked about or GA-616 named. One asked about an expense, then
  about a second one, and dropped can still be offered for the first by the daily search (the re-review's nit).
- Not verified: two rows of one vendor whose capture invoice is gone, swept while "Ninguno es un gasto" is tapped,
  may lock each other; the database ends one of the two and the task runs again a minute later.
