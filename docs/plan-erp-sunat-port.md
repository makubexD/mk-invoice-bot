# Plan: ERP phase E2a · erp-sunat-port

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp1/spec.md` (requirements R-S1–R-S7 and the E2a part of R-S15,
decisions E-D015–E-D018). Contract: `mk-sunat-api` `docs/contract-erp.md` §2–§5.

Lane setup:

- Worktree `~/WorkspaceMaku/Development/invoice-bot-wt/sunat`, branch `erp/sunat-port` from the updated `main`.
- In that shell: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_sunat_test`.
- Never touch the live bot, its database, its secrets or a deploy script. No test reaches the network.

This phase gives the bot one doorway to SUNAT data (`SunatPort`), a fake for tests and for E3a, the `perunio` fetcher
in capture's chain and Perunio credit tracking. Nothing user-facing changes: fetch by key, its texts and the admin
notices are E2b.

The capture session may still be changing these files. Read them, never edit them:

- `pipeline/*`, `rules/*`, `queue/outbox.py`
- `specs/05-open-questions.md`, `specs/06-business-rules.md`

E2b adds the `perunio` entry to `FETCHER_DESC` in `rules/messages_es.py`; until then BR-F07 bullets name it
`perunio`, which `fetcher_desc` already falls back to.

Fixtures use synthetic RUCs only (`tests/synthetic_rucs.txt`, checked by `scripts/check_fixtures.py`): `20000000001`
for a valid one, `20000000002` for a wrong check digit.

Shapes several steps share. They are defined in the step named, and later steps use them as written here:

- In `invoicebot/sunat/port.py`, Step 1, frozen dataclasses mirroring the contract's §2 by name and field:
  - `DocKey(ruc_emisor: str, tipo: str, serie: str, numero: int, modo: Literal["recibido", "emitido"])`;
  - `DocFile(kind: Literal["pdf", "xml", "cdr"], filename: str, content: bytes, sha256: str)`;
  - `Fetched(key: DocKey, files: tuple[DocFile, ...], provider: Literal["perunio", "sol"], fetched_at: datetime,
    credits_left: int | None)`;
  - `Establishment(codigo: str, tipo: str, direccion: str, ubigeo: str | None)`;
  - `Taxpayer(ruc, razon_social, estado, condicion, direccion_fiscal: str, establishments:
    tuple[Establishment, ...], source: str, fetched_at: datetime)`.
- Errors in `port.py`, Step 1: base `SunatPortError`; `SunatInvalid(SunatPortError)`, `SunatNotFound`,
  `SunatUnavailable(retry_after: int | None)`, `SunatBlocked(kind: Literal["quota", "auth", "changed"])`.
- `SunatPort` Protocol in `port.py`, Step 1: `async fetch_document(key: DocKey, kinds: frozenset[str]) -> Fetched` and
  `async lookup_ruc(ruc: str) -> Taxpayer`.
- `doc_key_text(key) -> str`: `"<ruc>-<tipo>-<serie>-<numero>"` (numero without zeros), in `port.py`, Step 1; the
  fake's table and its failure targets use it.
- `FakeSunat`: in `invoicebot/sunat/fake.py`, Step 2.
- `RecordingPort(inner: SunatPort, pool, now: Callable[[], datetime])` and `credits_left(conn) ->
  tuple[int, datetime] | None`: in `invoicebot/sunat/credits.py`, Step 5.
- `build_port(cfg: Config, store: SecretStore, pool, now) -> SunatPort`: in `invoicebot/sunat/factory.py`, Step 7,
  always returning a `RecordingPort`.

## Step 1: Port types, errors and protocol `[worker]`

Files: `src/invoicebot/sunat/port.py` (new), `src/invoicebot/sunat/__init__.py` (docstring only),
`tests/unit/test_sunat_port.py` (new).

