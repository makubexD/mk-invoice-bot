# Plan: ERP phase E2a · erp-sunat-adapter

Roadmap: `docs/plan-erp.md`. Specs: `specs/erp/mvp1/spec.md` (R-S1, R-S2, R-S4, R-S5, R-S16, E-D055–E-D057) and
`specs/erp/mvp2a/spec.md` (R-C6, R-C21, E-D022, E-D059, E-D060, text CA-241), both already updated. Contract: `mk-sunat-api`
`docs/contract-erp.md` §2–§7 at tag `v0.2.0` (pushed, 2026-12-01). The port's shapes and errors, `RecordingPort` and
`build_port` are in `docs/plan-erp-sunat-port.md`; the retry fixes of PR #103 in `docs/plan-erp-sunat-port-fixes.md`.

Lane setup:

- The `sunat` lane: worktree `~/WorkspaceMaku/Development/invoice-bot-wt/sunat`, a new branch `erp/sunat-adapter` from
  the updated `main`. Run it with the path: `/next docs/plan-erp-sunat-adapter.md`.
- In that shell: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_sunat_test`.
- Never touch the live bot, its database, its secrets or a deploy script. No test reaches the network.
- Part 3 of the catalog (PR #108) is merged; the catalog steps below were checked against it on 2026-12-01.
- Core-file exceptions, named by the coordinator: `config/models.py` (Step 7, one key) and `pipeline/fetch.py`
  (Step 11, one line). `feat/t3-fixes` also edits `pipeline/fetch.py`: rebase before Step 11 if it merged. Capture's
  padrón files (`padron.py`, `store/padron.py`) change for R-S16.
- Migrations: this plan owns revision `0027` (`0027_padron_address`, down revision `0026`, which is `0026_catalog_area`
  on `main`). The expenses plan owns `0028` and chains on `0027`. Alembic's chain is linear (each file names its
  `down_revision`; `test_migrations_single_head` fails on two heads), so the order is fixed: **Step 1 is merged on its
  own pull request** ("ERP E2a: padrón address columns") as soon as it passes, before Step 2, the way
  E2a's port-and-fake step was; the lane then continues on a branch from the updated `main`. The expenses lane starts
  its Step 1 only once `0027` is on `main`.
- Synthetic RUCs only, from `tests/synthetic_rucs.txt` (`scripts/check_fixtures.py` refuses any other RUC with a valid
  check digit). The library checks the check digit, so a RUC it must accept is one of `20000000001`, `20000000010`,
  `20000000028`, `20000000036`, `20000000044`, `20000000079`, `20999999990`; `20000000002` is the invalid one.

Not in this plan:

- Moving the RUC import to the library's `leer_padron_ruc`: its own later change (E-D056).
- `build_port` runs with the ERP off: kept, since capture's `perunio` fetcher uses the port too (R-S5).
- A call cancelled from outside (shutdown) loses the `paid_files` of a partial download (E-D055, contract §3).
- The padrón's anexo file and any anexo table (E-D059, owner 2026-12-01): nothing in the ERP reads per-RUC anexo rows.
  Supplier anexos are not saved, the company's own come from `modules.catalog.company_anexos` in the live config, and
  E6's loading places use the codes stored on branches. So the adapter's `PadronMatch` has `locales=()` and its
  `Taxpayer.establishments` is always `()`. The port's `Establishment` type and the fake stay as they are; catalog
  part 4 (`docs/plan-erp-catalog-4.md`) builds the config list and the new picker, which removes the only reader of
  `establishments`.
- The branch anexo picker. Until catalog part 4 merges, the existing picker (`screens_contacts._ask_anexo`, which calls
  `lookup_ruc(company RUC).establishments`) keeps working: with `sunat.port: mk_sunat` the tuple is empty, so adding a
  branch shows no anexo list and saves it without an anexo (an edit keeps its code); with the padrón not loaded yet it
  shows CA-142 (CA-218 for an edit), as when SUNAT is down. With `port: fake` nothing changes.

Finish: the usual finish (review, full suite, `Plan-Done` commit, push, pull request "ERP E2a: the mk_sunat adapter",
merge on `pr-ready` 0). The review runs `py-code-reviewer` and `py-security-auditor` (outbound requests, secrets and
file parsing). No roadmap edit; the coordinator updates it.

## Step 1: Migration: the padrón's address columns `[worker]`

Files: `migrations/versions/0027_padron_address.py` (new: `revision = "0027"`, `down_revision = "0026"`),
`tests/integration/test_schema.py`.

1. Docstring cites R-S16 and says it is expand-only: the previous image's 4-column `COPY` still works, since every new
   column has a default.
2. `upgrade()`: `ALTER TABLE padron ADD COLUMN IF NOT EXISTS <c> text NOT NULL DEFAULT ''` for `ubigeo`, `tipo_via`,
   `nombre_via`, `codigo_zona`, `tipo_zona`, `numero`, `interior`, `lote`, `departamento`, `manzana`, `kilometro`
   (one `ALTER TABLE`). No new table.
3. `downgrade()`: drop the eleven columns (one `ALTER TABLE`, `DROP COLUMN IF EXISTS`).
4. `test_schema.py`: `EXPECTED_TABLES` is unchanged; new `test_padron_has_the_address_columns`: `_columns(db_pool,
   "padron")` holds the eleven names.

Test: `uv run pytest -q tests/integration/test_schema.py tests/unit/test_migrations_single_head.py`

## Step 2: The `mk_sunat` dependency and its import contract `[worker]`

Files: `pyproject.toml`, `uv.lock`, `.importlinter`.

1. With the `py-add-package` skill: `uv add "mk-sunat-api @ git+https://github.com/makubexD/mk-sunat-api@v0.2.0"`.
2. `.importlinter` gains contract `mk-sunat-one-door` (R-S2): type `forbidden`, name "Only the adapter imports
   mk_sunat (R-S2)", source `invoicebot`, forbidden `mk_sunat`, `ignore_imports = invoicebot.sunat.mk_adapter ->
   mk_sunat`, and `unmatched_ignore_imports_alerting = none` until Step 6 adds the module.
3. Cases: `uv run python -c "import mk_sunat; assert mk_sunat.__version__ == '0.2.0'"` succeeds; `uv run lint-imports`
   passes with the new contract listed.

Test: `uv run python -c "import mk_sunat; assert mk_sunat.__version__ == '0.2.0'" && uv run lint-imports`

## Step 3: Port errors carry `may_have_billed` and `paid_files` `[worker]`

Files: `src/invoicebot/sunat/port.py`, `tests/unit/test_sunat_port.py`.

1. `SunatPortError.__init__(self, message: str = "", *, may_have_billed: bool = False, paid_files: tuple[DocFile, ...] =
   ())` calls `super().__init__(message)` and sets both attributes, documented as in contract §4 ("the provider may
   have charged for the request that failed"; "files already downloaded, and charged, earlier in the same call").
2. `SunatUnavailable(retry_after: int | None = None, *, may_have_billed: bool = False, paid_files: tuple[DocFile, ...] =
   ())` and `SunatBlocked(kind, *, may_have_billed: bool = False, paid_files: tuple[DocFile, ...] = ())` pass both to
   the base. Their messages and `retry_after` / `kind` are unchanged.
3. New `class SunatNotDownloadable(SunatPortError)`, between `SunatNotFound` and `SunatUnavailable`, docstring: "The
   key may be right, but the provider cannot give the file (a guía, Perunio `NO_DESCARGABLE`). A sibling of
   `SunatInvalid` on purpose: never ask the person to correct the key (E-D057)."
4. `SunatPort` docstring: every error carries the two fields; every call returns or fails within its deadline, and a
   passed deadline is `SunatUnavailable`. `fetch_document` lists `SunatNotDownloadable` under Raises.
5. Cases:
   - `SunatInvalid("x")` → `may_have_billed is False`, `paid_files == ()`;
   - `SunatUnavailable(30, may_have_billed=True, paid_files=(f,))` with a `DocFile` `f` → `str()` is
     `"SUNAT unavailable (retry after 30s)"`, `retry_after == 30`, `may_have_billed is True`, `paid_files == (f,)`;
   - `SunatUnavailable(None)` still builds, `str()` is `"SUNAT unavailable"`;
   - `SunatBlocked("quota", may_have_billed=True)` → `kind == "quota"`, `may_have_billed is True`;
   - `SunatNotDownloadable("guía")` is a `SunatPortError` and `not isinstance(err, SunatInvalid)`.

Test: `uv run pytest -q tests/unit/test_sunat_port.py && uv run mypy src`

## Step 4: Store: one RUC's padrón entry and its load time `[worker]`

Files: `src/invoicebot/store/padron.py`, `tests/integration/test_store_padron.py`.

1. `ADDRESS_COLUMNS: tuple[str, ...] = ("ubigeo", "tipo_via", "nombre_via", "codigo_zona", "tipo_zona", "numero",
   "interior", "lote", "departamento", "manzana", "kilometro")` (the RUC file's order); `RUC_LOADED_KEY =
   "padron.ruc_loaded_at"` (the `kv` key, R-S16).
2. `@dataclass(frozen=True) class PadronAddress` with those eleven `str` fields, and `@dataclass(frozen=True) class
   PadronEntry` with `row: PadronRow` and `address: PadronAddress`.
3. `async def entry(conn, ruc: str) -> PadronEntry | None`: None, without a query, for a value that is not 11 ASCII
   digits; else the `padron` row with its address columns (None when absent). One query, no commit. `LOOKUP_SQL` and
   `lookup` stay as they are (capture uses them).
4. `async def loaded_at(conn) -> datetime | None`: reads `RUC_LOADED_KEY` (ISO text written by Step 5); None when it
   is missing.
5. Cases (rows inserted with plain SQL, the key with `kv.put(..., ttl=None)`):
   - `20000000001` (`CAJAS EJEMPLO S.A.C.`, `ACTIVO`, `HABIDO`) with `tipo_via='AV.'`, `nombre_via='EJEMPLO'`,
     `numero='120'`, `ubigeo='150101'` → its row and that address;
   - `20000000010` absent → None; `"123"` → None;
   - key `2026-11-30T04:00:00+00:00` → `loaded_at` is that time, timezone-aware; no key → None.
   Each integration test file this step touches has an autouse fixture `empty_padron` (extend the file's existing one;
   add it to a new file) that runs `DELETE FROM padron` and `DELETE FROM kv WHERE key = RUC_LOADED_KEY` before each
   test, since Steps 4, 5 and 7 share `erp_sunat_test`.

Test: `uv run pytest -q tests/integration/test_store_padron.py`

## Step 5: The RUC import keeps the address columns and its load time `[worker]`

Files: `src/invoicebot/padron.py`, `tests/unit/test_padron.py`, `tests/integration/test_import_padron.py`.

1. `parse_line` returns a 15-tuple: RUC, razón social, estado, condición exactly as today, then the eleven address
   values. First strip the line ending (`\r\n` or `\n`), then split, strip each field, and drop the one empty last
   field the trailing `|` leaves; when exactly 15 fields remain, the
   address values are fields 5 to 15 with `-` turned into `""`; otherwise (fewer, or more, as a value holding `\|`
   gives) the eleven are `""`. Still None for under 4 fields or a first field that is not an 11-digit RUC. The module
   docstring no longer says the address columns are ignored.
2. `load_staging` copies `("ruc", "razon_social", "estado", "condicion", *ADDRESS_COLUMNS)`.
3. `swap_staging`, inside its transaction, also stores `RUC_LOADED_KEY` with `now()` read from the database as ISO
   text (as `sunat/credits.py` does), `ttl=None`.
4. Cases:
   - `"20000000001|EMPRESA|ACTIVO|HABIDO|150101|AV.|EJEMPLO|-|-|120|-|-|-|-|-|"` → `("20000000001", "EMPRESA",
     "ACTIVO", "HABIDO", "150101", "AV.", "EJEMPLO", "", "", "120", "", "", "", "", "")`;
   - a 4-column line `"20000000001|EMPRESA|ACTIVO|HABIDO|"` → the four, then eleven `""`;
   - a line with one extra field (`"…|AV.|EJ\|EMPLO|…"`, 16 fields) → the four as today, eleven `""`;
   - the same line ending in `"|\n"` and in `"|\r\n"` → the same tuple;
   - the existing short-line and ten-digit cases still give None; `_VALID_PARSED` in `tests/unit/test_padron.py`
     becomes the 15-tuple (its four values, then eleven `""`, since `_VALID_ROW` has four columns);
   - integration: importing a ZIP with the first line above → `entry(conn, "20000000001").address.nombre_via ==
     "EJEMPLO"` and `kv` holds `RUC_LOADED_KEY`; a refused (shrunk) import leaves the key as it was.
   Each integration test file this step touches has an autouse fixture `empty_padron` (extend the file's existing one;
   add it to a new file) that runs `DELETE FROM padron` and `DELETE FROM kv WHERE key = RUC_LOADED_KEY` before each
   test, since Steps 4, 5 and 7 share `erp_sunat_test`.

Test: `uv run pytest -q tests/unit/test_padron.py tests/integration/test_import_padron.py && uv run mypy src`

## Step 6: The adapter: `fetch_document` and the error mapping `[worker]`

Files: `src/invoicebot/sunat/mk_adapter.py` (new), `tests/unit/test_sunat_mk_adapter.py` (new), `.importlinter`.

1. Module docstring: the one module that imports `mk_sunat` (R-S2). `import mk_sunat` and call
   `mk_sunat.fetch_document` through the module, so tests can monkeypatch it.
2. `ADAPTER = "perunio"`, `SECRETS = frozenset({"perunio_api_key"})`. `class MkSunatPort` with `__init__(self, secrets:
   Secrets, timeout_seconds: float, client: httpx.AsyncClient | None = None)`. It reads `perunio_api_key` at once (a
   missing key raises `SecretMissing` at startup) and keeps `self._fetch_cfg = SunatConfig(providers=("perunio",),
   sol_enabled=False, perunio_api_key=SecretStr(key), timeout_seconds=timeout_seconds)`. It adds no timeout of its own
   around the library (a cancelled call loses `paid_files`).
3. `fetch_document(key, kinds)`: an empty `kinds`, or one outside `FILE_KINDS`, raises `SunatInvalid` before the
   library is called. Then, inside one `try`, it builds `mk_sunat.DocKey` from the port key field by field (the library
   checks the RUC check digit and raises `InvalidKey`) and calls `mk_sunat.fetch_document(self._fetch_cfg, lib_key,
   frozenset(mk_sunat.FileKind(k) for k in kinds), client=self._client)`. It returns the port `Fetched` field by field;
   each `DocFile` maps with `kind=f.kind.value`.
4. `_port_error(err: mk_sunat.SunatError) -> SunatPortError | None`, checked in this order, each built with
   `may_have_billed=err.may_have_billed` and `paid_files` mapped to port `DocFile`s: `NotDownloadable` →
   `SunatNotDownloadable(str(err))` (before `InvalidKey`, its parent); `InvalidKey`, `InvalidRuc` → `SunatInvalid`;
   `NotFound` → `SunatNotFound`; `ProviderUnavailable` → `SunatUnavailable(err.retry_after)`; `QuotaExhausted` →
   `SunatBlocked("quota")`; `AuthFailed` → `SunatBlocked("auth")`; `SourceChanged` → `SunatBlocked("changed")`; any
   other → None. The caller raises the mapped error `from None`, and re-raises the library error when it is None.
5. `.importlinter`: drop `unmatched_ignore_imports_alerting = none` from `mk-sunat-one-door`.
6. Cases (a `Secrets` holding `perunio_api_key`; monkeypatched `mk_sunat.fetch_document` unless said otherwise):
   - a library `Fetched` with one `pdf` `DocFile` → port `Fetched` with one `pdf`, same content and `sha256`,
     `provider == "perunio"`, `credits_left` and `fetched_at` carried;
   - one case per error of item 4 → the mapped port error; `NotDownloadable` gives `SunatNotDownloadable`, which is not
     a `SunatInvalid`; `ProviderUnavailable("x", may_have_billed=True, paid_files=(lib_pdf,), retry_after=30)` →
     `SunatUnavailable` with `retry_after == 30`, `may_have_billed is True`, one port `pdf` in `paid_files`;
     `SourceChanged("x", may_have_billed=True)` → `SunatBlocked("changed")` with `may_have_billed is True`;
   - a `class Other(mk_sunat.SunatError)` raised by the library → propagates as `Other`;
   - kinds `frozenset({"zip"})` and `frozenset()` → `SunatInvalid`, the library not called;
   - real library, port key with RUC `20000000002` → `SunatInvalid`; port key with tipo `"09"` and a `client` whose
     `httpx.MockTransport` fails the test when called → `SunatNotDownloadable`, no request sent;
   - real library with `client=httpx.AsyncClient(transport=httpx.MockTransport(...))` answering 200 with body
     `b"%PDF-1.4 synthetic"` for key `20000000001`, `01`, `F001`, `1`, `recibido` → a `Fetched` whose `pdf` content
     is that body (R-S15: HTTP mocked, no network);
   - a store without `perunio_api_key` → `SecretMissing`;
   - `port._fetch_cfg.providers == ("perunio",)`, `sol_enabled is False`, `timeout_seconds` as given.

Test: `uv run pytest -q tests/unit/test_sunat_mk_adapter.py && uv run lint-imports && uv run mypy src`

## Step 7: The adapter: `lookup_ruc` over the padrón table, with its own deadline `[worker]`

Files: `src/invoicebot/sunat/mk_adapter.py`, `src/invoicebot/config/models.py`,
`tests/integration/test_sunat_mk_adapter.py` (new), `tests/unit/test_sunat_mk_adapter.py`.

1. `config.models.Sunat` gains `lookup_timeout_seconds: float = Field(5, gt=0, le=30)`, commented "R-S1: the deadline
   of a RUC lookup, which a chat message's transaction waits for".
2. `class PadronTables` (a `mk_sunat.PadronSource`, R-S16) with `__init__(self, pool: Pool)` and `async def
   buscar(self, ruc: str) -> mk_sunat.PadronMatch | None`: on its own pool connection (never the caller's transaction)
   it reads `store.padron.loaded_at`; None raises the module-private `_PadronNotLoaded`; else `store.padron.entry`,
   None → None, else `PadronMatch(contribuyente=Contribuyente(ruc=…, razon_social=…, estado=…, condicion=…,
   **dataclasses.asdict(entry.address)), locales=(), descargado_at=loaded)`. Keywords only. `locales` is always empty:
   the anexo file is not loaded, since nothing reads it (E-D059); the library accepts an empty tuple.
3. `MkSunatPort.__init__(self, secrets, timeout_seconds, lookup_timeout_seconds: float, pool: Pool, client=None)` also
   keeps `self._lookup_cfg` (the same config with `timeout_seconds=lookup_timeout_seconds`) and
   `self._source = PadronTables(pool)`. Step 6's unit cases pass the extra arguments.
4. `lookup_ruc(ruc)`: `await mk_sunat.lookup_ruc(self._lookup_cfg, ruc, source=self._source)`; `_PadronNotLoaded` →
   `SunatUnavailable(None)` `from None`; library errors map as in Step 6. The port `Taxpayer` is built field by field,
   `source="padron"`, and `establishments=()` (not mapped from the library's, which are empty too): the port's
   `Establishment` and the fake are unchanged, and catalog part 4 removes the only reader.
5. Integration cases (`lookup_timeout_seconds=5`; Step 4's row for `20000000001`, its `padron` row being
   `CAJAS EJEMPLO S.A.C.`, `ACTIVO`, `HABIDO`; RUC key `2026-11-30T04:00:00+00:00`):
   - `20000000001` → `Taxpayer("20000000001", "CAJAS EJEMPLO S.A.C.", "ACTIVO", "HABIDO", "AV. EJEMPLO NRO. 120",
     (), "padron", datetime(2026, 11, 30, 4, tzinfo=UTC))`;
   - `20000000010` (no row) → `SunatNotFound`; `20000000002` → `SunatInvalid`;
   - the row stored but no RUC key → `SunatUnavailable`, `may_have_billed is False`.
   Each integration test file this step touches has an autouse fixture `empty_padron` (extend the file's existing one;
   add it to a new file) that runs `DELETE FROM padron` and `DELETE FROM kv WHERE key = RUC_LOADED_KEY` before each
   test, since Steps 4, 5 and 7 share `erp_sunat_test`.
6. Unit case: `PadronTables.buscar` monkeypatched to `await asyncio.sleep(1)`, `lookup_timeout_seconds=0.05` →
   `SunatUnavailable` in under 0.5 s.

Test: `uv run pytest -q tests/integration/test_sunat_mk_adapter.py tests/unit/test_sunat_mk_adapter.py && uv run mypy src`

## Step 8: `port: mk_sunat` builds the adapter `[worker]`

Files: `src/invoicebot/sunat/factory.py`, `tests/unit/test_sunat_factory.py`.

1. `port: mk_sunat` → `RecordingPort(MkSunatPort(store.scoped(ADAPTER, set(SECRETS)), cfg.sunat.timeout_seconds,
   cfg.sunat.lookup_timeout_seconds, pool), pool)`. `SunatConfigError`, the `del store` shortcut and their comments go.
2. Cases, replacing `test_mk_sunat_port_is_refused_until_the_adapter_exists`: `port: mk_sunat` with the secret → a
   `RecordingPort` over `MkSunatPort` (the pool is not touched while building); without it → `SecretMissing`; the
   two fake cases unchanged.

Test: `uv run pytest -q tests/unit/test_sunat_factory.py && uv run lint-imports && uv run mypy src`

## Step 9: The perunio fetcher retries only when nothing may be billed `[worker]`

Files: `src/invoicebot/fetchers/perunio.py`, `tests/unit/test_fetchers_perunio.py`.

1. `fetch` catches `SunatPortError` once and returns `_failure(_reason_for(err))`, with `_reason_for`:
   `SunatUnavailable` → `MISSING_DOCS` when `err.may_have_billed`, else `TIMEOUT`; `SunatBlocked` →
   `PROVIDER_BLOCKED`; every other port error (`SunatNotFound`, `SunatInvalid`, `SunatNotDownloadable`) →
   `NOT_FOUND`. The module docstring cites R-S5's new rule.
2. The two log lines in `_store` ("storing a paid download failed", "a paid download was dropped") add
   `extra={"invoice_id": out_dir.parent.name, "run": out_dir.name}`, where `out_dir` is `stem.parent`: `pipeline/fetch`
   names the run folder `<data_dir>/tmp/<invoice_id>/<job_id>-<hex>`. Still no path and no content.
3. Cases (`out_dir = tmp_path / "7" / "1-ab"`):
   - `SunatUnavailable(None)` → `TIMEOUT` (unchanged); `SunatUnavailable(None, may_have_billed=True)` →
     `MISSING_DOCS`, and `chain.decide` for the order `[perunio]` with that attempt → `Exhausted`;
   - `SunatNotDownloadable("x")` → `NOT_FOUND`; `SunatBlocked("changed", may_have_billed=True)` → `PROVIDER_BLOCKED`;
   - PR #103's storing-failure case: its error record now has `invoice_id == "7"` and `run == "1-ab"`; an oversized
     PDF's warning record likewise.

Test: `uv run pytest -q tests/unit/test_fetchers_perunio.py tests/unit/test_fetchers_chain.py`

## Step 10: A retry reuses the files already paid for `[worker:high: reasoning: the keep-before-store order must hold for every failure between the port call and the commit]`

R-S5, E-D055. Every paid file is kept in the invoice's folder, under its document key, the moment the port returns or
fails, before anything else can fail; the next run for the same key asks the port only for the kinds not kept. This
covers a failed commit, a lost job lease, a crash after the keep, and any error after `fetch_document` returned, and it
consumes a partial failure's `paid_files`. It does not cover a crash or cancellation while the call is in flight or
before the keep finishes: that run can still pay twice (accepted, E-D055). The key is in the path because
`FETCHING_DOCS` is editable (`states.EDITABLE`, `pipeline/edits.py`): after a correction of serie or numero, files
paid for the old key must never be returned for the new one.

Files: `src/invoicebot/fetchers/perunio.py`, `src/invoicebot/fetchers/base.py`, `tests/unit/test_fetchers_perunio.py`,
`tests/integration/test_pipeline_fetch.py`.

1. `fetchers/base.py`, `Fetcher.fetch` docstring: `out_dir` is a fresh run folder whose parent is the invoice's own
   folder; housekeeping and `forget` remove the parent with the invoice, and the pipeline's cleanup removes only
   `out_dir`, so a fetcher may keep files in the parent that a later run of the same invoice reads.
2. `perunio.py`: `PAID_DIRECTORY: Final = "perunio-paid"`. `fetch` becomes:
   - build the key (as now), `paid_dir = out_dir.parent / PAID_DIRECTORY / doc_key_text(key)` (the same stem the
     stored files use: RUC, tipo, serie and numero; `modo` is not in it, and this fetcher always asks `recibido`. If
     another `modo` ever writes here, add it to the folder name);
   - `kept = _load_paid(paid_dir, self._kinds)`; `missing = self._kinds - {f.kind for f in kept}`;
   - when `missing` is not empty: call `fetch_document(key, frozenset(missing))`; on `SunatPortError as err`, call
     `_keep_paid(paid_dir, err.paid_files, out_dir)` first, then return Step 9's failure; on success,
     `_keep_paid(paid_dir, fetched.files, out_dir)`;
   - `_store` the kept and new files together, ordered `pdf`, `xml`, `cdr`.
3. `_load_paid(paid_dir, kinds) -> tuple[DocFile, ...]`: for each kind in `kinds`, the file `paid_dir / kind` when it is
   a regular, non-empty file, read whole, as `DocFile(kind, kind, content, sha256 of content)`. A missing folder gives
   `()`; an `OSError` reading one file skips it (warning with the error type, `invoice_id` and `run`). Names ending in
   `.part` and 0-byte files are never read.
4. `_keep_paid(paid_dir, files, out_dir) -> None`: nothing for no files; else
   `paid_dir.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)`
   (`channels.media_limits`), then for each file write `<kind>.<uuid4 hex>.part` (unique, so two runs never share one),
   flush and `os.fsync` it, and `os.replace` it to `<kind>`, so a half-written file is never read. It never raises `OSError`: one error line "perunio: keeping a paid file failed" with the error
   type, `invoice_id` and `run`, and the fetch goes on with the files in memory. Every kind is kept, `cdr` too.
5. Unit cases (`out_dir = tmp_path / "7" / "1-ab"`, made by the test; a small recording port in the test file that
   returns or raises what the case sets and records each `kinds` it is asked for):
   - success with `pdf` and `xml` → `OK`, and `tmp_path/7/perunio-paid/<doc_key_text(key)>/pdf` and `/xml` hold the
     same bytes;
   - then a fetch with `out_dir = tmp_path / "7" / "2-cd"` → `OK` with both files, the port not called again;
   - the port raises `SunatUnavailable(None, paid_files=(pdf,))` for `{pdf, xml}` → `TIMEOUT`, `paid/pdf` exists; the
     next fetch, the port now answering, asks for `frozenset({"xml"})` only and returns `OK` with both;
   - the port returns but `out_dir` cannot be written (PR #103's case) → `MISSING_DOCS`, the paid folder still holds
     the `pdf`; the next fetch with a writable `out_dir` → `OK`, the port not called;
   - `tmp_path/7/perunio-paid` is a regular file (so the key folder can't be made) → the fetch still returns `OK` with its files, one error record with
     the error type and `invoice_id == "7"`, no exception;
   - a leftover `pdf.0a1b.part` and a 0-byte `pdf` in the key's folder → both ignored, the port asked for `pdf`;
   - files kept for key A (`F001`-1), then a fetch for key B (`F001`-2, same invoice folder) → the port asked for every
     kind, and none of A's bytes is in B's result; A's folder is left as it is;
   - a kept `cdr` with kinds `{"pdf"}` → the port asked for `{"pdf"}`.
6. Integration case in `test_pipeline_fetch.py`, after `test_failed_commit_leaves_no_fetch_folder` and with its
   trigger: `_run`'s `_handler` registers its fetcher as `portal_registry`, so build the handler directly, as
   `test_ok_without_a_required_document_records_missing_docs_and_chains` does: `make_fetch_handler(db_pool,
   _config(("perunio",), required_docs=("pdf",)), _directory(), {FLOW: {"perunio": fetcher}}, tmp_path)`, with
   `fetcher = PerunioFetcher(fake, frozenset({"pdf"}), <the config's media max bytes>)` over a `FakeSunat` holding the
   invoice's document under `doc_key_text` of the reading `_fetching_invoice` writes. The first run raises "commit
   refused"; after the trigger is dropped, the second run records `ok` and the
   fake's `calls` hold one `fetch`.

Test: `uv run pytest -q tests/unit/test_fetchers_perunio.py tests/integration/test_pipeline_fetch.py`

## Step 11: Removing a file for a missing required document never raises `[worker]`

PR #103 review: an `OSError` from the unlink in `_with_required_docs` leaves the handler after a paid download, so the
queue retries and pays again.

Files: `src/invoicebot/pipeline/fetch.py`, `tests/integration/test_pipeline_fetch.py`.

1. `_with_required_docs`: `with contextlib.suppress(OSError): fetched.path.unlink(missing_ok=True)`, with the comment
   "the run folder's cleanup removes it; a raise here would retry and pay again (R-S5)".
2. Case `test_unremovable_file_of_a_missing_required_document_still_chains`: as
   `test_ok_without_a_required_document_records_missing_docs_and_chains`, with `pathlib.Path.unlink` monkeypatched to
   raise `PermissionError` → the run records `missing_docs` and chains, no exception.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py -k "required"`

## Step 12: Supplier lookup goes through the port only `[worker]`

R-C6 and E-D022 as amended: the port's lookup already reads the padrón, so the padrón fallback is gone.

Files: `src/invoicebot/modules/catalog/suppliers.py`, `.importlinter`, `tests/integration/test_catalog_suppliers.py`,
`tests/integration/test_catalog_supplier_new_channels.py`.

1. `suppliers.py`: `_from_padron` and the `store.padron` import go; `SunatUnavailable` or `SunatBlocked` from
   `lookup_ruc` → `NoAnswer()`; `SupplierFacts.source` is `Literal["port"]`. The module, `Found`, `NoAnswer` and
   `verification_for` docstrings no longer mention the padrón.
2. `.importlinter`: drop `invoicebot.modules.** -> invoicebot.store.padron` from `modules-import-seams-only`.
3. `test_catalog_suppliers.py`: `test_lookup_port_unavailable_uses_the_padron_row` becomes
   `test_lookup_port_unavailable_is_no_answer_even_with_a_padron_row` (`PADRON_RUC` → `NoAnswer()`, docstring R-C6,
   E-D022); `test_verification_for_only_the_port_verifies` loses its `"padron"` row.
4. `test_catalog_supplier_new_channels.py`: `test_padron_answer_is_saved_unverified` becomes
   `test_sunat_down_is_asked_for_a_name_even_with_a_padron_row`: with the padrón row added, `_start(chat,
   "20000000028")` → `["CA-007"]`, then as `test_no_answer_is_saved_without_a_legal_name_and_rechecked_later` the
   supplier is saved `unverified` with no legal name. `test_an_old_suggestion_names_no_other_company` takes the
   `sunat` fixture and calls `sunat.clear("20000000028")` instead of `add_padron`.

Test: `uv run pytest -q tests/integration/test_catalog_suppliers.py tests/integration/test_catalog_supplier_new_channels.py && uv run lint-imports`

## Step 13: An empty address never replaces a stored one `[worker]`

R-C6, R-C21. The padrón's RUC row can have no address columns (a line the bot's reader could not split, Step 5).

Files: `src/invoicebot/modules/catalog/suppliers.py`, `tests/integration/test_catalog_suppliers.py`.

1. `lookup_supplier`: `address=taxpayer.direccion_fiscal or None`.
2. `_verify`: `"address"` is in the update only when `taxpayer.direccion_fiscal` is not empty.
3. Cases, each with a `FakeSunat` built in the test whose taxpayer `20000000044` has `direccion_fiscal=""`:
   - `lookup_supplier` → `Found` with `address is None`;
   - an unverified supplier `20000000044` stored with address `"JR. ESTE 45, LIMA"`, then the recheck → verified,
     address still `"JR. ESTE 45, LIMA"`, and the audit row does not list `address`;
   - the existing recheck case with a non-empty address still replaces it.

Test: `uv run pytest -q tests/integration/test_catalog_suppliers.py`

## Step 14: A RUC the padrón lacks is saved unverified `[inline: user-facing copy and the recheck's log]`

R-C6, R-C21, E-D060, text CA-241 in `specs/erp/mvp2a/spec.md` §4 (use it as written). The port's `SunatNotFound`
now only means that last week's padrón lacks the RUC.

Files: `src/invoicebot/modules/catalog/suppliers.py`, `src/invoicebot/modules/catalog/screens_suppliers.py`,
`src/invoicebot/modules/catalog/texts_es.py`, `tests/integration/test_catalog_suppliers.py`,
`tests/integration/test_catalog_supplier_new_channels.py`.

1. `suppliers.py`: new outcome `NotInPadron` (frozen dataclass, "the padrón copy has no such RUC yet; it may be new,
   E-D060"), in `LookupOutcome`; `SunatNotFound` → `NotInPadron()`; `SunatInvalid` → `Unknown()` as now (CA-005).
2. `_recheck`: `SunatNotFound` and `SunatInvalid` leave the supplier exactly as it is (no write, no notice) and are
   counted; after the loop, when the count is above 0, one INFO line `"supplier recheck: not in the padrón yet"` with
   `extra={"count": n}`. No WARNING, no party ids, no RUC, no name.
3. If `catalog.api.create_vendor` exists on `main` (E4a), its `lookup_supplier` mapping handles `NotInPadron` as
   `NoAnswer` (saved `unverified`); add that one branch and its case to its test file.
   `screens_suppliers._look_up`: `NotInPadron` takes the same path as `NoAnswer` (draft `{"ruc": …, "source": None}`,
   focus `sup_name`), with CA-241 (`ruc=`) instead of CA-007; one helper serves both.
4. `texts_es.py`: CA-241 exactly as in the spec.
5. Cases:
   - `lookup_supplier` for `20000000079` (the fake lacks it) → `NotInPadron()`; this replaces
     `test_lookup_ruc_sunat_lacks_is_unknown_despite_the_padron`;
   - `test_recheck_ruc_sunat_lacks_is_left_and_logged_by_id_only` becomes `..._is_left_and_only_counted`: the
     supplier row is unchanged, no notice, no WARNING record, one INFO record with `count == 1`, and neither the RUC,
     the name nor the party id in the log; run twice, still unchanged;
   - channels: `test_ruc_unknown_to_sunat_saves_nothing` becomes `test_ruc_missing_from_the_padron_is_saved_unverified`:
     `20000000079` → `["CA-241"]`; typing a name and finishing → saved `unverified` with no legal name, as in
     `test_no_answer_is_saved_without_a_legal_name_and_rechecked_later`.

Test: `uv run pytest -q tests/integration/test_catalog_suppliers.py tests/integration/test_catalog_supplier_new_channels.py tests/unit/test_catalog_texts.py`

## Step 15: The runbook `[worker]`

Files: `docs/runbook.md`.

1. §9 "Refresh the padrón by hand": the import now also keeps the RUC file's address columns and records its load
   time; `--download` and `import_padron.py <zip>` both do. Only the RUC file is downloaded: the anexo file is not
   needed (E-D059). After the first deploy with this plan, run `--download` once: until a RUC file is loaded with its
   load time, every RUC lookup answers "SUNAT no responde" and new suppliers are saved unverified.
2. A short section "SUNAT port": `sunat.port: mk_sunat` needs the `perunio_api_key` secret at startup, even for
   lookups only; `sunat.timeout_seconds` (downloads) and `sunat.lookup_timeout_seconds` (lookups, default 5);
   `<data_dir>/tmp/<invoice_id>/perunio-paid/` holds downloads already paid for, reused by
   a retry and removed with the invoice's folder: never delete it by hand while the invoice is open. Housekeeping
   removes `tmp/<invoice_id>/` once the invoice is terminal, `FAILED` included, so a later manual retry of a failed
   invoice pays Perunio again.
3. In §9, before the first refresh with address columns: check the host's free disk (`df -h` on the Postgres volume).
   The RUC file is 1.6 GB unzipped, the table grows by its address columns, and the refresh builds a full staging copy
   before the swap, so leave at least twice the current `padron` table size free
   (`SELECT pg_size_pretty(pg_total_relation_size('padron'))`).

Test: `grep -q "lookup_timeout_seconds" docs/runbook.md && grep -q "perunio-paid" docs/runbook.md && grep -q "pg_total_relation_size" docs/runbook.md`
