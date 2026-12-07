# Plan: paid files and buyer DNI fixes

Owner decisions, 2026-12-07: no spending cap on key lookups, only stop the second charge; every buyer without an
11-digit RUC shares one gap marker; `mk-sunat-api` v0.2.1 is tagged. Never the live bot, never deploy. Never
`mk-exec`.

## Step 1: Keep the buyer DNI out of the gap marker `[inline: privacy design, spec change]`

Files: `src/invoicebot/pipeline/route.py`, `tests/integration/test_pipeline_route.py`, `specs/05-open-questions.md`.

- `_marker_part` returns an 11-digit RUC as is, else the constant `persona`. Drop `hashlib` if unused. Update the
  docstring.
- Add decision D233, amending D120 and D232: no hash of a DNI leaves the host; non-RUC
  buyers share one gap, its count and its ignore state.
- Cases: a RUC buyer keeps its number; a DNI buyer gives `unrouted:persona`; two DNI buyers share one fingerprint; the
  issue title and body hold no DNI and no hash of it.
- Test: `uv run pytest -q tests/integration/test_pipeline_route.py tests/unit/test_github_issue_text.py`

## Step 2: Pin mk-sunat-api v0.2.1 and pass paid files through `[inline: coordinator forbids mk-exec]`

Files: `pyproject.toml`, `uv.lock`, `src/invoicebot/sunat/mk_adapter.py`, `tests/unit/test_sunat_mk_adapter.py`.

- `rev = "03e61c101848485e864bc365c96e4dc35624aa86"` (tag `v0.2.1`), then `uv lock` and `uv sync`.
- In `fetch_document`'s `except Exception` branch, pass `paid_files` from `getattr(err, "paid_files", ())`, mapped with
  `_port_file`, into the same `SunatBlocked("changed", may_have_billed=True)`. The log line stays type-only.
- Cases: a non-`SunatError` carrying one PDF gives `SunatBlocked` with that PDF in `paid_files`; one without the
  attribute gives an empty tuple; both keep `may_have_billed` true. `CancelledError` still propagates: keeping its
  `paid_files` is out of scope (see the end).
- Test: `uv run pytest -q tests/unit/test_sunat_mk_adapter.py`

## Step 3: Keep a cancelled invoice's paid files for 30 days `[inline: coordinator forbids mk-exec]`

Files: `src/invoicebot/ops/housekeeping.py`, `tests/integration/test_ops_housekeeping.py`, `specs/erp/mvp1/spec.md`.

- Today housekeeping removes the `tmp` folder of every terminal invoice, so a paid PDF is lost soon after a cancel.
- In the `tmp` root only: a `CANCELLED` invoice (`states.py`) whose folder has a `perunio-paid` subfolder is kept until its
  `updated_at` is 30 days old (a named constant). Every other folder is removed as today; the E-D075 rule for `FAILED`
  key invoices is unchanged; `forget` and `reset` still delete everything.
- Cases: cancelled with `perunio-paid`, 1 day old: kept; 31 days old: removed; cancelled without it: removed; a done
  invoice with it: removed. Record the rule as a new decision next to E-D075, with the next free `E-D` number.
- Test: `uv run pytest -q tests/integration/test_ops_housekeeping.py`

## Step 4: A retyped key reuses the PDF already paid for `[inline: money path]`

Files: `src/invoicebot/pipeline/fetch_key.py`, `tests/integration/test_pipeline_fetch_key.py`.

- In `_fetch_and_store`, when this invoice has no kept PDF and before `_buy`: look for one kept for the same
  `DocKey` (`paid_dir` + `load_paid`) in the `tmp` folder of this profile's `CANCELLED` invoices, newest first. A PDF
  found is copied into this invoice's `kept_dir` with `keep_paid` and used; the port is not called.
- Never another profile's invoice. Read only through `load_paid` (it refuses symlinks). The SQL goes where this
  module's other invoice queries live.
- Cases: send key, PDF paid, cancel, same key again: one port call in total and the new invoice has the file; same
  after a cancel during the purchase; another profile's kept PDF: bought again; a different key: bought again; a
  missing or unreadable kept file: bought again.
- Test: `uv run pytest -q tests/integration/test_pipeline_fetch_key.py tests/integration/test_flow_key_hooks.py`

## Not in this plan

- Old buyer DNIs: checked 2026-12-07, the ops repo is private and no issue holds one. The live `gaps` table was not read.
- `paid_files` on a `CancelledError`: still lost. The key flow asks for the PDF only, but the photo flow
  (`PerunioFetcher`) can ask for several kinds, so a shutdown mid-call can pay again for the PDF.
- A natural person's RUC (prefix 10, it holds the DNI) still reaches a gap issue under D120: the owner's call.
- The Low findings of #122 about BR-K05 wording and "Reintentar".
