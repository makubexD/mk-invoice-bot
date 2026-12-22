# Plan: live filing tool for the mail gap window (R-9.16, reconciliation step 7)

Brief: `backlog/claimed/1221-0926-catalog-1221-1420-live-filing-tool.md`. Branch `erp/live-filing-tool-1221`.
Tooling only. The tool is never run with `--apply` by the session that builds it, and nothing is deployed.

Two CLI commands, built like `mailbox-dry-run` (`cli.py`), logic in `modules/expenses/mailbox_filing.py` (import-linter:
`ops` may not import a module; only `cli.py` composes them):

- `mailbox-file --run-id <uuid> --batch <file>`: **dry run by default** (prints what it would do, writes nothing);
  `--apply` does it. A batch file is one message id per line, the ids the owner approved from run `<uuid>`.
- `mailbox-unfile --batch-id <uuid>`: undoes one applied batch from the log (dry run by default, `--apply` to do it).

## Decisions

- **Which files.** `--apply` re-fetches each approved message, runs the existing `classify()` again and files only rows
  that are `ok` now **and** equal (kind, folder, name) an `ok` row stored for that run in `mailbox_dry_run`. A message
  whose fresh rows differ from the stored ones, or that the run never saw, is refused whole and reported
  (`changed` / `unknown`), because it is not what the owner approved. The batch file is validated: at most 500 ids, each
  1 to 200 characters of `[A-Za-z0-9_-]`, no duplicates, 64 KiB at most; a bad file is refused whole before anything runs.
