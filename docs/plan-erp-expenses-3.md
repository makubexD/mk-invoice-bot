# Plan: ERP phase E4a · erp-expenses (part 3 of 3): adapters, jobs and wiring

Roadmap: `docs/plan-erp.md` (row E4a). Spec: `specs/erp/mvp4a/spec.md` (R-G9, R-G15–R-G21, R-G27, R-G28, R-G34's bank
lines; texts GA-018–GA-023; E-D047, E-D049, E-D050). Part 1: `docs/plan-erp-expenses.md` (its header gives this part its
scope). Part 2: `docs/plan-erp-expenses-2.md` (D5, D12, D14, Step 20, and the review findings it deferred to here).

What this part adds: the fixes for part 2's three deferred findings, the remaining R-G27 keys, the Google Drive, Sheets
and Gmail adapters, the real `FileReader`, the kernel's periodic module task, the sync job and the accountants' copy,
the daily tasks (owner rows, reminder, supplier invoices), the monthly check with the bank lines, the Google scopes, the
composition root and the runbook. After it `expenses` can be enabled.

## Before Step 1

Stop and tell the coordinator when one of these fails on `origin/main`:

- Part 2 is merged: `src/invoicebot/modules/expenses/handler.py` exists.
- `src/invoicebot/modules/bank/api.py` has `month_lines`.

Lane setup:

- Worktree `~/WorkspaceMaku/Development/invoice-bot-wt/expenses`, branch `erp/expenses-3` from the updated `main`.
- `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_expenses_test`.
- Every `[worker]` step runs inline (the owner does not use the DeepSeek worker).
- Never touch the live bot, its database or secrets, a deploy script, or the owner's Drive, sheets or mailbox. No test
  reaches the network: adapters run on `httpx.MockTransport`, the module on the fakes.
- Synthetic data only (`tests/synthetic_rucs.txt`, "Grifo Sur", "Banco A", invented ids and amounts).
- `pipeline/`, `rules/` and capture's tables are read, never written. `app.py`, `cli.py` and `auth/providers.py` change
  only in Steps 18 and 19.

## Decided while planning

Step 20 writes these into the spec under the next free `E-D` ids (`grep -rn "E-D06" specs docs`).

- D1, pool safety: at most 2 module messages at a time may do slow outside work (download, OCR, Drive) inside their
  transaction, out of a pool of 5. A third is refused at once with K-001, the answer the screens already give for an
  unavailable file or Drive. The two slots are the kernel's, so the bank intake can share them. Moving that work after
  the commit would change every screen's flow; not done.
- D2, one `asyncio.Lock` serialises every folder creation, file save and background book run. One process, so no
  database lock. It is not `book.BOOK_LOCK` (not reentrant): take this one first, and never wait for it while holding
  an expense row lock.
- D3, the sync job asks GA-022 to the expense's creator, else the owner, once per book row and person.
- D4, a mailbox message belongs to a RUC when an attachment's name or text holds it. Its date is the day it arrived.
  A candidate needs a PDF (R-G10) and is a factura or a boleta. Number, total and kind come from an XML in the same
  message; without one the number comes from the PDF's text or name (`reading.doc_from_text`, `doc_from_name`), the
  kind from the number's first letter (`F`, `B`; anything else is not a candidate), and there is no total, so it is
  only offered in GA-020, never filed alone.
- D5, a GA-020 button holds the expense and the document number; a press searches again. "Ninguno" and an unanswered
  question are not repeated until a new document number appears.
- D6, the accountants' copy is written when the digest of the book's columns A to M differs from the last copied one,
  so owner edits count as changes too.
- D7, the monthly check runs on the first daily run on or after `month_check_day` that finds no check for the month
  before, so a stopped bot catches up. The bank lines sum the book rows in state `present`.

## Step 1: At most two slow messages at a time `[inline: pool safety across the screens]`

Files: `src/invoicebot/kernel/files.py`, `kernel/wiring.py`, `modules/expenses/module.py`, `screens.py`,
`screens_proof.py`, `screens_attach.py`, `screens_new.py`.

