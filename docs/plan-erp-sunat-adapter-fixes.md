# Plan: ERP phase E2a fixes · PR #111 review findings

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp1/spec.md`. Earlier plan: `docs/plan-erp-sunat-adapter.md` (finished).
Written by the coordinator from the independent Opus review (`py-code-reviewer` and `py-security-auditor`) of PR #111
(merged as `656a8e0`, 2026-12-01). No blocker and no critical, high or medium finding; these fixes harden what merged.
They land before the adapter spends real credits (`sunat.port: mk_sunat` on a live server).

Deferred by the coordinator (not in this plan): `padron.py:97-121` where a `\|` inside the razón social shifts the
estado and condición fields (older than the adapter, "as today"); a runbook line for a kept paid file that fails
validation (the catalog lane's concern is not touched here).

Lane setup: the `sunat` lane (worktree `~/WorkspaceMaku/Development/invoice-bot-wt/sunat`,
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_sunat_test`), on branch
`erp/sunat-hardening` from `main` at `61236ec` (created by the coordinator, no upstream until the first push).
Run it with `lane.sh sunat-hardening`, which sends `/next docs/plan-erp-sunat-adapter-fixes.md`. Never touch the live
bot, its database, its secrets or a deploy script. No test reaches the network.

Finish: the usual finish (review, full suite, `Plan-Done` commit, push, pull request "ERP E2a fixes: PR #111 review
findings", merge on `pr-ready` 0). No roadmap edit. Stop after the merge.

## Step 1: Invoice bytes never reach a log `[worker]`

Finding (low): `DocFile.content` in the port has no `repr=False`, so a `%r` of a `SunatPortError` (it carries
`paid_files`), of `Fetched` or of a `DocFile` would put whole invoice PDFs and XMLs in a log.

Files: `src/invoicebot/sunat/port.py`, `tests/unit/test_sunat_port.py`.

1. `DocFile.content` becomes `field(repr=False)`, as `mk_sunat.DocFile` already does.
2. Cases: `repr(DocFile(..., content=b"SECRET"))` does not contain `SECRET`; `repr()` of a `Fetched` and of a
   `SunatPortError` holding that file does not contain it either.

Test: `uv run pytest -q tests/unit/test_sunat_port.py`

## Step 2: Paid files are delivered when the failure cannot be retried `[worker:high: reasoning: every failure path between the port call and the commit must keep and deliver what was paid for]`

Finding (should-fix, money): in `fetchers/perunio.py` (about lines 82-85) any `SunatPortError` returns
`_failure(...)` with no files. That drops `err.paid_files` and the files already loaded from `perunio-paid`. Example:
kinds `{pdf, xml}`, the pdf downloads, the xml returns `SunatNotFound`, `SunatNotDownloadable`, `SunatBlocked` or a
timeout with `may_have_billed`: the paid pdf is left on disk, never delivered, though `required_docs=("pdf",)` would
have been satisfied.

Files: `src/invoicebot/fetchers/perunio.py`, `tests/unit/test_fetchers_perunio.py`.

1. On a `SunatPortError` that cannot be retried, when `files + err.paid_files` is not empty: keep them (the existing
   keep step), `_store(...)` them and return OK. `pipeline/fetch._with_required_docs` then decides between OK and
   `MISSING_DOCS`. The retryable case still returns `TIMEOUT` and keeps the files for the next run.
2. A paid file that cannot be kept still becomes `MISSING_DOCS` (never a retry that pays again).
3. Cases (all with a fake port):
   - pdf paid, xml `SunatNotFound`, required `("pdf",)` → OK with the pdf;
   - pdf paid, xml `SunatNotDownloadable`, required `("pdf","xml")` → the pdf is kept and delivered, and the pipeline
     answers `MISSING_DOCS` for the xml only;
   - pdf paid, xml `SunatBlocked("changed")` → pdf delivered;
   - pdf paid, xml times out with `may_have_billed=True` → `TIMEOUT`, the pdf kept, the next run asks for the xml only;
   - nothing paid and `SunatNotFound` → unchanged (`NOT_FOUND`, no files).

Test: `uv run pytest -q tests/unit/test_fetchers_perunio.py tests/unit/test_fetchers_chain.py`

## Step 3: Files are kept before credits are recorded `[worker]`

Finding (should-fix, money): `RecordingPort.fetch_document` waits for `pool.connection()` to record credits before the
fetcher keeps the files. The pool has `max_size=5` and psycopg_pool's default wait is 30 s; a shutdown, cancellation or
lost lease during that wait drops a paid download and the retry pays again.

Files: `src/invoicebot/sunat/credits.py`, `src/invoicebot/fetchers/perunio.py`, `tests/unit/test_sunat_credits.py`.

1. The files are kept first, then the credits are recorded. Either the fetcher keeps before the recording runs, or
   `RecordingPort` records after returning to the fetcher; pick the smaller change and say which in the commit.
2. `_record` takes its connection with a short timeout (`pool.connection(timeout=5)`) and a timeout only logs (type
   only, no RUC) and skips the record.
3. Cases: with the pool exhausted, `fetch_document` still returns the files and the fetcher has kept them; a record
   that times out does not raise.

Test: `uv run pytest -q tests/unit/test_sunat_credits.py tests/unit/test_fetchers_perunio.py`

## Step 4: The adapter maps every library error and every padrón failure `[worker]`

Findings: (should-fix) in `mk_adapter.py` (lines 166-170) a `mk_sunat.SunatError` subclass missing from `_ERRORS`, and
any non-`SunatError` from the library (a pydantic `ValidationError`, a `ValueError`), leaves the adapter unconverted.
The fetcher catches only `SunatPortError`, so the job queue retries and Perunio is paid again. (Low) `lookup_ruc`
converts only `_PadronNotLoaded` and `SunatError`; a `ValueError` (malformed load time, a library `ValueError`) or a
`psycopg.Error` (a lookup waiting on `DROP TABLE padron` during `swap_staging`) crashes the chat handler and ends the
whole daily supplier recheck.

Files: `src/invoicebot/sunat/mk_adapter.py`, `tests/unit/test_sunat_mk_adapter.py`, `tests/integration/test_sunat_mk_lookup.py`.

1. `fetch_document`: an unknown `SunatError` becomes `SunatBlocked("changed", **_billing(err))` and one log line with
   the error type only. A non-`SunatError` exception becomes the same.
2. `lookup_ruc`: `ValueError` and `psycopg.Error` from the padrón path become `SunatUnavailable(None)` with a log line
   (type only, no RUC).
3. Cases: an unmapped `SunatError` subclass carrying paid files → `SunatBlocked("changed")` with those files and
   `may_have_billed` kept; a `ValueError` from `fetch_document` → `SunatBlocked("changed")`; a stored load time that
   is not ISO → `SunatUnavailable`; a `psycopg.errors.UndefinedTable` during the lookup → `SunatUnavailable`; the
   daily recheck keeps going after one such lookup.

Test: `uv run pytest -q tests/unit/test_sunat_mk_adapter.py tests/integration/test_sunat_mk_lookup.py`

## Step 5: A chat lookup does not need a second pool connection `[worker]`

Finding (low): the chat lookup holds `ctx.conn` and `PadronTables.buscar` borrows a second connection from a pool of
`max_size=5`. Five concurrent lookups, or fewer while fetch jobs hold connections, exhaust the pool; each lookup then
waits its whole timeout and answers "SUNAT no responde".

Files: `src/invoicebot/sunat/mk_adapter.py`, `src/invoicebot/store/padron.py`, `tests/integration/test_store_padron.py`.

1. The padrón read (a primary-key `SELECT`, no isolation needed) can run on the caller's connection: `lookup_ruc`
   accepts an optional connection and builds a per-call `PadronTables` on it; without one it behaves as today.
2. Cases: a lookup given a connection opens no pool connection (a pool of size 1 held by the caller does not time
   out); a lookup without a connection works as before.

Test: `uv run pytest -q tests/integration/test_store_padron.py tests/integration/test_sunat_mk_lookup.py`

## Step 6: Kept paid files are read safely `[worker]`

Findings (low): `_read_regular` checks `is_file()` and `is_symlink()` and then `read_bytes()`, which follows symlinks;
reloaded files have no size cap; `paid_dir.mkdir(mode=0o700, parents=True)` creates the middle `perunio-paid/` folder
with the umask default; the folder is not fsynced after `part.replace(...)`, so a power loss can lose the rename and a
later run pays again; the `.part` cleanup branch and the read-error skips are untested.

Files: `src/invoicebot/fetchers/perunio.py`, `tests/unit/test_fetchers_perunio.py`.

1. Read with `os.open(path, O_RDONLY | O_NOFOLLOW)`, cap the read at the library's 10 MB limit (a larger file is
   skipped like an unreadable one).
