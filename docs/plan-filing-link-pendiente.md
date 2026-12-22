# Plan: link a mailbox invoice to its PENDIENTE bank row (R-9.16 follow-up)

Source: `reports/pendiente-linking-1221.md`. Today `mailbox_filing._file_book` always appends a row, so invoices
FE07-35196 + FE07-35199 (163,114.27) would double-count the 13/10 PENDIENTE payment (163,114.26).

## Design (decided here, repeated in the PR)

- **Pending mark, one home:** the regex `month_check._PENDING` moves to `names.PENDING_MARK` and `month_check`
  imports it. It matches `FACTURA PENDIENTE` or `PENDIENTE`, any case, with the separators before it and a closing
  `)` after it, so `(02_Nestle -- FACTURA PENDIENTE)` matches. `names.concept()` keeps writing `FACTURA PENDIENTE`
  (constant `names.PENDING_TAIL`).
- **Candidate row:** a book row (columns A to K, read once per batch) is a candidate for an invoice group when all
  hold: column A equals the invoice's `sheet_code` (`account_for` already returns the one active account of the
  currency, and the invoice gets no book row when there are two); the concept matches `names.PENDING_MARK`; the out
  cell of the invoice currency (E for PEN, G for USD) is a Decimal within `LINK_TOLERANCE` (0.05, absolute) of the
  amount; columns H to K are empty; column B, read as text the way `book_owner` reads it (a Decimal is formatted
  plain), parses with `names.parse_date_text` to a date from `received - 45 days` (`LINK_WINDOW_DAYS`) up to
  `received`, inclusive. A row that matches on code, pending mark and amount but whose date cannot be parsed counts
  as a candidate that forces `human`, never as a silent miss.
- **Group:** the invoices of one run with the same issuer RUC and currency. Its amount is the sum of its totals.
  An invoice alone is a group of one. Try the whole group first; when no row matches the sum, try each invoice
  alone. Never a subset.
- **Decision:** exactly one candidate row = `link`; none = `new` (a new row, as today); two or more = `human`; one
  candidate that an earlier group of the run already took = `human`. `human` writes nothing of that message (no
  Drive file, no row): outcome `skipped`, reason `needs human: N pending rows match`.
- **Link write:** one `sheets.write` of column C only: the old concept with the match of `names.PENDING_MARK`
  replaced by ` -- <docs>` (docs sorted, joined by `, `) plus the `)` the match held, so `(02_Nestle -- FACTURA
PENDIENTE)` becomes `(02_Nestle -- FE07-35196, FE07-35199)`. Date and amount of the payment stay.
- **Where the data travels:** `BookCells` gains `issuer: str`, `doc: str` and `received: date` (set in
  `_book_cells`; `cells()` is unchanged). `mailbox_filing_link` takes them, nothing else from the plan.
- **Log:** the group's first invoice (message id order) writes. Its `book` log row stores `sheet_row` = the linked
  row, `cells` = the seven cells after the write, and the new column `previous_cells` = the seven cells before.
  Every other invoice of the group stores a `book` log row with the same `sheet_row`, `cells` NULL and
  `previous_cells` NULL (a follower).
- **Idempotency:** the existing `(message_id, kind, name)` log row, checked before any matching. A linked row has no
  pending mark, so a second run cannot find it again either.