`kernel/files.py` gets `SlowSlots`: `hold()` is an async context manager over a counter of 2 that raises
`MediaUnavailable` at once when both are taken (D1). `ModuleDeps.slots` (`field(default_factory=SlowSlots)`) carries it into `Seams`. Wrap each
place a message handler awaits `media.read`, `reader.read` or a `folders` call, so the download
and the OCR of one file are inside one block. Where only Drive is called, the caller's existing `StorageUnavailable`
answer is used.

Test: `uv run pytest -q tests/integration/test_expenses_limits.py`. Cases: two proofs held open by a gated `FakeMedia`,
a third person's proof → the unavailable answer, no wait, focus unchanged; after one is released the third resends →
read normally; a refused or failed read frees its slot.

## Step 2: Staged proofs survive a restart; one folder per expense `[inline: concurrency and crash safety]`

Files: `src/invoicebot/modules/expenses/drive.py`, `after.py`, `records.py`, `screens.py`, `module.py`, `api.py`, the
screens that build `after_message`.

1. Stage each file inside the message's transaction (call `drive.stage` before `ctx.after_commit`); `after_message`
   no longer takes `staged`.
2. `_remove_orphans` deletes only files older than 1 hour: a younger one may belong to an uncommitted transaction.
3. `Seams.env()` builds a new `ExpensesEnv` for every message, so the lock cannot be born there. `module.build`
   creates one `asyncio.Lock`, keeps it on `Seams`, and `env()` hands it to `ExpensesEnv.lock`; the later tasks use the
   same one (D2). `after_message` and `pick_row` hold it around their whole body.
4. `api.file_document` creates folders too (`_folder_of`), so its callers ("Adjuntar", later Step 14) hold the lock
   around the whole call. Nothing inside `api` takes it: `asyncio.Lock` is not reentrant. The caller takes it before
   anything in its transaction locks or updates the expense row (a job holding the lock may be waiting for that row,
   and Postgres cannot see that deadlock). "Adjuntar" takes its slot (Step 1) first, so at most two messages can be
   waiting for the lock with a connection in hand.

Test: `uv run pytest -q tests/integration/test_expenses_drive.py`. Cases: a job that never runs leaves the proof
staged and a later `sync_files` saves it; a young orphan stays, one older than 1 hour is deleted; two jobs on one new
expense run together → one folder, each file once, one book row; "Adjuntar" while the creation job runs → one folder.

## Step 3: The remaining R-G27 keys `[inline: new required keys touch every expenses test config]`

Files: `src/invoicebot/modules/expenses/settings.py`, `config/erp.example.yaml`, `scripts/check_erp_config.py`,
`tests/unit/test_expenses_settings.py`, and the `SETTINGS` of every other `tests/**/test_expenses_*.py`
(`grep -rn facturas_folder_id tests`): move them to one shared constant in `tests/integration/expenses_fakes.py`.

`ExpenseSettings` gains `account: str`, `mailbox_account: str`, `accountants_copy: CopySettings(spreadsheet_id, tab)`,
`daily_at: time = 08:00`, `month_check_day: int = 3` (1–28), `copy_delay_minutes: int = 5` (1–1440). The check script
validates `modules.expenses` when the section is present. The example holds a commented block with invented ids.

Test: `uv run pytest -q tests/unit/test_expenses_settings.py`. Cases: defaults; day 0 and 29, delay 0, a missing
`account`, an unknown key → `ValidationError`; the copy naming the book's own spreadsheet and tab → `ValueError`; the
check script exits non-zero on a bad section; the uncommented example block validates. Also run
`uv run pytest -q tests/integration -k expenses`.

## Step 4: The Drive adapter `[inline: the storage port's error contract and its import contracts]`

Files: `src/invoicebot/erp_google/__init__.py`, `erp_google/drive.py`, `kernel/storage.py`, `.importlinter`,
`tests/unit/test_erp_google_drive.py`.

`kernel/storage.py` gets `StorageRefused(StorageUnavailable)`: a failure no retry fixes, such as a 403 or a 404. As a
subclass, the screens answer it with K-001 as they do today; the sync job catches it first.
In `.importlinter`, add `invoicebot.erp_google` wherever `invoicebot.pdfunlock` is listed.

