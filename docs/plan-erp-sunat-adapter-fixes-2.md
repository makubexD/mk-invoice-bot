# Plan: ERP phase E2a fixes 2 · PR #114 review findings

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp1/spec.md`. Earlier plans: `docs/plan-erp-sunat-adapter.md` and
`docs/plan-erp-sunat-adapter-fixes.md` (both finished). Written by the coordinator from the independent Opus code
review and security audit of PR #114 (merged as `a9f9617`, 2026-12-01). No blocker; these close the two should-fix
findings and the cheap lows before the adapter spends real credits.

Deferred by the coordinator (not in this plan): the `mk-sunat-api` change so that any exception after a download keeps
`paid_files` (that is the S1 session's repo); the shutdown `settle()` call in `app.py` (a core file); the cosmetic
original reason when only a cdr is delivered.

Lane setup: the `sunat` lane (worktree `~/WorkspaceMaku/Development/invoice-bot-wt/sunat`,
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_sunat_test`), on branch
`erp/sunat-hardening-2` from `main` at `a9f9617`. Run it with `/next docs/plan-erp-sunat-adapter-fixes-2.md`. Do every
`[worker]` step inline (the owner does not use the DeepSeek worker). Never touch the live bot, its database, its
secrets or a deploy script. No test reaches the network.

Finish: the usual finish (review, full suite, `Plan-Done` commit, push, pull request "ERP E2a fixes 2: PR #114 review
findings", merge on `pr-ready` 0). No roadmap edit. Stop after the merge.

## Step 1: Paid files are delivered whenever the error is final `[worker]`

Findings: (should-fix, money) in `fetchers/perunio.py` (about lines 90-91) when `_keep_paid` returns False the fetcher
returns `MISSING_DOCS` with no files for every error type, throwing away `err.paid_files` that are in memory and paid
for; the success path delivers them. (Low) a `SunatBlocked` (quota, auth, changed), `SunatNotFound` or `SunatInvalid`
that carries paid files is delivered as OK with nothing logged, so quota or auth trouble is invisible for that run.

Files: `src/invoicebot/fetchers/perunio.py`, `tests/unit/test_fetchers_perunio.py`.

1. When the keep fails, still add the paid files and treat the error as final: return early only when the reason is
   `TIMEOUT` and the files were kept (or when there are no files). Otherwise fall through to `_store`;
   `_with_required_docs` then gives OK or `MISSING_DOCS`, neither retried.
2. When paid files are delivered despite a port error, log one warning with the error type only
   (`perunio: delivered paid files despite SunatBlocked`), and for `SunatBlocked` the `kind`. No path, no RUC, no
   content.
3. Cases: pdf paid, xml `SunatNotFound`, the paid folder cannot be written, required `("pdf",)` → OK with the pdf;
   same with required `("pdf","xml")` → `MISSING_DOCS` and the pdf is still delivered, the port called once;
   `SunatBlocked("quota")` with a paid pdf → OK with the pdf and one warning line naming `quota` and no file bytes.
   The existing test `test_fetch_partial_failure_that_cannot_keep_its_paid_file_is_not_retried` is updated to match.

Test: `uv run pytest -q tests/unit/test_fetchers_perunio.py tests/unit/test_fetchers_chain.py`

## Step 2: One bad RUC row does not stop the daily recheck `[worker]`

Finding (should-fix): `lookup_ruc` turns a `ValueError` or `psycopg.Error` into `SunatUnavailable`, but `_recheck`
(`modules/catalog/suppliers.py:162-164`) breaks on `SunatUnavailable`. A `ValueError` from one RUC's data (a bad
padrón row, a pydantic `ValidationError` building `Contribuyente`) would stop every daily recheck at that supplier.

Files: `src/invoicebot/sunat/mk_adapter.py`, `tests/unit/test_sunat_mk_adapter.py`, `tests/integration/test_catalog_suppliers.py`.

1. In `lookup_ruc`, a `ValueError` raised while reading or building one RUC's entry becomes `SunatInvalid` (the recheck
   logs and continues; the chat answers `Unknown`). A global failure (a malformed load time, any `psycopg.Error`) stays
   `SunatUnavailable`. Log the error type only, no RUC.
2. Cases: a padrón row that fails to build → `SunatInvalid`; a stored load time that is not ISO → `SunatUnavailable`;
   `psycopg.errors.UndefinedTable` → `SunatUnavailable`; the daily recheck with three suppliers, the first bad row →
   the other two are rechecked; a global failure stops the run as today.

