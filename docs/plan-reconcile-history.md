# Plan: old quotations and shipments as history (reconciliation step 6, tooling only)

Brief `1221-1410`. Old proformas (series `Prof[n]`) and the shipment documents under `Exportaciones` are indexed with
their original numbers and dates. The new series `COT-YYYY-NNN` is untouched. The importer has a dry-run default and an
explicit `--apply`; the live apply is NOT run here and waits for the owner. No deploy.

## Decisions made here

- **Separate history tables, not rows in `sales_quotes` or `exports_operations`.** Those tables require `customer_id`,
  `created_by`, `confirmed_by` and `quote_id` NOT NULL, which a file name cannot give, and about 60 readers (lapse, mail
  matching, payments, reminders, `embarque_lookup`) would each need a "not historic" filter. Two new tables
  (`history_quotes`, `history_shipments`) that no trigger path reads are historic by construction: no reminders, bank
  matching, SUNAT checks or renames, and the `COT` counter cannot move. Ventas and Embarques screens reading them is a
  later step and is out of this brief.
- **Source: `reconcile_inventory` rows that are `historic`** (flag from #658), never Drive again. Tests use database
  fixtures, and no Drive content reaches the worker.
- **Naming is private, so the parser guesses nothing.** A quotation is a file whose name matches `Prof` + optional
  separator + digits (case-insensitive); anything under `Exportaciones` that does not parse is reported as a conflict
  and skipped on `--apply`. A shipment is a folder two levels under `Empresa/Exportaciones` (`Empresa/Exportaciones/<year>/<folder>`, see step 5);
  a file directly under the year folder is a conflict. `shortcut:` comments say so.
- **Dates:** `document_date` is the Lima date of the inventory's `modified_at` (the only date the inventory holds).
- **Idempotent:** `history_quotes.number` and `history_shipments.source_folder` are UNIQUE and the insert is
  `ON CONFLICT DO NOTHING` for quotes and `DO UPDATE` of the counts for shipments (step 5); a second run creates nothing.
- **Where:** the code is one-off ops (`src/invoicebot/ops/reconcile_history.py`, command `reconcile-history`), next to
  the inventory it reads.
- **Spec ID.** The inventory code cites `R-9.16` for the reconciliation, but `specs/02` defines `R-9.16` as log
  redaction. New code here does not repeat it; it cites the brief id `1221-1410`. To raise in the PR: the reconciliation
  has no requirement id.
- **Migration number:** `0082` (main head is `0081`); re-check on rebase.

Tests per step: its own files, plus `uv run ruff check`, `ruff format --check`, `mypy src`, `lint-imports`.

## Step 1: history tables `[worker]`

Files: `migrations/versions/0082_history_tables.py`, `tests/integration/test_schema.py`.

Expand-only, plain SQL through `op.execute`. `history_quotes(id bigint identity pk, number text NOT NULL UNIQUE,
source_drive_id text NOT NULL, folder_path text NOT NULL, file_name text NOT NULL, document_date date NOT NULL,
imported_at timestamptz NOT NULL DEFAULT now())`. `history_shipments(id bigint identity pk, source_folder text NOT NULL
UNIQUE, year text NOT NULL, file_count integer NOT NULL CHECK (file_count > 0), first_date date NOT NULL, last_date date
NOT NULL, imported_at timestamptz NOT NULL DEFAULT now())`. Downgrade drops both. List the tables in `test_schema.py` the
way the other tables are listed.

Test: `uv run pytest -q tests/integration/test_schema.py`

## Step 2: pure planner `[worker]`

Files: `src/invoicebot/ops/reconcile_history.py`, `tests/unit/test_reconcile_history.py`.

Frozen dataclasses `InventoryRow` (drive_id, folder_path, name, modified_at: datetime, historic: bool), `QuoteRecord`,
`ShipmentRecord`, `Conflict` (drive_id, reason: str) and `HistoryPlan` (quotes, shipments, conflicts). Pure
`plan_history(rows: Sequence[InventoryRow]) -> HistoryPlan`, no I/O. Only rows with `historic` and a `folder_path` that
starts with `Exportaciones` are read. Quotation: name matches `^Prof[\s_-]*(\d+)` (case-insensitive) gives number
`Prof<digits>` without leading zeros (`Prof007` and `prof 7` are the same number; two files for one number: the first by
`drive_id` wins, the other is a conflict `duplicate number`). Other files: the path is split on `/`; with at least 3
parts (`Exportaciones`, year, folder, ...) the file counts for shipment `Exportaciones/<year>/<folder>` (file_count, min
and max Lima date); with fewer parts it is a conflict `no shipment folder`. A quotation file that sits inside a
shipment folder is still a quotation and also counts for the shipment. Docstring: "Plan the history import from
inventory rows; pure, no I/O (brief 1221-1410)."

Cases (each test docstring starts `H-1221:`): a non-historic row is ignored; a row outside `Exportaciones` is ignored;
`Prof 12.pdf`, `PROF_12.xlsx` and `prof-012.pdf` all give number `Prof12` (first wins, two conflicts); `Prof7` and
`Prof8` give two quotes; a file in `Exportaciones/2026/Cliente A/` gives one shipment with file_count 1; three files in
that folder give file_count 3 and the right first and last date; a file directly in `Exportaciones/2026` is a conflict
`no shipment folder`; a quotation file inside a shipment folder gives one quote and counts for the shipment; the Lima
date is used (`2026-03-01 03:00 UTC` is `2026-02-28`); an empty list gives an empty plan.

Test: `uv run pytest -q tests/unit/test_reconcile_history.py`

## Step 3: read, apply and report `[worker]`

Files: `src/invoicebot/ops/reconcile_history.py`, `tests/integration/test_reconcile_history_db.py`.

`async def run_history(conn: AsyncConnection, *, apply: bool) -> HistoryPlan`: selects the historic inventory rows
(`WHERE historic AND folder_path LIKE 'Exportaciones%'`, ordered by `drive_id`), calls `plan_history`, and only when
`apply` inserts with `ON CONFLICT DO NOTHING` (quotes by `number`, shipments by `source_folder`). The caller owns the
transaction; the function never commits. `render_report(plan, existing: Counts) -> str`: counts only (quotes, shipments,
conflicts by reason, how many already exist), no names, no paths. Counting what already exists is one `SELECT count(*)
... WHERE number = ANY(%s)` per table.

Cases (integration, real Postgres, docstring starts `H-1221:`): dry run writes nothing (both tables empty after); apply
creates the planned counts; apply twice leaves the same counts; a re-run after a new inventory row adds only the new
one; a conflict row is never inserted; `sales_quotes` and `exports_operations` stay empty and the next `COT` number is
unchanged (create one quote with the sales API before and after, compare the sequence part).

Test: `uv run pytest -q tests/integration/test_reconcile_history_db.py`

## Step 4: command `[worker]`

Files: `src/invoicebot/cli.py`, `README.md`, `tests/unit/test_cli_reconcile_history.py`.

Register `invoicebot reconcile-history` the way `reconcile-compare` is (read it first). `--apply` is a store_true flag,
default off; without it the command prints the report headed `dry run, nothing written`. With it the report is headed
`applied`. Add one row to the README command table (kept sorted like the others; run
`npx prettier --write README.md` with nvm loaded).

Cases: no flag calls the function with `apply=False`; `--apply` calls it with `apply=True`; the printed report holds no
path or file name; `test_readme_lists_every_cli_command` still passes.

Test: `uv run pytest -q tests/unit/test_cli_reconcile_history.py tests/unit/test_docs.py`

## Step 5: real path shape, duplicates, updates, one read `[worker]`

Review findings on steps 2 to 4 (Opus review of PR #661). Files: `src/invoicebot/ops/reconcile_history.py`,
`tests/unit/test_reconcile_history.py`, `tests/integration/test_reconcile_history_db.py`.

The inventory stores `folder_path` as `Empresa/Exportaciones/<year>/<folder>` (`COMPANY_FOLDER` and
`EXPORTACIONES_FOLDER` in `reconcile_inventory.py`), so steps 2 and 3 matched nothing real. Fix: the prefix is
`f"{COMPANY_FOLDER}/{EXPORTACIONES_FOLDER}"`, built from those constants, used by `_readable` (first two parts) and passed
as a SQL parameter (`folder_path = %s OR folder_path LIKE %s`, with the prefix and `prefix + '/%'`). A shipment is
`Empresa/Exportaciones/<year>/<folder>` (four parts, year is part 3); fewer parts is the `no shipment folder` conflict.
Also: (a) a duplicate-number file still counts for its shipment (no `continue` before the shipment accumulator); (b) the
shipment insert is `ON CONFLICT (source_folder) DO UPDATE SET file_count, first_date, last_date = EXCLUDED` (still
idempotent) and the quote insert stays `DO NOTHING`; (c) the SELECT adds `AND modified_at IS NOT NULL` and the planner's row
class is renamed `HistoricRow` (the module docstring says why); (d) split `run_history` into `load_rows(conn)`,
`plan_history(rows)` (already pure) and `apply_plan(conn, plan)`: no `apply` flag; (e) `render_report` and its test move
to the unit file (no database).

Update every fixture to the real `Empresa/Exportaciones/...` shape. Cases to add or change: a quote file directly in a
year folder is a quote with no conflict and no shipment; three files in one folder, two of them with the same quote number,
give one quote, one duplicate conflict and `file_count` 3; a re-run after a new historic file landed in an imported shipment
folder updates its `file_count` and `last_date` and adds no row; one integration test seeds `reconcile_inventory` through
the inventory module's own `_UPSERT` (or its public insert) with a path built from `COMPANY_FOLDER` and
`EXPORTACIONES_FOLDER`, so the shape cannot drift again. The COT counter test of step 3 stays dropped: nothing in this
module touches the sales tables, and the row-count test says so.

Test: `uv run pytest -q tests/unit/test_reconcile_history.py tests/integration/test_reconcile_history_db.py`

## Step 6: command reads once `[worker]`

Files: `src/invoicebot/cli.py`, `tests/unit/test_cli_reconcile_history.py`.

`_run_reconcile_history` does `rows = await load_rows(conn)`, `plan = plan_history(rows)`, `existing = await
count_existing(conn, plan)`, then `apply_plan(conn, plan)` and `commit` only with `--apply`, else `rollback`. Tests: the
fake connection records `commit` and `rollback`, and the apply test asserts the full order (load, count, apply, commit);
the dry-run test asserts no apply and a rollback; delete `test_reconcile_history_report_holds_no_path_or_file_name` (it
cannot fail: its plan is a fixed object; the report test in the unit file drives `render_report` from a real plan).

Test: `uv run pytest -q tests/unit/test_cli_reconcile_history.py tests/unit/test_docs.py`

## Step 7: finish `[inline: review and PR]`

Run the lint, type and import commands, push, open the PR (no real names, RUCs or paths; mention the two design points:
separate tables, and the missing requirement id), `py-code-reviewer` (and no security auditor: no webhook, secret,
parsing of untrusted files or outbound call; the inventory names are plain text), merge on `pr-ready 0`. No deploy.
