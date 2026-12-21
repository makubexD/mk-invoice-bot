# Reconcile: read-only inventory of the old Drive tree (step 1 of the reconciliation)

Brief `1220-2040`. The original working set was last edited 2026-10-23; we reconcile it with the new structure. Rule: old
files are never moved, renamed or written; business data never goes into the repo. This plan builds the inventory
command only. It does not deploy and it does not run on live (counts per folder and year are logged by the coordinator
after the owner's deploy). Tests: own tests plus ruff, mypy, lint-imports; never the full suite locally.

## Decisions made here

- **Where the code lives.** A one-off ops command, not ERP module code: `src/invoicebot/ops/reconcile_inventory.py`,
  registered as `invoicebot reconcile-inventory` in `cli.py`, opening Drive through `expenses_load.google_seams` (the
  same Google account wiring as `expenses-book-load`).
- **Read-only Drive.** A new `erp_google/drive_walk.py` lists a folder's children with `modifiedTime` and `size`. It
  only issues GET calls. The existing `Folders.children` does not carry those fields and is left alone.
- **Trees.** Under the company folder `Empresa`: `Facturas/<2024|2025|2026>`, `EECC` and `Exportaciones`, walked
  recursively. Folder names come from constants in the ops module, not config (one-off).
- **Table.** `reconcile_inventory(drive_id pk, folder_path, name, modified_at, size_bytes, supplier_ruc, serie_numero,
seen_at default now())`. Rerun upserts by `drive_id`. Expand-only migration `0078`.
- **Name parsing** (pure function, `ops/reconcile_names.py`): returns `(ruc, serie_numero)`, each `None` when absent.
  Patterns: `Factura_F005-3500.pdf` -> (None, `F005-3500`); `20000000001_01_F001-00000001.PDF` -> (`20000000001`,
  `F001-00000001`); `FACTURA_E001-828.pdf` -> (None, `E001-828`); `10000000006-31-EG01-001.pdf` -> (`10000000006`,
  `EG01-001`); an unparseable name -> (None, None). A RUC is 11 digits starting with 10, 15, 17 or 20.
- **Output.** The table, plus a CSV (`reconcile_inventory.csv`) put in the Drive folder named by the new setting-free
  argument `--csv-folder <drive folder id>` (the owner's private folder; the id is passed on the command line, never
  stored in the repo). Without the argument no CSV is written. Terminal output is counts per folder and year only
  (R-9.16: no names, no data in a log).
- **Shortcut:** `shortcut:` a file with a modified date missing in the Drive answer is stored with `modified_at` NULL.

## Step 1: migration `[worker]`

Files: `migrations/versions/0078_reconcile_inventory.py`, `tests/integration/test_reconcile_inventory_table.py`.
Plain SQL through `op.execute`, down-revision the current head (`0077`). Table as above. Test (docstring starts with
`R-9.16`): the table exists with those columns; inserting the same `drive_id` twice with `ON CONFLICT DO UPDATE`
leaves one row. Run: `uv run pytest -q tests/integration/test_reconcile_inventory_table.py`.

## Step 2: name parser `[worker]`

Files: `src/invoicebot/ops/reconcile_names.py`, `tests/unit/test_reconcile_names.py`. One function `parse_name(name:
str) -> ParsedName` (frozen dataclass with `ruc`, `serie_numero`). Cases and results are the five in the decisions list,
plus: lowercase `factura_f005-3500.pdf` -> (None, `F005-3500`); `scan 001.pdf` -> (None, None); a name with an
11-digit number that does not start with 10/15/17/20 -> ruc None. Docstrings start with `R-9.16`. Run:
`uv run pytest -q tests/unit/test_reconcile_names.py`.

## Step 3: read-only walker `[worker]`

Files: `src/invoicebot/erp_google/drive_walk.py`, `tests/unit/test_drive_walk.py`. `async def walk(http, tokens,
account, root_id) -> AsyncIterator[WalkedFile]` with `WalkedFile(drive_id, name, folder_path, modified_at, size_bytes)`,
paging with `nextPageToken`, recursing into folders, requesting `fields=nextPageToken,files(id,name,mimeType,
modifiedTime,size)`. GET only. Test with `httpx.MockTransport`: two pages, one subfolder, a file without `size`, and a
check that no request used a method other than GET. Copy the auth and URL handling of `erp_google/drive.py`
(`GoogleFolders.children`). Run: `uv run pytest -q tests/unit/test_drive_walk.py`.

## Step 4: the command `[worker]`

Files: `src/invoicebot/ops/reconcile_inventory.py`, `src/invoicebot/cli.py` (register `reconcile-inventory
--csv-folder <id>`), `tests/unit/test_reconcile_inventory.py`. `run_inventory` finds `Empresa` through the existing
`Folders.child`, walks the three trees, parses names, upserts rows in one transaction, builds the CSV bytes and puts it
with `Folders.put_file` when `--csv-folder` is given, and returns the counts per top folder and year. Test with a fake
`Folders` and a fake walker over synthetic names (the four patterns plus an unparseable one): counts are right, a
second run does not duplicate rows (integration test file allowed if the DB is needed: `tests/integration/
test_reconcile_inventory.py`), the CSV holds one line per file, and nothing but GET reached the fake. Run the two test
files, then `uv run ruff check src tests migrations scripts && uv run ruff format --check src tests migrations scripts
&& uv run mypy src && uv run lint-imports`.
