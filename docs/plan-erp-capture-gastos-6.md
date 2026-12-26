# A captured company receipt opens its expense, phase 6: "No es un gasto"

Roadmap: `docs/plan-erp-capture-gastos.md`. Needs phase 5 (`docs/plan-erp-capture-gastos-5.md`) merged. It is the
roadmap's last phase. After it a person can say, with one tap on any message about a captured receipt, that the
receipt is not a company expense: nothing is registered and it is never asked about again. An admin can then say
the same for every receipt of that vendor, and take it back.

## Design notes

- **One button, "No es un gasto" (GA-653), on every text about a receipt that has no expense yet.** The roadmap
  calls it "No es un gasto de la empresa"; a button title holds 20 characters, so the button is the short form
  and the answer says the whole sentence. It is the last button of GA-615, GA-647, GA-623, GA-627, GA-616 (which
  had none), GA-631 and the lists GA-636 and GA-637, and it comes before "Después" on GA-612 and GA-613. The
  pages of "Elegir el pago" (GA-640, GA-641, GA-649 to GA-651) do not carry it: they are full, and the text they
  come from has it.
- **What that does to the button counts.** WhatsApp shows up to three reply buttons and turns four or more into a
  list of up to ten rows (`channels/whatsapp/transport.py`). GA-612 and GA-613 get a fourth button, so on WhatsApp
  the first question becomes a list: "Registrar" takes two taps there. GA-615 for a receipt of unknown currency
  has four too ("Elegir el pago", two cash buttons, this one). A list of eight lines, "Ninguno de esos" and this
  button is ten rows, WhatsApp's most. Every other text stays at three or fewer. Telegram shows them all as
  buttons.
- **The tap is read against the row as it is now.** The button carries only the receipt's id. It stands while
  the receipt is `waiting` or `asked`, whatever text was told last, so the button of an older message still
  works after GA-624, GA-625, GA-634, GA-646 or GA-619, which carry no button of their own. A receipt that is
  `ready`, `opened`, `done`, `known` or already dropped answers as an old button: its expense exists or is being
  opened.
- **Who may tap.** The receipt's sender while they hold `gastos`, or an admin: the right the cash button has
  (`rights.allowed(..., "change", created_by=row.sender)`). Whoever is asked a question is one of the two (the
  sender when they hold `gastos`, else the owner).
- **A new state, `dropped`.** Not `known`: that state says Gastos already has the document, and `release_document`
  frees `known` copies. A dropped row keeps its document, so the same document sent again in another photo is
  `known` at once and nothing is said (`capture_store.same_document` reads every state). The row loses its bank
  line and `tapped`. A line it held is free again: another receipt may take it, and the bank's own
  unregistered-payment question asks about it as about any other. The PDF copy goes at the next run
  (`drive.sweep_captured` keeps the copies of open receipts only). No expense, book row or Drive file is written
  or removed.
- **A dropped receipt goes with its capture invoice**, as a `known` one does, and releases nothing: a `known` copy
  of its document stays `known`, so forgetting the invoice does not bring the question back.
- **No confirmation.** One tap drops. Nothing is written to the book, and the answer (GA-654) says how a mistake
  is fixed: the expense is written with `/gastos`.
- **The vendor is an admin's word (GA-656, "Ninguno es un gasto").** An admin's drop is answered with GA-655,
  GA-654 plus that button. The tap keeps the vendor's RUC in a table of its own, `expenses_captured_dropped`, and
  drops the receipts of that RUC that are `waiting` or `asked` at that moment, in one statement. From then on
  `capture_take` saves a new receipt of that RUC as `dropped`, with no PDF copy, no currency read and no message,
  also when R-G60 would have opened it with no question. The document check comes first, so a document Gastos
  already has is still `known`.
- **The vendor is keyed by RUC, not by a catalog entry.** A receipt's issuer may not be in the catalog, and the
  catalog entry keeps working: `/gastos` for that vendor is as before.
- **"Deshacer" (GA-608, the shared piece `offer_undo`).** GA-657, the answer to the vendor tap, carries it. It
  removes the RUC from the table and answers GA-658. Only later receipts are asked again: the ones already
  dropped stay dropped. Its button carries the RUC (11 digits), not a receipt's id, so it still works when that
  receipt's row is gone. After it the "Ninguno es un gasto" of the older GA-655 works again.
