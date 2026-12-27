# "Fila pendiente": documents for a book row the owner typed by hand

Source: `docs/decision-attach-doc-to-hand-row.md` (PR #694), brief `1227-1546-expenses-pending-row-plan-and-build`.
The owner (2026-12-27, reconciliation) asked to solve the stuck rows through the bot, with steps the staff can follow.
Nobody types during this chain, so the page's four "Owner calls" are taken as the recommended answers and recorded
as decisions here; the owner may overrule them.

## Decisions taken

- **E-D866 (page call 1, Option A, with "Dos filas").** A screen "Fila pendiente" on the `/gastos` home lists the
  book's pending rows the owner typed; a person picks one, or taps "Dos filas" and picks two (one invoice paid by
  two rows: their sum must equal the invoice's total, to the cent; no tip with two rows).
- **E-D867 (page calls 2 to 4).** No "Ya la pagué por otro monto". The invoice's total must equal the row's amount
  (two rows: their sum) to the cent, or, for one row, the row may pay the total plus a tip: the row's amount above
  the total by at most `expenses.tip_limit_percent` (`capture_pick.ceiling`), and the invoice's issue date equal to
  the row's date, exactly R-G58's tip rule (`capture_pick.fits`). The issue date is read from the invoice file's
  text by `reading.typed_date`; Adjuntar reads none today. With no date read there is no tip: only the exact total
  files (a shortcut, marked in the code). The tip is stored with `expenses.insert_tip` and the concept ends with
  ` [+N DE PROPINA]` (R-G59). The check is one function used on both paths (a PDF sent in chat and one read from
  the folder). After filing, the row reads as a bot row does, `(NN_Name) -- <document>`; with no invoice,
  `-- SIN FACTURA`. Anyone with the expenses area may use it: `rights.allowed(areas, "create", ...)` (a plain
  area holder passes `create`, not `change`, which needs `created_by`); the person who picks becomes the expense's
  creator, so the later "Adjuntar" steps (`change`) are theirs.
- **E-D868 (how).** Picking adopts the row(s): one `expenses_expenses` record, tied to each owner
  `expenses_book_rows` row by `expense_id`, with one payment per row and **no new book row** (`record_payment`'s
  `_insert_book_row` is skipped). From then on it is an expense: card, "Adjuntar", "Marcar sin factura", the proof
  (R-G69) and GA-055 work unchanged. **The bank line keeps its row through every write path** because the link is
  by book row id and the row id never changes: the concept is written only by `book_owner.correct_concept`, which
  rewrites column C and recomputes the owner row's digest key in one update under `book_guard` (the same guard
  `sync_owner_rows` takes), so the sync never sees the new text as a new row nor the old row as gone (the case
  E-D865 frees). The GA-022 answer ("which of identical rows") goes through the same function with the person's
  sheet row, never through `book.rewrite_at`, which does not rekey an owner row.
- **Folder.** The hand-made folder `Facturas/YYYY/MM/Compras - Pagos/NN_Name` is found by the row's `(NN_Name)`
  prefix, else by name, in the month of the row's date (`drive.ensure_expense_folder` already uses a folder found
  under either name). A row whose folder is not found gets a bot-made one; GA-669 says which.
- **Limits, said in the answer text.** The row's vendor must be in the catalog (`catalog_parties.short_name`, folded
  with `book_owner.fold_name`); its category is the vendor's last one (`queries.last_category`), else GA-007 asks.
  A row with no `NN_Name` and no vendor name found says so (GA-668) and stays as it is.

Ids taken (re-checked on `main` and sibling worktrees when step 1 starts): R-G70 to R-G73, E-D866 to E-D868,
GA-667 to GA-679. The highest on `main` today are R-G69, E-D865 and GA-666.

## The four real cases

1. Pending row, invoice already in the hand folder: pick the row; the bot lists the PDFs of the folder, reads the
   one the person taps (or one sent in chat), fixes the label, then offers "Enviar constancia".
2. Pending row waiting for its invoice: pick the row, send the PDF or photo (the "Adjuntar" step), or tap
   "Sin factura".