1. The shapes above. `port.py` imports only the standard library (it is the seam other modules may import, mvp2a
   R-C2). `DocKey.__post_init__` raises `SunatInvalid` when: `ruc_emisor` is not 11 digits; `tipo` is not one of
   `01`, `03`, `07`, `08`, `09`; `serie` is not 4 characters or not upper-case; `numero < 1`. It does not check the
   RUC check digit (the library does, contract §3).
   `invoicebot/sunat/token.py` already has an unrelated `SunatUnavailable` (the validez API's, caught by
   `pipeline/validate.py`). `port.py`'s docstring says so, and the package docstring in `sunat/__init__.py` becomes
   "SUNAT access: the validez API client (`token`, `validez`, `verdict`) and the ERP's `SunatPort` seam (`port`,
   `fake`, `credits`, `factory`, `mk_adapter`)". Port code imports `SunatUnavailable` only from `invoicebot.sunat.port`.
2. Test cases:
   - `DocKey("20000000001", "01", "E001", 40, "recibido")` builds; `doc_key_text` → `"20000000001-01-E001-40"`;
   - ruc `"2000000001"` (10 digits) → `SunatInvalid`;
   - tipo `"02"` → `SunatInvalid`;
   - serie `"e001"` → `SunatInvalid`; serie `"E01"` → `SunatInvalid`;
   - numero `0` → `SunatInvalid`;
   - `SunatUnavailable(retry_after=30).retry_after == 30`; `SunatBlocked("quota").kind == "quota"`;
   - every error is a `SunatPortError`;
   - the dataclasses are frozen (assigning a field raises `FrozenInstanceError`).

Test: `uv run pytest -q tests/unit/test_sunat_port.py`

## Step 2: The fake port `[worker]`

Files: `src/invoicebot/sunat/fake.py` (new), `tests/fixtures/sunat_fake.yaml` (new), `tests/unit/test_sunat_fake.py`
(new).

1. `FakeSunat(taxpayers: Mapping[str, Taxpayer], documents: Mapping[str, Mapping[str, bytes]], credits: int | None =
   100)`, a `SunatPort`. `FakeSunat.from_yaml(path)` reads:

   ```yaml
   credits: 100
   taxpayers:
     - ruc: "20000000001"
       razon_social: EJEMPLO SAC
       estado: ACTIVO
       condicion: HABIDO
       direccion_fiscal: AV. EJEMPLO 123, LIMA
       establishments:
         - {codigo: "0001", tipo: ALMACEN, direccion: CAL. UNO 1, ubigeo: "150101"}
   documents:
     - key: 20000000001-01-E001-40
       pdf: "%PDF-1.4 fake"
       xml: "<Invoice/>"
   ```

   A missing file or a malformed document raises `ValueError` naming the path.
2. `fetch_document(key, kinds)`: unknown key → `SunatNotFound`; a kind the document lacks → `SunatNotFound`; else a
   `Fetched` with one `DocFile` per kind asked (filename `<doc_key_text>.<kind>`, sha256 of the content), provider
   `perunio`, `fetched_at` = `datetime.now(UTC)`, `credits_left` = credits minus one per successful call (a call that
   raises spends nothing; stays `None` when `credits` is `None`). Taxpayers get `source = "fake"` and `fetched_at` =
   `datetime.now(UTC)`.
3. `lookup_ruc(ruc)`: a RUC not 11 digits → `SunatInvalid`; unknown → `SunatNotFound`; else the taxpayer.
4. `fail(target: str, error: SunatPortError)`: from then on, a call whose RUC (lookup) or `doc_key_text` (fetch)
   equals `target` raises `error`; `clear(target)` removes it. `calls: list[tuple[str, str]]` records
   `("fetch", key_text)` or `("lookup", ruc)` per call.