`GoogleFolders` implements `kernel.storage.Folders` over `httpx` with an injected token source and a 10 s timeout
(it can run inside a message). Reuse `sinks/google_api.py` for headers and error mapping; a transient error, timeout
or transport error raises `StorageUnavailable`, any other refusal `StorageRefused`. `children` follows `nextPageToken`; queries exclude trashed entries and
escape quotes and backslashes; shared-drive flags as `sinks/google_drive.py` sends them. No delete, move or rename.

Test: `uv run pytest -q tests/unit/test_erp_google_drive.py && uv run lint-imports`. Cases: `child` exact name or `None`; two pages listed;
`ensure_folder` finds an existing folder and creates a missing one; `put_file` returns the id; 429, 500 and a timeout →
`StorageUnavailable`; 403 and 404 → `StorageRefused`; a name with `'` is escaped.

## Step 5: The Sheets adapter, `replace_tab` and `hide_row` `[worker]`

Files: `src/invoicebot/kernel/storage.py`, `erp_google/sheets.py`, `tests/integration/expenses_fakes.py`,
`tests/unit/test_erp_google_sheets.py`.

`SheetValues` gains `replace_tab(spreadsheet_id, tab, rows)` (write `rows` from A1, clear every row below) and
`hide_row(spreadsheet_id, tab, row)`; the fake implements both. `GoogleSheetRows` reads unformatted values with JSON
numbers parsed as `Decimal`, pads rows to the column count, writes `RAW`, and maps errors as Step 4.

Test: `uv run pytest -q tests/unit/test_erp_google_sheets.py`. Cases: `12.50` comes back as `Decimal("12.50")`; a short
row is padded with `None`; a text date stays text; `Decimal` is sent as a number and `"=1+1"` stays literal text;
`replace_tab` with fewer rows clears the rest; `hide_row` sends one hidden-row request; 503 → `StorageUnavailable`.

## Step 6: The mail seam and its Gmail adapter `[worker]`

Files: `src/invoicebot/kernel/mail.py`, `erp_google/mail.py`, `kernel/wiring.py`, `tests/unit/test_erp_google_mail.py`.

`kernel/mail.py`: `MailMessage(received: date, files: tuple[MediaFile, ...])` and `MailSearch.find(term, since) ->
list[MailMessage]` (raises `StorageUnavailable`). `GmailSearch` wraps `fetchers/gmail.GmailMailbox`: at most 20 messages,
only `.pdf` and `.xml` attachments, at most 4 per message, each capped at capture's PDF size limit; an oversized one is
skipped. `ModuleDeps` gains `mail: MailSearch | None = None`, which Step 14 reads.

Test: `uv run pytest -q tests/unit/test_erp_google_mail.py`. Cases: a message before `since` is dropped; a `.zip` is not
downloaded; the 5th attachment and an oversized one are skipped; a message left with no file is not returned; a mailbox
transient error → `StorageUnavailable`.

## Step 7: The real file reader `[inline: untrusted files parsed in the sandboxed helper]`

Files: `src/invoicebot/extract/__main__.py` (or a small sibling entry point if its options do not fit),
`src/invoicebot/filetext/__init__.py`, `.importlinter` (add `invoicebot.filetext` wherever `invoicebot.pdfunlock` is
listed, `heavy-in-helper-only` included), `tests/unit/test_filetext.py`.

`HelperReader` implements `kernel.files.FileReader` (D14 of part 2) the way `pdfunlock/unlock.py` runs its helper:
`run_helper` with the image sandbox prefix, a timeout and capped output, inside the app's shared heavy-helper slot,
passed in as `HelperUnlocker` gets it (never its own semaphore: 2 GB host). A text-only mode returns
the text of a PDF (page cap) or a photo (OCR); an XML goes through `extract/ubl.py` and also gives `doc`, `total` and
`currency`. Any failure returns empty fields: reading is a help, never a gate (E-D045). No text or file name in logs.

Test: `uv run pytest -q tests/unit/test_filetext.py && uv run lint-imports`. Cases on synthetic files: PDF text; XML doc, total, currency; a
broken PDF, a billion-laughs XML, a timeout and oversized output → empty `FileText`; the sandbox prefix is in the argv.

