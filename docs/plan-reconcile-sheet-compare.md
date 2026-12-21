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

## Step 4: table and script `[inline: reads private sheets and Drive, live wiring]`

Files: `migrations/versions/<next>_reconcile_compare.py`, `scripts/reconcile_sheet_compare.py`.

Migration (plain SQL, expand only): table `reconcile_compare(month text, kind text, detail jsonb, created_at timestamptz
default now())`. The script takes `--month YYYY-MM`, reads the two tabs through `SheetValues.read` only (no write method
is called), reads `expenses_book_rows` and `reconcile_inventory` (stub columns until 1220-2040 merges), builds the
comparison, inserts findings and uploads the CSV to the private Drive folder from settings. It never touches the old
sheets' cells.

Test: `uv run pytest -q tests/unit/test_sheet_compare.py` plus a read-only assertion that the script module imports no
`append`/`write` call of `SheetValues` (grep in review).