5. Test cases, with the fixture file:
   - lookup `20000000001` → `EJEMPLO SAC`, one establishment `0001`;
   - lookup `20000000009` → `SunatNotFound`; lookup `"123"` → `SunatInvalid`;
   - fetch `20000000001-01-E001-40` with `{"pdf"}` → one file, `.pdf`, `credits_left == 99`; a second call → 98;
   - fetch with `{"pdf", "xml"}` → two files; with `{"cdr"}` → `SunatNotFound`;
   - fetch an unknown key → `SunatNotFound`;
   - `fail("20000000001", SunatUnavailable(60))` → lookup raises it with `retry_after == 60`; after `clear` it answers;
   - `fail("20000000001-01-E001-40", SunatBlocked("quota"))` → fetch raises it;
   - `calls` after one lookup and one fetch → `[("lookup", "20000000001"), ("fetch", "20000000001-01-E001-40")]`;
   - a YAML document without `key` → `ValueError` naming the file.

Test: `git add tests/fixtures/sunat_fake.yaml && uv run pytest -q tests/unit/test_sunat_fake.py && uv run python
scripts/check_fixtures.py` (the check reads only tracked files)

## Step 3: Merge the seam `[inline: lane gate for E3a]`

Files: none.

Push `erp/sunat-port`, open the PR "feat: sunat port and fake (E2a, part 1)", run the repo's `py-code-reviewer` on it,
fix, and merge when `pr-ready` exits 0 (spec scope row E2a: E3a starts once this is on `main`). Then
`git switch -c erp/sunat-port-2 origin/main` in the same worktree and carry on. Tell the coordinator the merge sha.

Test: `gh pr list --head erp/sunat-port --state merged --json number -q length` prints `1`.

## Step 4: Config `[worker]`

Files: `src/invoicebot/config/models.py`, `tests/unit/test_config_models.py`, `config/example.yaml`.

1. `Sunat` gains `port: Literal["fake", "mk_sunat"] = "fake"`, `fake_data: Path | None = None`,
   `timeout_seconds: int = Field(20, gt=0, le=120)`.
2. `config/example.yaml`, under `sunat:`, the three keys with comments: `port: fake  # fake | mk_sunat (R-S4)`,
   `fake_data: null  # the fake's YAML; null = an empty fake`, `timeout_seconds: 20`.
3. Test cases:
   - the example config loads with `port == "fake"`, `fake_data is None`, `timeout_seconds == 20`;
   - `port: mk_sunat` loads;
   - `port: perunio` → validation error;
   - `timeout_seconds: 0` → validation error; `121` → validation error.

Test: `uv run pytest -q tests/unit/test_config_models.py`

## Step 5: Perunio credit tracking `[worker]`

Files: `src/invoicebot/sunat/credits.py` (new), `tests/integration/test_sunat_credits.py` (new).

1. `CREDITS_KEY = "perunio.credits_left"`. `record_credits(conn, credits, now)` writes
   `json.dumps({"credits": credits, "at": now.isoformat()})` with `kv.put(..., ttl=None)`.
   `credits_left(conn) -> tuple[int, datetime] | None` reads it back (None when absent).
2. `RecordingPort(inner, pool, now)`, a `SunatPort`: `fetch_document` calls `inner`, then, when
   `fetched.credits_left is not None`, records it in its own short transaction and returns `fetched` unchanged.
   Errors from `inner` pass through and record nothing. `lookup_ruc` passes through.
3. Test cases (with `FakeSunat` from the fixture file):
   - one fetch → `credits_left(conn) == (99, now)`;
   - two fetches → `98`;
   - a fake with `credits: null` → nothing recorded, `credits_left(conn) is None`;
   - a fetch that raises `SunatNotFound` → raises it, nothing recorded;
   - lookup → the taxpayer, nothing recorded.

Test: `uv run pytest -q tests/integration/test_sunat_credits.py`

## Step 6: The `perunio` fetcher `[worker]`

Files: `src/invoicebot/fetchers/perunio.py` (new), `src/invoicebot/fetchers/base.py`,
`tests/unit/test_fetchers_perunio.py` (new), `tests/unit/test_fetchers_chain.py`.