3. Label cites a wrong number while the folder holds the right invoice: after picking, "Corregir número" reads the
   folder's invoice and rewrites the label from it (same as 1 for a row that already has a number).
4. Proof alone: pick the row, then "Constancia de pago" in "Adjuntar" files `Comprobantes/Pago_NN` (R-G69) and never
   blocks.

## Step 1: Spec rows, decisions and texts `[inline: fresh ids and the user-facing Spanish copy]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`, `tests/unit/test_expenses_texts.py`.

Re-check the highest R-G, E-D and GA ids on `main` and in sibling worktrees (`git grep` each worktree's
`specs/erp/mvp4a/spec.md`); if taken, shift this plan's ids. Spec rows: R-G70 (the screen and the list: which rows,
8 per page, newest first, "Dos filas", "Volver"), R-G71 (adoption: no new row, the row's bank link kept, one
payment per row), R-G72 (the folder invoice: list, read, label fixed, GA-055 refuses a number already filed for the
vendor), R-G73 (the total and tip rule of E-D867 on both paths, the label after filing), E-D866 to E-D868 as
above, and the GA-667 to GA-679 rows of the texts table. Catalog (`EXPENSES` in `texts_es.py`): GA-667 "Filas
pendientes del libro ({n}):"; GA-668 "No encontré a qué proveedor es esta fila. Revisa que su concepto empiece con
(NN_Nombre) o que el proveedor esté en el catálogo. No cambié nada."; GA-669 "{folder_note} Mándame la factura (PDF
o foto), o toca \"Sin factura\"."; GA-670 "Encontré estas facturas en la carpeta {folder}. ¿Cuál es?"; GA-671 "La
factura {doc} suma {total} y la fila dice {amount}. No la archivé."; GA-672 "Factura {doc} archivada. La fila ahora
dice: {concept}"; GA-673 "No hay filas pendientes en el libro."; GA-674 "Esa fila ya no está pendiente o cambió.
Elige otra."; GA-675 "La carpeta ya existía: {folder}."; GA-676 "No había carpeta: la hice yo, {folder}."
(GA-675 and GA-676 are the two values of `folder_note`); GA-677 "Ese número de carpeta ya es de otro gasto del mes.
No cambié nada."; GA-678 "Elige la segunda fila (la suma de las dos debe ser el total de la factura)."; GA-679
"Dos filas: {amount}. Mándame la factura (PDF o foto)." Piece titles (`PIECES`): "Fila pendiente", "Dos filas",
"Ver facturas de la carpeta", "Otra fila". Test cases: the catalog test lists each new id with its placeholders and
matches the spec's table. `uv run pytest -q tests/unit/test_expenses_texts.py`.

## Step 2: Pure rules for the list, the folder and the total `[worker]`

