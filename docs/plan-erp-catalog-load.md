# Plan: ERP phase E3b · Catalog first load from the company Drive

Roadmap: `docs/plan-erp.md`, row E3b. Spec: `specs/erp/mvp2a/spec.md` (R-C6, R-C13–R-C14, R-C17, R-C23, R-C24, CA-030,
E-D024, E-D051, E-D054, E-D060). Earlier plans: `docs/plan-erp-catalog.md`, `-2`, `-3`, `-4`, `-4-followup` and
`-oneword` (all finished); `docs/plan-erp-catalog-3.md` § "Before real data" is the gate this load runs behind.
Deferred to E3b by `docs/plan-erp-catalog-4.md`: matching on the event loop (Step 19) and what the load does with a
description over 80 characters (Step 2, E-D064).

The load is a CLI command run on the server (E-D024): `invoicebot catalog-load --drive <root id> [--dry-run]`. It reads
the company Drive and mailbox read-only, builds suppliers, products, aliases and prices through the catalog's own
functions, and sends the owner CA-030. Only its doubts come to the chat.

Design, so the code respects the import contract (R-C2, `.importlinter`):

- `invoicebot.modules.catalog.load` (inside the module): the load itself, on rows. `LoadRow`, `LoadFile`,
  `LoadReport`, `first_load` and `report_message` are reached through `catalog.api` only.
- `invoicebot.catalog_load` (a new composition-side package, like `importer.py`): the readers (Drive, invoice XML,
  xlsx, sheet column maps, mailbox) and the source walk. It may import `sinks`, `fetchers`, `extract` and `auth`, and
  from the modules only `invoicebot.modules.catalog.api` (a new contract, Step 18). `cli.py` wires both.
- Formats found by the spike go into config (`modules.catalog.load`, column maps per source), not into code; the real
  column map lives only in the live `erp.yaml`, the repo carries synthetic ones.

Real data (Drive, Gmail, SUNAT) never goes to the `mk-exec` worker. Steps 1 and 20 are the only ones that touch it;
they run inline, read-only, and never commit or log real data (no file ids, RUCs, names, descriptions, amounts or file
contents in the repo, a commit, a log line, a test or a fixture). Every test uses synthetic data (RUCs from
`tests/synthetic_rucs.txt`) and no test reaches the network.