- **Dry run:** each invoice reports in `reason`: `link row N: <old concept> -> <new concept>; total check <invoice
sum> vs <row amount>` (action `would-file`), or `new row`, or the `human` reason.
- **Lock:** `--apply` already runs under the tool's exclusive `BOOK_FILING_LOCK` (`cli_mailbox_filing`) and the
  link write sits inside `async with book.BOOK_LOCK` like `_file_book`. The brief names `book_guard`, but its shared
  lock is refused while the tool holds the exclusive one, so the tool cannot call it; the exclusive lock is
  stronger (the bot's writers get `BookLocked`). The write re-reads its row first: if the row no longer equals what
  planning saw, outcome `skipped`, reason `row changed`. The dry run takes no lock and writes nothing. The
  "lock held" case is tested at the CLI: `--apply` with the lock held exits 1 and the sheet is untouched.
- **Known limit (PR and runbook):** the tool never touches the expenses database. If the pending row belongs to a
  bot expense (concept `(NN_Name) -- FACTURA PENDIENTE`, E-D144), the sheet now shows the documents while the
  expense still says `missing`. The new concept keeps the `(NN_Name)` prefix so `parse_concept` still reads number
  and name; a multi-document concept may read back with a odd document (R-G17), which a test pins. Whether the sync
  then reverts the concept is an open question for the owner, not fixed here.
- **Undo:** a linked row is restored to `previous_cells` (not blanked) only while its seven cells still equal the
  logged `cells` and H to K are empty, else `skipped edited`. A follower is `skipped linked`; when its leader is
  undone in the same batch the follower's log row is marked undone too.

## Step 1: one home for the pending mark `[worker]`

Files: `src/invoicebot/modules/expenses/names.py`, `src/invoicebot/modules/expenses/month_check.py`,
`tests/unit/test_names.py`.

- `names.py`: add `PENDING_TAIL = "FACTURA PENDIENTE"` (used in `concept()`, output unchanged) and
  `PENDING_MARK`, the exact compiled regex now at `month_check.py:32`. `month_check.py` deletes its copy and uses
  `names.PENDING_MARK` (its one call site, line 105, stays equal in behaviour).
- Tests: `PENDING_MARK` matches `(02_Nestle -- FACTURA PENDIENTE)`, `(02_Nestle -- pendiente)` and
  `(02_Nestle) -- FACTURA PENDIENTE`; does not match `(02_Nestle -- FE07-35196)`; `concept(folder, "missing",
None)` still ends with `FACTURA PENDIENTE`. Existing `month_check` tests stay green.
- Test command: `uv run pytest -q tests/unit/test_names.py tests/unit/test_month_check.py`.

## Step 2: pure matching module `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_filing_link.py` (new), `src/invoicebot/modules/expenses/names.py`,
`tests/unit/test_mailbox_filing_link.py` (new).

- `names.py`: add `linked_concept(old: str, docs: Sequence[str]) -> str` as in the design.
- New module (docstring: decides which pending book row an invoice group links to, R-9.16). Frozen dataclasses
  `BookLine(row: int, cells: tuple[Cell, ...])`, `InvoiceGroup(sheet_code: str, currency: Literal["PEN","USD"],
docs: tuple[str, ...], total: Decimal, received: date)` (received = the latest mail date of the group) and
  `LinkDecision(kind: Literal["link","new","human"], row: int | None, old_concept: str | None, new_concept: str |
None, row_amount: Decimal | None, candidates: int)`. Constants `LINK_TOLERANCE = Decimal("0.05")` and
  `LINK_WINDOW_DAYS = 45`. `decide(group, lines, taken_rows: frozenset[int]) -> LinkDecision`. Read cells like
  `book_owner` does (`amount_of` for money, text for the date); reuse, do not copy, what it exports.
- Tests (each docstring starts with `R-9.16`), each with its result: one match = `link` with the right row and new
  concept `(02_Nestle -- FE07-35196, FE07-35199)`; no match (other amount) = `new`; two matching rows = `human`,
  `candidates` 2; one cent difference (163,114.27 vs 163,114.26) = `link`; 0.06 difference = `new`; sum of two
  invoices matches while each alone does not = `link`; row already linked (concept without mark) = `new`; other
  sheet code = `new`; payment 45 days before = `link`, 46 days before = `new`, one day after the mail = `new`;
  USD group reads column G; a note in H to K = `new`; the only candidate is in `taken_rows` = `human`; matching
  row with an unparsable date = `human`; `names.parse_concept(new_concept)` keeps number and name.
- Test command: `uv run pytest -q tests/unit/test_mailbox_filing_link.py`.

## Step 3: migration for `previous_cells` `[worker]`

Files: `migrations/versions/0087_mailbox_filing_log_previous_cells.py` (new; if 0087 is taken on `main` when this
runs, use the next free number and chain `down_revision` to the real head), and the migration test only if one
exists that lists this table's columns (search `tests/` for `mailbox_filing_log`).

- Plain SQL via `op.execute`, expand only: `ALTER TABLE mailbox_filing_log ADD COLUMN previous_cells jsonb`.
  Docstring like 0083.
- Test command: the migration tests found above, else `uv run pytest -q tests/integration/test_migrations.py`.

## Step 4: carry the data, plan all messages, then file `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_filing_plan.py`, `src/invoicebot/modules/expenses/mailbox_filing.py`,
`tests/unit/test_mailbox_filing_plan.py`.

- `BookCells` gains `issuer`, `doc`, `received` (design); `_book_cells` fills them; `cells()` unchanged.
- `file_batch`: read and plan every message first (`read_mail` + `plan_message`, keeping the `refused` and
  `failed` outcomes as today), then file the plans in the same order. No change of behaviour: every existing
  integration test in `tests/integration/test_mailbox_filing.py` must pass unmodified.
- Test: `BookCells` carries issuer, doc and received for an `ok` invoice row.
- Test command: `uv run pytest -q tests/unit/test_mailbox_filing_plan.py tests/integration/test_mailbox_filing.py`.

## Step 5: link a single invoice, dry run and apply `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_filing.py`, `tests/integration/test_mailbox_filing_link.py` (new;
reuse the helpers of `test_mailbox_filing.py` by importing them, or copy only if not importable).