- **Where.** Drive: the path of the approved row (`Empresa/Facturas/<year>`, `Empresa/EECC/<year>`) created below
  `facturas_folder_id` of `modules.expenses` in erp.yaml (the working tree root; the coordinator repoints settings). The
  file filed is the invoice PDF (the row's name); the XML is read for the number and total, not filed. Book: the book
  of `modules.expenses.book` (the coordinator points it at the fresh copy). `--apply` refuses to run when the book's
  tab is missing; the tool never creates a spreadsheet, tab or Drive root.
- **Statements** (`EECC`) are filed to Drive only: no book row (a statement is not an expense).
- **Book row** (invoices only, shortcut, owner question in the PR): columns A to G in the shape of the bot's own rows:
  A = the active account's `sheet_code` for the XML's currency (`account_for`), B = the mail's date as `dd/mm/yyyy`,
  C = `(<issuer ruc>) -- <doc>`, the out column of that currency = the XML total. No XML total, no currency, or no active
  account for it: the PDF is still filed and the book row is skipped with reason `no book row`. Appended at the first
  free row after A to K, under `book.BOOK_LOCK`, one row per invoice. With several active accounts in the currency a
  pending row of any of them may be linked; with no match no row is appended (the reason says to add it by hand).
- **No sends, no outbox, no expense rows, no `expenses_book_rows` rows:** the daily book sync reads the new sheet rows as the
  owner's rows (R-G17).
- **Idempotent.** The log table has a partial unique index over `(message_id, kind, name)` where the state is not
  `undone`; a second apply of the same message skips it (`already filed`). Before a Drive write the tool calls
  `child()`: a file of that name already in the folder that the log does not hold is skipped (`exists`) and never adopted,
  so undo can never trash a file this tool did not make.
- **Crash safety.** An intent row (`state = 'intent'`) is committed before each Drive or Sheets write and moved to `done`
  with the Drive file id and sheet row after it. An `intent` row left by a crash blocks that file (reported
  `interrupted`) until a person looks.
- **Undo.** Per batch, from the log: a Drive file is trashed through `trash_file` (new, on `GoogleFolders` only, trash
  not delete; R-G10 forbids touching only a file the bot did not save, and only files in the log are touched). A book row
  is cleared (columns A to G emptied) only when the cells still hold exactly the values the log recorded; a row that was
  edited meanwhile is skipped and reported `edited`. An undone log row is stamped `undone`.
- **Logs and privacy.** The log table holds ids, folder paths, proposed names and the cell values written (the owner's own
  book data, in the owner's database). Process logs and the terminal carry counts and reasons only, never RUCs, names or
  amounts (R-9.16). Fixtures are synthetic.
- **Dry run writes nothing.** It calls `child()` (read) only: no `ensure_folder`, no `put_file`, no sheet write, no log row.

## Step 1: log table `[worker]`

Files: `migrations/versions/0083_mailbox_filing_log.py` (head on origin/main is 0082), `tests/integration/test_schema.py`.
Table `mailbox_filing_log`: `id bigserial primary key`, `batch_id uuid not null`, `run_id uuid not null`, `message_id text
not null`, `kind text not null check (kind in ('file','book'))`, `folder text`, `name text not null`, `drive_file_id
text`, `spreadsheet_id text`, `tab text`, `sheet_row integer`, `cells jsonb`, `state text not null check (state in
('intent','done','undone'))`, `created_at timestamptz not null default now()`, `done_at timestamptz`, `undone_at
timestamptz`. Partial unique index `(message_id, kind, name) WHERE state <> 'undone'`. Index on `batch_id`. Plain SQL, expand
only, downgrade drops the table. Follow `0079_mailbox_dry_run.py` and its `test_schema` entry.
Test: `uv run pytest -q tests/integration/test_schema.py`.

## Step 2: what a row would file `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_dry_run.py`, `tests/unit/test_mailbox_dry_run.py` (the existing classifier
tests; add to them). Give `Row` five fields with defaults and `compare=False`: `issuer: str | None = None` (the XML issuer's RUC), `file_position: int | None = None` (the
mail position of the PDF to file), `doc: str | None = None`, `total: Decimal | None = None`, `currency: str | None =
None`. `_statement_row` sets `file_position` to the PDF's position; `_invoice_rows` sets it to the paired PDF's position and
`doc`, `total`, `currency`, `issuer` from the XML text (`text.total`, `text.currency`, `text.issuer`), for `ok` and `duplicate` rows; every other row
keeps the defaults. `csv_bytes`, `_INSERT_ROW` and the stored columns do not change. Existing tests keep passing; add
cases: an ok invoice row carries position, doc, total and currency; a statement row carries its PDF position; a
`needs-human` row carries none.
Test: `uv run pytest -q tests/unit/test_mailbox_dry_run.py`.

## Step 3: the planner `[worker]`

Files: new `src/invoicebot/modules/expenses/mailbox_filing_plan.py`, new `tests/unit/test_mailbox_filing_plan.py`. Pure
functions, no I/O:

- `read_batch(text: str) -> list[str]`: one id per line, blank lines and surrounding spaces ignored; raises `BatchError`
  (a `ValueError` subclass) for: more than 500 ids, an id not matching `[A-Za-z0-9_-]{1,200}`, a duplicate id, text over
  65536 bytes, no id at all.
- `FilePlan` frozen dataclass `(message_id, kind, folder, name, file_position, book: BookCells | None, book_skip: str)`;
  `BookCells` frozen dataclass `(sheet_code, date_text, concept, out_pen, out_usd)`, with `.cells() -> list[Cell]` of the 7
  columns A to G (`in` columns None).
- `plan_message(message_id, stored: Sequence[Row], fresh: Sequence[Row], accounts: Sequence[Account])`
  (`Row.issuer` comes from step 2). Returns `list[FilePlan]` or raises `Refused(reason)` with reason `unknown` (no stored ok rows for
  this message), `changed` (the multiset of `(attachment_kind, proposed_folder, proposed_name)` of the stored `ok` rows
  differs from the fresh `ok` rows). Only `ok` rows become plans; `duplicate` and `needs-human` rows are ignored.
- Book cells for an invoice plan: `account_for(accounts, currency)` gives the sheet code; date from `Row.received` via
  `names.date_text`; concept `f"({issuer}) -- {doc}"`; the out column of the currency gets `total`. Missing
  total/currency/issuer/doc/received or no account: `book=None`, `book_skip="no book row"`. Statements: `book=None`,
  `book_skip=""`.
  Tests (every case lists its result): valid batch of two ids; blank lines ignored; 501 ids refused; id with a space
  refused; id with `/` refused; duplicate refused; 65537 bytes refused; empty refused; stored equals fresh gives plans;
  fresh row has a different name gives `changed`; fresh has an extra ok row gives `changed`; no stored rows gives `unknown`;
  duplicate and needs-human rows are not planned; PEN invoice gives A=sheet code, B=`04/11/2026`, C=`(20000000001) -- F001-123`
  and total in column E (out PEN); USD invoice puts the total in column G; no account for the currency gives `no book row`;
  a statement gives no book cells and no skip reason.
  Test: `uv run pytest -q tests/unit/test_mailbox_filing_plan.py`.

## Step 4: trash a file `[worker]`

Files: `src/invoicebot/sinks/google_drive.py` (new `trash(file_id)`, PATCH `{"trashed": true}` like `rename`),
`src/invoicebot/erp_google/drive.py` (new `GoogleFolders.trash_file(file_id)` inside `storage_errors()`, and fix the module
docstring line "Nothing here deletes or moves" to say that `trash_file` exists for the filing tool's undo and only for files
it made), `tests/unit/test_erp_google_drive.py` (or the file that tests `rename_folder`; use `httpx.MockTransport`).
`trash_file` is **not** added to the `Folders` protocol. Test: a call sends one PATCH to `/files/<id>` with body
`{"trashed": true}`; a 500 raises `StorageUnavailable`; a 404 raises what `rename_folder` raises for 404.
Test: the file just edited.

## Step 5: apply and undo `[worker:high: reasoning: crash order of intent rows, edited-cell check and the never-adopt rule]`

Files: new `src/invoicebot/modules/expenses/mailbox_filing.py`, `src/invoicebot/modules/expenses/book.py` (rename the
private `_next_free_row` to public `next_free_row`, update its callers), new `tests/integration/test_mailbox_filing.py`.
Ports defined in the new module: `Filer` (`child`, `ensure_folder`, `put_file`, `trash_file`) and the existing
`SheetValues` (`read`, `write`). Functions (all take the caller's connection, never commit; the CLI commits per step so
an intent row survives a crash):

- `apply_batch(conn, run: Run-like (run_id), batch_id, message_ids, ...)`: for each id: load stored rows of the run, fetch the
  message through `DryRunMailbox` (reuse `_mail_rows`-style access, add a public helper in `mailbox_dry_run.py` that returns the
  fresh `Row`s **and** the downloaded `MailAttachment`s of one message), `plan_message`, then per plan: skip if a non-undone
  log row exists (`already filed`); `child()` the folder path segments below the root without creating them in dry-run
  mode, `child()` the name: exists and not in the log, skip (`exists`); apply mode: insert the `intent` row, commit,
  `ensure_folder` each segment, `put_file` (PDF mime), update the row to `done` with the file id, commit; then the book
  row: insert the `intent` row (kind `book`, cells recorded), `next_free_row`, `write` A to G, update to `done` with the
  sheet row, under `BOOK_LOCK`. Returns a list of `Outcome(message_id, action, reason)` with `action` in
  `filed | would-file | skipped | refused`.
- `undo_batch(conn, batch_id, filer, sheets, apply)`: for each `done` row of the batch, newest first: kind `file`:
  `trash_file(drive_file_id)`; kind `book`: read A to G of the logged row, if every cell equals the logged value
  (compare as text) `write` seven empty cells, else skip `edited`; stamp `undone`. In dry-run mode only reports.
  Tests with fakes (an in-memory `Filer` and sheet that record every call; the real database; never mock it): (a) dry run
  makes zero calls to `ensure_folder`, `put_file`, `trash_file`, `write` and inserts no log row; (b) apply files the PDF
  in `Empresa/Facturas/2026` below the root and one book row; (c) apply twice gives one file and one book row and the
  second run reports `already filed`; (d) a message not in the batch's run is `refused: unknown`; a changed message is
  `refused: changed`; (e) a file of the same name already in Drive and not in the log is skipped `exists` and never
  trashed by undo; (f) an `intent` row without a file id blocks a second apply (`interrupted`); (g) undo trashes the
  filed file and clears the book row, leaving the log rows `undone`; a second undo does nothing; (h) a book row edited after
  apply is not cleared (`edited`); (i) statements: PDF filed, no book row; (j) an invoice with no account for its currency
  is filed with `no book row`.
  Test: `uv run pytest -q tests/integration/test_mailbox_filing.py tests/integration/test_book.py` (the rename's callers).

## Step 6: the commands `[worker]`

Files: `src/invoicebot/cli.py`, new `tests/unit/test_cli_mailbox_filing.py` (follow the existing
`mailbox-dry-run` CLI test). Add `mailbox-file` and `mailbox-unfile` next to `mailbox-dry-run`, the same settings
checks and exit codes (2 for bad arguments or settings, 1 when Drive, Mail or the database failed, 0 done), the same failure
line style that prints the exception class only. `mailbox-file`: `--run-id` (uuid), `--batch` (path, read with a 64 KiB
cap), `--apply` (flag). `mailbox-unfile`: `--batch-id` (uuid), `--apply`. Without `--apply` the summary line says `dry run`.
`--apply` needs the book's tab to exist (`SheetValues.tabs`), else exit 1 with the line `the book tab is missing`. The
summary line is counts per action only. Composition (mailbox, Drive, Sheets, reader) mirrors `_open_mailbox_dry_run`,
adding `GoogleSheetRows` for the book. Tests: argument errors exit 2 (bad uuid, missing batch file, bad batch content);
without `--apply` nothing is written (fake transport sees no PATCH/POST/PUT); help lists both commands.
Test: `uv run pytest -q tests/unit/test_cli_mailbox_filing.py tests/unit/test_cli.py`.

## Step 7: runbook `[worker]`

Files: `docs/runbook.md` (the section next to the mailbox dry run; find it with a search for `mailbox-dry-run`). Add the
filing procedure: dry run, batch file shape, `--apply`, undo, what `exists`, `edited`, `interrupted`, `changed` and
`unknown` mean, and that nothing is deployed or sent. No real values.
Test: `uv run ruff format --check` is not needed for markdown; run `npx prettier --check docs/runbook.md` if the repo
formats docs.

## Review fixes (PR #663)

Decision: `file_batch` and `undo_batch` keep taking the pool and commit one short transaction per log write (the intent
row must commit before the Drive or Sheets write). This deviates from "caller owns the transaction" on purpose, as
step 5 and the module docstring say. Deferred: a Postgres advisory lock shared with the bot's book code, and a
create-only Drive upload; the runbook says to stop the bot during `--apply` instead.

## Step 8: a failed book row is retried or reported `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_filing.py`, `tests/integration/test_mailbox_filing.py`. In `_file_one`, when
`plan.book` is set, also read the `kind='book'` log state. File done and book `intent`: skipped with reason
`interrupted`. File done and no book row logged: file only the book row (intent row, write, mark done), outcome
`filed`. Both done: `already filed`. Also make the insert of an intent row `ON CONFLICT DO NOTHING RETURNING id`;
no id back means skipped `already filed`, not an abort. Tests (real crash order, fakes at the ports): a fake Drive
`put_file` that raises leaves the file row `intent` and a rerun reports `interrupted`; a fake sheet `write` that raises
leaves the book row `intent` and a rerun reports `interrupted`; file done with no book row is completed by a rerun.
Test: `uv run pytest -q tests/integration/test_mailbox_filing.py tests/unit/test_mailbox_filing_plan.py`.

## Step 9: undo is complete and keeps going `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_filing.py`, `src/invoicebot/cli_mailbox_filing.py`,
`tests/integration/test_mailbox_filing.py`, `tests/unit/test_cli_mailbox_filing.py`. (1) The edited-cell check in
undo reads columns A to K (`book._LAST_SCANNED_COL` is K; use the public name or add one) and any value in H to K
makes the row `edited`, left as it is. (2) In `file_batch` and `undo_batch` an exception from Drive, Sheets or Mail for one
message or row becomes an outcome with action `failed` and the exception class name as reason, and the loop goes on;
a `trash_file` 404 (find how the Google error exposes its status) is skipped with reason `gone` and the log row is
marked undone. Database errors still abort. The CLI summary counts `failed` and exits 1 when any outcome failed.
Tests: note in column I blocks the blank; a failing put_file for one message does not stop the second; a 404 on trash
is `gone` and later rows are still undone; exit 1 with a failed outcome.
Test: `uv run pytest -q tests/integration/test_mailbox_filing.py tests/unit/test_cli_mailbox_filing.py`.

## Step 10: mail-derived text is checked `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_filing_plan.py` (or `mailbox_dry_run.py` where `_invoice_rows` builds
the row), `tests/unit/test_mailbox_filing_plan.py`. A document number must match `[A-Z0-9]{1,4}-[0-9]{1,8}` and the
issuer `[0-9]{11}`; anything else makes the row `needs-human` with reason `xml unreadable`, never a file name. The
concept text goes through `invoicebot.text.escape_formula`. Synthetic values only. Tests: a number with a newline, a
number with `/`, a 12-digit issuer, an over-long number each give `needs-human`; a concept that starts with `=` is
escaped; a valid pair still plans.
Test: `uv run pytest -q tests/unit/test_mailbox_filing_plan.py tests/unit/test_mailbox_dry_run.py`.

## Step 11: runbook and one constant `[worker]`

Files: `docs/mailbox-filing.md`, `src/invoicebot/cli_mailbox_filing.py`, `src/invoicebot/modules/expenses/mailbox_filing_plan.py`.
Runbook: stop the bot (or at least the expenses module) during `--apply` of either command, because the book lock is
in-process and `put_file` reuses a same-named file; approve a message id only after checking its sender, the sender
header can be forged; a failed outcome and what to do; a message older than the search window is refused as `gone`.
Code: the 64 KiB batch cap is one constant, imported by the CLI; open the batch file once and read at most the cap plus 1 byte.
Test: `uv run pytest -q tests/unit/test_cli_mailbox_filing.py` and `npx prettier --check docs/mailbox-filing.md`.

## Finish

Own tests, `ruff check`, `ruff format --check`, `mypy src`, `lint-imports`; PR; `py-code-reviewer` (opus, medium) and
`py-security-auditor` (Drive writes, mail files); merge on `pr-ready` 0. No deploy (this assignment overrides the brief). Owner
questions for the PR body: the book row shape (columns, concept), the folder path below the root, and whether undo may
trash.
