# Reconcile: exceptions list and real missing-statement months (read-only)

Brief `1221-0926`. Builds on `reconcile-inventory` (`reconcile_inventory` table) and `reconcile-compare`
(`reconcile_compare` table, one row per finding, `detail` JSON). No write to Drive files, sheets or the book; the only
write is one new CSV in the owner's private folder (same rule as `reconcile-compare`). Tests per step: its own
files, plus `uv run ruff check`, `ruff format --check`, `mypy src`, `lint-imports`. No deploy.

## Decisions made here

- **One command, two outputs.** `invoicebot reconcile-exceptions --csv-folder <id> --from YYYY-MM --to YYYY-MM`.
  It reads the stored findings of every month, writes `reconcile_exceptions.csv` (refuses when it already exists,
  like `CsvExists`) and prints counts only (R-9.16: no names or data in the terminal).
- **Exception kinds** (from `reconcile_compare.kind`): `orphan_row` (sheet/book row cites a document with no file),
  `orphan_file` (file with no row), `only_db`, and `only_sheet` and `amount` (listed too: the owner decides those
  as well). Each CSV row: `kind, month, reference, suggested_action`; sorted by kind in that order, then month,
  then reference. The suggested action is one fixed Spanish-free English line per kind held in one mapping
  (`ACTIONS`), never built from data.
- **Statements by period, not by modified month.** Files under the `EECC` folder path whose bank is recognised
  (`bcp` or `ibk`/`interbank`, case-folded, in folder path or name). The period is parsed from the **file name**
  only: `YYYY-MM`, `YYYY_MM`, `MM-YYYY`, and a Spanish month name or 3-letter form beside a 4-digit year.
  `shortcut:` content parsing (opening the PDF) is not done; files whose period does not parse are counted and
  listed as `unparsed_statement` rows so the owner sees the gap. Missing months = months in `--from..--to` with no
  parsed statement for that bank.
- **Where.** Pure logic in `src/invoicebot/modules/expenses/reconcile_exceptions.py` and `modules/expenses/reconcile_statements.py`; the DB
  read and CSV put in the first; wiring in `cli.py` and `expenses_load.py` next to `reconcile-compare`.
  Folders protocol reused from `modules/expenses/reconcile_compare.py` (`CompareFolders`, `CSV_MIME`, `CsvExists`).

## Step 1: statement period and missing months `[worker]`

Files: `src/invoicebot/modules/expenses/reconcile_statements.py`, `tests/unit/test_reconcile_statements.py`.
Pure functions, no I/O, no DB:

- `bank_of(folder_path: str, name: str) -> str | None`: `"bcp"` when the casefolded text contains `bcp`; `"ibk"` when
  it contains `ibk` or `interbank`; else None. Both present: None.
- `period_of(name: str) -> tuple[int, int] | None`: `(year, month)` from the patterns in Decisions; None otherwise.
  Month 1-12 and year 2000-2100 only.
- `missing_months(first: str, last: str, present: set[tuple[int, int]]) -> list[str]`: months `YYYY-MM` from `first`
  to `last` inclusive absent from `present`; ValueError when either is not `YYYY-MM` or `first > last`.

Tests (docstring starts `R-9.16`): `bank_of("EECC/BCP", "x.pdf")=="bcp"`; `bank_of("EECC", "IBK_2025-03.pdf")=="ibk"`;
`bank_of("EECC", "Interbank marzo 2025.pdf")=="ibk"`; `bank_of("EECC", "x.pdf") is None`; both banks in one
text -> None. `period_of("BCP_2025-03.pdf")==(2025,3)`; `"2025_11 estado.pdf"->(2025,11)`; `"03-2025.pdf"->(2025,3)`;
`"Estado marzo 2025.pdf"->(2025,3)`; `"EECC Set 2024.pdf"->(2024,9)`; `"2025-13.pdf" is None`; `"abc.pdf" is None`;
`"estado.pdf"` with a 5-digit number only -> None. `missing_months("2025-01","2025-04",{(2025,1),(2025,3)})==["2025-02","2025-04"]`;
across a year end `("2024-12","2025-01",set())==["2024-12","2025-01"]`; `("2025-04","2025-01",set())` and
`("2025-1","2025-04",set())` raise ValueError.

## Step 2: exceptions rows and CSV `[worker]`