## Step 8: Periodic module tasks `[worker]`

Files: `src/invoicebot/kernel/registry.py`, `kernel/daily.py`, `kernel/wiring.py`,
`tests/unit/test_kernel_periodic.py`.

`PeriodicTask(key, every: timedelta, run)` and `Module.periodic: tuple[PeriodicTask, ...] = ()` (E-D050).
`ErpWiring.periodic` holds one forever-loop per task, with the same `TaskContext` as daily tasks: wait `every`, run,
log an exception by type and carry on; cancellation ends it.

Test: `uv run pytest -q tests/unit/test_kernel_periodic.py`. Cases: runs twice with a patched sleep; an error in the
first run does not stop the second; cancel ends the loop; a module without `periodic` adds none.

## Step 9: Who holds an area, in a task `[worker]`

Files: `src/invoicebot/kernel/registry.py`, `kernel/daily.py`, `kernel/store.py`, `tests/integration/test_kernel_holders.py`.

`TaskContext.holders(conn, area) -> tuple[str, ...]`: the profiles whose `areas_for(role, granted)` has `area` now,
config and database people.

Test: `uv run pytest -q tests/integration/test_kernel_holders.py`. Cases: owner and an `admin: true` profile always; a
granted person; a revoked grant and an ended cover absent; no one twice.

## Step 10: The read-only capture lookup `[worker]`

Files: `src/invoicebot/kernel/capture_lookup.py`, `tests/integration/test_kernel_capture_lookup.py`.

Read the `invoices` and `files` tables in `migrations/versions/` first. `delivered(conn, ruc, since) ->
tuple[CapturedInvoice(doc, kind, total, currency, issued_on, pdf_path), ...]`: delivered facturas and boletas of that
issuer RUC dated from `since` that have a stored PDF. `SELECT` only, no foreign key (R-G20). A purged file is left out.

Test: `uv run pytest -q tests/integration/test_kernel_capture_lookup.py`. Cases: a delivered match; not yet delivered,
another RUC, an older date and a missing file → none.

## Step 11: The sync job `[inline: retries of the owner's book, nothing written twice]`

Files: `src/invoicebot/modules/expenses/sync.py`, `after.py`, `module.py`, `tests/integration/test_expenses_sync.py`.

A periodic task `sync` every `copy_delay_minutes`, under `env.lock`: `sync_files` for each expense with no folder or an
unsaved staged document; `append_pending`; `sync_owner_rows`; `rewrite_expense` for each expense with a `present` bot
row whose concept is not `target_concept` (R-G9, R-G15–R-G17). GA-022 by D3. GA-021 once per `gone` row, from an audit
row, which also closes the `shortcut:` comment in `after.py`. `StorageUnavailable` leaves the rest for the next run. `StorageRefused` is caught per expense (and per book step),
logged with the expense number only, and the run goes on.

Test: `uv run pytest -q tests/integration/test_expenses_sync.py`. Cases: Drive down during the message, up at the run →
folder, file and one row; a second run writes nothing; a row gone during a rewrite that then fails → one GA-021 on the
next run; two identical rows → one GA-022, not repeated; job and after-message together → one row; one expense's
folder refused → the others, the append and the owner read still run.

## Step 12: The accountants' copy `[worker]`

Files: `src/invoicebot/modules/expenses/copy.py`, `sync.py`, `tests/integration/test_expenses_copy.py`.

At the end of `sync`: read the book's A–M from row 1; when its digest differs from the last `copy_written` audit row,
`replace_tab` the copy, `hide_row` 4 and write the audit row (R-G18, D6). The copy is never read. Cell values stay out
of the audit row.

Test: `uv run pytest -q tests/integration/test_expenses_copy.py`. Cases: first run copies; unchanged → no write; an
owner edit → copied; a shorter book clears the extra rows; a failed write leaves no audit row and retries.

## Step 13: Daily owner read and reminder `[worker]`

Files: `src/invoicebot/modules/expenses/daily.py`, `texts_es.py`, `module.py`,
`tests/integration/test_expenses_daily.py`.

