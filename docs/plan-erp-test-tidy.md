# ERP test tidy

Two leftovers. No change to `app.py`, `cli.py`, `kernel/` or `modules/`. Tests run with
`TEST_DATABASE_URL` naming this lane's own database (`.../invoicebot_tidy_test`).

`test_memprofile` fails late in a full run because it calls the script inside pytest. A subprocess alone does not fix
it: Linux carries `ru_maxrss` across `exec`, so a child of a process that peaked at 900 MB reports 912 MB while its
own `VmHWM` is 10 MB (measured 2026-12-07).

## Step 1: memprofile measures only its own work `[inline: coordinator forbids mk-exec]`

Files: `scripts/memprofile.py`, `tests/unit/test_memprofile_peak.py` (new), `tests/integration/test_memprofile.py`.

- `_peak_mb` reads the script's own peak from `VmHWM` in `/proc/self/status`; the largest helper still comes from
  `RUSAGE_CHILDREN`. `PEAK_LIMIT_MB` stays 800.
- New unit test: after the parent touches and frees 400 MB, a child Python that loads the script reports a
  `_peak_mb()` under 400. It fails before the change.
- The integration test runs the script as a subprocess (not blocking the loop, with a deadline under its 150 s mark),
  with `DATABASE_URL` set and `GITHUB_STEP_SUMMARY` removed, and asserts exit 0 and `invoices == 2`.

Test: `uv run pytest -q tests/unit/test_memprofile_peak.py tests/integration/test_memprofile.py`. Also run the
integration test once under an uncommitted plugin that touches 900 MB at session start: it fails on the old code and
passes on the new.

## Step 2: the 30 days count from the last update `[inline: spec wording]`

Files: `specs/erp/mvp1/spec.md`, `src/invoicebot/ops/housekeeping.py` (docstring and comment only).

- In E-D077 and E-D111, "after its last state change" becomes "after its last update (`updated_at`)". E-D110 only
  says "those 30 days", so it stays.
- The same two phrases in `housekeeping.py` say the same.

Test: `uv run pytest -q tests/integration/test_ops_housekeeping.py`
