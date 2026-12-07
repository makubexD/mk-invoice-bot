# Plan: paid files, the three rare losses left after #132

Coordinator, 2026-12-07: keep it small, no new table or queue, no new retention or deletion rules. Do not touch
`kernel/`, `app.py`, `cli.py`, `modules/bank` or `modules/expenses`. Tests run with `-n 4`. Never `mk-exec`.
`pipeline/fetch_key.py` changes because it is the typed-key flow named here.

All three fit. None needs a table, a queue or a new design.

## Step 1: A queued write survives a shutdown `[inline: coordinator forbids mk-exec]`

Files: `src/invoicebot/fetchers/perunio.py`, `tests/unit/test_fetchers_perunio.py`.

- Cancelling `await asyncio.to_thread(keep_paid, ...)` also drops a write that no thread has started. Add
  `keep_paid_through_cancel` next to `keep_paid`: it awaits the thread and, on `CancelledError`, calls `keep_paid`
  directly and re-raises. Writing twice is safe: a unique `.part` file, then a rename.
- Use it for both keeps after the port call in `PerunioFetcher.fetch` (success and port error).
- Cases, with a one-worker default executor held busy so the write stays queued: a cancel after a successful download
  keeps the PDF and XML and still raises `CancelledError`; a cancel after a port error that carries a PDF keeps it.
- Test: `uv run pytest -q -n 4 tests/unit/test_fetchers_perunio.py`

## Step 2: Keep them in the typed-key flow `[inline: coordinator forbids mk-exec]`

Files: `src/invoicebot/pipeline/fetch_key.py`, `tests/integration/test_pipeline_fetch_key.py`.

- In `_buy`, catch `asyncio.CancelledError` around the port call, keep its `paid_files` with a direct `keep_paid` and
  re-raise (as the photo flow does). The credits wrapper passes the same exception on.
- Use `keep_paid_through_cancel` for the keep after the port call.
- Cases: a cancel carrying a PDF keeps it and still raises, and the next run of the job files it without calling the
  port; a cancel with no files creates no kept folder; a cancel while the write of a returned PDF is queued keeps it.
- Test: `uv run pytest -q -n 4 tests/integration/test_pipeline_fetch_key.py`

## Step 3: A failed photo invoice keeps its paid files `[inline: coordinator forbids mk-exec]`

Files: `src/invoicebot/ops/housekeeping.py`, `tests/integration/test_ops_housekeeping.py`, `specs/erp/mvp1/spec.md`.

- The existing E-D110 rule also covers `FAILED`: only `perunio-paid` stays, for the same 30 days after the last state
  change, so `/reprocesar` does not buy again. No new window, constant or deletion code. A `FAILED` key invoice keeps
  everything as before (E-D075).
- Add decision E-D111 amending E-D110, and update the docstrings.
- Cases: `FAILED` with paid files changed 1 day ago keeps them and loses the rest; changed 31 days ago loses the whole
  folder; `FAILED` without paid files loses the whole folder.
- Test: `uv run pytest -q -n 4 tests/integration/test_ops_housekeeping.py`

## Not in this plan

- The other threaded writes in `fetch_key.py` (the invoice's copy, and the copy of a reused PDF): the paid copy they
  read from stays, so nothing is bought again.
- The housekeeping shortcut that reads the disk before locking the rows.
- A hard kill (power loss, `SIGKILL`) between the download and the write: only a change in `mk-sunat-api` could cover it.