Lane setup: the `catalog` lane (worktree `~/WorkspaceMaku/Development/invoice-bot-wt/catalog`,
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_catalog_test`), on branch `erp/catalog-load`
from `main` at `f43b50d`. Run it with `/next docs/plan-erp-catalog-load.md`. Do every `[worker]` step inline (the owner
does not use the DeepSeek worker). Never touch the live bot, its database, its secrets or a deploy script. No test
reaches the network.

The new top-level package `invoicebot.catalog_load` is outside the roadmap rule (ERP code only in `kernel/` and
`modules/<name>/`): the coordinator approved it as an exception (2026-12-01, review of this plan). Every `[worker]` step
is done inline, no `mk-exec`.

Stops (besides the usual ones): after Step 1 when a usable source does not fit `LoadRow` or the access route is not a
read-only OAuth token; at Step 20 when no read-scoped Google token exists on this machine (the owner runs the consent).
A spike finding that changes Steps 5 or 11–17 is written into this plan and committed as
`docs: plan erp catalog load edits` before the step runs.

Finish: the usual finish (review, full suite, `Plan-Done` commit, push, pull request "ERP E3b: catalog first load",
merge on `pr-ready` 0), then mark E3b done in its roadmap row (`docs/plan-erp.md`, "(done <date>, PR #<n>)"). The load
on the server is the owner's step after the merge and the deploy, by the runbook section of Step 20, once the E2a
adapter is in place there (`sunat.port: mk_sunat`, the `perunio_api_key` secret, one padrón refresh with addresses;
until then every lookup is unavailable and suppliers are saved unverified). Delete the spike's scratch folder.

Not in this plan: customers from proformas (they carry no RUC lookup and belong with E5's quotations), sale prices
(`catalog_prices` holds purchase prices, R-C17), export units and factors from packing lists (people set them per
product), expense-only vendors (E4).

## Spike findings

Filled by Step 1. Counts, folder names, column header names and the Gmail query only; nothing that names a supplier, a
product, a RUC, an amount or a file id.

**Partial (Drive part, 2026-12-01; the mailbox part is pending, see the end).** Read-only through the Drive and Sheets
connectors. The Drive root is a folder named `Empresa` in the owner's My Drive (no shared drive exists), so Step 17's
account needs `drive.readonly` on that account only. Its children: `Facturas`, `Exportaciones`, `Cotizaciones`, `EECC`,
`Datos - Documentos`, `Plantillas`, `Giros Ingresos`, `SPHR`, and the sheets `Gastos` and `Movimientos RK`.

| Source (R-C23)                            | Path from the root                                                | Types found                                                                                                                            | Count and years                                                                | Usable                       | Reason                                                                                                                                                                                                                                                                                |
| ----------------------------------------- | ----------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ | ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Supplier invoice XMLs under Facturas      | `Facturas/<year>/<month>/<folder>` (years 2024, 2025, 2026)       | PDF and PNG (nearly all), one UBL XML (`text/xml`, named `<RUC>-<tipo>-<serie>-<número>.xml`), one `.xls`, one Google Doc note; no zip | XML: 1 file, 2025; PDFs: many (more than 100 across the three years)           | No (XML), PDF only otherwise | The Drive holds invoices as PDFs, not XML. The one XML is readable, but a single file does not make a source.                                                                                                                                                                         |
| Gastos sheet                              | `Gastos` (root), sheets `Movimientos`, `Notas_2024`, `Notas_2025` | Google Sheet                                                                                                                           | about 1,250 rows                                                               | No                           | Bank movements: columns Banco, Fecha (`dd/mm/yyyy`), Concepto (free text), Ingresos/Salidas Soles/Dolares, Tag. No RUC, no item description, no unit. `Notas_*` are free-text notes. No `LoadRow` field but a date and an amount can be mapped.                                       |
| Movimientos RK sheet                      | root, sheet `Entradas-Salidas`                                    | Google Sheet                                                                                                                           | about 1,250 rows                                                               | No                           | Same bank-movement columns as Gastos.                                                                                                                                                                                                                                                 |
| Proforma spreadsheets under Exportaciones | `Exportaciones/<year>/…` (years 2025, 2026)                       | proformas are PDFs (`Prof[n]_…pdf`); a few `.xlsx` and one `.xls` (shipping instructions, amounts and quantities, a price list)        | spreadsheets: a few; PDFs: many                                                | Partly                       | A few `.xlsx` carry the `LoadRow` columns without a header row: Cantidad, Unidad Medida, Descripción, Peso, Valor Unitario, Precio, in blocks titled by section (no RUC, no supplier, no date; E-D068 rows: descriptions only, a price only with a date). Proforma PDFs are not read. |
| Last packing lists                        | `Exportaciones/<year>/…`                                          | `PACKING LIST_<n>.xlsx` and `PackingList_<n>.docx`                                                                                     | 2 to 3 per container, 2025 and 2026                                            | Yes, descriptions only       | A form, not a table: the descriptions are in the column headed "(6) Description of Goods" under a fixed layout; package count and weights beside. No RUC, price, currency or date column (a date is in the footer).                                                                   |
| Supplier emails, company mailbox          | Gmail, the owner's Google account                                 | XML attachments (query below); zip attachments rare                                                                                    | about 55 threads match the XML query (estimate); 6 threads match the zip query | Partly                       | The XML hits are not yet confirmed to be supplier UBL invoices (they may include own issued invoices and CDRs, hence E-D071 and E-D073); contents not read here (header-level count only, owner rule). Step 20's rehearsal measures the true yield.                                   |

Amounts: the one UBL XML and the proforma sheets state them without IGV (to confirm against the XML's tax totals in
Step 12). Dates: `dd/mm/yyyy` in the sheets, ISO in the XML. Amounts: a dot as the decimal point in the xlsx, a comma
thousands separator in text exports.

**Findings that change the plan's later steps:** (1) the Drive itself gives almost no XML or priced rows, so most
supplier invoices and prices can only come from the mailbox, if it holds XML attachments (the Gmail zip query found six
threads); the mailbox is therefore the main source and Steps 12, 15 and 16 should treat it as such. (2) The proforma
spreadsheets and packing lists need a "find the header row by its text" reader, not a fixed column map (Step 14).

**Mailbox (closed 2026-12-01).** The Gmail query is `has:attachment filename:xml` (about 55 threads; a second pass
with `has:attachment filename:zip` found 6). The mailbox is the owner's Google account, the same account that owns the
Drive root, so one account (config account name set in Step 17's `load.account`) with `drive.readonly` and
`gmail.readonly` serves both; the root is in My Drive, not a shared drive. No message was opened: the count came from
thread ids only.

## Timing

Step 19, 2026-12-01 (`scripts/catalog_match_timing.py`, 5,000 synthetic products, 20 typed `create` calls, no pool,
local Postgres): median 144 ms, 95th percentile 171 ms. Under the 200 ms line, so `find` stays on the loop and
nothing moved to a thread.

## Rehearsal

Filled by Step 20: counts, run times and skipped-file reasons by kind only.

Run on the real Drive and mailbox with a local throwaway database and the fake SUNAT port (empty), so no supplier is
verified. Sources: `Facturas` (invoice XML), `Exportaciones` (sheets, description column) and the mailbox query
`has:attachment {filename:xml filename:zip}`.

| Run     | Time  | Read | Skipped | Ignored | Rows | New suppliers | New products | New prices | New doubts |
| ------- | ----- | ---- | ------- | ------- | ---- | ------------- | ------------ | ---------- | ---------- |
| Dry run | 347 s | 75   | 841     | 62      | 130  | 10            | 76           | 57         | 60         |
| Load    | 313 s | 75   | 841     | 62      | 130  | 10            | 76           | 57         | 60         |
| Again   | 315 s | 75   | 841     | 62      | 130  | 0             | 0            | 0          | 0          |

- Every skipped file has one reason kind: `formato no leído`.
- Yield by source: 56 prices from the mailbox and 1 from the Drive; 25 of the 76 names have no supplier (sheets).
- Not covered: the real SUNAT port, a run inside the app container, and the CA-030 message in a chat.

The spot-check found service lines saved as products and one bill that is no company purchase. With the two RUC lists
(E-D076; five service providers, one ignored) the same three runs gave:

| Run     | Time  | Read | Skipped | Ignored | Rows | New suppliers | New products | New prices | New doubts |
| ------- | ----- | ---- | ------- | ------- | ---- | ------------- | ------------ | ---------- | ---------- |
| Dry run | 299 s | 75   | 841     | 62      | 39   | 9             | 31           | 10         | 6          |
| Load    | 319 s | 75   | 841     | 62      | 39   | 9             | 31           | 10         | 6          |
| Again   | 303 s | 75   | 841     | 62      | 39   | 0             | 0            | 0          | 0          |

- All 6 doubts are between goods. One service line remains, from a supplier not on the lists (asked of the owner).

## Finish review (2026-12-07): fixes still to apply

The finish's one review round is **done** (py-code-reviewer and py-security-auditor, Opus): do not review again. The
full suite passed on the merge of main (7018 tests, 93.6%), before these fixes. The DeepSeek worker had no balance.
Apply the list, each with its test, then continue the finish at the full suite (`/next`). Run the suite serially: the
shared Postgres refuses `-n auto` ("too many clients").

In `modules/catalog/load.py`:

1. `first_load` wraps a real run in one outer transaction, so nothing commits until the end (E-D069 says per file).
   Wrap only a dry run (`force_rollback=True`), else `contextlib.nullcontext()`. Test: the file stream raises after
   file 1; file 1 is stored.
2. `load_row`: a row with `own_ruc` counts `own_skipped` and returns before any product or alias (E-D071).
3. `_resolve`: an `Existing` party whose kind is not `supplier` (vendor, customer) gives no supplier; count
   `suppliers_refused`.
4. `_add_price`: an amount with `abs >= 1e8` (`numeric(12,4)`) is a skipped price; today `quantize` raises
   `decimal.InvalidOperation` and kills the run.
5. `load_row`: cut the description to 500 characters before matching.
6. A repeat run re-creates a hidden product. Have `CandidatePool.load` (`adding.py`) also read the merge keys of
   hidden products' aliases (new query in `products.py`); a row with such a key and no visible match counts as ignored.

In `catalog_load/`:

7. `mailbox.py`: `MailboxError` and `httpx.HTTPError` from `attachments` or `download` give a `LoadFile` problem and
   the walk goes on. `sources.py` `_FILE_ERRORS` gains `httpx.HTTPError`. A refused listing stays fatal.
8. Sheet number cells are read with the text locale rule (`12.345` becomes 12345). `xlsx.py` marks number cells
   (a `str` subclass); `sheet_rows.py` reads them with `Decimal` directly; a text amount with a minus sign is None.
9. `sources.py` `_csv_table`: apply `MAX_COLUMNS`.
10. `command.py` `report_lines`: escape control and format characters in file names; also print `lines_ignored`,
    `names_cut`, `own_skipped`, `rucs_invalid`, `suppliers_refused`, `suppliers_unverified`, `prices_skipped`.

Docs:

11. Runbook, first load: say to limit `mail_query` to known senders (`from:`); step 5 becomes: remove the app's access
    in the Google account's security page, then sign in again for every account name of that address (the old broad
    token stays valid otherwise).

Not changed, on purpose: a verified supplier keeps the source's name as short name (tested behavior); folder names and
the mail query in this plan (Step 1 allows them); one bad XML drops its Drive zip; zip and xlsx memory peaks; UBL 2.0
supplier RUC.

For the owner (not blocking): should unread types (PDF, image) stop counting in CA-030 as files that could not be read
(841 in the rehearsal)? Is the supplier of the remaining fumigation line a service provider?

Cleanup after the PR: drop `erp_catalog_load_rehearsal`; move
`~/WorkspaceMaku/Development/catalog-load-scratch/config/erp.yaml` (real RUC lists, needed for the live load) to
`~/.local/share/invoicebot-catalog-load/`, then delete the scratch folder and that folder's `tokens/`.

## Step 1: Drive-sources spike `[inline: real data]`

Files: `docs/plan-erp-catalog-load.md` (§ Spike findings). Nothing else is committed.

1. Read-only access through this session's Google Drive, Google Sheets and Gmail connectors: search, metadata, read.
   Never create, edit, move, share, trash or label anything. Any downloaded sample goes to the scratch folder
   `~/WorkspaceMaku/Development/catalog-load-scratch/` (outside every worktree; deleted at the finish), never into a
   worktree.
   Header rows and structure only: read the first rows of a sheet for its header names and count rows by their
   metadata; no data row, supplier, description or amount enters the session's context.
2. For each R-C23 source (supplier invoice XMLs under Facturas, the Gastos sheet, proforma spreadsheets under
   Exportaciones, supplier emails, the last packing lists, the company mailbox) record: the folder path from the root
   as names, the file types (UBL XML, zip, Google Sheet, xlsx, csv, PDF), the number of files and the years covered,
   the header row's column names mapped to the `LoadRow` fields of Step 6 (`ruc`, `supplier`, `description`, `unit`,
   `amount`, `currency`, `date`), whether amounts include IGV, the date and amount formats, and whether the source is
   usable. A source that is not usable (PDF only, no descriptions) becomes a decision row in Step 2, not a silent drop.
3. The mailbox: which account holds it, and the Gmail query that finds supplier invoice XMLs (the option R-C23 asks
   the spike to name), with an approximate message count.
4. The access route for the server: the Google account that can read the root folder and the mailbox (Step 17 asks
   it for `drive.readonly` and `gmail.readonly`), and whether the root is in a shared drive.
5. Write § Spike findings with the above. Nothing from the scratch folder, no file id, RUC, name, description or amount
   enters the repo or a log.
6. Cases: the section lists every R-C23 source with usable yes/no and its reason; the mailbox query is named; the
   access account is named by its config account name, not its address.

Test: `uv run pytest -q tests/unit/test_docs.py`

## Step 2: Load decisions in the spec `[inline: spec decisions]`

Files: `specs/erp/mvp2a/spec.md`, `docs/plan-erp-catalog-load.md`.

1. Add to §5 (renumber at rebase if another lane took these ids):
   - E-D062: every loaded supplier and every new loaded product goes to the category of its source
     (`LoadSource.category`) or else `modules.catalog.load.category` (default "Por clasificar") in the group
     `category_group` (default "Alimentos y bebidas"), created by the load when missing; a hidden category is refused
     with a clear error (R-C11) and never added twice; people move them later (R-C11, R-C12). A source of expense
     vendors gets its own category or none is loaded from it (a decision row).
   - E-D063: UBL unit codes map to purchase units: `NIU`, `C62`, `ZZ`, `UND` → unidad; `BX`, `CJ` → caja; `PK`, `PQ`
     → paquete. `KGM` → `kg` and `LTR` → `l` are price units only; any other code gives no unit. Export unit none,
     factor 1. A line with unit `ZZ` (services, freight) is not a product: it is dropped and counted as ignored.
   - E-D064: a description over 80 characters is cut at the last space at or before 80 (a hard cut when there is
     none) for the product's display name and its alias only; its merge key is built from the full description, so two
     names that differ in a trailing size stay two products (E-D051). The CLI counts the cut ones.
   - E-D065: running twice adds nothing: suppliers by RUC, products by exact key, doubts by pair, prices by product
     family, supplier, amount rounded to 4 places (the column is `numeric(12,4)`), currency, unit, date and source
     `first_load`, so one invoice read from the Drive and from the mailbox gives one price; `includes_igv` is part of
     the comparison.
   - E-D066: in the load, `SunatNotFound` and no answer save the supplier `unverified` with the source's name as its
     short name (cut to 40; the RUC when the source has no name), as E-D054 and E-D060 say; `SunatInvalid` saves
     nothing (R-C6), and that supplier's rows give products but no prices; both are counted.
   - E-D067: the mailbox gives only supplier invoice XML attachments (and XMLs inside zip attachments) found by
     `modules.catalog.load.mail_query`; RUCs in mail bodies are not loaded (a body RUC can be the company's or a
     customer's and carries no description or price).
   - E-D068: rows without a supplier (proformas, packing lists) give product descriptions only; a row without an
     amount, a date or a known currency gives no price.
   - E-D069: `--dry-run` runs the whole load in one transaction that is rolled back, so its counts are the real
     run's; a real run commits one transaction per file, and a file that fails is rolled back, counted and named. Two runs
     (real or dry) never interleave: the load holds `pg_advisory_lock` for its whole run. SUNAT lookups use their own
     pooled connection, not the load's transaction.
   - E-D070: "Ver resumen" (R-C24) shows CA-031, the live summary of what the load created; the names of the files it
     could not read are in the CLI's printout, not the chat.
   - E-D071: a row whose supplier RUC is the company's own (`own_ruc`) is skipped and counted: its own issued
     invoices are sales, not purchases (R-C17).
   - E-D072: the load needs a working SUNAT port. Runbook rule: do not load before `sunat.port: mk_sunat` works, or
     every supplier is saved unverified and the daily recheck sends one CA-009 each (R-C21); keep the load out of the
     weekly padrón refresh window.
   - E-D073: credit and debit notes, CDRs and other non-invoice XMLs, and free-text notes are ignored and counted
     apart; `{skipped}` in CA-030 counts only files that could not be read.
   - One row per source Step 1 found unusable, with the reason.
2. R-C23 gains "(decisions E-D062–E-D074)" at its end.
3. Cases: every new id is unique across `specs/`; R-C23 links them; no real data in the rows.

Test: `uv run pytest -q tests/unit/test_docs.py tests/unit/test_catalog_texts.py`

## Step 3: First-load matching mode `[worker]`

Files: `src/invoicebot/modules/catalog/match.py`, `src/invoicebot/modules/catalog/adding.py`,
`tests/unit/test_catalog_match.py`, `tests/integration/test_catalog_products.py`.

1. `DoubtReason` gains `"first_load"` (migration `0025`'s CHECK already allows it).
2. `match(key, candidates, settings, *, first_load=False)`: with `first_load`, the exact branch is unchanged; a
   product that `_can_be_alias` accepts is not an alias: the answer is `new`, and that product is a doubt with reason
   `first_load` and its score. Every other product at or above `doubt_threshold` is a doubt as today (reasons `size`,
   `pack`, `similar` unchanged), each product once (R-C14, E-D051).
3. `Matching` gains `first_load: bool = False`; `find` passes it to `match`. Typed text is unchanged.
4. Cases: `first_load` with a same-size, same-pack candidate at 0.95 → `new`, doubts `[(id, 0.95, "first_load")]`;
   the same without `first_load` → `alias` as today; an exact key with `first_load` → `exact`, no doubt; a 0.8
   candidate → `new` with a `similar` doubt in both modes; a 0.95 candidate of another size → a `size` doubt in both
   modes; integration: `create` twice with `first_load`, the second name alias-grade → two products, one open doubt
   with reason `first_load`.

Test: `uv run pytest -q tests/unit/test_catalog_match.py tests/integration/test_catalog_products.py`

## Step 4: One candidate list for a bulk load `[worker]`

Files: `src/invoicebot/modules/catalog/adding.py`, `tests/integration/test_catalog_products.py`.

1. `CandidatePool`: `await CandidatePool.load(conn, dictionary)` reads `products.candidates` once; `add(product_id,
key)` appends one. Its docstring says a pool is valid for one load run and must be reloaded after a failed file (Step 8).
2. `find` and `create` take `pool: CandidatePool | None = None`. With a pool they match against it and add the new
   product's key, or the new alias's key, to it; without one they read the candidates as today.
3. Cases: 50 synthetic names created with a pool give the same products, aliases and doubts as without one;
   with a pool, `products.candidates` is called once (a counting monkeypatch); a name created through the pool is
   found `exact` by the next name with the same key.

Test: `uv run pytest -q tests/integration/test_catalog_products.py`

## Step 5: Load settings `[worker]`

Files: `src/invoicebot/modules/catalog/settings.py`, `config/erp.example.yaml`,
`tests/unit/test_catalog_settings_ruc.py`.

1. `LoadSource` (frozen, `extra="forbid"`): `name` (1–40 characters), `path` (folder names under the `--drive` root,
   `/`-separated, 1–200), `kind` (`invoice_xml` or `sheet`), `columns` (a map from the fields `ruc`, `supplier`,
   `description`, `unit`, `amount`, `currency`, `date` to a header name; required for `sheet` with `description`
   present, refused for `invoice_xml`), `includes_igv: bool = False`, `currency: Literal["PEN", "USD", "EUR"] | None`
   (used when the sheet has no currency column), `category: str | None = None` (E-D062).
2. `LoadSettings` (frozen, `extra="forbid"`): `account: str | None = None` (the Google account with the read scopes),
   `sources: tuple[LoadSource, ...] = ()` (names unique), `mail_query: str | None = None`, `mail_limit: int = 500`
   (1–5000), `category: str = "Por clasificar"`, `category_group: str = "Alimentos y bebidas"`.
3. `CatalogSettings.load: LoadSettings = LoadSettings()`.
4. `config/erp.example.yaml`: a commented `load:` block with synthetic folder names and headers, and the line "real
   folder names, headers and query only in the live erp.yaml".
5. Cases: a missing section → defaults; a full synthetic section parses; a `sheet` without `columns` → error;
   `invoice_xml` with `columns` → error; `columns` without `description` → error; two sources with one name → error;
   `mail_limit` 0 → error; an unknown key → error; the example file's block, uncommented, parses.

Test: `uv run pytest -q tests/unit/test_catalog_settings_ruc.py tests/unit/test_kernel_config.py`

## Step 6: Loaded suppliers go through the port `[worker]`

Files: `src/invoicebot/modules/catalog/load.py` (new), `src/invoicebot/modules/catalog/api.py`,
`tests/integration/test_catalog_load.py` (new).

1. `LoadRow` (frozen): `source`, `file_ref`, `file_name`, `line: int`, `supplier_ruc: str | None`,
   `supplier_name: str | None`, `description: str`, `unit_code: str | None`, `amount: Decimal | None`,
   `currency: str | None`, `priced_on: date | None`, `includes_igv: bool`. `LoadFile` (frozen): `source`, `file_ref`,
   `file_name`, `rows: tuple[LoadRow, ...]`, `problem: str | None`, `ignored: str | None` (a non-invoice file, E-D073). `LoadReport`: counters `files_read`,
   `files_skipped: list[tuple[str, str]]` (name, reason), `rows`, `suppliers_new`, `suppliers_verified`,
   `suppliers_unverified`, `suppliers_refused`, `rucs_invalid`, `own_skipped`, `files_ignored`, `lines_ignored`, `products_new`, `prices_new`, `prices_skipped`,
   `doubts_new`, `names_cut`, `first_date`, `last_date`.
2. `Loader` (conn, port, settings, matching, actor, now, own_ruc, report, a per-run `ruc → party id | None` cache).
   `load_category(name)` finds the `catalog` category `name` in the group `category_group`, hidden ones included: a
   hidden one raises `LoadError` naming it; none → `parties.add_category` (E-D062); once per run and name.
3. `supplier_for(row) -> int | None`: no RUC → None; the RUC equals `own_ruc` → `own_skipped += 1`, None (E-D071);
   `ruc_problem` → `rucs_invalid += 1`, None, no port call;
   cached → cached; `suppliers.lookup_supplier` once per RUC, on its own pooled connection (`conn=None`), never the
   load's transaction: `Existing` → its id; `Found` → `add_supplier` verified
   (short name = the source's name or the legal name, cut to 40 at a word boundary; legal name, estado, condición,
   address, `checked_at = now`; a flagged estado or condición is saved with its mark, R-C7); `NotInPadron` or
   `NoAnswer` → `unverified` with the short name from the source, or the RUC (E-D066); `Unknown` → nothing saved,
   `suppliers_refused += 1`, cached None.
4. `api.py` re-exports `LoadRow`, `LoadFile`, `LoadReport`.
5. Cases (`FakeSunat`, synthetic RUCs): a known RUC → verified with the port's legal name; a RUC the fake lacks →
   unverified with the source's name; the fake unavailable → unverified; the fake refusing it as invalid → nothing
   saved, refused 1; a bad check digit → `rucs_invalid` 1 and no port call; one RUC on three rows → one port call; a
   RUC already in the catalog → no new party, no port call; estado `BAJA DE OFICIO` → saved with the mark; the
   category is added once and found by a second `Loader`; a hidden "Por clasificar" → `LoadError`, nothing added; a
   row with the company's own RUC → `own_skipped` 1, no party, no port call.

Test: `uv run pytest -q tests/integration/test_catalog_load.py`

## Step 7: Loaded products and prices `[worker]`

Files: `src/invoicebot/modules/catalog/load.py`, `src/invoicebot/modules/catalog/prices.py`,
`src/invoicebot/modules/catalog/adding.py`, `src/invoicebot/modules/catalog/products.py`,
`tests/integration/test_catalog_load.py`.

1. `take(row)`: strip the description; empty → the row is dropped; unit `ZZ` → dropped, `lines_ignored += 1`
   (E-D063). The merge key is built from the full description: `ProductRequest` gains `full_text: str | None = None`: `adding.create` normalises `full_text or name`, and the product's first alias keeps that full text (`NewProduct.alias_raw`), because candidates are rebuilt from alias text. Over 80 characters → the display name is cut at the last space at
   or before 80, else at 80, and `names_cut += 1` (E-D064). The category is the source's own or the load's.
2. The product: `adding.create` with `ProductRequest(name, load category, purchase unit by the E-D063 map, export unit
None, factor 1, source "first_load", party_id = the supplier or None)`, `Matching(first_load=True)` and the run's
   `CandidatePool`; a `new` answer adds `products_new += 1`.
3. `has_price(conn, price: NewPrice) -> bool`: a row with source `first_load` for the product's family
   (`products.family_ids`), the same party, amount, currency, unit, date and `includes_igv`. The amount is rounded to
   4 places (`quantize(Decimal("0.0001"))`) before `has_price` and `add_price` (E-D065).
4. The price, when the row has a supplier, an amount above 0, a currency in PEN, USD, EUR and a date: unless
   `has_price`, `prices.add_price` with source `first_load`, `source_ref = f"{file_ref}#{line}"`, the row's
   `includes_igv`, unit by E-D063 (`kg`, `l` included); `prices_new += 1`. A missing piece → `prices_skipped += 1`.
   `first_date` and `last_date` follow the stored prices.
5. Cases: one description from two suppliers → one product, two prices; `Aceite Primor 1L` and `ACEITE PRIMOR 1 LT`
   → one product; two alias-grade names → two products and one `first_load` doubt; a 95-character description → a
   name of at most 80 ending at a word boundary, `names_cut` 1; `NIU` → purchase unit `unidad`; `KGM` → no purchase
   unit, price unit `kg`; an amount without a supplier → a product, no price; currency `GBP` → no price; the same row
   twice → one price; the same invoice line under another `file_ref` → one price; after a person merges the loaded
   product, loading the row again → no new price; a 6-decimal amount twice → one price; two 90-character descriptions
   differing only in a trailing `1L`/`5L` beyond 80 characters → two products; a `ZZ` line → no product,
   `lines_ignored` 1.

Test: `uv run pytest -q tests/integration/test_catalog_load.py`

## Step 8: Dry run, one transaction per file, a second run adds nothing `[worker:high: reasoning: a failed file's rollback must also drop the products and suppliers it added from the candidate pool and the RUC cache, and dry-run nests per-file transactions as savepoints inside one forced rollback; the spec cannot hold those invariants]`

Files: `src/invoicebot/modules/catalog/load.py`, `src/invoicebot/modules/catalog/api.py`,
`tests/integration/test_catalog_load.py`.

1. `api.first_load(conn, port, files: AsyncIterable[LoadFile], context: LoadContext, *, dry_run) -> LoadReport`, with `LoadContext(settings, dictionary, actor, now, own_ruc)` (lint caps arguments at 6), on a connection with no open transaction (E-D069), under `pg_advisory_lock` for the whole run (a second
   run waits or refuses; released at the end, also on error). The port's lookups use their own pooled connection. Dry run: everything inside
   `conn.transaction(force_rollback=True)`; real run: the category and the pool in a first transaction, then one
   transaction per file. Inside the dry run each file is a savepoint.
2. A `LoadFile` with a `problem` → `files_skipped` gets (name, problem). An exception while taking a file's rows
   (`ValueError`, `LookupError`, `psycopg.DataError`, `psycopg.IntegrityError`) rolls that file back, records (name,
   the error's class name), reloads the `CandidatePool` (valid for the run, reloaded after a failed file) and clears the RUC cache entries added during that file; the
   next file goes on. Any other exception propagates.
3. `doubts_new` counts what `add_doubts` adds in this run, not a before/after difference. A `LoadFile` with
   `ignored` → `files_ignored += 1`, not skipped.
4. One INFO log line with the counts at the end; no name, RUC, file name or amount in any log line.
5. Cases: a dry run leaves every `catalog_` table and `k_audit` count unchanged and returns the same report as the
   real run that follows; a second real run on the same files → `suppliers_new`, `products_new`, `prices_new`,
   `doubts_new` all 0 and no table count changes; a file whose second row raises `ValueError` (monkeypatched) → none
   of its rows stored, it is named in `files_skipped`, the next file loads, and a description added only by the failed
   file creates a new product in the next file (the pool was reloaded); a `LoadFile` with a problem is counted, not
   fatal; the log line holds counts only; two concurrent runs never interleave (the second waits for the lock); a lookup
   does not run in the load's transaction.

Test: `uv run pytest -q tests/integration/test_catalog_load.py`

## Step 9: CA-030 and CA-031 in the catalog `[inline: user-facing copy]`

Files: `specs/erp/mvp2a/spec.md`, `src/invoicebot/modules/catalog/texts_es.py`, `tests/unit/test_catalog_texts.py`.

1. Spec §4 gains CA-031: `Carga inicial de tu Drive:\n· {suppliers} proveedores, {unverified} sin verificar en
SUNAT\n· {products} productos con {names} nombres\n· {prices} precios de la carga\n· {doubts} dudas abiertas`.
2. `CATALOG` gains CA-030 exactly as its spec row and CA-031; labels `LOAD_REVIEW = "Revisar dudas"` and
   `LOAD_SUMMARY = "Ver resumen"` (the existing `LATER` is "Más tarde").
3. `test_catalog_texts.py`: the `E3B_ID` exclusion goes; CA-030 is checked like every other row.
4. Cases: every spec row equals its entry; every button label fits a channel button (20 characters).

Test: `uv run pytest -q tests/unit/test_catalog_texts.py`

## Step 10: The report message and "Ver resumen" `[worker]`

Files: `src/invoicebot/modules/catalog/api.py`, `src/invoicebot/modules/catalog/load.py`,
`src/invoicebot/modules/catalog/screens_home.py`, `tests/integration/test_catalog_load_report_channels.py` (new).

1. `api.report_message(report) -> tuple[str, tuple[Button, ...]]`: CA-030 under the catalog heading
   (`kernel.context.heading`), `{period}` as `MM/YYYY – MM/YYYY` from `first_date` and `last_date` (`—` when none),
   `{descriptions}` the rows taken, `{skipped}` the skipped files. Buttons (R-C24): "Revisar dudas" → the doubt
   review's start press, "Ver resumen" → `cat_loadsum`, "Más tarde" → the doubt review's `later` press (with no review
   on it opens the home, R-C15).
2. `load.summary(conn)`: suppliers and products whose `created_by` is the load's actor `catalog-load`, the unverified
   among those suppliers, aliases and prices with source `first_load`, open doubts.
3. Screen `loadsum` (needs `doubts`, like the review): CA-031 from `summary`, with "Revisar dudas" and "Más tarde".
4. Cases on Telegram and WhatsApp payloads: the message's three buttons; "Ver resumen" shows CA-031 with the
   synthetic counts; "Revisar dudas" asks the first doubt; "Más tarde" opens the home; a person without `doubts`
   pressing "Ver resumen" gets the usual refusal; with no doubts the review says so as today.

Test: `uv run pytest -q tests/integration/test_catalog_load_report_channels.py`

## Step 11: Read-only Drive reader `[worker]`

Files: `src/invoicebot/catalog_load/__init__.py` (new), `src/invoicebot/catalog_load/drive.py` (new),
`docs/architecture.md`, `tests/unit/test_catalog_load_drive.py` (new).

1. `DriveReader(http, tokens: TokenSource, timeout_s, account)`: `children(folder_id)` lists `id`, `name`,
   `mimeType`, `size` with `q="'<id>' in parents and trashed=false"`, `supportsAllDrives` and
   `includeItemsFromAllDrives`, following `nextPageToken`; `resolve(root_id, path) -> str | None` walks the path's
   names; `walk(folder_id)` yields files depth-first, sorted by name, at most 8 levels; `download(file_id, max_bytes)`
   (`alt=media`, streamed, 20 MiB cap → `TooLarge`); `export_xlsx(file_id, max_bytes)` for a Google Sheet.
2. An id is checked against `^[A-Za-z0-9_-]{10,200}$` before it goes into a query or a path. Only GET requests. A 429 or 5xx is retried up to 3 times with backoff (`queue/retry.py`'s policy) before it raises.
   Errors through `sinks.google_api.raise_google_error`: status only, never a URL, name or body.
3. `docs/architecture.md`: a `catalog_load` node in the component diagram, linked to `modules` (through
   `catalog.api`), `sinks` and `cli`.
4. Cases (`httpx.MockTransport`): two pages joined; a nested path resolved; a missing name → None; a bad id refused
   with no request; 403 → `GoogleError(403)` with no name in its text; a download over the cap → `TooLarge`; the
   export asks for the xlsx mime type; every request is a GET with the bearer token.

Test: `uv run pytest -q tests/unit/test_catalog_load_drive.py tests/unit/test_docs.py`

## Step 12: Invoice XML lines `[worker]`

Files: `src/invoicebot/catalog_load/invoice_xml.py` (new), `src/invoicebot/extract/ubl.py`,
`tests/unit/test_catalog_load_invoice_xml.py` (new), `tests/unit/test_extract_ubl.py`.

1. `extract/ubl.py`: `parse_root` is a public alias of `_parse_root` (same hardening); no caller changes.
2. `invoice_rows(data, *, source, file_ref, file_name) -> tuple[LoadRow, ...]`: only an `Invoice` root (a
   `CreditNote`, `DebitNote` or a CDR `ApplicationResponse` → `NotAnInvoice`, which the walk counts as ignored, E-D073); supplier = `AccountingSupplierParty` RUC (`schemeID` 6) and
   `RegistrationName`; date = `IssueDate`; currency = `DocumentCurrencyCode`; per `InvoiceLine`: description =
   `Item/Description` texts joined by a space, `unit_code` = `InvoicedQuantity/@unitCode`, amount =
   `Price/PriceAmount` (without IGV), `includes_igv` False, `line` = its position. `XmlRejected` propagates with its
   reason.
3. Cases (a synthetic UBL 2.1 built in the test): two lines → two rows with every field; a credit note →
   `NotAnInvoice`; an entity-expansion document → rejected, nothing expanded; a line without `PriceAmount` → amount
   None; a two-part description joined; a backslash namespace declaration still parses; the existing UBL tests pass.

Test: `uv run pytest -q tests/unit/test_catalog_load_invoice_xml.py tests/unit/test_extract_ubl.py`

## Step 13: xlsx cell values `[worker]`

Files: `src/invoicebot/catalog_load/xlsx.py` (new), `src/invoicebot/sinks/xlsx_patch.py`,
`tests/unit/test_catalog_load_xlsx.py` (new), `tests/unit/test_sinks_xlsx_patch.py`.

1. `xlsx_patch.py`: `read_package` is a public alias of `_read_package` (same caps); no caller changes.
2. `first_sheet(data) -> list[list[str]]`: the workbook's first sheet through its relationship; shared strings,
   inline strings, numbers as stored, booleans; a cell reference places its value in its column (gaps are `""`);
   dates stay serial numbers (Step 14 converts them). More than 50,000 rows or 200 columns → `TooBig`.
3. Cases (`tests/xlsx_factory.py`): shared and inline strings; a gap column; `1234.5` → `"1234.5"`; a second sheet
   ignored; a zip bomb refused by the package caps; 50,001 rows → `TooBig`; the existing patch tests pass.

Test: `uv run pytest -q tests/unit/test_catalog_load_xlsx.py tests/unit/test_sinks_xlsx_patch.py`

## Step 14: Sheet rows by column map `[worker]`

Files: `src/invoicebot/catalog_load/sheet_rows.py` (new), `tests/unit/test_catalog_load_sheet_rows.py` (new).

1. `sheet_rows(table, source: LoadSource, *, file_ref, file_name) -> tuple[LoadRow, ...]`: the header row is the first
   of the first 10 rows that holds every mapped header (trimmed, case- and accent-insensitive); none →
   `MissingColumns(names)`.
2. Values: an amount's last `,` or `.` followed by one or two digits is the decimal mark, other separators and a
   currency sign are dropped (`1.234,50`, `1,234.50`, `S/ 12.30`, `1234.5`); empty → None. A date is `dd/mm/yyyy`,
   `yyyy-mm-dd` or an Excel serial number. Currency `S/`, `PEN`, `SOLES` → PEN; `US$`, `$`, `USD`, `DOLARES` → USD;
   `EUR`, `€` → EUR; anything else → None. The RUC keeps its digits. An empty description drops the row.
   `includes_igv` and the default currency come from the source.
3. Cases: each amount format; each date format; serial `45292` → 2024-01-01; a header on row 3; no description
   header → `MissingColumns`; an empty description dropped; no currency column → the source's currency; `line` is the
   sheet row number.

Test: `uv run pytest -q tests/unit/test_catalog_load_sheet_rows.py`

## Step 15: Mailbox invoice XMLs `[worker]`

Files: `src/invoicebot/catalog_load/mailbox.py` (new), `tests/unit/test_catalog_load_mailbox.py` (new).

1. `mail_files(http, tokens, timeout_s, account, query, limit) -> AsyncIterator[LoadFile]`: Gmail
   `users/me/messages?q=<query>` with `pageToken` paging, at most `limit` messages; per message
   `fetchers.gmail.GmailMailbox.attachments` and `download`; an `.xml` attachment, or the `.xml` members of a `.zip`
   (checked with `channels.media_limits.check_zip`), → `invoice_rows` with source `correo`, `file_ref =
"<message id>/<attachment name>"`, `file_name` the attachment name (E-D067). A reader error → a `LoadFile` with
   the error's class name as its problem; `NotAnInvoice` → a `LoadFile` with `ignored`. When the query holds more
   messages than `limit`, the cut is reported (a final `LoadFile` problem-free marker is not needed: the printout in
   Step 18 says "limit reached").
2. The query and the message ids never reach a log line.
3. Cases: two pages cut at `limit` 3 → three messages read; an XML attachment → rows; a zip holding an XML → rows; a
   PDF only → no file; a bad XML → one `LoadFile` with a problem; 403 → `GoogleError` with the status only.

Test: `uv run pytest -q tests/unit/test_catalog_load_mailbox.py`

## Step 16: The source walk `[worker]`

Files: `src/invoicebot/catalog_load/sources.py` (new), `tests/unit/test_catalog_load_sources.py` (new).

1. `drive_files(reader, root_id, sources) -> AsyncIterator[LoadFile]`: per source, `resolve` its path (missing → one
   `LoadFile` with problem `carpeta no encontrada`), then `walk`. `invoice_xml`: `.xml` files and the `.xml` members
   of `.zip` files. `sheet`: a Google Sheet (`export_xlsx`), `.xlsx`, `.csv` (`utf-8-sig`, `,` or `;` sniffed). Any
   other file in a source → problem `formato no leído`; a `NotAnInvoice` file or a notes sheet → `ignored`. A reader error on a file → that file's problem is the error's
   class name, and the walk goes on. A 401 or 403 on the root → raised: nothing can be read.
2. Files come in path, then name order, so two runs read the same order.
3. Cases (a fake reader tree): an XML → rows; a zip → rows; a Google Sheet and a csv → rows; a PDF in a sheet source
   → skipped and named; a missing folder → one problem; one file raising → its problem, the next file read; root 403
   → raises.

Test: `uv run pytest -q tests/unit/test_catalog_load_sources.py`

## Step 17: Read scopes for the load account `[worker]`

Files: `src/invoicebot/auth/providers.py`, `src/invoicebot/cli.py`, `tests/unit/test_cli.py`,
`tests/unit/test_auth_google_oauth.py`.

1. `DRIVE_READ_SCOPE = "https://www.googleapis.com/auth/drive.readonly"`. `google_scopes_for(cfg, account, *,
catalog_load=False)`: with `catalog_load` it adds `DRIVE_READ_SCOPE` and `GMAIL_READ_SCOPE` to the account's
   scopes, and an account no flow names gets just those.
2. `invoicebot auth-google --account <name> --catalog-load` signs in with those scopes; its success line names them
   and says that a later `auth-google` without the flag drops them.
3. Cases: with the flag the scopes hold `drive.readonly` and `gmail.readonly`; without it they are as today; an
   account no flow names is accepted with the flag and refused without it as today; the help lists the flag.

Test: `uv run pytest -q tests/unit/test_cli.py tests/unit/test_auth_google_oauth.py`

## Step 18: The `catalog-load` command `[worker]`

Files: `src/invoicebot/cli.py`, `.importlinter`, `README.md`, `tests/integration/test_cli_catalog_load.py` (new).

1. `invoicebot catalog-load --drive <root id> [--dry-run]`: reads the config and `CatalogSettings.from_erp`; refuses
   (exit 2, `parser.error`) when `load.account` or `load.sources` is empty; opens the pool; builds the port with
   `sunat.factory.build_port` (as at startup); a token source for `load.account` with the read scopes; the
   `DriveReader`; the mailbox when `mail_query` is set; runs `api.first_load` with actor `catalog-load`.
2. Prints the counts, then each skipped file as `<name>: <reason>`, and on a dry run `simulación: no se guardó nada`.
   These lines go to the terminal only, never to the log.
3. After a real run, queues `api.report_message` to the owner in its own transaction with
   `pipeline.outgoing.queue_message` to `Addressee(recipient_channel(owner), owner)`, as `kernel/daily.py` does. A
   dry run queues nothing. Exit 1 when the root cannot be read; nothing is written then.
4. `.importlinter`: contract "The load package reaches the catalog through its api only": `invoicebot.catalog_load`
   may not import `invoicebot.modules`, except `invoicebot.catalog_load.** -> invoicebot.modules.catalog.api`; and `invoicebot.catalog_load` joins the
   forbidden list of the `modules-import-seams-only` contract (modules never import it).
   `README.md` lists `invoicebot catalog-load`.
5. Cases (a fake reader through a factory seam, `FakeSunat`, the test database): a dry run prints the counts and
   writes nothing, no outbox row; a real run → the counts and one outbox row CA-030 with three buttons; a second real
   run → zero new counts; no `load.account` → exit 2 with its message; root 403 → exit 1, nothing written; the
   README test and the import contracts pass.

Test: `uv run pytest -q tests/integration/test_cli_catalog_load.py tests/unit/test_docs.py && uv run lint-imports`

## Step 19: Matching speed on a loaded catalog `[worker]`

Files: `scripts/catalog_match_timing.py` (new), `src/invoicebot/modules/catalog/adding.py`,
`tests/integration/test_catalog_products.py`, `docs/plan-erp-catalog-load.md` (§ Timing).

1. The script builds a synthetic catalog of 5,000 products (generated names, never real) in the
   `TEST_DATABASE_URL` database, times 20 typed `create` calls without a pool, and prints the median and the 95th
   percentile. Record them in § Timing.
2. When the median is over 200 ms: `find` runs `normalize` and `match` through `asyncio.to_thread` (the candidates
   read stays on the loop). Under 200 ms: no code change; § Timing is the record (part 4's deferred item).
3. Cases: the script runs on a 200-product catalog as a smoke test; when moved, the threaded `find` returns the same
   `Match` as before.

Test: `uv run pytest -q tests/integration/test_catalog_products.py`

## Step 20: Rehearsal on the real Drive, and the runbook `[inline: real data]`

Files: `docs/runbook.md`, `docs/plan-erp-catalog-load.md` (§ Rehearsal).

1. Needs the owner's consent on this machine first: `invoicebot auth-google --account <load account>
--catalog-load`. Without a read-scoped token, stop and ask.
2. A local rehearsal database `erp_catalog_load_rehearsal` (never the live one), migrated to head; a rehearsal
   `erp.yaml` in the scratch folder with the `load` section from Step 1; the fake SUNAT port unless a local padrón
   with addresses is loaded.
3. Run `--dry-run`, then the load, then the load again. The dry run's counts equal the load's; the second load's new
   counts are all 0. Time each run. The owner does the spot-check of products and doubts
   in `psql`; this session never reads real rows.
4. Record in § Rehearsal: counts, run times, skipped files by reason kind. No file names, RUCs, names, descriptions
   or amounts. Never commit or log real data. Drop the rehearsal database and empty the scratch folder at the end.
5. `docs/runbook.md`, section "Catálogo: primera carga": the server prerequisites (`sunat.port: mk_sunat`, the
   `perunio_api_key` secret, one padrón refresh with addresses, the `--catalog-load` consent, the live
   `modules.catalog.load` section; never load before the port works, E-D072; keep the load out of the padrón refresh
   window), the pre-prod gate of `docs/plan-erp-catalog-3.md`, then dry run, load, a second
   run that must add nothing, CA-030 in the chat, what to do with skipped files, and that a later `auth-google`
   without the flag drops the read scopes.
6. Cases: the runbook links resolve; § Rehearsal holds no real value.
7. Added after the first rehearsal (E-D076, owner 2026-12-07), inline: `LoadSettings.service_rucs` and
   `ignored_rucs` (11-digit RUCs, none in both) in `settings.py`, applied in `load.py` `load_row` before the `ZZ`
   check; `config/erp.example.yaml`, the runbook section and the spec say so. Tests: a service RUC saves the supplier
   and no product or price; an ignored RUC saves nothing; a repeat adds nothing; a bad RUC or one in both lists is
   refused. Then run the rehearsal again; this session may run read-only queries on the rehearsal database (owner).
   Test: `uv run pytest -q tests/integration/test_catalog_load.py tests/unit/test_catalog_settings_ruc.py`

Test: `uv run pytest -q tests/unit/test_docs.py`
