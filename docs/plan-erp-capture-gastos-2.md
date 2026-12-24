# A captured company receipt opens its expense, phase 2: the behavior

Roadmap: `docs/plan-erp-capture-gastos.md`. Needs phase 1 (`docs/plan-erp-capture-gastos-1.md`) merged: the tables,
the lookup (`kernel/capture_lookup.py`), Gastos's copy of the PDF (`drive.py`), `candidates.pdf_currency`,
`capture_pick.py` and `capture_store.py`. After this phase Gastos opens a captured company receipt: expense, book row,
invoice PDF in the order folder, bank line linked. Nothing runs until step 8 wires the task.

## Design notes

- **Phases of one run.** Take the new receipts, then decide each open row, then open the ready ones. Messages and the
  row's state are saved in one transaction.
- **The env lock** (`env.lock`, not reentrant) is held while rows are decided, so the sync task cannot link a line in
  between. `after.after_message` takes it itself, so it runs outside.
- **Retry.** Opening is one transaction. Filing the PDF, writing the row to the sheet and telling come after it, and
  each is skipped when already done, so a run after a failure never makes a second expense or row. After the opening,
  finishing uses only the expenses tables, the row and Gastos's own copy, never capture's.
- **Why the PDF is not filed inside the opening transaction.** `api.file_document` creates the Drive folder and
  uploads at once; a rollback would leave the folder behind and every retry would take the next number.
- **`told`** holds the id of the last waiting text sent: GA-615, GA-616, GA-619, GA-623, GA-624 or GA-625.

## Texts (proposals: the owner reads them before step 1)

| Id     | Text                                                                                                                                                                                                            | Buttons                   |
| ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------- |
| GA-612 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. Pago en {account} el {paid}: {amount}. ¿La registro en Gastos?                                                                                          | GA-124, GA-622, "Después" |
| GA-613 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. Pago en {account} el {paid}: {amount}, con {tip} de propina. ¿Es así?                                                                                   | GA-620, GA-622, "Después" |
| GA-614 | ¿Con qué nombre corto guardo a {issuer}? Escríbelo, o toca el botón para usar "{name}".                                                                                                                         | GA-621, "Después"         |
| GA-615 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. No encuentro en el banco un pago único que coincida. Si aparece, la registro; si la pagaste en efectivo, usa /gastos.                                   |                           |
| GA-616 | Llegó la {kind} {doc} de {issuer}: {total}. Si es del gasto {number}, adjúntala ahí. Mientras ese gasto espere su {kind}, no abro otro de ese proveedor por este monto.                                         |                           |
| GA-617 | Registré la {kind} {doc} de {vendor} en {path}. Pago: {account} el {paid}: {amount}. Fila {row} del libro: {concept}. Carpeta: {folder_url} Libro: {book_url}                                                   |                           |
| GA-618 | Registré el gasto de {vendor} en {path}. Pago: {account} el {paid}: {amount}. Fila {row} del libro: {concept}. La factura quedó sin adjuntar: adjúntala desde el gasto. Carpeta: {folder_url} Libro: {book_url} |                           |
| GA-619 | SUNAT no reconoce el RUC de {issuer}. Regístralo con /gastos y, cuando te pida el RUC, toca «Sin RUC».                                                                                                          |                           |
| GA-620 | Sí, con propina                                                                                                                                                                                                 | (button title)            |
| GA-621 | Usar ese nombre                                                                                                                                                                                                 | (button title)            |
| GA-622 | No es ese pago                                                                                                                                                                                                  | (button title)            |
| GA-623 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. Si se pagó por el banco, la registro cuando llegue el estado de cuenta de ese mes.                                                                      |                           |
| GA-624 | Entendido: ese pago no es de la {kind} {doc}. Si aparece otro que coincida, te pregunto.                                                                                                                        |                           |
| GA-625 | Ese pago ya no está libre: no registré la {kind} {doc}. Si aparece otro que coincida, te pregunto.                                                                                                              |                           |
| GA-626 | La {kind} {doc} ya está en Gastos: no la registré otra vez.                                                                                                                                                     |                           |

`{kind}` is "factura" or "boleta". GA-124 is the existing "Registrar" (piece `register`) and "Después" the existing
later button (`screens.later_button`). `{total}` has no symbol when the currency is unknown. The category question
reuses GA-007, with "Después" as its last row.

## Step 1: the texts `[inline: user-facing copy]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`,
`tests/unit/test_expenses_texts.py`.

