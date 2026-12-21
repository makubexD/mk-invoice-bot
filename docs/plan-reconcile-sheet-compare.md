# Plan: sheet vs database comparison report (reconciliation step 4)

Read-only monthly report comparing the old `Gastos` and `Movimientos RK` sheets (in `Empresa`) with the database:
sheet rows missing from the database, database rows missing from the sheet, amount differences, orphan invoices (file
without row) and orphan rows (row without file). Output goes to the database and a private Drive folder, never the repo.
Zero writes to the old sheets. The file side reads `reconcile_inventory` (brief 1220-2040); it is not merged, so step 3
builds against a stub of its columns and says so in the PR.

Tests per step: its own files, plus `uv run ruff check`, `ruff format --check`, `mypy src`, `lint-imports`.

## Step 1: pure comparison `[worker]`

Files: `src/invoicebot/modules/expenses/sheet_compare.py`, `tests/unit/test_sheet_compare.py`.

Frozen dataclasses `SheetLine` (tab, sheet_row, row_date, concept, amount: Decimal, currency) and `DbLine` (id, row_date,
concept, amount, currency). `compare_lines(sheet: Sequence[SheetLine], db: Sequence[DbLine]) -> Comparison` with
`only_in_sheet`, `only_in_db`, `amount_differs: list[tuple[SheetLine, DbLine]]`. Match on (row_date, normalized concept,
currency) first, one-to-one in order for equal keys; a match with another amount goes to `amount_differs`. Module
docstring: "Compare sheet lines with database lines for one month; pure, no I/O."

Cases (each a test, docstring starts `E-D074:`): identical lists give an empty comparison; one extra sheet line; one extra
db line; same key with different amount; two equal-key lines on each side pair one-to-one; two on the sheet and one in the
db leaves one only_in_sheet; concept differing only in case and spacing still matches; different currency does not match.

Test: `uv run pytest -q tests/unit/test_sheet_compare.py`

## Step 2: orphan files and rows `[worker]`

Files: `src/invoicebot/modules/expenses/sheet_compare.py`, `tests/unit/test_sheet_compare.py`.

Add `InventoryFile` (drive_id, ruc, serie_numero, year, month) and `compare_files(files, rows_with_doc) -> Orphans`:
`files_without_row` (file whose (ruc, serie_numero) is on no row) and `rows_without_file` (row with a `parsed_doc` but no
file). Rows with no `parsed_doc` are not orphans.

Cases: file with matching row gives nothing; file with no row is an orphan invoice; row with doc and no file is an orphan
row; row with `parsed_doc` None is ignored; a file with no parsed serie_numero is ignored (reported by the inventory).

Test: `uv run pytest -q tests/unit/test_sheet_compare.py`

## Step 3: report text and CSV `[worker]`

Files: `src/invoicebot/modules/expenses/sheet_compare_report.py`, `tests/unit/test_sheet_compare_report.py`.

`report_csv(month: str, comparison, orphans) -> str`: one header row `kind,tab,sheet_row,db_id,date,concept,sheet_amount,
db_amount` and one row per finding, kinds `only_sheet`, `only_db`, `amount`, `orphan_file`, `orphan_row`. No other text.

Cases: empty input gives only the header; one finding of each kind gives five rows in that order; a concept with a comma
and a quote is quoted by the csv module.

Test: `uv run pytest -q tests/unit/test_sheet_compare_report.py`

## Step 4: match files to rows by document number `[worker]`

Files: `src/invoicebot/modules/expenses/sheet_compare.py`, `tests/unit/test_sheet_compare.py`,
`tests/unit/test_sheet_compare_report.py`.

Finding: `expenses_book_rows.parsed_doc` holds the document number only (`F001-123`, from `names.parse_concept`), never
the RUC, and the inventory's `serie_numero` is the same shape. `compare_files` must key on `serie_numero` alone and
`InventoryFile.ruc` goes away (no caller). Update the tests; add a case where two suppliers' files share a number, which
now count as one key.

Test: `uv run pytest -q tests/unit/test_sheet_compare.py tests/unit/test_sheet_compare_report.py`

## Step 5: table `[worker]`

Files: `migrations/versions/0080_reconcile_compare.py`, `tests/integration/test_schema.py` (list the table if that file
lists tables).

Plain SQL through `op.execute`, expand only, same style as `0078_reconcile_inventory.py`: table
`reconcile_compare(id bigint generated always as identity primary key, month text not null, kind text not null,
detail jsonb not null, created_at timestamptz not null default now())`; `downgrade` drops it.

Test: `uv run pytest -q tests/integration/test_schema.py`

## Step 6: run module `[worker]`

Files: `src/invoicebot/modules/expenses/reconcile_compare.py`, `tests/unit/test_reconcile_compare.py`,
`tests/integration/test_ops_reconcile_compare.py`.

`SheetSpec(spreadsheet_id, tab, first_row)`; `sheet_lines(cells, tab, first_row)` turns rows of columns A to G (the
book layout: A code, B date text via `names.parse_date_text`, C concept, D to G in/out PEN/USD) into `SheetLine`s,
skipping rows whose date does not parse; amount is in minus out of the first currency that has a value. `db_lines(conn,
month)` reads `expenses_book_rows` of that month the same way into `DbLine`s. `inventory_files(conn, month)` reads
`reconcile_inventory` rows whose `modified_at` falls in the month and that have a `serie_numero`
(`# shortcut: the folder path carries no month; modified_at stands in until the owner says how the tree is laid out`).
`doc_rows(conn, month)` reads rows with a `parsed_doc` in the month.
`async run_compare(conn, sheets: SheetValues, specs, month, folders, csv_folder)`: reads each tab only through
`SheetValues.read`, builds the comparison and the orphans, inserts one `reconcile_compare` row per finding in one
transaction, puts `report_csv` in `csv_folder` as `reconcile_compare_<month>.csv` (refuse an existing file, as
`run_inventory` does), returns the counts per kind. No `SheetValues` method but `read` is called.

Cases: parsing skips a bad date and keeps others; the month filter; findings land in the table; a fake `SheetValues`
that raises on any method but `read`; an existing CSV is refused; a second run for the same month adds nothing twice
(delete the month's rows first inside the same transaction).

Test: `uv run pytest -q tests/unit/test_reconcile_compare.py tests/integration/test_ops_reconcile_compare.py`

## Step 7: command `[inline: cli.py wiring over the owner's Google account]`

Files: `src/invoicebot/cli.py`, `tests/unit/test_cli_reconcile_compare.py`.

`reconcile-compare --month YYYY-MM --sheet SPREADSHEET_ID:TAB:FIRST_ROW (twice) --csv-folder ID`, wired like
`reconcile-inventory`. Not run live here: the old sheets' ids are owner data.