2. `chmod(DIRECTORY_MODE)` the `perunio-paid` folder after creating it.
3. fsync the key folder after each rename.
4. Cases: a symlink in place of a kept file is skipped; a kept file over the cap is skipped; the middle folder is
   `0o700`; a read error in `_load_paid` is skipped and the file is asked for again; a leftover `.part` is removed and
   never delivered.

Test: `uv run pytest -q tests/unit/test_fetchers_perunio.py`

## Step 7: The padrón refresh survives a migration mid-run `[worker]`

Finding (low): an old-image refresh runs `CREATE TABLE padron_staging (LIKE padron ...)` before migration 0027 and
swaps after it. The swapped-in table has no address columns while alembic says 0027, so `ENTRY_SQL` and every
new-image import fail (`LIKE padron` copies a table without the 11 columns).

Files: `src/invoicebot/store/padron.py`, `tests/integration/test_import_padron.py`, `docs/runbook.md`.

1. `load_staging` also runs `ALTER TABLE padron_staging ADD COLUMN IF NOT EXISTS ...` for the eleven address columns
   with the migration's defaults.
2. Runbook: one line, "do not deploy during a padrón refresh".
3. Case: a staging table created without the address columns (as the old image does) is repaired by `load_staging`
   and the swap leaves a `padron` that `ENTRY_SQL` reads.

Test: `uv run pytest -q tests/integration/test_import_padron.py`

## Step 8: The library is pinned by commit, and the uncovered branches get tests `[worker]`

Findings: (info) `pyproject.toml` pins `mk-sunat-api` by the movable tag `v0.2.0`; `uv.lock` holds commit `79bc719`.
(low) no test reaches the `SunatInvalid` branch of the daily recheck (`modules/catalog/suppliers.py:161`) or
`SunatInvalid` → `Unknown()` (line 111); (nit) the name `test_fetch_kept_cdr_is_not_asked_for_again_but_only_asked_kinds_count`
says the opposite of what it asserts.

Files: `pyproject.toml`, `uv.lock`, `tests/integration/test_catalog_suppliers.py`, `tests/unit/test_fetchers_perunio.py`.

1. `rev` becomes the full commit sha of `79bc719`; `uv lock` leaves the resolved commit unchanged (check the diff of
   `uv.lock` is only the recorded `rev` text, if any).
2. Add the two supplier cases; rename the test to say what it asserts.

Test: `uv run pytest -q tests/integration/test_catalog_suppliers.py tests/unit/test_fetchers_perunio.py`