Daily task `daily` at `daily_at`: `sync_owner_rows` under `env.lock` with GA-021 as Step 11, then GA-018 to each creator
of an expense with a missing document and to the owner (all of them), at most 10 lines then "y {n} más", button
"Ver pendientes" (`queries.missing_by_creator`, R-G21). A sheet failure does not stop the reminder.

Test: `uv run pytest -q tests/integration/test_expenses_daily.py` on both channels. Cases: nothing missing → nothing
sent; a creator sees only their lines, the owner all and no duplicate message; 11 lines → 10 and "y 1 más"; a cancelled
expense is absent; the button opens "Pendientes" without a focus; a closed WhatsApp window changes no expense.

## Step 14: Find and file supplier invoices `[worker:high: reasoning: money documents are filed with no person looking, so every doubt must fall to the question]`

Files: `src/invoicebot/modules/expenses/invoices.py`, `daily.py`, `texts_es.py`,
`tests/integration/test_expenses_invoices.py`.

For each open expense with a missing invoice and a vendor RUC (R-G20): candidates from `capture_lookup.delivered` from
15 days before it was opened, then from `MailSearch.find` (D4), one per document number; a number already filed on
another expense is dropped. Exactly one candidate for that vendor, only one open expense waiting for that vendor, same
currency and total equal to the payments → `expenses.api.file_document`, the rewrite, GA-019 to the creator and the
owner. Anything else → GA-020 (D5) to the creator, else the owner when the creator lacks `gastos`: at most 8 rows, then
"Más" and "Ninguno"; ids `gas_inv_<expense>_<doc>`. An expense marked "sin factura" is not searched.

The searches and downloads run outside a database transaction. Filing is one short transaction under `env.lock`:
re-read the expense `FOR UPDATE` and stop unless it is open and `invoice_state = 'missing'` (`changes.file_invoice`
does not check), then call `expenses.api.file_document` as the owner with the owner's areas; its Drive put runs inside
that transaction. A GA-022 from this filing goes to every `gastos` holder (R-G16, not D3), one asked audit row each.

Test: `uv run pytest -q tests/integration/test_expenses_invoices.py`. Cases: one equal candidate → filed, row rewritten,
GA-019; different total, no total, two candidates, two open expenses of one vendor, other currency → GA-020, nothing
filed; a document filed elsewhere → skipped; no payment → GA-020; an XML with no PDF → no candidate; the person files
the invoice or marks "sin factura" during the search → nothing overwritten; two identical rows → GA-022 to each holder; mailbox down → capture's candidates still work; the
same set next day → no new question.

## Step 15: Answering GA-020 `[worker]`

Files: `src/invoicebot/modules/expenses/handler.py`, `invoices.py`, `tests/integration/test_expenses_invoice_pick.py`.

A `gas_inv_` press needs no focus. Check the right (R-G23) and that the invoice is still missing, then queue an
after-commit job that searches again, files the chosen number through Step 14's same filing function (its re-check
included) and sends GA-019 (D5). "Ninguno" writes an audit row;
"Más" shows the next page. A button id from a channel is parsed strictly.

Test: `uv run pytest -q tests/integration/test_expenses_invoice_pick.py` on both channels. Cases: pick → filed once; a
second press → nothing; a person without the right → refused as other screens refuse; a number no longer found →
nothing filed; a malformed id → ignored; "Ninguno" → not asked again.

## Step 16: The monthly comparison and the bank lines `[worker]`

Files: `src/invoicebot/modules/expenses/month_check.py`, `texts_es.py` (GA-023 and its lines, spec §4), `.importlinter`,
`tests/integration/test_expenses_month_check.py`.

`run(conn, erp, folders_children, year, month)` returns the findings of R-G19 as data and the bank lines. It sums
`expenses_book_rows` in state `present` dated in the month by `(sheet_code, currency)` into `bank.api.BookTotals` and
calls `bank.api.month_lines(conn, erp, year, month, book)`. In `.importlinter`, add `invoicebot.modules.expenses` to
`bank-internals-private`'s sources with `invoicebot.modules.expenses.** -> invoicebot.modules.bank.api` ignored.