- **Drafts and jobs that were under way.** The dropper's own category or name question is closed
  (`screens_captured.close_flow`, today `_close_flow`). Another person's draft ends at their next answer with the
  home: `_still_asked_line` would answer GA-626 ("ya está en Gastos") for a dropped row, which is false, so it
  shows the home for one; the cash and pick drafts already do (`waits_for` is false). A "Sí, adjuntarla" filing
  under way files nothing (`capture_attach` requires `waiting`), and `_why_not_filed` says nothing for a dropped
  row, where today it would say GA-635.
- **Migration `0093`.** It widens the state CHECK of `expenses_captured` (as `0084` widened `k_grants`) and
  creates the table. The previous image runs against it: it names its columns, never writes `dropped`, and passes
  over rows in a state it does not list (`open_rows`, `_forget_gone` and `_decide` name their states). It does
  not read the new table, so during a rollback a receipt of a remembered vendor is asked as before. If another
  lane takes `0093` first, the number is the next free one.
- **Still left out.** Everything the roadmap carries from phases 2, 4 and 5 stays as it is and is written into the
  roadmap as "Still open after phase 6" (step 8). Two of those notes change: a receipt told GA-616 now has a
  button, though only this one; and a receipt that waits for nothing (GA-627's row is its own purchase typed by
  hand, or a hand row in the other currency cites it) still waits with no further message. Tapping "No es un
  gasto" closes such a receipt too, though the words do not fit it. The owner is not told when another person
  drops a receipt. There is no screen that lists the remembered vendors: "Deshacer" on GA-657 is the only door.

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
2. **Where it is.** On every message about a receipt that has no expense yet, as the last button, and before
   "Después" on the first question. What it costs: the first question (GA-612, GA-613) has four buttons, and
   WhatsApp shows four as a list, so "Registrar" takes two taps there; Telegram shows four buttons. The other way:
   take "Después" off the first question (not answering does the same) and keep three. Default: four buttons,
   "Después" stays.
3. **Who may tap.** The receipt's sender while they hold `gastos`, or an admin. The owner is not told when another
   person drops a receipt they sent. Default: yes.
4. **No confirmation.** One tap drops the receipt; nothing was written, and a mistake is fixed with `/gastos`.
   Default: yes.
5. **For good.** A dropped receipt is not asked about again, also when the same document is sent again. A bank
   payment that fit it is free again: the bank's own question asks about it as about any unregistered payment.
   Default: yes.
6. **The vendor.** Only an admin is offered "Ninguno es un gasto", on the answer to their own drop. It also drops
   the receipts of that vendor that wait now, and later ones are taken with no message at all. What it costs: a
   real expense of that vendor is then never proposed; only the bank's question about its payment and the monthly
   check show it. Default: yes.
7. **"Deshacer"** on the answer to "Ninguno es un gasto" takes the vendor back for the receipts that arrive
   later; the ones already dropped stay dropped. There is no list of remembered vendors. Default: yes.
8. **To tell:** the vendor is remembered by its RUC. Its catalog entry and `/gastos` work as before.
9. **To tell:** what stays open after this last phase (the design note "Still left out").

## Step 1: the rules and the texts `[inline: spec wording and user-facing copy]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`,
`tests/unit/test_expenses_texts.py`.

In the spec:

- The section's opening lines: phase 6 adds R-G68.
- R-G57: the receipts left without a message gain "a receipt of a vendor an admin said has no expenses (R-G68)",
  and the list says that this is looked at after "already in Gastos".
- R-G60: the first message's buttons are "Registrar" or "Sí, con propina", "No es ese pago", "No es un gasto"
  (GA-653, R-G68) and "Después".
- R-G61: GA-623, GA-615, GA-647 and GA-627 carry "No es un gasto" last; the PDF copy is kept "until the receipt is
  done, dropped (R-G68) or its invoice is forgotten".
- R-G63: GA-631 and GA-616 carry "No es un gasto"; a filing under way for a receipt dropped meanwhile files
  nothing and says nothing.
