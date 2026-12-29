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
- Gastos reads those rows through `kernel/capture_lookup.py`. A document filed from a captured receipt carries
  `move_from_id`; `drive.sync_files` MOVES that Drive file into the expense folder under its final name instead of
  uploading, but only a file of Gastos' own Google account. Only the invoice PDF has staged bytes, so only it falls
  back to an upload when the file is gone; a photo or XML whose file is gone is settled and dropped, not retried.
  A move is safe to repeat.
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
  `expenses_foreign_moved(invoice_id integer PRIMARY KEY, moved_at timestamptz NOT NULL)` (step 16's ledger). Column
  `expenses_documents.move_from_id text NULL`. Column `pending_move boolean NOT NULL DEFAULT false` on the captured
  row's table (find it in `capture_store.py`). Additive only. Match the style of `0099_tax_searched.py`.
- `store/forget.py` `PURGED_TABLES` gets `capture_drive_files` (its guard test names every table that references
  invoices; `store/reset.py` reads the same list). `tests/integration/test_schema.py` `EXPECTED_TABLES` and the table
  list in `specs/03-design.md` section 3 get the new tables.
- Test every case: upgrade creates all; a row round-trips; the defaults (`move_from_id` NULL, `pending_move`
  false); downgrade drops them; the forget guard test and `test_schema.py` pass.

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

## Step 10: sync moves a document that has a source file `[inline: transactions and retry order]`

Files: `src/invoicebot/modules/expenses/changes.py`, `src/invoicebot/modules/expenses/api.py`,
`src/invoicebot/modules/expenses/drive.py`, `tests/integration/test_expenses_sync_move.py`.

- `NewDocument` and `file_document` take `move_from_id` (and the source account); the row stores the id.
  `sync_files` for a document with `move_from_id` and no `file_id` runs `move_saved` even when nothing is staged,
  only when the source row's account is Gastos' own `Folders` account (else the staged upload as today). After the
  move: `set_document_file`, unlink staged bytes. `FileGone` or a 403: with staged bytes (the invoice PDF) fall back
  to `save_file`; without bytes (photo, XML) settle the document (clear its file name, log) and never retry. Other
  failures leave the row for the retry; the expense is never undone (R-G9).
- Test every case: live source: the expense folder holds it as `Factura_<serie-número>.pdf`, `file_id` equals the
  source id, nothing uploaded; source gone with bytes: one upload; gone without bytes: document settled, no loop;
  another account's row: today's upload; move fails once then works: one file; `sync_files` twice: no change; no
  `move_from_id`: unchanged.

## Step 11: "Registrar" and "Elegir el pago" move the PDF `[inline: user-visible filing]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `tests/integration/test_capture_open_move.py`.

- `_file_invoice` passes the PDF row's id as `move_from_id` (R-G65 "Elegir el pago" goes through it). It no longer
  needs Gastos' local copy for the move: the Drive file alive is enough; the copy serves the fallback only.
- Test every case: PDF receipt, "Registrar": inbox file moved and renamed, expense document holds the SAME id, one
  invoice file in the expense folder, none left in the inbox folder; local copy swept but Drive file alive: still
  moved; "Elegir el pago": same; no Drive file known: today's upload, one file.

## Step 12: the photo and the XML move with it `[inline: photo naming, what the expense lacks]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `src/invoicebot/modules/expenses/names.py`,
`tests/integration/test_capture_open_photo_move.py`.

- The photo files as a document of kind `other`, label `names.PHOTO_LABEL` (the label stays its identity for
  `_has_photo`), `move_from_id` the photo's id, file name `Foto_<serie-número>.jpg`, then `_2`, `_3` (its own naming
  rule, not `file_name_for`'s `_02`), at the expense folder's own level. A photo-only receipt (D260) moves its photo
  the same way and keeps the invoice missing. An XML row, if a flow has one, files as a document the same way.
- Test every case: PDF with a photo: `Foto_…jpg` in the expense folder, id unchanged, `lacks_invoice` unchanged;
  two photos: `_2`; photo-only: photo moved, nothing uploaded, invoice still missing; a PDF filed over a photo-only
  receipt later: both moved; photo file gone: document settled.

## Step 13: joining a waiting expense moves the file too `[worker]`

Files: `src/invoicebot/modules/expenses/capture_attach.py`, `src/invoicebot/modules/expenses/capture_late.py`,
`tests/integration/test_capture_attach_move.py`.

- R-G63 (a receipt joins a waiting expense) and the late-document path file the PDF; both pass the capture ids as
  `move_from_id` like step 11. Name any other path that files a captured document (`rtk grep -rn "read_captured"
src`).
- Test every case: the receipt joins a waiting expense: moved into that expense's existing folder, same id; late
  PDF for an opened expense: moved; no Drive file: upload as today.

## Step 14: the mover for receipts that are no expense, with its retry `[inline: retry vehicle]`

Files: `src/invoicebot/modules/expenses/capture_store.py`, `src/invoicebot/modules/expenses/capture_task.py`,
`src/invoicebot/modules/expenses/drive.py`, `tests/integration/test_capture_no_expense_move.py`.

- `capture_store.save` sets `pending_move` in the same transaction whenever the state becomes `dropped`. The capture
  task's periodic pass moves the files of every row with the marker to
  `Facturas/<YYYY>/<MM>/Compras - Pagos/00_No es gasto/` (month of the receipt's date, folders ensured from
  `env.settings.facturas_folder_id`), names kept, then clears it. `FileGone` clears the marker; transient failures
  keep it. Only files of Gastos' own account. Never undoes the answer.
- Test every case: marker set on drop; pass moves the files and clears it; the first move fails, a later pass
  completes it; `FileGone` clears the marker; another account's file untouched; no Drive file: marker cleared, no call.

## Step 15: every drop trigger, and the left-over files `[inline: R-G68 and R-G57 behaviour]`

Files: `src/invoicebot/modules/expenses/screens_captured_drop.py`, `src/invoicebot/modules/expenses/capture_take.py`,
`src/invoicebot/modules/expenses/capture_open.py`, `tests/integration/test_capture_drop_triggers.py`.

- All three drops (the "No es un gasto" tap, the admin's "Ninguno es un gasto", the automatic drop at take time for a
  remembered RUC) end in `capture_store.save` with state `dropped`, so step 14's marker covers them; the test proves
  each. A dropped receipt taken again later and then registered: its file moves out of `00_No es gasto` into the
  expense folder (the move reads the file, wherever it is).
- A receipt left over in the inbox (E-D881): the expense already had its invoice, `InvoiceAlreadyFiled`, or the
  receipt is `known` (`capture_open._already_there`): bin the inbox file when its md5 equals the expense's invoice
  file, otherwise set `pending_move` so step 14 files it under `00_No es gasto`.
- Test every case: each of the three triggers; retaken then registered; same bytes: inbox file binned; other bytes:
  moved to `00_No es gasto`; `known` receipt: same as the second.

## Step 16: a buyer that is not the company `[inline: new source, ledger]`

Files: `src/invoicebot/kernel/capture_lookup.py`, `src/invoicebot/modules/expenses/capture_task.py`,
`tests/integration/test_capture_foreign_move.py`.

- These receipts never enter Gastos (`_COMPANY_SQL` filters on the buyer's RUC). `capture_lookup.foreign_receipts(conn,
company_ruc, since)` returns delivered invoices that have `capture_drive_files` rows and a buyer RUC that is not
  the company's, created after the start marker. The capture task's pass moves their files to `00_No es gasto` and
  records each invoice id in `expenses_foreign_moved`, so none is moved twice. Decision for a boleta with no buyer
  RUC: not foreign (it may be the company's), left in the inbox.
- Test every case: a foreign receipt is moved and recorded; a second pass moves nothing; the company's receipt is not
  touched; a boleta with no buyer RUC is not touched; the move fails once, a later pass completes it.

## Step 17: docs `[inline: docs wording]`

Files: `docs/platform-map.md`, `docs/architecture.md`, `config/example.yaml`.

- Platform map: capture's folder (`Facturas/<YYYY>/<MM>/Compras - Pagos/00_Por registrar`, account `invoices_a`) and
  the move at "Registrar". Architecture pictures: replace any "Comprobantes" folder. Example in step with step 1.
  Formatter, then `rtk git diff --stat`.
- Test: none (docs).

## Step 18: finish `[inline: roadmap and memory]`

Mark the brief done in the roadmap row if one exists, write the project memory note (`receipt-one-home`: merged, NOT
deployed; the live config change and the old "Comprobantes" root clean-up are the recon lane's), then the finish of
`skills/next/SKILL.md` at the FULL review tier with `py-security-auditor` (migration, Drive writes, external input).
