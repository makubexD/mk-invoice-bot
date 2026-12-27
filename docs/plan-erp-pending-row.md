# "Fila pendiente": documents for a book row the owner typed by hand

Source: `docs/decision-attach-doc-to-hand-row.md` (PR #694), brief `1227-1546-expenses-pending-row-plan-and-build`.
The owner (2026-12-27, reconciliation) asked to solve the stuck rows through the bot, with steps the staff can follow.
Nobody types during this chain, so the page's four "Owner calls" are taken as the recommended answers and recorded
as decisions here; the owner may overrule them.

## Decisions taken

- **E-D866 (page call 1, Option A, with "Dos filas").** A screen "Fila pendiente" on the `/gastos` home lists the
  book's pending rows the owner typed; a person picks one, or taps "Dos filas" and picks two (one invoice paid by
  two rows: their sum must equal the invoice's total, to the cent).
- **E-D867 (page calls 2 to 4).** No "Ya la pagué por otro monto". The invoice's total must equal the row's amount
  (two rows: their sum) to the cent, in the rows' currency. One exception, for one row: the row may be above the
  total by at most `expenses.tip_limit_percent` (`capture_pick.ceiling`); the invoice is then filed and the
  existing R-G66 offer (GA-643, "Es propina", `capture_tip.offer`) asks whether the difference is a tip, so the
  tip is the person's word. Adjuntar reads no issue date from a PDF today, so R-G58's "same day" test cannot be
  made here: the person's answer stands in for it (said in R-G73). Anything else gives GA-671 and files nothing. The
  check is one function used on both paths (a PDF sent in chat and one read from the folder). After filing, the row
  reads as a bot row does, `(NN_Name) -- <document>` (with the tip suffix once confirmed, R-G59); with no invoice,
  `-- SIN FACTURA`. An invoice is a PDF only (R-G13: Adjuntar takes no photo invoice; a photo goes in as "Otro
  documento"). Anyone with the expenses area may use it: `rights.allowed(areas, "create", ...)` (a plain area
  holder passes `create`; `change` needs `created_by`); the person who picks becomes the expense's creator, so the
  later "Adjuntar" steps (`change`) are theirs.
- **E-D868 (how).** Picking adopts the row(s): one `expenses_expenses` record, tied to each owner
  `expenses_book_rows` row by `expense_id`, with one payment per row and **no new book row**
  (`record_payment(book_row=False)`). The adoption is marked by a new column `expenses_expenses.adopted boolean NOT
  NULL DEFAULT false` (expand-only migration); every owner-row path below keys on that mark and never on "has an
  owner row", because `book_owner._insert_owner_row` already links owner rows to bot expenses through
  `_linked_expense`. An adopted expense without any filed document can be undone with "Cancelar" (the expense, its
  payments and documents go; the rows are free again), since a chat user cannot "Anular" an expense with a payment.
  **The bank line keeps its row through every write path** because the link is by book row id and the id never
  changes: the concept is written only by `book_owner.correct_concept`, which rewrites column C and recomputes
  the owner row's digest key in one update under `book_guard` (the guard `sync_owner_rows` takes), so the sync
  never reads the new text as a new row nor the old row as gone (the case E-D865 frees). The GA-022 answer, the
  periodic retry (`sync._rewrite_stale`) and the mail path (step 13) all go through or around it as steps 12 and 13
  say. The pending text stays on the row until filing; the mail path skips adopted rows.
- **Folder.** The hand-made folder `Facturas/YYYY/MM/Compras - Pagos/NN_Name` (or with the pending ending) is found
  by the row's `(NN_Name)` prefix, else by name, in the month of the row's date; `folder_name` stores it without the
  pending ending and the folder id is stored (`changes.set_folder`). A row whose folder is not found gets a
  bot-made one with the month's next number (`_next_nn`); GA-676 says which.
- **Vendor and category.** The vendor must be in the catalog (`catalog_parties.short_name`); the row's name may carry
  the category label (`13_Comida_Pan del Sur`, `names.folder_name`), which is removed before matching. Its category
  is the vendor's last one (`queries.last_category`), else the person is asked (step 8). A row with no `NN_Name` and
  no vendor name found says so (GA-668) and stays as it is.

Ids taken (re-checked on `main` and sibling worktrees when step 1 starts; the highest today are R-G69, E-D865 and
GA-666): R-G70 to R-G73, E-D866 to E-D868, GA-667 to GA-679.

## The four real cases

1. Pending row, invoice already in the hand folder: pick the row, "Facturas carpeta", tap the file; the bot reads it,
   fixes the label; the proof goes through "Adjuntar" → "Constancia de pago" at any time.
2. Pending row waiting for its invoice: pick the row, send the PDF, or tap "Sin factura".
3. Label cites a wrong number while the folder holds the right invoice: "Otra fila", type the vendor, pick the row,
   then as 1; the label is corrected from the file. A row `_linked_expense` already tied to a bot expense is not
   adoptable and stays as it is.
4. Proof alone: pick the row, then "Adjuntar" → "Constancia de pago" files `Comprobantes/Pago_NN` (R-G69) and never
   blocks.

## Step 1: Spec rows, decisions and texts `[inline: fresh ids and the user-facing Spanish copy]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`, `tests/unit/test_expenses_texts.py`.

Re-check the highest R-G, E-D and GA ids on `main` and in sibling worktrees (`git grep` each worktree's
`specs/erp/mvp4a/spec.md`); if taken, shift this plan's ids. Spec rows: R-G70 (the screen and the list), R-G71
(adoption: no new row, the bank link kept, one payment per row, the `adopted` mark, "Cancelar"), R-G72 (the folder
invoice: list, read, label fixed, GA-055 refuses a number already filed for the vendor), R-G73 (the total and tip
rule of E-D867 on both paths, the label after filing), E-D866 to E-D868 as above, and the GA-667 to GA-679 rows of
the texts table. Catalog (`EXPENSES`): GA-667 "Filas pendientes del libro ({n}):"; GA-668 "No encontré a qué
proveedor es esta fila. Revisa que su concepto empiece con (NN_Nombre) o que el proveedor esté en el catálogo. No
cambié nada."; GA-669 "{folder_note} Mándame la factura (PDF), o toca \"Sin factura\"."; GA-670 "Encontré estas
facturas en la carpeta {folder}. ¿Cuál es?"; GA-671 "La factura {doc} suma {total} y la fila dice {amount}. No la
archivé."; GA-672 "Factura {doc} archivada. La fila ahora dice: {concept}"; GA-673 "No hay filas pendientes en el
libro."; GA-674 "Esa fila ya no está pendiente o cambió. Elige otra."; GA-675 "La carpeta ya existía: {folder}.";
GA-676 "No había carpeta: la hice yo, {folder}." (GA-675 and GA-676 are the two values of `folder_note`); GA-677
"Ese número de carpeta ya es de otro gasto del mes. No cambié nada."; GA-678 "Elige la segunda fila (la suma de las
dos debe ser el total de la factura)."; GA-679 "Dos filas: {amount}. Mándame la factura (PDF)." Piece titles
(`PIECES`, each at most 20 characters, R-K16): "Fila pendiente", "Dos filas", "Facturas carpeta", "Otra fila",
"Cancelar". Test cases: the catalog test lists each new id with its placeholders, matches the spec's table, and
every title fits 20 characters. `uv run pytest -q tests/unit/test_expenses_texts.py`.

