# Plan: ERP phase E2a · erp-sunat-adapter

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp1/spec.md` (requirements R-S2 and R-S4). Contract: `mk-sunat-api`
`docs/contract-erp.md`.

Waits for S1: a pinned mk-sunat-api tag.

Lane setup:

- Worktree `~/WorkspaceMaku/Development/invoice-bot-wt/sunat`, on a new branch from the updated `main`.
- In that shell: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_sunat_test`.
- Never touch the live bot, its database, its secrets or a deploy script. No test reaches the network.

The port's shapes and errors, `RecordingPort` and `build_port` are defined in `docs/plan-erp-sunat-port.md`.

## Before this plan runs

Two retry risks can still pay for the same download twice. The coordinator settles both first.

1. Reuse of a paid download: a failed database commit or a lost job lease after `fetch_document` still makes the next
   run pay again. Decide how a retry reuses the files already paid for, and add it as a step.
2. Contract: `ProviderUnavailable` must say whether Perunio may have billed (for example a read timeout after the
   request was sent). `SunatUnavailable` maps to `TIMEOUT`, which retries once and would pay twice.

## Step 1: The `mk_sunat` dependency and its import contract `[worker]`

Prerequisite (S1): `mk-sunat-api` has a pinned release tag that `uv add` can install. If it has none, stop the lane
here and tell the coordinator; Steps 1–9 of `docs/plan-erp-sunat-port.md` stand on their own.

Files: `pyproject.toml`, `uv.lock`, `.importlinter`.

1. `uv add "mk-sunat-api @ git+https://github.com/makubexD/mk-sunat-api@<tag>"`.
2. `.importlinter` gains contract `mk-sunat-one-door` (R-S2): type `forbidden`, source `invoicebot`, forbidden
   `mk_sunat`, `ignore_imports = invoicebot.sunat.mk_adapter -> mk_sunat`, and
   `unmatched_ignore_imports_alerting = none` until Step 2 adds the module.
3. Cases: `uv run python -c "import mk_sunat"` succeeds; `uv run lint-imports` passes with the new contract listed.

Test: `uv run python -c "import mk_sunat" && uv run lint-imports`

## Step 2: The `mk_sunat` adapter `[worker]`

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
cfg.sunat.timeout_seconds), pool)`; `SunatConfigError` goes away. `.importlinter`: drop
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
