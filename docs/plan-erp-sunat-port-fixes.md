# Plan: ERP phase E2a fixes · PR #100 review findings

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp1/spec.md`. Earlier plan: `docs/plan-erp-sunat-port.md` (finished).
Written by the coordinator from the independent review of PR #100 at `18ef4e7` (`py-code-reviewer`). Nothing spends
real credits yet (`port: mk_sunat` refuses to start); these fixes land before the adapter plan runs.

Deferred by the coordinator (not in this plan): the stored credit count can go stale under concurrent downloads (goes
to E2b, which first reads it), and `FakeSunat.fail()` re-raising one stored error object (accepted).

Lane setup: the `sunat` lane (worktree `~/WorkspaceMaku/Development/invoice-bot-wt/sunat`,
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_sunat_test`), on branch
`erp/sunat-port-fixes` from `main` at `5590a85` (created by the coordinator, no upstream until the first push).
Run it with the path: `/next docs/plan-erp-sunat-port-fixes.md` (a bare `/next` can pick the adapter plan). Never
touch the live bot, its database, its secrets or a deploy script. No test reaches the network.

Finish: the usual finish (review, full suite, `Plan-Done` commit, push, pull request "ERP E2a fixes: PR #100 review
findings", merge on `pr-ready` 0). No roadmap edit. Stop after the merge; do not start the adapter plan.

## Step 1: A paid download is never retried `[worker]`

Findings (medium, reproduced): the credit is spent when the port returns. After that, an `OSError` from
`path.write_bytes` in `_store` reaches the job queue, which retries and pays again; and a PDF over the size cap returns
`TECHNICAL`, whose one retry pays again. In `fetchers/chain.py` a reason that is neither a wait nor a technical reason
is final for the fetcher.

Files: `src/invoicebot/fetchers/perunio.py`, `tests/unit/test_fetchers_perunio.py`, `specs/erp/mvp1/spec.md`.

1. In `fetchers/perunio.py` only: after `fetch_document` returns, no result is in `TECHNICAL_REASONS` and no
   `OSError` leaves `fetch`.
2. An `OSError` while storing (writing or hashing) → remove the files already written, log at error level with the
   exception type only (no path, no content), return `MISSING_DOCS`.
3. A PDF over `max_bytes.pdf` → `MISSING_DOCS`. Other reasons are unchanged.
4. R-S5 says: once the download is paid, a storing failure or an oversized PDF ends this fetcher (`MISSING_DOCS`), so
   no retry pays again.
5. Cases:
   - the port returns files and `out_dir` cannot be written → `MISSING_DOCS`, no files kept, one error log line with
     `FileNotFoundError` or `PermissionError` and no path, the port called once;
   - the second file's write raises `OSError` → the first file is removed, `MISSING_DOCS`;
   - an oversized PDF → `MISSING_DOCS`, and `chain.decide` for the order `[perunio]` with that attempt → `Exhausted`;
   - `SunatUnavailable` from the port still → `TIMEOUT`.

Test: `uv run pytest -q tests/unit/test_fetchers_perunio.py tests/unit/test_fetchers_chain.py`

## Step 2: Production refuses `perunio` on the fake port `[worker]`

Finding (low): with `sunat.port: fake` (the default) and `perunio` in a flow, production answers "not found" for every
invoice and never calls Perunio.

Files: `src/invoicebot/config/models.py`, `tests/unit/test_config_models.py`.

1. Next to `_fake_sunat_data_needs_development`, a validator raises when `env` is `production`, `sunat.port` is `fake`
   and any flow's fetcher list holds `perunio`. The message names the flow and says `sunat.port`.
2. Cases: production + `perunio` + `port: fake` → error naming the flow; development with the same → loads;
   production without `perunio` + `port: fake` → loads; production + `perunio` + `port: mk_sunat` → loads.

Test: `uv run pytest -q tests/unit/test_config_models.py`

## Step 3: The adapter plan records the two retry risks left `[inline: contract wording]`

Files: `docs/plan-erp-sunat-adapter.md`.

Add a section "Before this plan runs", above Step 1, with these two open items for the coordinator to settle:

1. Reuse of a paid download: a failed database commit or a lost job lease after `fetch_document` still makes the next
   run pay again. Decide how a retry reuses the files already paid for, and add it as a step.
2. Contract: `ProviderUnavailable` must say whether Perunio may have billed (for example a read timeout after the
   request was sent). `SunatUnavailable` maps to `TIMEOUT`, which retries once and would pay twice.

Cases: the section holds both items; no step of the plan changes.

Test: `plan-next --check docs/plan-erp-sunat-adapter.md`