- `file_batch` reads the book once (`sheets.read(..., book.first_row, None, "A", book.LAST_SCANNED_COL)` into
  `BookLine`s with absolute row numbers) and calls `decide` for each invoice as a group of one. `new` = today's
  append; `human` = outcome `skipped` before any Drive write; `link` = `_insert_book_intent` with cells and
  `previous_cells`, then under `BOOK_LOCK` re-read the row, check it equals what planning saw, write column C only,
  mark the log done with `sheet_row` = the linked row. The insert SQL takes `previous_cells`.
- Dry run: `would-file` with reason `link row N: <old> -> <new>; total check <a> vs <b>`.
- Tests (integration, real Postgres; docstrings start with `R-9.16`): one match (apply writes column C of the old
  row only, nothing appended, log has `sheet_row` and `previous_cells`); none (new row as today); several
  (skipped `needs human: 2 pending rows match`, no file, no write); one-cent difference links; already linked (a
  second apply: skipped `already filed`, one write in total); row changed between planning and writing (skipped
  `row changed`, no write); dry run shows the link reason and writes nothing.
- Test command: `uv run pytest -q tests/integration/test_mailbox_filing_link.py tests/integration/test_mailbox_filing.py`.

## Step 6: link a sum of invoices `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_filing.py`, `tests/integration/test_mailbox_filing_link.py`.

- Group the plans of the run by issuer and currency, pass the group to `decide` in message-id order with a growing
  `taken_rows`; the first invoice writes, every other one stores a follower `book` log row (NULL cells, NULL
  `previous_cells`, same `sheet_row`) and writes nothing to the sheet. When the whole group matches no row, fall
  back to each invoice alone (step 5 path).
- Tests: two invoices of one issuer in two messages whose sum matches one row = one write, concept lists both
  documents, the second invoice a follower, a second apply writes nothing; two groups matching the same single row
  = the second `human`; a group whose sum matches nothing but one invoice matches a row alone = that one links, the
  other gets a new row.
- Test command: `uv run pytest -q tests/integration/test_mailbox_filing_link.py`.

## Step 7: undo of a linked row `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_filing.py` (undo half), `tests/integration/test_mailbox_filing_link.py`.

- `_LogRow` gains `previous_cells`; `_SELECT_BATCH_SQL` selects it. `_undo_book`: a row with `previous_cells`
  writes them back to A..G only while the current cells equal `cells` and H to K are empty, else `skipped edited`;
  a follower (`cells` NULL, `sheet_row` set) is `skipped linked`, and is marked undone after its leader is undone in
  the same batch.
- Tests: undo restores the old PENDIENTE concept; undo after a person edited the concept = `skipped edited`; undo
  of a follower alone = `skipped linked`; dry-run undo = `would-undo`; undo of a leader with a follower marks both
  undone.
- Test command: `uv run pytest -q tests/integration/test_mailbox_filing_link.py`.

## Step 8: CLI lock test, runbook `[worker]`

Files: `tests/unit/test_cli_mailbox_filing.py`, `docs/mailbox-filing.md`, `docs/live-filing-first-batch-1221.md`
(only the double-count warning, if it has one).

- Test: `mailbox-file --apply` with the filing lock held exits 1 and the fake sheet got no write (extend the
  existing lock test if one already asserts this; add only the missing assertion).
- `mailbox-filing.md`: a "Pending rows" section: the match rule, tolerance 0.05, 45 days, `needs human`, the
  dry-run line, undo, and the known limit about the expenses database. A linked row never changes the payment's
  date or amount. `live-filing-first-batch-1221.md`: replace the double-count warning with a pointer.
- Test command: `uv run pytest -q tests/unit/test_cli_mailbox_filing.py`; `npx prettier --check` on the two docs
  (after `source ~/.nvm/nvm.sh`).

## Finish

Own tests, `uv run ruff check src tests scripts migrations && uv run ruff format --check src tests scripts
migrations`, `uv run mypy src`, `uv run lint-imports`. Never the full suite locally (CI runs it). The PR body carries
the design above. Review: full tier, `py-code-reviewer` and `py-security-auditor` (it writes to the live book).
Merge on `pr-ready` 0, deploy with `deploy-main.sh`, apply nothing live.
