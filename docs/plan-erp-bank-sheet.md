# E4c `erp-bank-sheet`: first load, generated book, parallel run

Spec: `specs/erp/mvp4a/spec.md`, R-G36 to R-G38. The switch (R-G39, GA-026, GA-031, GA-032 and the "Libro de
bancos" menu entry) is not built: E-D041 is open.

Rules for every step: synthetic data only; never read the live book; no deploy; no migration. Tests are in
`tests/unit/` or `tests/integration/`, each docstring starting with its requirement ID.

## Step 1: Record the decisions `[inline: owner bars mk-exec]`

Files: `specs/erp/mvp4a/spec.md`. Add E-D260 to E-D266 to the decision table:

- E-D260: `expenses-book-load --tab NAME` loads an older year's tab of the book's file. The command uses the
  settings in effect (chat changes included) and `book.first_row`, because the owner sync would retire rows
  loaded above it. It locks the book rows while it runs and refuses while a bot append is unresolved.
- E-D261: the book's header-total cells are optional config `expenses.book_totals` (sheet code, currency, the
  in and out cells in rows 1 to 6). Without it the load prints the database sums only.
- E-D262: a row with no readable date, or text or an over-large number in D to G, is stored without that value
  and named by row number. A row with nothing in A to G or K is empty, whatever H to J hold.
- E-D263: generated tabs: totals block (bank, currency, in, out), a blank row, column headings, rows. H to J are
  empty (never stored). A row with no date is only in `Todos`. The bot never overwrites a non-empty tab it did
  not write; a year left with no rows keeps its headings.
- E-D264: `generated_book` is refused when it is the book's file or the accountants' copy's.
- E-D265: GA-030 is a line of the GA-023 message, only when `generated_book` is set. It compares the checked
  month: the old book is read fresh from the tabs that hold that month's rows and the configured tab; the new
  side is the database. A pair's difference is the in difference plus the out difference.
- E-D266: nothing of R-G39 is built.

Test: `npx prettier --check specs/erp/mvp4a/spec.md`

## Step 2: Owner sync can load, and one home for bank totals `[inline: owner bars mk-exec]`

Files: `modules/expenses/book_owner.py`, new `modules/expenses/totals.py`, `modules/expenses/month_check.py`.

- `sync_owner_rows(..., origin="owner")`; owner matching and the occurrence count read `owner` and `backfill`
  rows; the key stays `own:<digest>#<n>`. New rows are inserted in sheet order.
- `OwnerSync` also returns `read` (rows found) and `unreadable` (row numbers, E-D262). Over-large amounts are
  stored as none.
- `adopt_unplaced` becomes public.
- `totals.by_bank(rows)` replaces the sum in `month_check._totals`.

Cases (`tests/integration/test_expenses_book_load.py`): load then sync adds nothing and retires nothing; sync
then load adds nothing; a bot row in the tab is not duplicated; two identical rows load as occurrences 1 and 2
and a second load adds 0; bad date and text amount rows are stored and listed; a row with only column H is
ignored; ids follow sheet order.

Test: `uv run pytest -q tests/integration/test_expenses_book_load.py tests/integration/test_expenses_book_owner.py tests/integration/test_expenses_month_check.py`

## Step 3: Config and live settings `[inline: owner bars mk-exec]`

Files: `modules/expenses/settings.py`, new `modules/expenses/live.py`, `modules/expenses/module.py`,
`config/erp.example.yaml`.

- `book_totals` (E-D261) and `generated_book: GoogleId | None` (E-D264).
- Move `_settings_items` and the `LiveSection` construction to `live.py`, so the CLI reads the same settings.

Cases (`tests/unit/test_expenses_settings.py`): generated_book equal to the book's or the copy's id is refused;
absent is accepted; a total cell outside rows 1 to 6 is refused.

Test: `uv run pytest -q tests/unit/test_expenses_settings.py tests/integration/test_expenses_settings_live.py`

## Step 4: The first load and its command `[inline: owner bars mk-exec]`

Files: new `modules/expenses/book_load.py`, `modules/expenses/api.py`, new `src/invoicebot/expenses_load.py`,
`src/invoicebot/cli.py`.

- One transaction: lock `expenses_book_rows`, adopt unplaced rows into the configured tab, sync with origin
  `backfill`, sum the tab's present rows, read the total cells, compare. `--dry-run` rolls it back.
- Output: rows read, added, already held, retired, unreadable row numbers, sums per bank and currency,
  differences. Exit 1 when the append is unresolved or Google cannot be reached; 2 when not configured.

Cases: dry run writes nothing and prints the same counts; a matching total prints no difference; a wrong one
prints database and book values; `--tab` leaves unplaced rows with the configured tab; a stored chat setting
moves the tab read; unresolved append exits 1; unreadable total cell is a difference.

Test: `uv run pytest -q tests/integration/test_expenses_book_load.py tests/unit/test_cli_expenses_load.py`

## Step 5: A tab can be added `[inline: owner bars mk-exec]`

Files: `kernel/storage.py`, `erp_google/sheets.py`, `tests/integration/expenses_fakes.py`.

- `SheetValues.add_tab(spreadsheet_id, tab)` as one `addSheet`.

Cases (`tests/unit/test_erp_google_sheets.py`): sends one batchUpdate addSheet; a refusal raises.

Test: `uv run pytest -q tests/unit/test_erp_google_sheets.py tests/integration/test_expenses_fakes.py`

## Step 6: The generated book `[inline: owner bars mk-exec]`

Files: new `modules/expenses/generated.py`, `modules/expenses/sync.py`.

- Per year and `Todos` from present rows, date then entry order (E-D263). Write a tab only when its digest
  changed; claim a tab in the audit log before the first write.

Cases (`tests/integration/test_expenses_generated.py`): tabs and totals for two years; undated row only in
`Todos`; unchanged data writes nothing; a foreign non-empty tab is left alone; a failed first write is retried;
a gone row leaves; an emptied year is rewritten with headings; no `generated_book` writes nothing.

Test: `uv run pytest -q tests/integration/test_expenses_generated.py tests/integration/test_expenses_sync.py`

## Step 7: GA-030 in the monthly check `[inline: user-facing copy]`

Files: new `modules/expenses/books_check.py`, `modules/expenses/month_message.py`,
`modules/expenses/texts_es.py`.

- E-D265. Save `{"books": {"match": bool}}` next to `items` in `expenses_checks.result`.

Cases (`tests/integration/test_expenses_month_message.py`): matching books; a differing pair named with the
amount; December checked after `book.tab` moved to the new year still matches; no `generated_book`, no line.

Test: `uv run pytest -q tests/integration/test_expenses_month_message.py`

## Step 8: Runbook `[inline: owner bars mk-exec]`

Files: `docs/runbook.md`. A short section: create "Libro de bancos" in the book's folder, set `generated_book`
and `book_totals`, dry run, load, older tabs with `--tab`, what to check.

Test: `npx prettier --check docs/runbook.md`