Test: `uv run pytest -q tests/integration/test_expenses_month_check.py && uv run lint-imports`. Cases: one per finding of
R-G19 (row from the two months before counts; one NN with two names; PENDIENTE folder holding a PDF; paid above the
total); no `modules.bank` → no bank lines; a `gone` row is not summed.

## Step 17: GA-023 and "Ver los {n}" `[worker]`

Files: `src/invoicebot/modules/expenses/month_message.py`, `daily.py`, `handler.py`,
`tests/integration/test_expenses_month_message.py`. The texts are Step 16's.

Per D7: save an `expenses_checks` row, send GA-023 with its counts, `other_lines` and bank lines (each `text`; a line
with `ok=False` counts as an item) to every `gastos` holder, under the heading `Gastos · cierre de <mes>`, button
`gas_check_<id>_0`. The text is cut at 1024 characters as spec §4 says. The press lists every item, 9 rows plus "Más",
without a focus. It only reports.

Test: `uv run pytest -q tests/integration/test_expenses_month_message.py` on both channels. Cases: singular and plural
lines; zero counts absent; a long message ends in "y {n} más" at 1024 or less; day 2 → nothing, day 3 and a late day 5
→ once; "Ver los" pages; a person without `gastos` gets nothing from the button.

## Step 18: Google scopes for the ERP accounts `[worker]`

Files: `src/invoicebot/auth/providers.py`, `src/invoicebot/cli.py`, `tests/unit/test_google_scopes.py`.

`google_scopes_for` and `google_accounts` take the ERP needs as an argument (`Mapping[account, scopes]`, empty by
default so `app.py`'s call stays; `auth` imports neither kernel nor modules). When `expenses` is enabled, `cli` builds it from its settings: `account` → full
`drive` and `spreadsheets`; `mailbox_account` → `gmail.readonly` (E-D049). Without it the scopes are unchanged.

Test: `uv run pytest -q tests/unit/test_google_scopes.py`. Cases: no ERP → today's lists; the two accounts; one account
doing both; an account also used by capture keeps its scopes once each.

## Step 19: Wire expenses into the bot `[inline: composition root]`

Files: `src/invoicebot/app.py`, `cli.py`, `tests/unit/test_app_erp.py`.

When `expenses` is enabled, build `GoogleFolders`, `GoogleSheetRows`, `GmailSearch` and `HelperReader` and pass them in
`ModuleDeps`; `HelperReader` gets the app's one heavy-helper slot, the same object the other helpers use; start
`erp.periodic`. Do whatever of part 2's Step 20 (the `MediaSlot`, `data_dir`, `settle()`) the
coordinator has not merged. `cli`'s registry build passes the same seams, so listing modules does not turn every module
off. A missing Google sign-in must not stop capture: check how `erp_wiring` treats a refused module (R-K17) and keep it.
The bank module's own seams are the bank plan's.

Test: `uv run pytest -q tests/unit/test_app_erp.py`. Cases: not enabled → no Google object built; enabled → all seams
set, the reader sharing the heavy slot, and the periodic task started; a missing token → capture starts; `cli` builds the registry with `expenses` on.

## Step 20: Runbook and spec `[inline: owner-facing text]`

Files: `docs/runbook.md`, `specs/erp/mvp4a/spec.md`.

Runbook "Gastos": the `erp.yaml` keys, the Drive and book ids, the one-time sign-in with the full Drive scope, enabling
`expenses`, retiring the macro (R-G18), a first-run checklist on a copy of the book before the real one, and how to
turn it off. Spec: D1–D7.

Test: `uv run pytest -q tests/unit/test_docs.py && npx prettier --check docs/runbook.md specs/erp/mvp4a/spec.md`

## Finish

Review with `py-code-reviewer` and `py-security-auditor` (outbound Google calls, mailbox and file parsing, button ids,
supplier data in logs and audit), `uv run bandit -r src -q`, the full suite with `--cov`, the `Plan-Done` commit, push,
pull request "ERP E4a part 3: adapters, jobs and wiring", merge when `pr-ready` exits 0, without `--delete-branch`.
Mark the roadmap row E4a done. No deploy and no first run on real data: both wait for the owner.