1. `base.py`: `FetchReason` gains `PROVIDER_BLOCKED = "provider_blocked"` with the comment "The provider stopped
   answering this bot (quota, rejected credential, changed response); final for this fetcher (R-S5)". It is not in
   `TECHNICAL_REASONS`.
2. `perunio.py`: `PERUNIO_FETCHER = "perunio"`; `PerunioFetcher(port: SunatPort, kinds: frozenset[str])`, a `Fetcher`.
   It imports `invoicebot.sunat.port` only (the `fetchers-are-low` contract forbids `store`).
   `fetch(invoice, out_dir)`: builds `DocKey(invoice.ruc_emisor, invoice.tipo, invoice.serie, int(invoice.numero),
   "recibido")`, calls `fetch_document(key, kinds)`, writes each file to `out_dir / file.filename` and returns
   `FetchResult(OK, files, None)` with `FetchedFile(kind, path, size, sha256)`. Mapping, never raising:
   `SunatNotFound` → `NOT_FOUND`; `SunatUnavailable` → `TIMEOUT`; `SunatInvalid` (also from `DocKey` or a
   non-numeric `numero`) → `NOT_FOUND`; `SunatBlocked` → `PROVIDER_BLOCKED`. A `cdr` file is not written.
3. Test cases (a `FakeSunat` built in the test, `tmp_path` as `out_dir`):
   - a known invoice, kinds `{"pdf"}` → `OK`, one `.pdf` in `out_dir`, its size and sha256 match;
   - kinds `{"pdf", "xml"}` → `OK`, two files;
   - unknown key → `NOT_FOUND`, nothing written;
   - `fail(key, SunatUnavailable(None))` → `TIMEOUT`;
   - `fail(key, SunatBlocked("auth"))` → `PROVIDER_BLOCKED`;
   - `numero = "00A1"` → `NOT_FOUND`, the port not called (`fake.calls == []`);
   - serie `"e001"` from a reading → `NOT_FOUND` (DocKey refuses lower case; capture upper-cases before this);
   - `FetchReason.PROVIDER_BLOCKED not in TECHNICAL_REASONS`;
   - in `test_fetchers_chain.py`: order `[perunio, manual]`, history `[(perunio, PROVIDER_BLOCKED)]` → the chain's
     next decision is `Run("manual")` (final, moves on: R-S5).

Test: `uv run pytest -q tests/unit/test_fetchers_perunio.py tests/unit/test_fetchers_chain.py && uv run lint-imports`

## Step 7: Factory and chain wiring `[worker]`

Files: `src/invoicebot/sunat/factory.py` (new), `src/invoicebot/app.py`, `tests/unit/test_sunat_factory.py` (new),
`tests/unit/test_app_wiring.py`.

1. `build_port(cfg, store, pool, now)`: `port: fake` → `RecordingPort(FakeSunat.from_yaml(cfg.sunat.fake_data) or an
   empty FakeSunat when None, pool, now)`; `port: mk_sunat` → raises `SunatConfigError("sunat.port mk_sunat needs
   the adapter (E2a Step 11)")` for now. `SunatConfigError(Exception)` lives in `factory.py`.
2. `app.py`: add a `port: SunatPort` parameter to `_fetch_registries` and `_fetcher_builders`; in `_runtime`, where
   `pool` and the secret store exist, build `build_port(cfg, store, pool, lambda: datetime.now(UTC))` once and pass it
   to the `_fetch_registries` call. In `_fetcher_builders` add
   `PERUNIO_FETCHER: lambda _name, flow: PerunioFetcher(port, _kinds(flow))` to `_fetcher_builders`, where
   `_kinds(flow)` is `frozenset(flow.required_docs) & {"pdf", "xml"}` or `{"pdf"}` when that is empty. No schedule
   entry in `_fetch_schedules`: `TIMEOUT` gets the default schedule like any fetcher without one. No flow lists
   `perunio` yet, so capture is unchanged.
