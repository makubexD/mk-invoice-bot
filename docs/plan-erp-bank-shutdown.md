# Plan: a shutdown never leaves a filed statement without its row

Two findings left open by PR #135. `bank` and `expenses` stay off.

- A shutdown cancel during or after the Drive upload rolls the filing back. The file stays in Drive, so the month
  counts as filed (R-G31) and has no totals row, and nobody is asked for it again.
- `test_later_with_a_file_waiting_stops_taking_statements` gets BR-S01 instead of BR-S09 after the expenses tests:
  capture jobs of the chat tests' owner are never removed, so the sender's queue is full.

## Step 1: chat tests start with an empty capture queue `[inline: no worker]`

Files: `tests/integration/catalog_chat.py`.

`clean_catalog_chat` setup also deletes the `jobs` of `OWNER`'s and `SENDER`'s invoices.

Test (red before, green after):
`uv run pytest -q tests/integration/test_expenses_*.py tests/unit/test_erp_google_drive.py tests/integration/test_bank*.py`
→ all pass.

## Step 2: finish a statement being filed when the shutdown cancels it `[inline: no worker]`

Files: `src/invoicebot/modules/bank/intake.py`, `tests/integration/test_bank_intake.py`.

- The filing transaction runs as its own task. A cancel that finds the upload started waits up to 10 s for it;
  before that it cancels at once. It re-raises either way, so the task never outlives `settle()` or the pool.
- What is still missing is read before the upload, without the month being filed. After the upload there is only
  database work.

Tests:

- cancel while `put_file` has stored the file and not returned → the job is cancelled, the row has the totals,
  BA-002 is queued;
- cancel and an upload that never returns → `settle()` ends after the wait, no row, nothing left running;
- the last Drive call of a filing is `put_file`.

`uv run pytest -q tests/integration/test_bank_intake.py`

## Step 3: record the decision `[inline: no worker]`

Files: `specs/erp/mvp4a/spec.md`.

E-D123: a statement being filed when a shutdown cancels (E-D121) gets up to 10 s to finish.

## Finished 2026-12-07

Reviews done and fixed (extra time only once the upload started). Full suite 7638 passed, 93.64%.
