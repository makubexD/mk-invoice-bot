# Plan: paid files, the two leftovers of #130

Coordinator, 2026-12-07: a shutdown during a SUNAT download in the photo flow must not lose a paid file, and a
cancelled invoice keeps only its paid files. Do not touch `kernel/`, `app.py` or `cli.py` (expenses-3 is open). The
RUC-10 question is with the owner. Never the live bot, never deploy, never `mk-exec`. Tests run with `-n 4`.

## Step 1: Hand the paid files of a cancelled call to the caller `[inline: coordinator forbids mk-exec]`

Files: `src/invoicebot/sunat/mk_adapter.py`, `src/invoicebot/sunat/port.py`, `tests/unit/test_sunat_mk_adapter.py`.

- `mk-sunat-api` v0.2.1 puts library files in `paid_files` on a `CancelledError`. In `fetch_document`, catch
  `asyncio.CancelledError`, replace that attribute on the same exception with port files (`_port_file`), and re-raise
  it bare. No timeout or shield around the library call.
- State the invariant on `SunatPort.fetch_document` (a cancelled call may carry `paid_files`) and fix the module
  docstring.
- Cases: a cancel carrying one library PDF re-raises `CancelledError` with one port PDF; a cancel without the
  attribute carries an empty tuple.
- Test: `uv run pytest -q -n 4 tests/unit/test_sunat_mk_adapter.py`

## Step 2: Keep them in the photo flow `[inline: cancellation design]`

Files: `src/invoicebot/fetchers/perunio.py`, `tests/unit/test_fetchers_perunio.py`.

- In `PerunioFetcher.fetch`, catch `asyncio.CancelledError` around the port call, keep its `paid_files` in the key's
  kept folder and re-raise. `keep_paid` is called directly, not in a thread: a second cancel at shutdown would drop an
  awaited write. The job keeps its lease, and the next run reads the kept files first.
- Cases: a cancel carrying a PDF keeps it and still raises `CancelledError`; a task cancelled twice keeps it; a second
  run for the same invoice asks the port only for the other kinds; a cancel with no files creates no kept folder.
- Test: `uv run pytest -q -n 4 tests/unit/test_fetchers_perunio.py`

## Step 3: A cancelled invoice keeps only its paid files `[inline: coordinator forbids mk-exec]`

Files: `src/invoicebot/ops/housekeeping.py`, `tests/integration/test_ops_housekeeping.py`, `specs/erp/mvp1/spec.md`.

- A `CANCELLED` invoice with paid files, changed within 30 days, loses every entry of `tmp/<id>/` except
  `perunio-paid`: files and symlinks are unlinked, only real folders are removed as trees. Its row is locked
  `FOR SHARE` like the others, and a failure counts in the same warning. After 30 days the whole folder goes.
- Add decision E-D110, amending E-D077 (a high number, clear of the open expenses-3 branch). Update the module and
  function docstrings.
- Cases: the sender uploads, run folders and a symlink (not its target) are gone and the paid file is byte-identical;
  an older cancelled invoice and one with no paid files still lose the whole folder; an entry that cannot be removed
  is counted and the rest still go.
- Test: `uv run pytest -q -n 4 tests/integration/test_ops_housekeeping.py tests/integration/test_pipeline_fetch_key.py`

## Not in this plan

- The typed-key flow (`pipeline/fetch_key.py`, `_buy`) does not keep `paid_files` on a cancel either. It asks for one
  PDF, so the window is the close of the response.