3. Test cases:
   - `port: fake`, `fake_data` the fixture → a `RecordingPort`; lookup `20000000001` answers;
   - `port: fake`, `fake_data: null` → lookup `20000000001` → `SunatNotFound`;
   - `port: mk_sunat` → `SunatConfigError`;
   - in `test_app_wiring.py`: `_kinds` of a flow with `required_docs: [pdf]` → `{"pdf"}`; `[]` → `{"pdf"}`;
     `[pdf, xml]` → both;
   - in `test_app_wiring.py`: a flow listing `perunio` → its registry holds a `PerunioFetcher`; a flow without it →
     no `perunio` entry.

Test: `uv run pytest -q tests/unit/test_sunat_factory.py tests/unit/test_app_wiring.py && uv run lint-imports`

## Step 8: Example flow and runbook `[inline: docs for the owner]`

Files: `config/example.yaml`, `docs/runbook.md`.

1. `config/example.yaml`, Mi empresa flow: `fetchers: [qr_url, portal_registry, email_inbox, perunio, manual]`, the
   comment saying `perunio` needs `sunat.port: mk_sunat` and the `perunio_api_key` secret (R-S6). The Trabajo flow is
   unchanged (E-D018).
2. `docs/runbook.md`, a "Perunio" section: where the API key goes (the secrets file, scope `perunio`), the line to add
   to the live Mi empresa flow, how to read the stored credits (`perunio.credits_left` in `kv`), and that Trabajo
   waits for the one-invoice test (E-D018). Until E2b, a Perunio block (quota, rejected key) shows in BR-F07 as
   "perunio: no encontré el comprobante"; check the logs for `provider_blocked`.

Test: `uv run pytest -q tests/unit/test_docs.py tests/unit/test_config_models.py`

## Step 9: FakeSunat review fixes from the coordinator `[worker]`

Files: `src/invoicebot/sunat/fake.py`, `tests/unit/test_sunat_fake.py`, `tests/unit/test_sunat_port.py`.

The coordinator's review of PR #99. E3a builds on `FakeSunat` as merged, so its public surface (constructor,
`from_yaml`, `fail`, `clear`, `calls`) does not change.

1. `_taxpayer` and `_establishment` reject a field they don't know, as `_document` does (`ValueError` naming the
   field). A typo such as `establishment:` no longer loads a taxpayer with no establishments.
2. `from_yaml` prefixes every entry error with `taxpayers[<i>]: ` or `documents[<i>]: ` (0-based), and rejects a
   duplicate RUC or document key: `taxpayers[1]: duplicate ruc '20000000001'`, `documents[1]: duplicate key '…'`.
3. `fetch_document` with credits at 0 raises `SunatBlocked("quota")` (how the adapter maps Perunio's
   `QuotaExhausted`) and spends nothing, so `credits_left` never goes below 0. Order of checks: fail target, unknown
   kind, quota, unknown document or kind.
4. `fail`: re-raising the stored error no longer grows its traceback: raise `error.with_traceback(None)`. Not
   `copy.copy`: `SunatUnavailable` and `SunatBlocked` rebuild from `args` (their message), so a copy gets a wrong
   message.
5. Test cases:
   - a taxpayer with `establishment:` (typo) → `ValueError` naming the path and `'establishment'`; an establishment
     with an unknown field → `ValueError`;
   - two taxpayers with the same RUC → `ValueError` matching `taxpayers[1]: duplicate ruc`; two documents with the
     same key → `documents[1]: duplicate key`;
   - a document without `key` → the message holds `documents[0]`;
   - `FakeSunat({}, {KEY_TEXT: {"pdf": b"x"}}, 1)`: the first fetch → `credits_left == 0`; the second →
     `SunatBlocked` with `kind == "quota"`;
   - `fail(RUC, SunatUnavailable(60))` and two lookups: both raise with `retry_after == 60`, and the second
     traceback has no more frames than the first;
   - in `test_sunat_port.py` (R-S1): `port.py`, parsed with `ast`, imports only modules in
     `sys.stdlib_module_names`.