## Step 2: One folder-name key `[worker]`

Files: `src/invoicebot/modules/expenses/names.py`, `src/invoicebot/modules/expenses/month_check.py`,
`tests/unit/test_expenses_names.py`.

Move `month_check._key` (its body: `nn_prefix`, then `book_owner.fold_name` of `short_name_of` without
`PENDING_MARK`) to `names.folder_key(name: str, labels: Collection[str] = ()) -> tuple[int, str] | None`, which also
removes a leading configured category label (`13_Comida_Pan del Sur` with label `Comida` gives `(13, "pan del
sur")`); `fold_name` moves with it if `names` cannot import `book_owner` (no import cycle: check with
`uv run lint-imports`). `month_check` calls it. Test cases: the existing `_key` results are unchanged; the label
form; a pending ending; no number gives None. `uv run pytest -q tests/unit/test_expenses_names.py
tests/integration/test_expenses_month_check.py`.

## Step 3: Pure rules for the list, the folder and the total `[worker]`

Files: `src/invoicebot/modules/expenses/hand_rows.py` (new, module docstring: which owner rows can be adopted, which
hand folder a row names and whether an invoice's total fits its rows), `tests/unit/test_expenses_hand_rows.py` (new).

Functions, pure, no I/O: `adoptable(row: BookRow, *, with_document: bool = False) -> bool` (true for `origin` in
`{"owner", "backfill"}`, `kind == "expense"`, `expense_id is None`, `state == "present"`, `row_date` set, exactly one
of `out_pen`/`out_usd` set, and `names.PENDING_MARK` found anywhere in the concept, or, with `with_document`, a
concept whose `names.parse_concept` reads a document); `payee_of(row, labels) -> tuple[int | None, str | None]`
(the number and folded name of `names.folder_key` for `(NN_Name) -- ...`, else `(None, name)` from the words around
the mark, mark removed); `pick_folder(children: Sequence[DriveItem], nn: int | None, key: str, labels) ->
DriveItem | None` (a folder whose `names.folder_key` number equals `nn`, else whose name part equals `key`; two
matches give None); `fit(total: Decimal, currency: str, rows: Sequence[BookRow], limit_percent: int) ->
Literal["exact", "over", "mismatch"]` (`exact` when the rows' sum in the rows' currency equals `total`; `over` for
one row above `total` up to `capture_pick.ceiling(total, limit_percent)`; else `mismatch`, also for another
currency). Test cases (synthetic words): `(07_Acme) -- FACTURA PENDIENTE` is adoptable and reads `(7, "acme")`;
`FACTURA PENDIENTE ACME` reads `(None, "acme")`; a row with no mark, a linked row, a gone row, an income row and a
row with no date are not adoptable; `with_document` takes `(07_Acme) -- F001-99`; `pick_folder` finds by number, by
name, refuses two matches, returns None for none, and sees `13_Comida_Pan del Sur` under the name `pan del sur`;
`fit`: 118.00 for 118.00 is exact; a 120.00 row for 118.00 is over; 140.00 is mismatch; two rows 100.00 + 18.00
are exact; two rows with a sum above the total are mismatch; USD against PEN is mismatch.
`uv run pytest -q tests/unit/test_expenses_hand_rows.py`.

## Step 4: Adopt hand rows: migration and store functions `[inline: transaction and book-row semantics]`

Files: `migrations/versions/<next>_expenses_adopted.py` (new; plain SQL, expand only: `ALTER TABLE expenses_expenses
ADD COLUMN adopted boolean NOT NULL DEFAULT false`), `src/invoicebot/modules/expenses/expenses.py`,
`src/invoicebot/modules/expenses/records.py`, `tests/integration/test_expenses_adopt.py` (new).

Add `adopt_hand_rows(conn, rows: Sequence[BookRow], new: AdoptedExpense, *, actor, now) -> Expense` (frozen dataclass
`AdoptedExpense` in `records.py`: `year`, `month`, `nn: int | None`, `folder_nns`, `party_id`, `category_id`,
`short_name`, `folder_name`, `folder_id: str | None`, `account: Account`, `invoice_expected`). All its writes run
inside `async with conn.transaction():` (a savepoint, as `reconcile_compare` does), after checks made first:
`SELECT ... FOR UPDATE` on the rows (each still `expense_id IS NULL AND state = 'present'`, else `RowChanged`) and,
for a given `nn`, `expenses.by_number` (taken: `NumberTaken`); a `nn` of None takes the month's next number through
`_next_nn` (its lock and counter). Then: the expense with `adopted = true`, the invoice document when expected, one
payment per row (amount and currency of the row, `paid_on` its date; `record_payment(..., book_row=False)` skips
`_insert_book_row`), each row's `expense_id`, `changes.set_folder` when the folder is known, one audit row
`expense_adopted`. Add `unadopt_hand_rows(conn, expense_id, *, actor, now)`: only while no document of the expense
is filed (`file_id IS NULL` for all), it deletes the payments, documents and expense and sets the rows'
`expense_id` back to NULL, in a savepoint; otherwise `AlreadyFiled`. Add `is_adopted(conn, expense_id) -> bool`. Test
cases (real Postgres): one row makes one expense, one payment and zero new book rows, `adopted` true; two rows make
one expense with two payments; the owner row keeps its id; adopting twice raises `RowChanged` and leaves nothing
(the expense count unchanged, the transaction still usable); a taken `nn` raises `NumberTaken` and the transaction
is still usable; `nn=None` takes the next number; un-adopting frees the rows; un-adopting after a filed document
raises `AlreadyFiled`; a bank line linked to the row id is still linked. `uv run pytest -q
tests/integration/test_expenses_adopt.py tests/integration/test_expenses_open.py tests/integration/test_expenses_schema.py`.

## Step 5: Rewrite an owner row's concept `[inline: sheet write, rekey and race rules]`

Files: `src/invoicebot/modules/expenses/book_owner.py`, `tests/integration/test_expenses_book_owner_concept.py` (new).

Add `ConceptCorrection(row_id, concept, sheet_row: int | None = None)` and `correct_concept(tx, sheets, book, fix,
*, actor, now) -> ConceptResult` (`status: Literal["corrected", "not_found", "ambiguous"]` and `candidates:
tuple[int, ...]`, the sheet rows GA-022 asks about; `correct_amount`'s `_alone` drops them today, so `correct_concept`
keeps its own list). Shaped as `correct_amount` (read `_locate_owner`, `_owner_rekey`, `_correct_amount`,
`_store_amount` first; the amount code is spread over those, so the amount-only parts are generalised, not copied):
under `book_guard(tx)`, find the row, or use `fix.sheet_row` when the person picked among identical rows; write
column C only; update `concept`, `parsed_nn`, `parsed_name`, `parsed_doc` (from `names.parse_concept`) and the
digest key in one update; audit action `concept_corrected`. A pending row or `old_book_archived` changes the
database only (R-G39, E-D801); a sheet row already holding the new concept is not written again. Mark the crash
window between the sheet write and the rekey with `shortcut:` as `_correct_amount` does. Test cases: present row
rewritten and rekeyed (the next `sync_owner_rows` adds none and marks none gone; a bank line stays); gone row
`not_found`; two identical rows `ambiguous` with both sheet rows, then corrected with `sheet_row`; already written;
old book archived writes nothing. `uv run pytest -q tests/integration/test_expenses_book_owner_concept.py
tests/integration/test_expenses_book_owner.py tests/integration/test_expenses_correct_amount.py`.

## Step 6: Door functions: adopt with the folder and the vendor `[inline: ties Drive, catalog and store]`

Files: `src/invoicebot/modules/expenses/api.py`, `tests/integration/test_expenses_adopt_api.py` (new).

Add `api.adopt_rows(conn, areas, env, *, person, row_ids, category_id: int | None, now) -> Adopted` (`Adopted`:
the `Expense` and `folder_found: bool`; one or two ids of one vendor and currency): `rights.require(areas,
"create", person=person)`; reads the rows and checks `hand_rows.adoptable`; finds the party by `payee_of` against
`catalog_parties` with `env.settings.folder_labels`; the category is `category_id`, else `queries.last_category`,
else `NeedsCategory`; finds the month folder through `env.folders` (`drive.month_path`, `Folders.child` and
`children`, `hand_rows.pick_folder`; the month is the first row's date) and its id; the account from the row's
`sheet_code` (`ExpenseSettings` accounts); then `expenses.adopt_hand_rows` (`nn` None when no folder). Add
`api.unadopt(conn, areas, *, person, expense_id, now)` and `api.row_fit(conn, expense_id, total, currency, limit)
-> Literal["exact", "over", "mismatch", "not_adopted"]` (loads the adopted expense's owner rows, calls
`hand_rows.fit`; `not_adopted` when `expenses.is_adopted` is false, so no other expense is ever checked). Errors are
specific exceptions: `NotAdoptable`, `PayeeUnknown`, `NeedsCategory`, plus the store's. Test cases: found by number;
found by name; found with the category label; not found gives a bot number and `folder_found False`; unknown vendor
raises `PayeeUnknown` and writes nothing; two rows of two vendors raise `NotAdoptable`; a person without the area
is refused; `row_fit` on a bot expense that has a `_linked_expense` owner row gives `not_adopted`.
`uv run pytest -q tests/integration/test_expenses_adopt_api.py`.

## Step 7: The list screen, with "Dos filas" `[worker]`

Files: `src/invoicebot/modules/expenses/screens_hand.py` (new), `src/invoicebot/modules/expenses/handler.py`,
`tests/integration/test_expenses_screens_hand.py` (new).

New screen `hand` (imported in `handler.py` with the other screen modules; a home button "Fila pendiente" in
`_home`, shown to a person who may `create`). It lists adoptable owner rows, newest date first, **7 per page** with
"Más" and "Volver" (a channel list holds 10 rows: 7, "Más", "Volver", "Dos filas"), each titled with the date and
the amount cut by `format.cut` to the channel's title limit, the concept in the row's `description`. "Dos filas"
starts the pick of two (GA-678 asks for the second; the same vendor and currency only). The button argument holds
book row ids only, strictly parsed as `_ROW_ARG` is. With none: GA-673. Test cases: three rows listed in date order;
a linked row is not listed; 8 rows make a second page; every title fits the WhatsApp limit; none gives GA-673;
"Dos filas" then two rows reaches the pick with both; "Volver" returns home.
`uv run pytest -q tests/integration/test_expenses_screens_hand.py`.

## Step 8: Pick: adopt, ask the category, ask for the invoice, cancel `[inline: user-facing flow]`

Files: `src/invoicebot/modules/expenses/screens_hand.py`, `tests/integration/test_expenses_screens_hand.py`.

Screen `handpick` (arg: one or two book row ids): looks first at the rows' `expense_id` (an already adopted row of
this person opens the expense's card instead, so a second tap changes nothing); calls `api.adopt_rows`; on
success shows GA-669 with its folder note (GA-675 or GA-676) and the buttons "Facturas carpeta" (only when the
folder was found and holds PDFs), "Sin factura" (`noinv_<expense id>`, existing), "Adjuntar" (`attach_<expense
id>`, existing), "Cancelar" (`handcancel_<expense id>`, calls `api.unadopt`; after a filed document it opens the
card) and "Volver"; the focus becomes `screens_attach.ATTACH_STEP` with the state `_state_for` builds and `"kind":
"invoice"`, so a PDF sent now is the invoice. `NeedsCategory` asks the category with its own screen `handcat`, built
on `screens_new.category_page` (the `cat` screen of `screens_new` opens a new expense and cannot be reused), keeping
the row ids in the focus, then calls `adopt_rows` with the chosen id. `PayeeUnknown` and `NotAdoptable` answer
GA-668 or GA-674; `NumberTaken` answers GA-677; `RowChanged` answers GA-674; each leaves nothing behind (the store
runs in a savepoint). Test cases: pick then "Sin factura" gives `-- SIN FACTURA` on the sheet row; two taps give one
expense; "Cancelar" frees the rows and a later pick works; "Cancelar" after a filed document opens the card; the
category is asked once and used; an unknown vendor, a taken number and a changed row each answer their text and
write nothing; two rows give one expense with two payments. `uv run pytest -q
tests/integration/test_expenses_screens_hand.py`.

## Step 9: The total check on the shared invoice path `[inline: money and the one place both paths use]`

Files: `src/invoicebot/modules/expenses/screens_attach.py`, `tests/integration/test_expenses_attach_channels.py`.

`_file_invoice` (the end of every invoice, whether sent in chat or taken from the folder) gets one check before
`_save`: `api.row_fit(ctx.conn, expense.id, Decimal(state["total"]), currency, tip_limit_percent)`. `not_adopted` and
`exact` go on as today; `mismatch` answers GA-671 and asks for the file again (`_ask_file`, the state without the
document); `over` files the invoice and then schedules the R-G66 offer (`ctx.after_commit` with a job that calls
`capture_tip.offer(task, conn, expense.id, person)`, as `_rewrite_after` schedules its job). Test cases: an adopted
row of 118.00 and an invoice of 118.00 files; an invoice of 100.00 gives GA-671 and files nothing; a row of 120.00
and an invoice of 118.00 files and sends GA-643 once; 140.00 against 118.00 gives GA-671; a non-adopted expense,
and a bot expense with a linked owner row, file as before. `uv run pytest -q
tests/integration/test_expenses_attach_channels.py`.

## Step 10: Drive side of "the invoice is already in the folder" `[inline: untrusted file from Drive]`

Files: `src/invoicebot/modules/expenses/drive.py`, `src/invoicebot/modules/expenses/api.py`,
`tests/integration/test_expenses_drive.py`, `tests/integration/test_expenses_api.py`.

`drive.folder_invoices(folders, folder_id) -> list[DriveItem]`: the PDFs directly in the folder
(`Folders.children`, `.pdf`, at most 6). `api.read_folder_file(folders, file_id) -> MediaFile` reads with
`Folders.read_file(file_id, mail_filing.MAX_BYTES)` (the cap the mail path already uses; one constant) and refuses
a file that is not a PDF (`kernel.files.agrees`). `api.file_document` takes `existing_file_id: str | None`: the
document is recorded with that id and name and nothing is uploaded or staged, so the folder holds no second copy.
Test cases: a folder with two PDFs and a photo lists the two PDFs; a read over the cap is refused; a non-PDF
refused; `file_document` with `existing_file_id` records the document and stages no upload.
`uv run pytest -q tests/integration/test_expenses_drive.py tests/integration/test_expenses_api.py`.

## Step 11: Read the invoice in the folder `[inline: user-facing flow over an untrusted file]`

Files: `src/invoicebot/modules/expenses/screens_hand.py`, `src/invoicebot/modules/expenses/screens_attach.py`,
`tests/integration/test_expenses_screens_hand.py`.

Screen `handfile` (arg: expense id and the Drive file id, strictly parsed; the list is read again when tapped, so a
file no longer there answers the list again): keeps `{"drive_file_id": ...}` in the attach state instead of a
channel attachment; `screens_attach._read` accepts either (a channel attachment through `seams.media`, a Drive
file through `api.read_folder_file`), so the number step (GA-012) and the total step (GA-013) work after the bytes
left memory; the reading and filing steps are the existing ones (`_take`, `_invoice`, `_file_invoice` with step
9's check), and `_save` passes `existing_file_id`. GA-055 refuses a number already filed for the vendor
(`api.invoice_filed`). Test cases: one PDF in the folder is listed and read; with its total asked (GA-013) and
matching it files, the label becomes `(NN_Name) -- F001-123` and the folder holds no second file; a different total
gives GA-671; a number already on another expense gives GA-055; a file removed since the list answers the list
again. `uv run pytest -q tests/integration/test_expenses_screens_hand.py`.

## Step 12: The label reaches the sheet, and retries `[inline: rewrite paths of an owner row]`

Files: `src/invoicebot/modules/expenses/after.py`, `src/invoicebot/modules/expenses/sync.py`,
`tests/integration/test_expenses_after.py`, `tests/integration/test_expenses_sync.py`.

`after.after_message(..., rewrite=True)` calls `book.rewrite_expense`, which handles `origin = 'bot'` rows only
(`_present_ids`); `after._pick` loads its row through `_present_row` (bot rows only) and calls `book.rewrite_at`, which
cannot rekey an owner row; `sync._PRESENT_SQL` and `_rewrite_stale` retry bot rows only, and `after` swallows
`StorageUnavailable`. Add the owner path, for an expense with `expenses.is_adopted`: `after` calls
`book_owner.correct_concept` with `book.concept_of(expense)` for each of its owner rows; an `ambiguous` result asks
GA-022 with its candidates, and `_pick` for an owner row calls `correct_concept` with the person's `sheet_row`;
`sync._rewrite_stale` also selects adopted expenses' owner rows whose stored concept differs from the target and
retries them through `correct_concept`, so a sheet that was down is caught up. The bot path is unchanged. Test
cases: an adopted row with an invoice filed gets its concept rewritten and rekeyed; "Sin factura" gives `-- SIN
FACTURA`; a confirmed tip adds ` [+3 DE PROPINA]`; two identical sheet rows ask GA-022 and the pick writes the
chosen one; the row deleted by hand first gives GA-021 and no write; the sheet down at filing, then the next sync
writes it; a bot expense with a linked owner row is not touched; the next `sync_owner_rows` frees no bank line.
`uv run pytest -q tests/integration/test_expenses_after.py tests/integration/test_expenses_sync.py`.

## Step 13: The mail path leaves adopted rows alone `[inline: money and a second writer of column C]`

Files: `src/invoicebot/modules/expenses/mailbox_filing.py`, `tests/integration/test_expenses_mail_filing.py`.

`mailbox_filing._file_book_link` writes column C straight to the sheet with no rekey and never looks at
`expense_id`, and an adopted row keeps its pending text until filed, so the mail path could link it, the next owner
sync would read the row as new (E-D865 frees its bank line) and the invoice could be filed twice. In
`_read_book_lines` (where the sheet lines are read), drop the sheet rows whose stored owner row belongs to an
adopted expense (a query on `expenses_book_rows` joined to `expenses_expenses.adopted`, by `sheet_row` and the book
settings); `mailbox_filing_link.decide` is unchanged. Test cases: a pending adopted row of the exact total is not a
candidate (the group becomes `new`); an identical not-adopted pending row still links as before.
`uv run pytest -q tests/integration/test_expenses_mail_filing.py`.

## Step 14: A wrong number in the label, "Otra fila" `[worker]`

Files: `src/invoicebot/modules/expenses/screens_hand.py`, `tests/integration/test_expenses_screens_hand.py`.

"Otra fila" asks one text (the vendor's name or a document) and lists up to 7 owner rows whose concept holds it,
using `hand_rows.adoptable(row, with_document=True)`. The pick adopts as in step 8 with the invoice state `missing`,
so the folder invoice can be filed; filing it rewrites the label from the file (step 12), whatever number the
label held. Test cases: a row `(07_Acme) -- F001-99` found by "acme", picked, the folder holds `F001-123`, the label
becomes `(07_Acme) -- F001-123`; a row `_linked_expense` tied to a bot expense is not listed.
`uv run pytest -q tests/integration/test_expenses_screens_hand.py`.

## Step 15: Proof alone `[worker]`

Files: `tests/integration/test_expenses_screens_hand.py`.

No new code: a test proves case 4 through the adopted expense's existing "Adjuntar", then "Constancia de pago": the
file goes to `Comprobantes/Pago_01.<ext>` of the hand folder (R-G69, `drive.SUBFOLDERS`), the invoice state is
untouched, and nothing blocks. A defect found here is fixed in the step's own source file, named in the commit, not
hidden. `uv run pytest -q tests/integration/test_expenses_screens_hand.py`.

## Step 16: Platform map and manual `[worker]`

Files: `docs/platform-map.md`, `docs/manual/erp-modules.md`.

`docs/platform-map.md`: the new flow (`/gastos` → "Fila pendiente" → adopt → folder invoice or "Adjuntar" → label
rewritten on the sheet), the new modules (`hand_rows`, `screens_hand`), the `adopted` mark and the owner-row
correction path. `docs/manual/erp-modules.md`: a short staff section "Fila pendiente" with the four cases and the
buttons of each (read the neighbouring sections first and follow their language and form). Test: `npx prettier
--check docs/platform-map.md docs/manual/erp-modules.md`.

## Step 17: Walk and gates `[inline: end-to-end check]`

Files: `tests/integration/test_expenses_hand_row_walk.py` (new).

One walk per real case on the fake channel, fake Drive and a fake sheet (synthetic values only): case 1 (invoice in
the folder), case 2 (sent PDF), case 3 (wrong number), case 4 (proof alone), plus one "Dos filas" walk and one
walk with a tip, each ending with the concept on the sheet, no second book row and the bank line still linked after
a `sync_owner_rows`. Then the gates: `uv run ruff check src tests scripts migrations deploy/ops-repo`, `uv run ruff
format --check src tests scripts migrations deploy/ops-repo`, `uv run mypy src`, `uv run lint-imports`. Test:
`uv run pytest -q tests/integration/test_expenses_hand_row_walk.py`.

## Finish

Review tier: full (user-facing copy, a sheet write and money): `py-code-reviewer` on the whole diff and
`py-security-auditor` too (an untrusted Drive file is read in step 9). Own tests only
locally; CI runs the full suite. When merged: one `RECON NOTE` line in the coordinator log with the pull request
numbers and, for each of the four cases, the chat steps: `/gastos` → "Fila pendiente" → the row → de la carpeta" → the invoice → "Enviar constancia"; (2) send the PDF or "Sin factura"; (3) the same as 1 with the
row found by "Otra fila"; (4) "Adjuntar" → "Constancia de pago".
