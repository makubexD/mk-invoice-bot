# Plan: one home for a receipt (`erp-receipt-one-home`)

Branch: `erp/receipt-one-home-1229`. Brief: `backlog/claimed/1229-1341-expenses-1229-1340-receipt-one-file-under-empresa.md`
(lane-recon, owner words: ONE file that moves, always under `Empresa`). Paths are relative to the repo root.
Tests: real Postgres and the fake Drive, no database mocks; own tests only locally, plus ruff, mypy, lint-imports.
The `schema-compat` check is a CI job (previous main image against the new schema); it cannot run locally.

Design in short:

- Capture's Drive sink files under `Facturas/<YYYY>/<MM>/Compras - Pagos/00_Por registrar` (config only, with
  `account: invoices_a`) and remembers every file it uploads in `capture_drive_files` (Drive id, account, name,
  sha256, folder at upload time). A later delivery whose stored file is alive AND has the same sha256 and name
  uploads nothing; a changed file or name uploads again.
- Gastos reads those rows through `kernel/capture_lookup.py`. Where `api.file_document` uploaded a captured
  receipt's file, it now MOVES the reader's Drive file into the expense folder under its final name, inside the same
  call and before the filing is recorded, but only a file of Gastos' own Google account. When that file is gone it
  uploads Gastos' own copy if it has one; a photo or XML with neither is not filed. A move is safe to repeat, so the
  caller's own retry (the capture task, or the person) covers a failure, as it does for an upload today.
