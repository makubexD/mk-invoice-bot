# Plan: link a mailbox invoice to its PENDIENTE bank row (R-9.16 follow-up)

Source: `reports/pendiente-linking-1221.md`. Today `mailbox_filing._file_book` always appends a row, so invoices
FE07-35196 + FE07-35199 (163,114.27) would double-count the 13/10 PENDIENTE payment (163,114.26).

## Design (decided here, repeated in the PR)

- **Candidate row:** a book row (columns A to K, read once per batch) is a candidate for an invoice group when
  all hold: column A equals the invoice's `sheet_code`; the concept ends with the pending tail
  `names.PENDING_TAIL` (`FACTURA PENDIENTE`); the out cell of the invoice currency (E for PEN, G for USD) is a
  Decimal within `LINK_TOLERANCE` (0.05, absolute) of the amount; columns H to K are empty; column B parses
  (`names.parse_date_text`) to a date from `received - 45 days` (`LINK_WINDOW_DAYS`) up to `received`, inclusive.
- **Amount:** a _group_ is the invoices of one run sharing the same issuer RUC and currency. A group's amount is
  the sum of its totals. An invoice alone also counts as a group of one. Order: try the whole group first; when
  no row matches the sum, try each invoice alone. Never a subset of a group.
- **Decision per group:** exactly one candidate row = `link`; none = `new` (a new row, as today); two or more =
  `human` (nothing of that message is written, outcome `skipped`, reason `needs human: N pending rows match`).
  A row is used by one group only; a second group matching the same row sees it taken and gets `human`.
- **Link write:** one `sheets.write` of column C only: the old concept with `PENDING_TAIL` replaced by the
  document numbers of the group, sorted and joined by `, `. Date and amount of the payment stay.
- **Log:** the group's first invoice (by message id order) writes. Its `book` log row stores `sheet_row` = the
  linked row, `cells` = the seven cells after the write, and the new column `previous_cells` = the seven cells
  before. Every other invoice of the group stores a `book` log row with the same `sheet_row`, `cells` NULL and
  `previous_cells` NULL (a follower).
- **Idempotency:** the existing `(message_id, kind, name)` log row. Once a link is `done` the row has no pending
  tail, so a second run cannot find it again; the log state check runs before any matching.
- **Dry run:** each invoice reports in `reason`: `link row N: <old concept> -> <new concept>; total check
<invoice sum> vs <row amount>` (a `would-file` outcome), or `new row`, or the `human` reason.
- **Lock:** `--apply` already runs under the tool's exclusive `BOOK_FILING_LOCK` (`cli_mailbox_filing`) plus
  `BOOK_LOCK`; the link write sits inside `async with book.BOOK_LOCK` like `_file_book` and re-reads its row
  right before writing: if the row no longer equals what planning saw, the outcome is `skipped`, `row changed`.
  The dry run takes no lock and writes nothing.
- **Undo:** a linked row is restored to `previous_cells` (not blanked) only while its seven cells still equal the
  logged `cells` and H to K are empty, else `skipped edited`. A follower is `skipped linked` and stays; undoing the
  leader restores the row, and the followers' log rows are marked undone with it.

## Step 1: pure matching module `[worker]`

Files: `src/invoicebot/modules/expenses/names.py`, `src/invoicebot/modules/expenses/mailbox_filing_link.py` (new),
`tests/unit/test_mailbox_filing_link.py` (new).

- `names.py`: add `PENDING_TAIL = "FACTURA PENDIENTE"` and use it in `concept()` (no change of output).
- New module, docstring says: decides which pending book row an invoice group links to (R-9.16). Frozen
  dataclasses `BookLine(row: int, cells: tuple[Cell, ...])`, `InvoiceGroup(issuer: str, currency: str, sheet_code:
str, docs: tuple[str, ...], total: Decimal, received: date)` (received = the latest mail date of the group),
  `LinkDecision(kind: Literal["link","new","human"], row: int | None, old_concept: str | None, new_concept: str
| None, row_amount: Decimal | None, candidates: int)`. Constants `LINK_TOLERANCE = Decimal("0.05")`,
  `LINK_WINDOW_DAYS = 45`. Function `decide(group, lines, taken_rows: frozenset[int]) -> LinkDecision` and
  `linked_concept(old: str, docs: Sequence[str]) -> str` (replaces the tail, docs sorted, `, ` joined).
  A row in `taken_rows` is not a candidate but still counts toward `human`? No: it is skipped (not counted).
- Tests (every docstring starts with `R-9.16`), each with its result: one match = `link` with the right row and
  new concept `(02_Nestle -- FE07-35196, FE07-35199)` from `(02_Nestle -- FACTURA PENDIENTE)`; no match (other
  amount) = `new`; two matching rows = `human` with `candidates` 2; one cent difference (163,114.27 vs 163,114.26)
  = `link`; difference of 0.06 = `new`; sum of two invoices matches, each alone does not = `link`; row already
  linked (concept without tail) = `new`; other sheet code = `new`; payment 46 days before = `new`, 45 days before
  = `link`, one day after the mail = `new`; USD group reads column G; a row with a note in H to K = `new`;
  a row in `taken_rows` = `new`.
- Test command: `uv run pytest -q tests/unit/test_mailbox_filing_link.py tests/unit/test_names.py`.