Test: `uv run pytest -q tests/unit/test_sunat_fake.py tests/unit/test_sunat_port.py`

## Step 10: The `mk_sunat` dependency and its import contract `[worker]`

Prerequisite (S1): `mk-sunat-api` has a pinned release tag that `uv add` can install. If it has none, stop the lane
here and tell the coordinator; Steps 1–9 stand on their own.

Files: `pyproject.toml`, `uv.lock`, `.importlinter`.

1. `uv add "mk-sunat-api @ git+https://github.com/makubexD/mk-sunat-api@<tag>"`.
2. `.importlinter` gains contract `mk-sunat-one-door` (R-S2): type `forbidden`, source `invoicebot`, forbidden
   `mk_sunat`, `ignore_imports = invoicebot.sunat.mk_adapter -> mk_sunat`, and
   `unmatched_ignore_imports_alerting = none` until Step 11 adds the module.
3. Cases: `uv run python -c "import mk_sunat"` succeeds; `uv run lint-imports` passes with the new contract listed.

Test: `uv run python -c "import mk_sunat" && uv run lint-imports`

## Step 11: The `mk_sunat` adapter `[worker]`

Files: `src/invoicebot/sunat/mk_adapter.py` (new), `src/invoicebot/sunat/factory.py`,
`tests/unit/test_sunat_mk_adapter.py` (new), `tests/unit/test_sunat_factory.py`, `.importlinter`.

1. `ADAPTER = "perunio"`, `SECRETS = frozenset({"perunio_api_key"})`. `MkSunatPort(secrets: Secrets, timeout_seconds:
   int, client: httpx.AsyncClient | None = None)`, a `SunatPort`. Its constructor reads `perunio_api_key` (so a missing
   key raises `SecretMissing` at startup) and builds `SunatConfig(providers=("perunio",), sol_enabled=False,
   perunio_api_key=SecretStr(key), timeout_seconds=timeout_seconds)`. Calls map the library's types to the port's
   dataclasses field by field and its errors: `InvalidKey`, `InvalidRuc` → `SunatInvalid`; `NotFound` →
   `SunatNotFound`; `ProviderUnavailable` → `SunatUnavailable(retry_after)`; `QuotaExhausted` → `SunatBlocked("quota")`;
   `AuthFailed` → `SunatBlocked("auth")`; `SourceChanged` → `SunatBlocked("changed")`. Any other exception propagates.
   `kinds` becomes `frozenset(FileKind(k) for k in kinds)`, after a kind outside the port's `FILE_KINDS` raises
   `SunatInvalid` (the `SunatPort` docstring's contract).
2. `factory.py`: `port: mk_sunat` → `RecordingPort(MkSunatPort(store.scoped(ADAPTER, set(SECRETS)),
   cfg.sunat.timeout_seconds), pool, now)`; `SunatConfigError` goes away. `.importlinter`: drop
   `unmatched_ignore_imports_alerting = none` from `mk-sunat-one-door`.
3. Test cases, with `mk_sunat.fetch_document` and `mk_sunat.lookup_ruc` monkeypatched to return or raise the
   library's own types (no HTTP shape needed, no network):
   - a library `Fetched` with one `pdf` `DocFile` → port `Fetched` with one `pdf` file, `provider == "perunio"`,
     `credits_left` carried;
   - one case per library error above → the mapped port error (`retry_after` carried through);
   - a lookup answer → `Taxpayer` with its establishments mapped;
   - a store without `perunio_api_key` → constructing `MkSunatPort` raises `SecretMissing`;
   - the built `SunatConfig` has `providers == ("perunio",)` and `sol_enabled is False`;
   - in `test_sunat_factory.py`, replacing the `SunatConfigError` case: `port: mk_sunat` with the secret → a
     `RecordingPort` over `MkSunatPort`; without it → `SecretMissing`.

Test: `uv run pytest -q tests/unit/test_sunat_mk_adapter.py tests/unit/test_sunat_factory.py && uv run lint-imports`