- R-G64: the list's last row is "No es un gasto", after "Ninguno de esos"; with eight lines that is ten rows.
- New R-G68 (not an expense): which texts carry GA-653 and where; the tap stands while the receipt is `waiting`
  or `asked`, whatever was told last, for the sender while they hold `gastos` or an admin, and is an old button
  otherwise; the receipt becomes `dropped`, loses its line and is never looked at again; nothing is written to
  the book or to Drive; a line it held is free (R-G58, R-G45); its PDF copy is removed; the same document under
  another invoice is `known` (R-G57); a category or name being asked ends (the dropper's at once, another
  person's at their next answer, with the home); the answer is GA-654, or GA-655 with "Ninguno es un gasto"
  (GA-656) for an admin; that tap stands for an admin while the receipt is `dropped` and the vendor is not
  remembered, keeps the RUC, drops that vendor's `waiting` and `asked` receipts and answers GA-657 with
  "Deshacer" (GA-608); a later receipt of a remembered RUC is saved `dropped` with no copy and no message, after
  the "already in Gastos" check; "Deshacer" stands for an admin while the RUC is remembered, removes it and
  answers GA-658, and the receipts already dropped stay dropped; a dropped receipt is deleted with its capture
  invoice and releases no `known` copy.
- New decision E-D860, dated 2026-12-26: the design notes "The tap is read against the row as it is now", "A new
  state, `dropped`", "The vendor is keyed by RUC" and "No confirmation", each in a sentence.
- Section 3: `expenses_captured.state` gains `dropped`; new row `expenses_captured_dropped`: `ruc` (primary key),
  `issuer_name`, `person` (who said it), `said_at` (the database's clock).
- Section 4: GA-653 to GA-658.

In the catalog: the same six texts; `PIECES` gets `capture_drop` (GA-653) and `capture_drop_vendor` (GA-656), and
both ids join the ids given `LABEL` beside GA-638, GA-639, GA-644 and GA-648. In `test_expenses_texts.py`,
`CAPTURE_IDS` runs to 658 and `CAPTURE_TITLES` gets the two pieces. `test_text_style.py` is run, not changed.

Cases (R-G68): each id from GA-612 to GA-658 is in the catalog and equals its spec row; `capture_drop` and
`capture_drop_vendor` fit 20 characters.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/unit/test_text_style.py`

## Step 2: the state, the table and the store `[worker]`

Files: `migrations/versions/0093_captured_dropped.py` (new), `src/invoicebot/modules/expenses/capture_store.py`,
`tests/integration/test_expenses_schema.py`, `tests/integration/test_expenses_capture_store.py`.

- Migration `0093`, revises `0092`, plain SQL through `op.execute`. Upgrade: drop the state CHECK of
  `expenses_captured` and add it again with `'dropped'` as a seventh state (the constraint is the unnamed column
  CHECK of `0090`; read its name from `pg_constraint` on the dev database before writing it, expected
  `expenses_captured_state_check`, and keep that name); then
  `CREATE TABLE expenses_captured_dropped (ruc text PRIMARY KEY, issuer_name text NOT NULL, person text NOT NULL,
said_at timestamptz NOT NULL DEFAULT now())`. Downgrade: drop the table, set `dropped` rows to `known`, put the
  six-state CHECK back. The module docstring says why it is expand-only (the design note "Migration `0093`").
- `capture_store.py`, four functions, none commits:
  - `async def vendor_dropped(conn, ruc: str) -> bool`: whether the RUC is in `expenses_captured_dropped`.
  - `async def drop_vendor(conn, ruc: str, issuer_name: str, person: str) -> None`: insert the row,
    `ON CONFLICT (ruc) DO NOTHING`.
  - `async def undrop_vendor(conn, ruc: str) -> str | None`: `DELETE ... RETURNING issuer_name`; None when the RUC
    was not there.
  - `async def drop_open(conn, ruc: str) -> None`: one `UPDATE` that sets `state = 'dropped'`, the four line
    columns to NULL and `tapped = false` on the rows of that RUC whose state is `waiting` or `asked`.
- The module docstring and `Captured`'s name the `dropped` state (R-G68). `open_rows`, `held_lines`,
  `listed_lines` and `same_document` are not changed.

Cases (R-G68):

- schema: a row with state `dropped` is accepted and one with state `gone` is refused; `expenses_captured_dropped`
  is in the test's table list; a second row of the same RUC is refused; `said_at` is set by the database, within
  a minute of `now()`.
- `vendor_dropped` is False for an unknown RUC and True after `drop_vendor`.
- `drop_vendor` twice with another name and person keeps the first row.
- `undrop_vendor` returns the saved name, after which `vendor_dropped` is False; for an unknown RUC it returns
  None.
- `drop_open`: a `waiting` row and an `asked` row with a line, both of the RUC, become `dropped` with no line and
  `tapped` false; rows of that RUC that are `ready`, `opened`, `done` and `known`, and a `waiting` row of another
  RUC, are unchanged.
- after it `held_lines` no longer has the asked row's line, `open_rows` returns neither row, and `same_document`
  is True for a dropped row's document.
- `save` then `get` of a row with state `dropped` returns it unchanged.

Test: `uv run pytest -q tests/integration/test_expenses_schema.py tests/integration/test_expenses_capture_store.py`

## Step 3: a remembered vendor's receipt is taken as dropped `[worker]`

Files: `src/invoicebot/modules/expenses/capture_take.py`, `tests/integration/test_expenses_capture_take.py`.

- `_take_one`: in the first transaction, after `_has_document` says no, `capture_store.vendor_dropped(conn,
receipt.issuer_ruc)` saves `_row(receipt, "dropped", receipt.currency)` and returns. No copy is kept and the
  PDF is not read.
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

Test: `uv run pytest -q tests/integration/test_expenses_capture_take.py`

## Step 4: the button on every text about a waiting receipt `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/capture_task.py`, `src/invoicebot/modules/expenses/screens_captured.py`,
`tests/integration/test_expenses_capture_task.py`, and the capture tests that assert a message's exact buttons
(`tests/integration/test_expenses_capture_flow.py`, `test_expenses_capture_pick_flow.py`,
`test_expenses_capture_other_flow.py`, `test_expenses_capture_channels.py`): each such assertion gains the
button, none is removed or loosened.

- `capture_task.drop_button(texts, row) -> Button`, beside `cash_buttons`:
  `screens.button("capdrop", texts[PIECES["capture_drop"]], str(row.invoice_id))`, with a docstring (R-G68).
- `capture_task._say` sends `(*buttons, drop_button(task.texts, receipt))`: every waiting text it says (GA-616,
  GA-623, GA-615, GA-647, GA-627, GA-631, GA-636, GA-637) ends with the button. Its docstring says so.
- `capture_task._ask`: the button goes between `capno` and `later_button`.
- `screens_captured.book_row_first`: GA-627's buttons are `(*cash_buttons, drop_button)`.
- The screen itself is step 5's. The module docstrings of both files name the button.

Cases (R-G68), in `test_expenses_capture_task.py` unless said:

- GA-612: "Registrar", "No es ese pago", "No es un gasto", "Después", in that order; the third's id ends with the
  receipt's id alone. GA-613 the same with "Sí, con propina".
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
tests/integration/test_expenses_capture_flow.py tests/integration/test_expenses_capture_pick_flow.py
tests/integration/test_expenses_capture_other_flow.py tests/integration/test_expenses_capture_channels.py`

## Step 5: the tap drops the receipt `[inline: conversation design]`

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
  (`screens_proof.stale`). Then: save `replace(row, state="dropped", line=None, tapped=False)`;
  `screens_captured.close_flow(ctx, row.invoice_id)`; answer with the receipt's `kind`, `doc` and `issuer`
  (`capture_task.receipt_values`): GA-655 with the button `capnever` (`PIECES["capture_drop_vendor"]`, arg the
  receipt's id) when the person holds every area of `rights.OWNER_AREAS`, else GA-654 with no button. The
  `capnever` screen is step 6's.

Cases (R-G68), a factura of a known vendor, S/ 112.80, sent by a person who holds `gastos`:

- told GA-615, the sender taps: the row is `dropped`, the answer is GA-654 with no button, no expense, payment or
  book row exists.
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

## Step 6: "Ninguno es un gasto" and "Deshacer" `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured_drop.py`,
`tests/integration/test_expenses_capture_drop_flow.py`.

- Screen `capnever`, arg `<invoice id>` as `capdrop`'s. The row is read locked. It stands when the row is
  `dropped`, the person holds every area of `rights.OWNER_AREAS` and `capture_store.vendor_dropped` is False;
  else the stale screen. Then `capture_store.drop_vendor(conn, row.ruc, row.issuer_name or row.ruc, ctx.person)`
  and `capture_store.drop_open(conn, row.ruc)`; answer GA-657 with `issuer` and the button `capundo`
  (`PIECES["offer_undo"]`, arg the RUC).
- Screen `capundo`, arg a RUC (`[0-9]{11}`). It stands when the person holds every area of `rights.OWNER_AREAS`
  and `capture_store.undrop_vendor` returns a name; else the stale screen. Answer GA-658 with that name as
  `issuer`.

Cases (R-G68), the admin has dropped a factura of vendor A and was answered GA-655:

- "Ninguno es un gasto": `expenses_captured_dropped` has A's RUC with the name and the admin; another receipt of
  A told GA-615 and one asked GA-612 are `dropped` with no line; a receipt of A that is `ready` and a `waiting`
  receipt of vendor B are unchanged; the answer is GA-657 with "Deshacer".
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

## Step 7: the worked examples, end to end `[inline: the end-to-end cases]`

Files: `tests/integration/test_expenses_capture_drop_flow.py`,
`tests/integration/test_expenses_capture_channels.py`.

Cases (the roadmap's "Done when" for phase 6):

- **A dropped receipt is never asked again.** A factura of a known vendor arrives and the statement has its
  payment: GA-612 with four buttons. "No es un gasto": GA-655. Three more runs of the task say nothing about it.
  The bank line is held by no receipt. The same document sent again under a new capture invoice is `known` and
  nothing is said. No expense, no book row and no file in the order folder exist, and the PDF copy is gone.
- **The vendor.** "Ninguno es un gasto": GA-657. The vendor's next factura, with its payment in the statement,
  is taken, nothing is said and nothing opens.
- **Taken back.** "Deshacer": GA-658. The factura after that is asked with GA-612.
- **Channels.** GA-612 with its four buttons is sent on Telegram as four buttons and on WhatsApp as a list of
  four rows; GA-615 for a receipt of unknown currency the same; GA-636 with eight lines has ten rows; GA-616,
  GA-631, GA-655 and GA-657 are sent on both with every title, id and description within the channel's limits.

Test: `uv run pytest -q tests/integration/test_expenses_capture_drop_flow.py
tests/integration/test_expenses_capture_channels.py`

## Step 8: the platform map and the roadmaps `[inline: doc wording]`

Files: `docs/platform-map.md`, `docs/plan-erp-capture-gastos.md`, `docs/plan-erp.md`.

The map's captured-receipts flow gains the drop and the remembered vendor (R-G68), and names
`screens_captured_drop.py` and `expenses_captured_dropped`. The roadmap's spec line runs to R-G68, E-D860 and
GA-658; it marks phase 6 built, records the nine questions under "Questions the owner answered" as "the owner
asked for the recommended answer", and replaces "For phase 6's plan" and "Left by phase 5" with one list, "Still
open after phase 6": the notes of phases 2, 4 and 5 as they stand, with the two this phase changes (the design
note "Still left out") and its own (the owner is not told of another person's drop; no list of remembered
vendors). `docs/plan-erp.md`'s E4f row runs to R-G68.

Test: `npx prettier --check docs/platform-map.md docs/plan-erp-capture-gastos.md docs/plan-erp.md`

## After merge (host steps)

The session operator does these, with the owner's GO. The host steps of phases 2 to 5 come first if they are
still open.

1. Deploy with `deploy/deploy-live.sh`. It runs migration `0093`, which widens a CHECK and adds a table. If the
   deploy rolls back, the previous image leaves dropped receipts alone and asks about a remembered vendor's new
   receipts as before, until the new image is back.
2. Check the journal for one run of the `capture` task with no warning, then open `/gastos`.
3. When the owner next gets a question about a receipt that is not an expense, expect "No es un gasto" on it,
   GA-655 after the tap, and no further message about that receipt. Until then the test suite's worked example
   stands in.