Apply the owner's corrections to the table first. Add its fifteen rows to section 4 of the spec and the same texts to
the catalog, in the file's style. Add to `PIECES` `capture_tip` (GA-620), `capture_name` (GA-621) and `capture_not`
(GA-622) and give the three the kind `LABEL` as the file does for button titles. Add a sample for each placeholder
that has none (`kind`, `issuer`, `tip`, `folder_url`, `book_url`) and a `GA-614.name` override. In
`test_expenses_texts.py` add the list of the new ids to the ones compared with the spec.

Cases (R-G60): each new id is in the catalog and equals its spec row; each of the three titles fits 20 characters.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/unit/test_text_style.py`

## Step 2: the unknown-line flow leaves a held line alone `[worker]`

Files: `src/invoicebot/modules/expenses/unknown.py`, `src/invoicebot/modules/expenses/screens_unknown.py`,
`tests/integration/test_expenses_unknown.py`.

Add `async def unheld(conn, lines) -> list[bank_api.OpenLine]` to `unknown.py`: `lines` without those whose
`(code, year, month, nn)` is in `capture_store.held_lines(conn)`. Use it for the candidates of `ask_next`, for the
lines given to `pending_question` in `screens_unknown._send_pending`, and for the lines of `_ask_month` and `_next`.
Difference questions and `run`'s linking of rows are not filtered.

Cases (R-G45, R-G58):

- a line held by an `asked` row is not asked by `ask_next`; the next line is. The same with a `ready` row.
- a `waiting` or `done` row holds nothing.
- the pending list and a month button skip a held line.
- `run` still links a held line to a new plain book row of its amount.

Test: `uv run pytest -q tests/integration/test_expenses_unknown.py`

## Step 3: open, file and tell one ready receipt `[worker:high: reasoning: crash-safe order across three transactions, the env lock, Drive and the sheet, where each failure must retry without a second expense, row or message]`

Files: `src/invoicebot/modules/expenses/capture_open.py` (new), `src/invoicebot/modules/expenses/book.py`,
`tests/integration/test_expenses_capture_open.py` (new).

In `book.py` add `async def is_held(conn, row_id: int) -> bool`, the `EXISTS` query on `k_audit` that `_record_held`
makes, and use it there.

`capture_open.py` has `async def open_ready(env: ExpensesEnv, task: TaskContext, invoice_id: int) -> None`, one
function per transaction:

1. Under `env.lock`, only when the row is `ready`. First
   `book_owner.sync_owner_rows(task.transaction, env.sheets, env.settings.book, task.now())`, so a row typed by hand a
   moment ago counts. Then transaction A, row locked and still `ready`:
   - `capture_store.in_gastos` true: save `known`; when `tapped`, notify GA-626. Stop.
   - `capture_store.awaiting_invoice` gives an expense: save `waiting` with no line; when `tapped`, notify GA-616 and
     set `told` to it. Stop.
   - the line: the one of `capture_store.unwritten_lines` with key `row.line` that still `capture_pick.fits` and is not
     `under_question`; the vendor: `catalog.vendor_by_ruc`. If either is missing: save `waiting` with no line; when
     `tapped`, notify GA-625 and set `told` to it. Stop.
   - `api.create_expense` with `rights.OWNER_AREAS`, `person=row.person`,
     `opened_at=datetime.combine(line.line.day, time(12), env.tz)` (the payment's month, E-D839),
     `short_name=api.short_name(vendor.short_name)`, `category_id=row.category_id`, and
     `NewPayment(line.line.amount, account.currency, line.line.day, account, proof_ext=None, tip=pick_tip or None)`,
     where `account` is the settings account of the line's code and `pick_tip` what `fits` returned.
   - `bank_api.link_line(conn, row.line, row_id)` with the id of `expenses.book_rows(conn, expense.id)[0]`; False
     raises and rolls all back.
   - save `opened` with `expense_id` and `currency=account.currency`, `tapped` false.
2. Still under the lock, transaction B, only when `opened`: `data = drive.read_captured(env.data_dir, invoice_id)`.
   When there is data, the expense's invoice is missing and it is not cancelled:
   `api.file_document(..., kind="invoice", label=None, ext="pdf", mime="application/pdf",
invoice=(row.kind, row.doc, row.total, row.currency))`; `InvoiceAlreadyFiled` is ignored.
3. Outside the lock: `await after.after_message(env, expense_id, person=row.person, rewrite=True)(task)`.
4. Transaction C, row locked and still `opened`, with the expense's first book row:
   - no row, `gone`, or `pending` and `book.is_held`: save `done`, no message (GA-021 or GA-056 told the owner).
   - the expense has a `folder_id` and the row is `present`: notify GA-617 (GA-618 when the invoice is still missing)
     with `record=expense.number`, `vendor` the catalog short name, `path=drive.shown_path(expense)`, `account`,
     `paid` and `amount` of the expense's payment, `row=sheet_row`, `concept=book.concept_of(expense)`,
     `folder_url=drive_links.folder_url(...)`, `book_url=drive_links.spreadsheet_url(...)` of the row's spreadsheet
     (else the configured book's); save `done` in the same transaction.
   - else leave `opened` for the next run.

`StorageUnavailable` and `StorageRefused` are not caught here.

Cases, with `FakeFolders`, `FakeSheet`, a bank line as `test_expenses_unknown.py` makes one, and rows written with
`capture_store.save` and `drive.keep_captured`:

- R-G58: ready, tip line: expense with `month` 10, row out 115.80 dated 29/10/2026 with the tip mark, line linked to
  it, PDF `Factura_FF02-2830.pdf` in the folder root, folder name with no pending suffix, one GA-617 naming the
  account, 29/10 and S/ 115.80, `done`.
- R-G57: a second call changes nothing: one expense, one row, one message.
- R-G60: no copy: invoice `missing`, concept `FACTURA PENDIENTE [+3 DE PROPINA]`, GA-618, `done`.
- R-G58: the line was linked meanwhile: no expense, `waiting`; silent when not tapped, GA-625 once when tapped.
- R-G58: an unlinked book row of the same amount appeared: the same.
- R-G57: the document is on an expense meanwhile: `known`, no expense; GA-626 when tapped.
- R-G57: a hand row citing the document is in the sheet but not yet imported: it is imported, `known`, no expense.
- R-G57: the vendor now has an expense waiting for its invoice: `waiting`, no expense; GA-616 when tapped.
- R-G60: Drive unavailable at the PDF upload: raises, expense and linked line kept, `opened`; a second call with
  Drive back files it and tells once, still one expense.
- R-G60: the sheet unavailable: `opened`, no message; a second call writes the row once and tells.
- R-G58: Drive unavailable while the month's folders are read: nothing written, still `ready`.
- R-G60: `opened` and the first row `gone`: `done`, no GA-617. The same with a held row.
- R-G61: after the opening the capture invoice and the copy are deleted: it still finishes, with GA-618.

Test: `uv run pytest -q tests/integration/test_expenses_capture_open.py`

## Step 4: take the new receipts `[worker]`

Files: `src/invoicebot/modules/expenses/capture_take.py` (new),
`tests/integration/test_expenses_capture_take.py` (new).

`async def take(env: ExpensesEnv, task: TaskContext) -> None`:

1. In one transaction: `capture_store.since`; delete the `waiting`, `asked`, `ready` and `known` rows whose invoice is
   no longer in `capture_lookup.existing(conn, capture_store.ids)`, so a receipt forgotten and sent again is new.
2. `drive.sweep_captured(env.data_dir, keep=the ids of capture_store.open_rows)`: this removes the copies of `done`,
   `known` and deleted rows.
3. `capture_lookup.company_receipts(conn, CompanyQuery(env.company_ruc, since, env.data_dir, skip=capture_store.ids))`.
4. For each, oldest id first: `capture_store.same_document` or `capture_store.in_gastos` (ceiling from
   `tip_limit_percent`): save `known`. Else, outside a transaction, `drive.keep_captured` when it has a `pdf_path`, and
   `currency = receipt.currency`, or `candidates.pdf_currency(env.reader, drive.read_captured(...), issuer_ruc, total,
candidates.company_on(env.company_ruc, task.now(), env.tz))` when a copy was kept. Then save the `waiting` row.

Cases (R-G57, R-G61):

- the first call sets the marker; a receipt created before it is never taken.
- a new receipt becomes a `waiting` row with its facts, `PEN` read from its PDF, and a copy.
- a PDF in dollars gives `USD`; an unreadable text gives NULL; no PDF gives NULL and no copy.
- already on an expense, or cited by a book row with that amount: `known`, no copy, no message. A row with another
  amount does not count.
- the same document from two senders: the oldest is `waiting`, the later `known`, in one call and across two.
- the invoice of a `waiting` row is deleted: the next call removes the row and the copy. An `opened` row stays.
- the copy of a `done` row is removed by the next call.

Test: `uv run pytest -q tests/integration/test_expenses_capture_take.py`

## Step 5: decide each receipt: open it or ask `[worker]`

Files: `src/invoicebot/modules/expenses/capture_task.py` (new),
`tests/integration/test_expenses_capture_task.py` (new).

`async def run(env: ExpensesEnv, task: TaskContext) -> None`. Return at once when `env.company_ruc` is empty. Call
`capture_take.take`. Then, holding `env.lock`, take each row of `capture_store.open_rows` oldest first, in its own
transaction with the row locked:

1. `ready` or `opened`: note its id to open.
2. `capture_store.in_gastos`: save `known`.
3. `told` is GA-619: nothing.
4. `asked`: keep it while its line is in `capture_store.unwritten_lines`, `fits` and is not `under_question`; else
   save `waiting` with no line.
5. `waiting`: `codes` are the active `env.settings.accounts` of `row.currency`, or all active ones when it is None.
   `usable` are the unwritten lines that are not in `capture_store.held_lines`, not `under_question`, and whose
   `reconcile.line_key` is not in `row.refused`. `pick = capture_pick.pick_payment(Wanted(total, issued_on, codes),
usable, tip_limit_percent)`. No pick: nothing (step 6).
6. With a pick, open with no question only when all hold: `row.currency` is known; the vendor is
   `catalog.vendor_by_ruc` and its `queries.last_category` is still among `catalog.categories` of both purposes;
   `capture_pick.silent_line(pick, all unwritten lines, the Wanted of every other waiting, asked or ready row, limit)`;
   and `covered`: `(code, year, month of issued_on)` is in `bank_api.matched_months` or `closed_months` for every code.
   Then save `ready` with the person, line and category, and note it to open.
7. Else, when that person already has an `asked` row: leave it `waiting`. Else save `asked` with the line and send
   GA-613 (tip) or GA-612 with the buttons `screens.button("cap", title, f"{invoice_id}_{line_key}")` (title
   `register` or `capture_tip`), `screens.button("capno", <capture_not>, f"{invoice_id}_{line_key}")` and
   `screens.later_button(task.texts)`.

After the lock, `capture_open.open_ready` for each noted id. `StorageUnavailable` and `StorageRefused` from one are
logged with the invoice id only and the next is taken; raise `TaskDegraded` at the end.

`person` is the row's sender when in `task.holders(conn, rights.AREA)`, else `task.owner`. `issuer` is the issuer name,
or the RUC when it is empty; `total` is `capture_pick.total_text`; amounts `names.money`; dates
`kernel.report_format.shown_date(task.settings, day)`; the account `format.account_title`.

Cases:

- R-G60: unknown vendor, tip line: `asked`, one GA-613 with three buttons; a second run sends nothing.
- R-G60: unknown vendor with an exact line, and a known vendor with no earlier expense: GA-612.
- R-G60: known vendor, last category, exact line, currency read, month in: opened and `done` with only GA-617.
- R-G60, each asks GA-612 instead: currency unknown; a second account of the currency with no statement of the month;
  the line answered `later`. With a tip: GA-613.
- R-G58: currency unknown and only a dollar line of 112.80: GA-612 names the dollar account and `USD 112.80`.
- R-G58: currency `PEN`: a dollar line of that number is not offered.
- R-G58: no question for a line answered `sale` or `gone`, under an open unknown-line question, or with an unlinked
  book row of its amount.
- R-G60: two equal receipts and one line, known vendor: neither opens alone; the older is asked, the younger waits
  with no message.
- R-G60: one person, two receipts, two lines: only the older is asked; the other after the first is `done`.
- R-G58: a refused key is not proposed again.
- R-G58: an `asked` row whose line was linked elsewhere: `waiting`, no message. One whose document reached Gastos:
  `known`.
- R-G60: a sender holding `gastos` is told; a sender without it: the owner is.
- R-G60: Drive unavailable for the first ready receipt: the second is still handled and the run raises
  `TaskDegraded`.
- R-G57: with `company_ruc` empty nothing is read.

Test: `uv run pytest -q tests/integration/test_expenses_capture_task.py`

## Step 6: what is said while a receipt waits `[worker]`

Files: `src/invoicebot/modules/expenses/capture_task.py`, `tests/integration/test_expenses_capture_task.py`.

In the `waiting` branch of step 5, each message saved with `told` in the same transaction:

- before the pick: `capture_store.awaiting_invoice(ruc, currency, total, ceiling)` names an expense: send GA-616 once
  (`told` not already GA-616) and stop.
- no pick, and some unwritten line fits but is held or under question: nothing.
- no pick, and not `covered`: send GA-623 when `told` is None or GA-616.
- no pick, and `covered`: send GA-615 unless `told` is GA-615, GA-624 or GA-625.

Cases (R-G57, R-G61):

- the vendor has an expense waiting for its invoice: GA-616 once over two runs, no expense, no question.
- that expense has 50.00 paid (total 112.80): it does not block.
- no line and the month's statement not in: GA-623 once over two runs; the statement is then matched without it:
  GA-615 once; the line then appears: the next run asks.
- no line and the month in: GA-615 once over two runs. A month closed without statement counts as in.
- currency unknown and only the dollar account's month missing: GA-623.
- a line held by another receipt's question, or under an unknown-line question: no message.
- after GA-624 or GA-625: no GA-615 and no GA-623.

Test: `uv run pytest -q tests/integration/test_expenses_capture_task.py`

## Step 7: the questions `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured.py` (new), `src/invoicebot/modules/expenses/handler.py`,
`tests/integration/test_expenses_capture_channels.py` (new).

Screens, with `screen`, `step`, `choice`, `pressed`, `ask_at`, `REASK` and `category_page` as `screens_new.py` uses
them. The draft is `screens_proof.new_draft("captured")` plus `invoice_id` and the line key. `handler.py` imports
`screens_captured` as it imports the other screen modules (with their `noqa` reason).

- `cap` and `capno` (arg `<invoice id>_<CODE:YYYY-MM:NN>`, read with `reconcile.parse_difference`; no focus needed):
  lock the row. It must be `asked` with that line, the presser `row.person` or an admin with
  `rights.allowed(..., "create")`; otherwise `screens_proof.stale`. An old message never acts on another line.
- `capno`: append the key to `refused`, save `waiting` with no line and `told` GA-624, reply GA-624.
- `cap`: the line must still be free (as step 5.4), else save `waiting`, `told` GA-625, reply GA-625. Vendor and usual
  category known: finish. Else ask GA-007 at step `capcategory` (rows `capcat`, "Más" `capcats`, last row
  `later_button`).
- `capcat`: the category must be listed. Keep it in the draft. Vendor known: finish. Else ask the name.
- The name question, step `capname`: GA-614 with the button `capuse` when `capture_pick.proposed_name` gives one,
  else GA-028; last row `later_button`. A typed line goes through `names.clean_short_name`; None asks again.
- `capuse` or a typed name: `catalog.create_vendor(ctx.conn, ctx.areas, seams.sunat,
catalog.VendorRequest(name, row.ruc), ...)` inside `seams.slots.hold()`. `VendorCreated` or `VendorExisting`:
  finish. `VendorInvalid` or `VendorNotFound`: reply GA-619, save `waiting` with `told` GA-619, close the focus.
- finish: the row must still be `asked` with the draft's line, else reply GA-626 when it is `known` and GA-625
  otherwise. Save `ready` with the category and `tapped`; `ctx.after_commit` a job that calls
  `capture_open.open_ready`; `ctx.close_focus()`. A failed job is finished by the next periodic run.

The buttons live under the module's prefix, so they work with another flow open (R-K8). No container question
(E-D848).

Cases, each on Telegram and WhatsApp payloads (R-G28), following `test_expenses_new_channels.py`:

- R-G60: unknown vendor, tip line: tap "Sí, con propina", GA-007, pick a category, GA-614, tap "Usar ese nombre":
  a vendor with the issuer's RUC, one expense, GA-617, row and focus closed.
- R-G60: the same with a typed name; a name with parentheses is asked again.
- R-G60: known vendor with a category, tip line: one tap opens it, no other question.
- R-G60: known vendor without a category: GA-007, then opened, no name asked.
- R-G58: "No es ese pago": GA-624, `waiting`, the key in `refused`, no expense.
- R-G60: a second tap after `done`, and a tap on a message of an earlier line: the stale answer, one expense at most.
- R-G60: another person without rights taps it: nothing is written.
- R-G58: the line was linked before the tap: GA-625, `waiting`, no expense.
- R-G57: the document reached Gastos while the category was being asked: GA-626, no second expense.
- R-G60: SUNAT refuses the RUC: GA-619, no vendor, no expense.
- R-G60: "Después" keeps the row `asked`, and the first button still works.

Test: `uv run pytest -q tests/integration/test_expenses_capture_channels.py`

## Step 8: wire it and prove the worked example `[inline: wiring and the end-to-end case]`

Files: `src/invoicebot/modules/expenses/module.py`, `tests/integration/test_expenses_capture_flow.py` (new).

`module.py` appends `PeriodicTask("capture", timedelta(minutes=1), partial(_capture, seams))` after the two existing
periodic tasks, where `_capture` calls `capture_task.run(seams.env(task.timezone), task)`.

The test runs the registered task of a built module, with 8 folders `01_` to `08_` in
`Facturas/2026/10/Compras - Pagos`, a DONE factura FF02 number `00002830` of 29/10/2026 for 112.80 built with
`save_reading`, a kept PDF whose text is not readable (so the currency comes from the line), and the line of 115.80
answered `expense`, with the run's clock in December.

Cases:

- R-G58, R-G59: after one run, one tap, a category and a name: expense `G-2026-10-09` in folder `09_<name>` with
  `Factura_FF02-2830.pdf` in its root; one row dated `29/10/2026`, soles out 115.80, concept
  `(09_<name>) -- FF02-2830 [+3 DE PROPINA]`; the line linked to that row; the card says `pagado`.
- R-G57: a sync and a daily run afterwards change no row, send no GA-021, GA-022 or unknown-line question for it, and
  the monthly check of 2026/10 does not list it as overpaid.
- R-G57: attaching a PDF `FF02-2830` by hand to another expense of that vendor answers GA-055.
- R-G20: with another open expense of that vendor and no invoice, the daily search does not offer or file it.
- R-G57: approving a reimbursement claim of the same document afterwards is refused as already filed; no second
  expense.

Test: `uv run pytest -q tests/integration/test_expenses_capture_flow.py`

## Step 9: the platform map and the roadmap `[inline: doc wording]`

Files: `docs/platform-map.md`, `docs/plan-erp.md`.

In the platform map's ERP section say: Gastos takes capture's delivered company receipts every minute (read-only, by
buyer RUC), keeps its own copy of the PDF, opens the expense, writes the book and order folder and links the bank
line; capture's own Drive folder and sheet are unchanged. Where the map says what `forget --purge` and `reset` remove,
add Gastos's copies. Add the arrow to the flow diagram if it draws the ERP's inputs. In `plan-erp.md` add the row
`E4f erp-capture-gastos` to the phases table, pointing at `plan-erp-capture-gastos.md`.

Test: `npx prettier --check docs/platform-map.md docs/plan-erp.md`

## After merge (host steps)

The session operator does these, with the owner's GO for each removal. None is a worker step.

1. Deploy with `deploy/deploy-live.sh` (it dumps the database first; `0090` runs). Know this first:
   `deploy/deploy.sh` migrates before it switches, and when the new image is not healthy it starts the previous one
   again by itself. After `0090` that previous image passes `/health` but cannot read expenses. So check the script's
   last lines say `deploy succeeded`, then open `/gastos` and one expense card. If it rolled back, fix and deploy
   forward again; do not leave the previous image running.
2. Wait one minute so the task sets its start marker: receipts from before it, the live test case included, are never
   taken.
3. Take one more database dump into the backups folder and note its file name. It is the undo of steps 4 and 7.
4. Capture invoice #109: run `invoicebot invoice forget 109` (dry run), then add `--purge --yes`. It removes the
   invoice's database rows (with its messages, jobs and files rows), its host files (the kept PDF among them) and
   frees its duplicate key. Do not use `invoicebot reset`, which wipes every invoice. `--drive` is not for this flow.
   Undo: restore those rows from the dump of step 3; the host files are not recoverable, and the photo is sent again
   anyway.
5. Capture's Drive folder `Comprobantes/2026/10`: move the two files of that receipt to the Drive trash. Undo:
   restore them from the trash (30 days).
6. Capture's sheet, tab "Compras": copy that row's cells to a note, then delete the row. Undo: the sheet's version
   history, or paste the cells back.
7. `learned_links`: `SELECT` the issuer's row, keep the output, then `DELETE FROM learned_links WHERE ruc_emisor`
   equals that issuer. Undo: insert the saved row.
8. Check that the bank line of 29/10/2026 is still unlinked and answered "Es un gasto", and that the book has no row
   of S/ 115.80 near that date (it would keep the line from being proposed).
9. The owner sends the photo again. Expect capture's usual delivery, then GA-613 within a minute, and after the
   answers GA-617 with expense `09_<name>` of 2026/10.