## Step 2: migration for `previous_cells` `[worker]`

Files: `migrations/versions/0087_mailbox_filing_log_previous_cells.py` (new; if 0087 is taken on `main` when this
runs, use the next free number and chain `down_revision` to the real head), the integration test for migrations
if one lists columns (search `tests/` for `0083` and extend it only if it exists).

- Plain SQL via `op.execute`, expand only: `ALTER TABLE mailbox_filing_log ADD COLUMN previous_cells jsonb`.
  Docstring like 0083. `downgrade` is not defined if 0083 has none.
- Test command: `uv run pytest -q tests/integration/test_migrations.py` (or the file found above).

## Step 3: link in the apply and dry-run flow `[worker:high: reasoning: restructure of file_batch from message-at-a-time to plan-all-then-file with group matching and the log intent for a link]`

Files: `src/invoicebot/modules/expenses/mailbox_filing.py`, `src/invoicebot/modules/expenses/mailbox_filing_plan.py`,
`tests/integration/test_mailbox_filing.py`.

- `plan.py`: `FilePlan` gains nothing new; add a small helper to build an `InvoiceGroup` input from
  `FilePlan.book` plus the row's issuer, doc and received (put `issuer` and `doc` in `BookCells` only if needed;
  prefer reading them from the fresh `Row`).
- `file_batch`: first read and plan every message (`read_mail` + `plan_message`, keep the `refused` outcomes),
  then read the book once (`sheets.read(spreadsheet_id, tab, first_row, None, "A", book.LAST_SCANNED_COL)` into
  `BookLine`s with absolute row numbers), group the plans with a `book`, call `mailbox_filing_link.decide` per
  group in message-id order with a growing `taken_rows`, then file each plan. Messages with no invoice plan file
  as before.
- A plan whose file log is `done` and book log is `done` is skipped before matching (idempotency), and is not part
  of a group.
- `_file_book` takes the decision: `new` = today's append; `link` = `_insert_book_intent` with `cells` and
  `previous_cells`, then under `BOOK_LOCK` re-read the row, check it still equals the planned cells, write column C
  only (`sheets.write(..., row, "C", [new_concept])`), mark the log done with `sheet_row` = the linked row;
  followers get a done `book` log row with NULL cells; `human` = outcome `skipped`, reason `needs human: N pending
rows match`, before the Drive file is written.
- Dry run reports the `link row N: old -> new; total check A vs B` reason per invoice.
- Tests (integration, real Postgres; docstring starts with `R-9.16`), each with its result: one match (apply
  writes only column C of the old row, log has `sheet_row`, `previous_cells`, no new row appended); none (new row as
  today); several (outcome skipped `needs human: 2 pending rows match`, no file, no write); one-cent difference
  links; sum of two invoices in two messages links one row, concept lists both docs, second invoice a follower;
  already linked (second apply: both skipped `already filed`, one write only); lock held (an exclusive
  `BOOK_FILING_LOCK` holder: the CLI test already covers refusal, here assert `file_batch` run twice
  concurrently never double-writes via `BOOK_LOCK`); row changed between planning and writing = skipped
  `row changed` and no write; dry run shows the link reason and writes nothing.
- Test command: `uv run pytest -q tests/integration/test_mailbox_filing.py tests/unit/test_mailbox_filing_plan.py`.

## Step 4: undo of a linked row `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_filing.py` (undo half), `tests/integration/test_mailbox_filing.py`
(or `test_mailbox_unfile*.py` if the undo tests live apart; follow where they are).

- `_LogRow` gains `previous_cells`; `_SELECT_BATCH_SQL` selects it. `_undo_book`: a row with `previous_cells`
  restores the seven cells (write `previous_cells` to A..G) only while the current cells equal `cells` and H to K
  are empty, else `skipped edited`; a follower (`cells` NULL, `sheet_row` set) is `skipped linked`, and marked
  undone after its leader is undone in the same batch.
- Tests: undo restores the old PENDIENTE concept; undo after a person edited the concept = `skipped edited`; undo
  of a follower alone = `skipped linked`; dry-run undo shows `would-undo`.
- Test command: the undo tests of the file above, plus `uv run pytest -q tests/unit/test_cli_mailbox_filing.py`.

## Step 5: runbook and spec note `[worker]`

Files: `docs/mailbox-filing.md`, `docs/live-filing-first-batch-1221.md` (only if it describes the double count).

- `mailbox-filing.md`: add a "Pending rows" section: the match rule, tolerance 0.05 and 45 days, `needs human`,
  the dry-run line, undo. State that a linked row never changes the payment's date or amount.
- `live-filing-first-batch-1221.md`: replace the double-count warning (if any) with a pointer to the section.
- Test command: `npx prettier --check docs/mailbox-filing.md docs/live-filing-first-batch-1221.md` (nvm) or skip
  if the repo has no prettier config; then `uv run ruff check src tests` is unaffected.

## Finish

Own tests, `uv run ruff check src tests scripts migrations && uv run ruff format --check src tests scripts
migrations`, `uv run mypy src`, `uv run lint-imports`. Never the full suite locally (CI runs it). PR body carries
the design above. Review: full tier, `py-code-reviewer` and `py-security-auditor` (it writes to the live book).
Merge on `pr-ready` 0, deploy with `deploy-main.sh`, apply nothing live.