Files: `src/invoicebot/modules/expenses/reconcile_exceptions.py`, `tests/unit/test_reconcile_exceptions.py`.
Pure part first (DB later in step 3):

- `ACTIONS: Final[dict[str, str]]` for the five kinds plus `missing_statement` and `unparsed_statement`.
- `@dataclass(frozen=True) ExceptionRow(kind, month, reference, action)`.
- `finding_rows(findings: Sequence[tuple[str, str, dict[str, Any]]]) -> list[ExceptionRow]` from `(month, kind, detail)`:
  reference = `detail["parsed_doc"]` for `orphan_row`, `detail["drive_id"]` for `orphan_file`, `detail["concept"]`
  for `only_sheet`/`only_db`, `detail["sheet"]["concept"]` for `amount`; a missing key gives `""`. Sorted by
  kind order `orphan_row, orphan_file, only_db, only_sheet, amount`, then month, then reference.
- `exceptions_csv(rows: Sequence[ExceptionRow], escape: CellEscape) -> str`: header `kind,month,reference,action`;
  `reference` passed through `escape` (R-6.6); `\n` line endings.
- `counts(rows) -> dict[str, int]` per kind present in `ACTIONS`, zeros included.

Tests: one fixture of five findings (one per kind) gives rows in the stated order; reference picks per kind; a
missing key gives `""`; `=cmd` reference is escaped by a passed fake escape that prefixes `'`; header and empty
list give the header only; `counts` has every key with zeros; two orphan_rows of different months sort by month.

## Step 3: database read and run `[worker]`

Files: `src/invoicebot/modules/expenses/reconcile_exceptions.py`, `tests/integration/test_reconcile_exceptions_run.py`.
Add `async def run_exceptions(conn, folders: CompareFolders, csv_folder: str, escape: CellEscape, first: str, last: str) -> dict[str, int]`:

1. Refuse with `CsvExists` when `reconcile_exceptions.csv` already exists in `csv_folder` (same check as `run_compare`).
2. Read `SELECT month, kind, detail FROM reconcile_compare WHERE month >= %s AND month <= %s` (strings compare as
   months).
3. Read `SELECT folder_path, name FROM reconcile_inventory` for rows whose `folder_path` has an `EECC` path
   component (split on `/`); build per bank the set of parsed `(year, month)`; files with a bank but no period add
   one `unparsed_statement` row (reference = the drive_id, month `""`); each bank's missing months add a
   `missing_statement` row (reference `bcp` or `ibk`, month the month).
4. `put_file` the CSV (`CSV_MIME`); return `counts(rows)`. Only SELECTs; the caller's connection is not committed.

Integration tests (real Postgres, a fake `CompareFolders` recording `put_file`): seed `reconcile_compare` rows for
two months and `reconcile_inventory` rows (EECC bcp 2025-01, 2025-03, an ibk file with no period, a Facturas file
ignored); with `first="2025-01", last="2025-03"`: `missing_statement` is 4 (bcp 2025-02, plus ibk 2025-01, 2025-02
and 2025-03, none of its files parsed), `unparsed_statement` is 1; the CSV has no row for the
Facturas file; the tables are unchanged afterwards; an existing CSV raises `CsvExists` and puts nothing.

## Step 4: CLI wiring `[worker]`

Files: `src/invoicebot/cli.py`, `src/invoicebot/expenses_load.py`, `tests/unit/test_cli_reconcile_exceptions.py`.
Follow `reconcile-compare` exactly: parser `reconcile-exceptions` with `--csv-folder` (Drive id pattern checked),
`--from`, `--to` (both required, `YYYY-MM`); a `run_exceptions_command` beside `run_compare_command` (same
pool/opener/error handling, failure line `reconcile-exceptions: the report could not run ({kind})`, prints
`kind: count` per kind); the command name added to the same tuple that lists `reconcile-compare` (cli.py near line
262). Tests, modelled on `tests/unit/test_cli_reconcile_inventory.py`: a bad `--csv-folder` exits 2; a bad `--from`
exits 2; missing `DATABASE_URL` exits 2; the help text names the command.

## Step 5: finish `[inline: review and PR]`

Run py-code-reviewer on the diff; fix findings; push, PR, `gh pr checks --watch`, merge on `pr-ready 0`.