- Amended 2026-12-29 at step 10. The first draft filed the document first and moved the file later in
  `drive.sync_files`, through a column `expenses_documents.move_from_id`. That marks the invoice as filed before its
  PDF is in the folder, against R-G11 ("the invoice status clears only when the bot has saved the invoice PDF in the
  folder"), and a PDF that turned out to be gone would leave a filed invoice with no file. Every path that files a
  captured receipt already uploads inside `api.file_document`, so the move takes the upload's place there and the
  column is dropped from 0100 (not merged yet).
- A receipt that will never be an expense (`dropped` by any of its three triggers, buyer not the company, or a
  file left over because the expense already had its invoice) has its files moved to
  `Facturas/<YYYY>/<MM>/Compras - Pagos/00_No es gasto`, or binned when the expense holds the same bytes.
- `00_Por registrar` and `00_No es gasto` are never an expense folder: every reader of a month's folders skips them,
  decided once at the source (`names.nn_prefix` and `names.folder_key` return None for them).
- The folder link capture stored (BR-D10, "Abrir carpeta") keeps pointing at the inbox folder after a move; nothing
  is done about it, the expense card gives the folder. File links stay good (same Drive id).

## Step 1: the sink may use `invoices_a` (the brief's hard stop, first) `[inline: stop rule, judgment]`

Files: `tests/unit/test_config_drive_account.py` (new), `config/example.yaml`; production code only if a test fails.

- Prove that config validation, `auth/providers.py` and `kernel/google_state.py` accept a `google_drive` sink with
  `account: invoices_a` and the whole-Drive scope, with no new sign-in, and that `app.py` (the `drives` dict, one
  `GoogleDrive` per token account) holds a drive for `invoices_a` when only a Drive sink names it. If a new
  sign-in would be needed, STOP and tell the recon lane.
- Update the example sink: four-part path under `Facturas`, `account: invoices_a` (the live change is the recon lane's).
- Test every case: config with the sink on `invoices_a` loads; the scopes that account needs are covered by its
  whole-Drive scope; the drives map has the account; a sink on an unknown account is refused as today.

## Step 2: decisions and spec text `[inline: decision text and spec rows]`

Files: `specs/05-open-questions.md`, `specs/erp/mvp4a/spec.md`, `docs/plan-erp.md` if it lists the phase.

- Capture decision D265 (re-check the last plain D with `grep -ohP '(?<![-\w])D\d{3}\b' specs/05-open-questions.md | sort -V | tail -1`):
  the sink files under `Empresa` in the receipt's month, remembers each uploaded file, never uploads a second copy of
  a file it still has (same sha256, same name); marked as a shortcut where it is one.
- Next free E-D (E-D882: E-D881 is taken by the tax spec): Gastos moves and renames the reader's file instead of uploading, only for its
  own Google account; a photo or XML with no live file is dropped quietly; `00_Por registrar` / `00_No es gasto`;
  the stored folder link is left alone; a receipt Gastos holds no local copy of is still moved when its Drive file is
  alive (the local copy only serves the fallback upload). A receipt whose file is left in the inbox because the
  expense already had its invoice, or filing raised `InvoiceAlreadyFiled`, or the receipt is `known`: the inbox file
  is binned when its bytes equal the expense's invoice file, otherwise moved to `00_No es gasto`.
- R-G10: a file the bot saved, the reader's file of a captured receipt included, may be moved and renamed by Gastos;
  a file a person put in Drive is never touched. Add the sentences for points 2 to 4 of the brief to R-G9, R-G63,
  R-G65, R-G68 and R-G57. Update the module docstrings that say the bot never moves files
  (`modules/expenses/drive.py` line 1, `erp_google/drive.py` line 3). Formatter on the touched files.
- Test: none (docs). Check: `rtk git diff --stat` shows only these files.

## Step 3: migration, the new places `[inline: migration plus three registry files]`

Files: `migrations/versions/0100_receipt_one_home.py`, `tests/integration/test_migration_receipt_one_home.py`,
`src/invoicebot/store/forget.py`, `tests/integration/test_schema.py`, `specs/03-design.md`.

- Table `capture_drive_files(invoice_id integer NOT NULL REFERENCES invoices(id), kind text, position integer,
account text, file_id text, name text, sha256 text, folder_id text, PRIMARY KEY (invoice_id, kind, position))`;
  kinds `photo`, `pdf`, `xml`; `folder_id` is the folder at upload time and goes stale after a move. Table
  `expenses_foreign_moved(invoice_id integer PRIMARY KEY, moved_at timestamptz NOT NULL)` (step 17's ledger). Column
  `expenses_documents.move_from_id text NULL` (dropped again at step 10, see the design note). Column `pending_move boolean NOT NULL DEFAULT false` on the captured
  row's table (find it in `capture_store.py`). Additive only. Match the style of `0099_tax_searched.py`.
- `store/forget.py` `PURGED_TABLES` gets `capture_drive_files` (its guard test names every table that references
  invoices; `store/reset.py` reads the same list). `tests/integration/test_schema.py` `EXPECTED_TABLES` and the table
  list in `specs/03-design.md` section 3 get the new tables.
- Test every case: upgrade creates all; a row round-trips; the defaults (`pending_move` false; `move_from_id` is gone since step 10); downgrade drops them; the forget guard test and `test_schema.py` pass.

## Step 4: capture's Drive port can look a file up `[worker]`

Files: `src/invoicebot/sinks/base.py`, `src/invoicebot/sinks/google_drive.py`, `tests/unit/test_sinks_google_drive.py`.

- `FolderDrive.get_file(file_id) -> DriveFile | None` and `GoogleDrive.get_file`: `files.get` with
  `fields=id,webViewLink,trashed`; HTTP 404 or `trashed` gives None; other errors raise as the client does. Only
  the fakes the new tests use need the method (mypy checks `src` only).
- Test every case: a live file returns its link; a trashed file gives None; 404 gives None; 500 raises `GoogleError`.

## Step 5: `file_to_drive` returns what it uploaded and skips files it still has `[worker]`

Files: `src/invoicebot/sinks/drive_files.py`, `tests/unit/test_sinks_drive_files.py`.

- `DriveInput` gets `known: Mapping[tuple[str, int], KnownFile]` (kind, position) to (file id, name, sha256), default
  empty. For each file the sink would upload: a known entry with the same rendered name and sha256 whose
  `drive.get_file(id)` is alive gives its link and uploads nothing; anything else uploads as today. The result is a
  frozen `DriveResult(links, uploaded)` where `uploaded` maps (kind, position) to (id, name, sha256, folder id);
  keep the `LINK_*` names. Update the two callers only as far as to keep them working (storing is step 6).
- Test every case: path `{fecha:%Y}/{fecha:%m}/Compras - Pagos/00_Por registrar` under a given root creates each
  missing folder once and files there; known, alive, same sha and name: no `put_file`; known but trashed: uploaded
  again; known with another sha (a replaced PDF) or another name (a corrected date): uploaded again; nothing known:
  today's behaviour (existing tests stay green).

## Step 6: capture stores and reuses the rows `[worker]`

Files: `src/invoicebot/pipeline/drive_ids.py` (new), `src/invoicebot/pipeline/deliver_google.py`,
`tests/integration/test_deliver_drive_ids.py`.

- `drive_ids.load(conn, invoice_id)` and `drive_ids.save(conn, invoice_id, account, uploaded)` over
  `capture_drive_files` (upsert by key). `load_inputs` fills `DriveInput.known`; `run_sinks` saves what
  `file_to_drive` uploaded in its own short transaction right after the Drive sink and before the Sheets sink.
  `pipeline/file_pending.py` reaches the same code through `run_sinks` (the only other caller).
- Test every case (real Postgres, fake Drive): first delivery stores one row per file with the account; a second
  delivery after the fake Drive MOVED the file (alive, other parent, same sha) uploads nothing and writes no new
  file; after the file was trashed it uploads again and replaces the row; early filing then final delivery makes
  one file.

## Step 7: Gastos' `Folders` can move a file `[inline: five or more implementers, a dry run must not move]`

Files: `src/invoicebot/kernel/storage.py`, `src/invoicebot/erp_google/drive.py`,
`src/invoicebot/modules/expenses/mailbox_filing.py`, `src/invoicebot/modules/expenses/mailbox_dry_run.py`, the fake
`Folders` of the tests (`rtk grep -rn "async def rename_folder" tests`), and any other class mypy reports as `Folders`.

- `Folders.move_file(file_id, folder_id, name) -> str` returns the name the file has. It reads the file first
  (`parents,name,trashed`): in the target folder already, whatever its name: done, return its current name (so a
  retry after a `_02` rename crash finds its own file). Else `addParents` the target, `removeParents` the ones it
  read, new name, in one `files.update`. `FileGone(StorageRefused)` for a 404 or a file in the bin; a 403 raises the
  existing refusal (the caller falls back to today's upload); transient failures raise `StorageUnavailable`.
- The dry-run `Folders` of `mailbox_dry_run.py` RECORDS a move and never forwards it.
- Test every case: moved and renamed; already in the target under another name: no change, current name returned;
  gone and in the bin: `FileGone`; 403: refusal; 500: `StorageUnavailable`; a dry run calls `move_file` and the real
  folders see nothing.

## Step 8: Gastos finds capture's files and names a free place `[worker]`

Files: `src/invoicebot/kernel/capture_lookup.py`, `src/invoicebot/modules/expenses/drive.py`,
`tests/integration/test_capture_lookup_drive_files.py`.

- `capture_lookup.drive_files(conn, invoice_id) -> tuple[CapturedDriveFile, ...]` (kind, position, account, file id,
  name); the kind constants live here (modules may not import `invoicebot.sinks`). No import of capture's pipeline.
- `drive.move_saved(folders, folder_id, kind, file_id, wanted_name) -> str`: calls `folders.move_file`, taking the
  next free name `_02` onwards when a DIFFERENT file holds the wanted name (E-D122, via `folders.child`), never
  overwriting; a file already in the target counts as done (step 7's rule).
- Test every case: rows in position order, none for an unknown invoice; free name; name taken by another file takes
  `_02`; the same file already moved is a no-op; `FileGone` propagates.

## Step 9: `00_…` folders are never an expense folder `[inline: several readers, one source]`

Files: `src/invoicebot/kernel/storage.py`, `src/invoicebot/modules/expenses/names.py`,
`src/invoicebot/modules/expenses/month_check.py`, `src/invoicebot/modules/expenses/hand_rows.py`,
`tests/unit/test_expenses_inbox_folders.py`.

- `INBOX_FOLDER = "00_Por registrar"` and `NO_EXPENSE_FOLDER = "00_No es gasto"` next to `PURCHASES_FOLDER`.
  `names.nn_prefix` and `names.folder_key` return None for both, so `month_nns`, `month_check` (R-G19),
  `hand_rows.pick_folder` ("Fila pendiente", R-G71) and the next number skip them together. Confirm and test the
  daily mailbox filing (R-G20) and `catalog_load/sources.py` skip `Compras - Pagos`. `ops/` may not import `kernel`
  (import-linter `ops-below-kernel`): leave `ops/reconcile_inventory.py` alone, an inventory listing the inbox
  files is right; check `reconcile.py` and `reconcile_compare.py` and skip the names there only if they list a
  month's children (import from `modules`, not `ops`).
- Test every case: a month with `00_Por registrar`, `00_No es gasto` and `01_x`: next number is 2; `month_check`
  reports no stray folder; "Fila pendiente" ignores both; a hand-made `03_x` still matches.

## Step 10: `file_document` moves the reader's file in place of the upload `[inline: transactions and retry order]`

Files: `src/invoicebot/modules/expenses/api.py`, `src/invoicebot/modules/expenses/drive.py`,
`tests/integration/test_expenses_file_move.py`; and, to drop the column, `migrations/versions/0100_receipt_one_home.py`,
`tests/integration/test_migration_receipt_one_home.py`, `src/invoicebot/modules/expenses/records.py`.

- Drop `expenses_documents.move_from_id` from 0100 and `Document.move_from_id` (see the design note).
- `api.file_document` takes `move_from: CapturedDriveFile | None = None`, and `data` may be None. With a
  `move_from` of Gastos' own account (`env.settings.account`) it calls `drive.move_saved` where it called
  `save_file`: the document's file id is the source's id and nothing is uploaded. `FileGone`: with `data` it uploads
  as today; without, it raises `NoFileToSave` and records nothing. Another refusal that is not `SignInNeeded` (a
  403): with `data` it uploads as today (`shortcut:` the original stays in `00_Por registrar`, nothing cleans it
  up); without, it propagates, since the file is alive and a later call may move it. `SignInNeeded` always
  propagates. A transient failure propagates as an upload's does today: the caller's transaction rolls back and its own
  retry repeats the call, where a move already done is a no-op. Another account's file, or no `move_from`: today's
  upload, and `data` None is refused up front (`ValueError`), before any Drive call.
- The expense folder: `_folder_of` runs before the move and fixes the folder's name. When `data` is None and the
  expense lacks its invoice, create it with `pending=True`, so a `NoFileToSave` leaves a photo-only expense with
  its pending ending; `_drop_suffix` renames it once the invoice is filed.
- Test every case: live source: the expense folder holds it as `Factura_<serie-número>.pdf`, the document's
  `file_id` equals the source id, nothing uploaded, the invoice is filed; source gone with bytes: one upload; gone
  without bytes: `NoFileToSave`, no document, the invoice still missing; another account's file: today's upload; the
  move fails once and the call is repeated: one file, filed once; the transaction rolled back after a move, then
  repeated: the same file, filed; no `move_from`: unchanged; a 403 with bytes: one upload; a 403 without bytes:
  the refusal propagates, nothing recorded; `SignInNeeded` and a transient failure with bytes: no upload; the
  wanted name held by another file: `_02`; `data` None with no `move_from`: `ValueError`, no Drive call; `data`
  None and the source gone: the folder keeps its pending ending.

## Step 11: "Registrar" and "Elegir el pago" move the PDF `[inline: user-visible filing]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `tests/integration/test_capture_open_move.py`.

- `_file_invoice` passes the PDF's row of `capture_lookup.drive_files` as `move_from` (R-G65 "Elegir el pago" goes
  through it). It no longer needs Gastos' local copy for the move: the Drive file alive is enough; the copy serves
  the fallback only. `NoFileToSave` (no Drive file and no copy) falls to the photo, as a missing copy does today.
- Test every case: PDF receipt, "Registrar": inbox file moved and renamed, expense document holds the SAME id, one
  invoice file in the expense folder, none left in the inbox folder; local copy swept but Drive file alive: still
  moved; "Elegir el pago": same; no Drive file known: today's upload, one file.

## Step 12: the photo and the XML move with it `[inline: photo naming, what the expense lacks]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `src/invoicebot/modules/expenses/names.py`,
`src/invoicebot/modules/expenses/api.py`, `tests/integration/test_capture_open_photo_move.py`.

- `api.file_document` names a file itself (lines 527 to 531), so it takes the name to file under for these:
  `Foto_<serie-número>.jpg` and an XML's own name (E-D882). The PDF and the photos are filed in the same
  transaction B: today `_file_invoice` returns as soon as the expense has its invoice, so the photos go before
  that return. A refusal or `NoFileToSave` on a photo or XML is logged and skipped, never raised: raised, it would
  roll the PDF's filing back on every run.

- The photo files as a document of kind `other`, label `names.PHOTO_LABEL` (the label stays its identity for
  `_has_photo`), `move_from` the photo's row, file name `Foto_<serie-número>.jpg`, then `_2`, `_3` (its own naming
  rule, not `file_name_for`'s `_02`), at the expense folder's own level. A photo-only receipt (D260) moves its photo
  the same way and keeps the invoice missing. An XML row, if a flow has one, files as a document the same way.
- Test every case: PDF with a photo: `Foto_…jpg` in the expense folder, id unchanged, `lacks_invoice` unchanged;
  two photos: `_2`; photo-only: photo moved, nothing uploaded, invoice still missing; a PDF filed over a photo-only
  receipt later: both moved; photo file gone and no local copy: no document, nothing raised.

## Step 13: joining a waiting expense moves the file too `[inline: six files, three filing paths]`

Files: `src/invoicebot/modules/expenses/capture_attach.py`, `src/invoicebot/modules/expenses/capture_late.py`,
`src/invoicebot/modules/expenses/invoices.py`, `src/invoicebot/modules/expenses/candidates.py`,
`src/invoicebot/kernel/capture_lookup.py`, `tests/integration/test_capture_attach_move.py`.

- From the review of the amendment, to confirm in the code first: the R-G20 search and the GA-020 pick file a
  captured PDF through `invoices._found` and `capture_lookup.delivered`, whose `CapturedInvoice` has no invoice id
  (`rtk grep -n "delivered(" src`), so they would still upload a second copy. `CapturedInvoice` gets `invoice_id`
  and `Candidate` the source file; both paths pass it as `move_from`.
- These paths keep asking for Gastos' local copy, as today (`capture_attach.py` line 49, `capture_late.py` lines 52
  to 56): only step 11 moves without one.

- R-G63 (a receipt joins a waiting expense, through `invoices.file_candidate`) and the late-document path file the
  PDF; both pass the PDF's row as `move_from` like step 11. Name any other path that files a captured document (`rtk grep -rn "read_captured"
src`).
- Test every case: the receipt joins a waiting expense: moved into that expense's existing folder, same id; late
  PDF for an opened expense: moved; no Drive file: upload as today; a captured PDF found by the R-G20 search:
  moved, no upload; the GA-020 pick of one: moved, no upload.

## Step 14: the mover for receipts that are no expense, with its retry `[inline: retry vehicle]`

Files: `src/invoicebot/modules/expenses/capture_store.py`, `src/invoicebot/modules/expenses/capture_task.py`,
`src/invoicebot/modules/expenses/drive.py`, `tests/integration/test_capture_no_expense_move.py`.

- `capture_store.save` sets `pending_move` in the same transaction whenever the state becomes `dropped`. The capture
  task's periodic pass moves the files of every row with the marker to
  `Facturas/<YYYY>/<MM>/Compras - Pagos/00_No es gasto/` (month of the receipt's date, folders ensured from
  `env.settings.facturas_folder_id`), names kept, then clears it. `FileGone` clears the marker; transient failures
  keep it. Only files of Gastos' own account. Never undoes the answer.
- A file whose Drive id is the `file_id` of any `expenses_documents` row is an expense's file now (a move keeps
  the id): the pass leaves it where it is and clears the marker.
- Test every case: marker set on drop; pass moves the files and clears it; the first move fails, a later pass
  completes it; `FileGone` clears the marker; another account's file untouched; no Drive file: marker cleared, no call; a file an expense's document holds:
  not moved, marker cleared.

## Step 15: every drop trigger, and the left-over files `[inline: R-G68 and R-G57 behaviour]`

Files: `src/invoicebot/modules/expenses/capture_store.py`, `src/invoicebot/modules/expenses/capture_open.py`,
`src/invoicebot/modules/expenses/drive.py`, `tests/integration/test_capture_drop_triggers.py`,
`tests/integration/test_capture_leftover_move.py`, `tests/integration/test_capture_no_expense_move.py`.

- As built: the three triggers need the chat's test world and the other cases the opening's, whose cleanup
  fixtures do not mix, so the tests are two files. Step 14's "refused" case left its file for the new rule.
  `_file_invoice` marks only an expense whose invoice is `filed`, not a cancelled one or one that needs none.
- Amended 2026-12-29 after step 14. The first draft said all three drops end in `capture_store.save`; the admin's
  "Ninguno es un gasto" updates the rows itself (`capture_store.drop_open`), so step 14 marks there too. It also
  binned a duplicate here, which needs a bin on the `Folders` port and the upload folder of a reader's file: that
  is step 16 now, and this step only marks and moves.
- The test proves each of the three drops (the "No es un gasto" tap, the admin's "Ninguno es un gasto", the
  automatic drop at take time for a remembered RUC) through its real flow. A dropped receipt taken again later and
  then registered: its file moves out of `00_No es gasto` into the expense folder (the move reads the file,
  wherever it is).
- A receipt left over in the inbox (E-D882). `capture_store.save` marks a row that becomes `known` as it marks one
  that becomes `dropped`: one place for every path that closes a receipt as known (`capture_open._already_there`,
  the minute task's `_now_known`, take time). `capture_open._file_invoice` marks, through a new
  `capture_store.mark_move`, a receipt whose expense no longer lacks its invoice and one whose filing raised
  `InvoiceAlreadyFiled`. Step 14's pass moves their files to `00_No es gasto`.
- A file Drive refuses to move (a 403 that is no sign-in) is logged and left where it is, and the mark is cleared:
  no retry fixes it, and a kept mark would degrade the task every minute (the upload fallback of step 10 leaves
  such a file in the inbox). `SignInNeeded` keeps the mark, as a transient failure does.
- Never move a file whose Drive id is the `file_id` of any `expenses_documents` row (step 14's pass). Two ways
  there, both tested: the receipt joined an expense in one transaction and the minute task marked it `known` before
  the second (`capture_attach.py` lines 59 to 66); a rolled-back filing whose moved file a later upload of the same
  PDF reused (`drive.save_file` reuses a file of that name and checksum).
- Test every case: each of the three triggers; retaken then registered; the expense already had its invoice:
  moved to `00_No es gasto`; `InvoiceAlreadyFiled`: same; `known` receipt: same; a refused move: file left, mark
  cleared, nothing raised; `SignInNeeded`: mark kept; the inbox row's file is the expense's own document (both
  ways above): not moved, marker cleared.

## Step 16: a left-over file the expense already holds goes to the bin `[inline: bins a Drive file]`

Files: `src/invoicebot/kernel/storage.py`, `src/invoicebot/erp_google/drive.py`,
`src/invoicebot/kernel/capture_lookup.py`, `src/invoicebot/modules/expenses/capture_store.py`,
`src/invoicebot/modules/expenses/capture_task.py`, `src/invoicebot/modules/expenses/drive.py`,
`tests/integration/test_capture_leftover_bin.py`, and the tests that build a `CapturedDriveFile`
(`rtk grep -rn "CapturedDriveFile(" tests`).

- `Folders` gets `trash_file(file_id)` (the Google class has it, for the filing tool's undo; its docstrings now
  name this second use). `CapturedDriveFile` gets `folder_id`, the folder at upload time.
- In the pass, for a marked receipt that is not `dropped`: a file of Gastos' own account that no expense's
  document holds is binned when its Drive md5 (read from the listing of its upload folder) equals the md5 of an
  invoice file of the receipt's own expense or of a standing expense of the vendor with the receipt's number
  (read from the listing of that expense's folder). No md5 on either side, or none equal: moved to
  `00_No es gasto`, as in step 15. A dropped receipt's files are never binned.
- Test every case: same bytes as the own expense's invoice: binned, mark cleared; same bytes as the invoice of
  the vendor's expense with that number (`known`): binned; other bytes: moved to `00_No es gasto`; a dropped
  receipt with the same bytes as some invoice: moved, not binned; the file is no longer in its upload folder:
  moved, not binned; the file is the expense's own document: neither; the bin fails once: mark kept, a later
  pass bins it.

## Step 17: a buyer that is not the company `[inline: new source, ledger]`

Files: `src/invoicebot/kernel/capture_lookup.py`, `src/invoicebot/modules/expenses/capture_task.py`,
`tests/integration/test_capture_foreign_move.py`.

- These receipts never enter Gastos (`_COMPANY_SQL` filters on the buyer's RUC). `capture_lookup.foreign_receipts(conn,
company_ruc, since)` returns delivered invoices that have `capture_drive_files` rows and a buyer RUC that is not
  the company's, created after the start marker. The capture task's pass moves their files to `00_No es gasto` and
  records each invoice id in `expenses_foreign_moved`, so none is moved twice. Decision for a boleta with no buyer
  RUC: not foreign (it may be the company's), left in the inbox.
- Test every case: a foreign receipt is moved and recorded; a second pass moves nothing; the company's receipt is not
  touched; a boleta with no buyer RUC is not touched; the move fails once, a later pass completes it.

## Step 18: the photos and XML follow a receipt that joins an expense `[inline: what the expense holds]`

Files: `src/invoicebot/modules/expenses/capture_rest.py` (new), `src/invoicebot/modules/expenses/capture_open.py`,
`src/invoicebot/modules/expenses/invoices.py`, `src/invoicebot/modules/expenses/capture_late.py`,
`src/invoicebot/modules/expenses/capture_store.py`, `src/invoicebot/modules/expenses/capture_task.py`,
`src/invoicebot/modules/expenses/drive.py`, `tests/integration/test_capture_join_rest_move.py`.

- As built: confirmed in the code, and there is no other such path (`move_from=` has three callers: the opening,
  `invoices.file_candidate`, `capture_late._file`). The wider comparison is step 16's query, so
  `capture_store.invoice_files` became `held_files` (every file of the receipt's own expense, the invoice file of
  the vendor's other expenses), with its caller in `capture_task.py` and its reader in `drive.py`: three files the
  first list left out. The rule is in `capture_rest`, for every path: an expense that carries a photo which is
  none of the reader's files holds Gastos' copy, so the reader's first photo is not filed and the receipt is
  marked. The search's receipt may have no row in Gastos; then nothing is marked.
- Added 2026-12-29 after step 15, from the code (no owner review): only `capture_open._file_rest` files a
  receipt's photos and XML. A receipt that joins a waiting expense (`capture_attach`, through
  `invoices.file_candidate`), the R-G20 search and the GA-020 pick of a captured PDF, and a late PDF
  (`capture_late._file`) move the PDF alone, so the reader's photo and XML stay in `00_Por registrar`. E-D882
  says they go with the invoice. Confirm in the code first, then name any other such path.
- `_extras`, `_Extra` and `_file_rest` move from `capture_open.py` to `capture_rest.py`, which says what of a
  receipt the expense does not hold yet and files it; they take the invoice id, the document number and the
  person, not a `Captured`. `invoices.file_candidate` (a candidate with a `capture_id`) and `capture_late._file`
  call it after the PDF, in the same transaction, as `capture_open._file_invoice` does.
- A D260 expense carries the photo uploaded from Gastos' copy: the reader's photo that arrives with the late PDF
  is not filed a second time. The receipt is marked (`capture_store.mark_move`) and step 16's pass bins that photo
  when its md5 equals a file of the receipt's own expense (widen step 16's comparison from the invoice files to
  every file of that expense), else moves it to `00_No es gasto`.
- Test every case: a receipt with a photo and an XML joins a waiting expense: both in the expense's folder, ids
  kept, nothing uploaded; the R-G20 search of a captured PDF: its photo follows; a late PDF with an XML: both
  moved; a late PDF over a photo-backed expense: one `Foto_…jpg` in the folder, the reader's photo binned; the
  same with other bytes: moved to `00_No es gasto`; a refused photo move: logged, the invoice stays filed; no
  reader files: nothing filed, nothing raised.

## Step 19: docs `[inline: docs wording]`

Files: `docs/platform-map.md`, `docs/architecture.md`, `config/example.yaml`.

- Platform map: capture's folder (`Facturas/<YYYY>/<MM>/Compras - Pagos/00_Por registrar`, account `invoices_a`) and
  the move at "Registrar". Architecture pictures: replace any "Comprobantes" folder. Example in step with step 1.
  Formatter, then `rtk git diff --stat`.
- Test: none (docs).

## Step 20: finish `[inline: roadmap and memory]`

Mark the brief done in the roadmap row if one exists, write the project memory note (`receipt-one-home`: merged, NOT
deployed; the live config change and the old "Comprobantes" root clean-up are the recon lane's), then the finish of
`skills/next/SKILL.md` at the FULL review tier with `py-security-auditor` (migration, Drive writes, external input).