Files: `src/invoicebot/modules/expenses/hand_rows.py` (new, module docstring: which owner rows can be adopted, which
hand folder a row names and whether an invoice's total fits its rows), `tests/unit/test_expenses_hand_rows.py` (new).

Functions, pure, no I/O: `adoptable(row: BookRow) -> bool` (true for `origin` in `{"owner", "backfill"}`, `kind ==
"expense"`, `expense_id is None`, `state == "present"`, `out_pen` or `out_usd` set, and `names.PENDING_MARK` found
anywhere in the concept: the page's mock-up has hand rows such as `FACTURA PENDIENTE ACME`);
`payee_of(row) -> tuple[int | None, str | None]` (the number and name of `names.parse_concept` for `(NN_Name) --
...`, else `(None, name)` from the words around the mark, mark removed); `pick_folder(children:
Sequence[DriveItem], nn: int | None, name: str) -> DriveItem | None` (a folder whose `names.nn_prefix` equals `nn`,
else whose `names.short_name_of` folded with `book_owner.fold_name` equals `name`; two matches give None);
`fit(total: Decimal, rows: Sequence[BookRow], issued_on: date | None, limit_percent: int) -> Decimal | None`
(E-D867: `Decimal(0)` for an exact match of the rows' sum, the tip when one row pays above the total up to
`capture_pick.ceiling(total, limit_percent)` and `issued_on == row.row_date`, else None). Test cases (synthetic
words): `(07_Acme) -- FACTURA PENDIENTE` is adoptable and reads `(7, "Acme")`; `FACTURA PENDIENTE ACME` is adoptable
and reads `(None, "ACME")`; a row with no mark, a linked row, a gone row and an income row are not; `pick_folder`
finds by number, by name, refuses two matches, returns None for none; `fit`: exact 118.00 gives 0; 120.00 on the
same day gives 2.00; 120.00 on another day, or with no date, gives None; 140.00 over the 15% ceiling gives None;
two rows 100.00 + 18.00 for 118.00 give 0; two rows with a tip give None.
`uv run pytest -q tests/unit/test_expenses_hand_rows.py`.

## Step 3: Adopt hand rows: the store function `[inline: transaction and book-row semantics]`

Files: `src/invoicebot/modules/expenses/expenses.py`, `src/invoicebot/modules/expenses/records.py`,
`tests/integration/test_expenses_adopt.py` (new).

Add `adopt_hand_rows(conn, rows: Sequence[BookRow], new: AdoptedExpense, *, actor, now) -> Expense` (frozen dataclass
`AdoptedExpense` in `records.py`: `year`, `month`, `nn`, `party_id`, `category_id`, `folder_name`, `account:
Account`, `invoice_expected`). It inserts the expense with the folder's own `nn` and `folder_name` (not `_next_nn`:
the hand folder owns its number; a clash with `UNIQUE (year, month, nn)` raises `NumberTaken`, a `ValueError`
subclass), the invoice document when expected, one payment per row (`expenses_payments`: the row's amount and
currency, `paid_on` the row's date), **no** `_insert_book_row`, and for each row `UPDATE expenses_book_rows SET
expense_id = %s WHERE id = %s AND expense_id IS NULL AND state = 'present'` (zero rows raises `RowChanged`, the
whole call rolls back with the caller's transaction). `record_payment` takes the keyword `book_row: bool = True`
and skips `_insert_book_row` when False. One audit row `expense_adopted`. Test cases (real Postgres): one row makes
one expense, one payment and zero new book rows; two rows make one expense, two payments, both rows linked; the
owner row keeps its id; adopting twice raises `RowChanged` and leaves one expense; a taken `nn` raises `NumberTaken`
and leaves nothing; a bank line linked to the row id is still linked afterwards.
`uv run pytest -q tests/integration/test_expenses_adopt.py tests/integration/test_expenses_open.py`.

## Step 4: Rewrite an owner row's concept `[inline: sheet write, rekey and race rules]`

Files: `src/invoicebot/modules/expenses/book_owner.py`, `tests/integration/test_expenses_book_owner_concept.py` (new).

Add `ConceptCorrection(row_id, concept, sheet_row: int | None = None)` and `correct_concept(tx, sheets, book, fix,
*, actor, now) -> Correction`, shaped as `correct_amount` (read its docstring and `_correct_amount` first): under
`book_guard(tx)`, find the row as `_locate` finds it, or at `fix.sheet_row` when the person picked among identical
rows (GA-022), write column C only, and recompute the owner row's digest key in the same database update
(`_owner_rekey`, `_store_amount`'s rekey path), so the next `sync_owner_rows` keeps the row and frees no bank line
(E-D865). `not_found` for a missing or gone row; `ambiguous` as there; with `old_book_archived` the database only
(R-G39, E-D801); a sheet row already holding the new concept is not written again. Generalize the one place that
names the amount column rather than copying `_correct_amount`. Test cases: present row rewritten and rekeyed (the
next `sync_owner_rows` adds none and marks none gone); gone row `not_found`; two identical rows `ambiguous`, then
corrected with `sheet_row`; already written; old book archived writes nothing.
`uv run pytest -q tests/integration/test_expenses_book_owner_concept.py tests/integration/test_expenses_book_owner.py tests/integration/test_expenses_correct_amount.py`.

## Step 5: Door function: adopt with the folder and the vendor `[inline: ties Drive, catalog and store]`

Files: `src/invoicebot/modules/expenses/api.py`, `tests/integration/test_expenses_adopt_api.py` (new).

Add `api.adopt_rows(conn, areas, env, *, person, row_ids, now) -> Adopted` (`Adopted`: the `Expense` and
`folder_found: bool`; one or two ids, both rows of one vendor and currency): `rights.require(areas, "create",
person=person)`; reads the rows and checks `hand_rows.adoptable`; finds the party by `payee_of` against
`catalog_parties` (`short_name` folded with `book_owner.fold_name`), the category by `queries.last_category` (None:
raises `NeedsCategory`), the month folder through `env.folders` (`drive.month_path`, `Folders.child` and
`children`, `hand_rows.pick_folder`; the month is the first row's date), the account from the row's `sheet_code`
(`ExpenseSettings` accounts) and calls `expenses.adopt_hand_rows`. A folder not found: the number comes from
`drive.month_nns` and the month counter as `create_expense` does, and `folder_found` is False. Errors are specific
exceptions: `NotAdoptable`, `PayeeUnknown`, `NeedsCategory`, `expenses.NumberTaken`, `expenses.RowChanged`. Test
cases: found by number; found by name; not found gives a bot number and `folder_found False`; unknown vendor
raises `PayeeUnknown` and writes nothing; two rows of two vendors raise `NotAdoptable`; a person without the area
is refused. `uv run pytest -q tests/integration/test_expenses_adopt_api.py`.

## Step 6: The list screen, with "Dos filas" `[worker]`

Files: `src/invoicebot/modules/expenses/screens_hand.py` (new), `src/invoicebot/modules/expenses/handler.py`,
`tests/integration/test_expenses_screens_hand.py` (new).

New screen `hand` (imported in `handler.py` with the other screen modules; a home button "Fila pendiente" in
`_home`, shown to a person who may `create`). It lists adoptable owner rows, newest date first, 8 per page with
"Más" and "Volver" (the paged-list pattern of R-K46), each as `dd/mm · concepto · S/ monto` (`names.money`); "Dos
filas" starts the pick of two (GA-678 asks for the second; the same vendor and currency only). The button
argument holds book row ids only, strictly parsed as `_ROW_ARG` is. With none: GA-673. Test cases: three rows
listed in date order; a linked row is not listed; 9 rows make a second page; none gives GA-673; "Dos filas" then
two rows reaches the pick with both; "Volver" returns home.
`uv run pytest -q tests/integration/test_expenses_screens_hand.py`.

## Step 7: Pick: adopt and ask for the invoice `[inline: user-facing flow]`

Files: `src/invoicebot/modules/expenses/screens_hand.py`, `tests/integration/test_expenses_screens_hand.py`.

Screen `handpick` (arg: one or two book row ids): calls `api.adopt_rows`; on success shows GA-669 with its folder
note (GA-675 or GA-676) and the buttons "Ver facturas de la carpeta" (only when the folder was found and holds PDFs),
"Sin factura" (`noinv_<expense id>`, existing), "Adjuntar" (`attach_<expense id>`, existing) and "Volver"; the focus
becomes `screens_attach.ATTACH_STEP` with the state `_state_for` builds and `"kind": "invoice"`, so a PDF or photo
sent now is taken as the invoice. Outcomes: `NeedsCategory` asks GA-007 through the existing category screen, then
continues; `PayeeUnknown` and `NotAdoptable` answer GA-668 or GA-674; `NumberTaken` answers GA-677; `RowChanged`
answers GA-674; each changes nothing. A second tap of the same button opens the card of the expense already made.
Test cases: pick then "Sin factura" gives `-- SIN FACTURA` on the sheet row; two taps give one expense; an unknown
vendor, a taken number and a changed row each answer their text and write nothing; two rows give one expense with
two payments. `uv run pytest -q tests/integration/test_expenses_screens_hand.py`.

## Step 8: The total check on the shared invoice path `[inline: money and the one place both paths use]`

Files: `src/invoicebot/modules/expenses/screens_attach.py`, `src/invoicebot/modules/expenses/api.py`,
`tests/integration/test_expenses_attach_channels.py`.

`_file_invoice` (the end of every invoice, whether sent in chat or taken from the folder) gets one new check before
`_save`: `api.row_fit(conn, expense_id, total, issued_on) -> Decimal | None | NotAdopted`, which loads the
expense's owner book rows (`expenses_book_rows.origin` in `owner`, `backfill`, `expense_id = expense id`) and calls
`hand_rows.fit` with `ExpenseSettings.tip_limit_percent`; an expense with no owner row is not checked (its
behaviour does not change). None answers GA-671 and asks for the file again (`_ask_file`, state without the
document); a tip is stored with `expenses.insert_tip` in the same transaction as the document (R-G59) and the
concept gets its suffix through the existing `names.concept(..., tip)`. The invoice's issue date comes from
`reading.typed_date(file text, today)` in `_document_fields`/`_xml_fields`, put in the state as `issued_on`; none
read means no tip (marked `shortcut:` in the code). Test cases: an adopted row of 118.00, an invoice of 118.00 files;
an invoice of 100.00 gives GA-671 and files nothing; a row of 120.00 and an invoice of 118.00 dated the row's
day files with tip 2.00 and the label ends ` [+2 DE PROPINA]`; the same on another day gives GA-671; a
non-adopted expense files as before. `uv run pytest -q tests/integration/test_expenses_attach_channels.py`.

## Step 9: Read the invoice already in the folder `[inline: untrusted file from Drive, size cap]`

Files: `src/invoicebot/modules/expenses/screens_hand.py`, `src/invoicebot/modules/expenses/drive.py`,
`src/invoicebot/modules/expenses/api.py`, `tests/integration/test_expenses_screens_hand.py`,
`tests/integration/test_expenses_drive.py`.

`drive.folder_invoices(folders, folder_id) -> list[DriveItem]`: the PDFs directly in the folder
(`Folders.children`, `.pdf`, at most 6). Screen `handfile` (arg: expense id and index into that list, listed
again when tapped so an old button is told apart by the file id): reads the file with `Folders.read_file(file_id,
max_bytes)` (the cap `drive`/settings already use for files, never unbounded), then runs the same steps as a sent
PDF through `screens_attach._take`'s reading and `_invoice`/`_file_invoice` (step 8's check included); the
reading functions are shared, not copied (`screens_attach` gets one public `take_invoice_bytes(ctx, seams,
state, file: MediaFile)` that `_take` also calls). The file already is in Drive: `api.file_document` takes
`existing_file_id` and records the document with that id and name instead of uploading a second copy. GA-055 still
refuses a number already filed for the vendor (`api.invoice_filed`). Test cases: one PDF in the folder is listed
and read; a matching total files it, the label becomes `(NN_Name) -- F001-123` and the folder holds no second
file; a different total gives GA-671; a number already on another expense gives GA-055; an oversized file is
refused with the existing unreadable-file text. `uv run pytest -q tests/integration/test_expenses_screens_hand.py
tests/integration/test_expenses_drive.py`.

## Step 10: The label reaches the sheet `[inline: rewrite path of an owner row]`

Files: `src/invoicebot/modules/expenses/after.py`, `src/invoicebot/modules/expenses/book.py`,
`tests/integration/test_expenses_after.py`.

`after.after_message(..., rewrite=True)` calls `book.rewrite_expense`, which handles `origin = 'bot'` rows only
(`_present_ids`), and `after.pick_row` calls `book.rewrite_at`, which does not rekey an owner row. Add the owner
path in `after`: for an expense with owner rows, call `book_owner.correct_concept` with `book.concept_of(expense)`
for each row, and the GA-022 answer (`pick_row`) calls it with the person's `sheet_row`; the bot path is
unchanged. A row not found uniquely is reported as `rewrite_expense` reports a bot row (GA-021, GA-022), never
guessed. Test cases: an adopted row with an invoice filed gets its concept rewritten and rekeyed; "Sin factura"
gives `-- SIN FACTURA`; a tip adds ` [+3 DE PROPINA]`; two identical sheet rows ask GA-022 and the pick writes
the chosen one, rekeyed; the row deleted by hand first gives GA-021 and no write; the next `sync_owner_rows` frees
no bank line. `uv run pytest -q tests/integration/test_expenses_after.py`.

## Step 11: A wrong number in the label, "Otra fila" `[worker]`

Files: `src/invoicebot/modules/expenses/screens_hand.py`, `src/invoicebot/modules/expenses/hand_rows.py`,
`tests/integration/test_expenses_screens_hand.py`, `tests/unit/test_expenses_hand_rows.py`.

"Otra fila" asks one text (the vendor's name or a document) and lists up to 8 owner rows whose concept holds it,
using `adoptable` extended with `with_document: bool = False` (a row whose concept `names.parse_concept` reads a
document from). The pick adopts as in step 7 with the invoice state `missing`, so the folder invoice can be filed;
filing it rewrites the label from the file (step 10), whatever number the label held. Test cases: a row
`(07_Acme) -- F001-99` found by "acme", picked, the folder holds `F001-123`, the label becomes `(07_Acme) --
F001-123`; with `with_document` False the same row is not adoptable. `uv run pytest -q
tests/integration/test_expenses_screens_hand.py tests/unit/test_expenses_hand_rows.py`.

## Step 12: Proof alone `[worker]`

Files: `tests/integration/test_expenses_screens_hand.py`.

No new code: a test proves case 4 through the adopted expense's existing "Adjuntar", then "Constancia de pago": the
file goes to `Comprobantes/Pago_01.<ext>` of the hand folder (R-G69, `drive.SUBFOLDERS`), the invoice state is
untouched, and nothing blocks (no file sent: the expense stays as adopted). A defect found here is fixed in
the step's own source file, named in the commit, not hidden.
`uv run pytest -q tests/integration/test_expenses_screens_hand.py`.

## Step 13: Platform map and manual `[worker]`

Files: `docs/platform-map.md`, `docs/manual/erp-modules.md`.

`docs/platform-map.md`: the new flow (`/gastos` → "Fila pendiente" → adopt → folder invoice or "Adjuntar" →
label rewritten on the sheet), the new modules (`hand_rows`, `screens_hand`) and the owner-row correction path.
`docs/manual/erp-modules.md`: a short staff section "Fila pendiente" with the four cases and the buttons of each
(read the neighbouring sections first and follow their language and form). Test: `npx prettier --check
docs/platform-map.md docs/manual/erp-modules.md`.

## Step 14: Walk and gates `[inline: end-to-end check]`

Files: `tests/integration/test_expenses_hand_row_walk.py` (new).

One walk per real case on the fake channel, fake Drive and a fake sheet (synthetic values only): case 1 (invoice
in the folder), case 2 (sent PDF), case 3 (wrong number), case 4 (proof alone), plus one "Dos filas" walk, each
ending with the concept on the sheet, no second book row and the bank line still linked after a
`sync_owner_rows`. Then the gates: `uv run ruff check src tests scripts migrations deploy/ops-repo`, `uv run ruff
format --check src tests scripts migrations deploy/ops-repo`, `uv run mypy src`, `uv run lint-imports`. Test:
`uv run pytest -q tests/integration/test_expenses_hand_row_walk.py`.

## Finish

Review tier: full (user-facing copy, a sheet write and money): `py-code-reviewer` on the whole diff and
`py-security-auditor` too (an untrusted Drive file is read in step 9). Own tests only
locally; CI runs the full suite. When merged: one `RECON NOTE` line in the coordinator log with the pull request
numbers and, for each of the four cases, the chat steps: `/gastos` → "Fila pendiente" → the row → (1) "Ver facturas
de la carpeta" → the invoice → "Enviar constancia"; (2) send the PDF or "Sin factura"; (3) the same as 1 with the
row found by "Otra fila"; (4) "Adjuntar" → "Constancia de pago".