Test: `uv run pytest -q tests/unit/test_sunat_mk_adapter.py tests/integration/test_catalog_suppliers.py`

## Step 3: Kept paid folders are opened without following links `[worker]`

Findings (low): `O_NOFOLLOW` covers only the last name; `perunio-paid/` and `perunio-paid/<key>/` are followed if they
are symlinks, and `paid_dir.parent.chmod(0o700)` follows a symlink and changes the target. `.part` files get the umask
mode. `MAX_KEPT_BYTES` repeats the library's 10 MiB.

Files: `src/invoicebot/fetchers/perunio.py`, `tests/unit/test_fetchers_perunio.py`.

1. Open `perunio-paid` and the key folder with `os.open(..., O_DIRECTORY | O_NOFOLLOW)` and `os.fchmod` the fd, not
   `Path.chmod`; a symlink in place of either folder is refused (the keep fails, the in-memory files are still
   delivered, per Step 1).
2. Create the `.part` file with `os.open(part, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600)`.
3. `MAX_KEPT_BYTES` is the library's `MAX_FILE_BYTES` (import it) with a test that fails if they differ.
4. Cases: `perunio-paid` is a symlink to another folder → that folder's mode is unchanged and nothing is written there;
   the key folder is a symlink → not read; a kept file is mode `0o600`; the constant equals the library's.

Test: `uv run pytest -q tests/unit/test_fetchers_perunio.py`

## Step 4: A padrón swap never waits behind chat transactions without a deadline `[worker]`

Findings (low): a lookup on the caller's connection holds an ACCESS SHARE lock on `padron` until the chat transaction
ends, and `swap_staging`'s `DROP TABLE padron` has no `lock_timeout`, so it queues and every later lookup queues behind
it until the lookup deadline. The staging `ALTER` is built from a constant list with a stale `# nosec`; no test covers a
lookup that times out while holding the caller's connection.

Files: `src/invoicebot/store/padron.py`, `tests/integration/test_store_padron.py`, `tests/integration/test_sunat_mk_lookup.py`.

1. `swap_staging` sets `SET LOCAL lock_timeout` (as `store/reset.py` does) and retries a few times with a short pause;
   after the last retry it raises a clear error and the refresh is reported as failed, the old padrón kept.
2. Build the staging `ALTER` with `psycopg.sql.Identifier`; drop the unneeded `# nosec B608`.
3. Cases: a connection holding an open read of `padron` while `swap_staging` runs → it gives up after the timeout and
   leaves the old table in place; it succeeds once the reader commits; a lookup that times out while holding the caller's
   connection (another connection holds the table lock) → `SunatUnavailable` and the caller's connection is still
   usable.

Test: `uv run pytest -q tests/integration/test_store_padron.py tests/integration/test_sunat_mk_lookup.py`

## Step 5: Credit records land in order `[worker]`

Finding (low): two background records in flight can land out of order and leave the stored credit count too high, which
can delay E2b's low-credit notice. The `settle` docstring says records never raise but only `psycopg.Error` is caught.

Files: `src/invoicebot/sunat/credits.py`, `tests/unit/test_sunat_credits.py`.

1. A per-port `asyncio.Lock` around `_record`, so records are written in the order they were read; fix the `settle`
   docstring to say what is caught (and catch `Exception`, logging the type only).
2. Cases: two records started together are written in start order and the stored count is the later reading; a
   non-`psycopg` exception in a record is logged and does not raise out of `settle`.

Test: `uv run pytest -q tests/unit/test_sunat_credits.py`

## Step 6: The MVP 1 spec matches the code `[inline: contract wording]`

Findings (nits): R-S1 still says `lookup_ruc(ruc: str)` (it takes an optional connection); R-S2 still says the
dependency is pinned at tag `v0.2.0` (it is pinned by commit) and does not mention the unknown-error fallback to
`SunatBlocked("changed")` or the lookup's mapping of `ValueError` and `psycopg.Error`.

Files: `specs/erp/mvp1/spec.md`.

1. Reword R-S1 and R-S2 to match, including the Step 2 rule (one bad row → `SunatInvalid`, a global failure →
   `SunatUnavailable`) and the Step 1 rule (a final error with paid files delivers them).

Test: `uv run pytest -q tests/unit/test_docs.py`.
