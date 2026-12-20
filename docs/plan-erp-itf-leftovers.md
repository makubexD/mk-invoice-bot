# ITF leftovers of PR #592 (brief 1220-0057)

Branch `erp/itf-leftovers-1220`. Brief:
`../backlog/claimed/1220-0057-catalog-1220-0101-planner-itf-correction-leftovers.md`.

**Base first.** Steps 1 to 3 are built on PR #594, which changes `book.py`, `book_owner.py` and `itf.py` and was still
open when this was written. Before step 1: `gh pr view 594 --json state`. Merged: `git rebase origin/main`. Still
open: run one background `gh event listen --resource https://github.com/makubexD/mk-invoice-bot/pull/594 --event
com.github.pull_request.state.changed.v1 --timeout 60m`. Never merge #594 (another lane's).

**Rules for every step.** Synthetic data. Failing test first. Integration tests use this lane's own
`TEST_DATABASE_URL`; never the full suite locally. No migration (#594 adds 0068).

**Finish.** Review with Opus at high (money in the book); reviewers must not use this lane's `TEST_DATABASE_URL`. A
delta review covers the last fix commit. PR body: item (c), the ambiguous correction retried with a warning on every
sync, is reported only (it returns before any write, so the fix below does not reach it). Merge on pr-ready 0. No
deploy.

## Step 1: write-ahead record and retry of a correction `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `tests/integration/test_expenses_itf_pass.py`.

The bug: a correction reaches the sheet but is not read back, so the database keeps the old values. A later change of
the total then finds neither the old nor the new values and marks the row gone.

- In `_rewrite_change`, right before `sheets.write`, commit (own `tx()`) an audit row with action
  `book_row_correcting` through `_audit_income` (actor `change.actor`, or the module actor), detail: `book_row`,
  `sheet_row`, and the written values `sheet_code`, `row_date` (ISO), `date_text`, `concept`, `in_pen`, `out_pen`,
  `in_usd`, `out_usd` (amounts as `str` or null).
- Add a public reader `unfinished_corrections(conn, rows) -> dict[int, BookRow]`, one query for all rows: for each
  row, the values of its latest `book_row_correcting` record that has no later `income_corrected`, `itf_corrected` or
  `book_row_gone` audit of the same row, as `replace(row, ...)`.
- In `_rewrite_change`, when the sheet does not hold `row` at its place, also accept the unfinished values: at
  `row.sheet_row`, or else as the one candidate. Found so: store them as the row's current values (the same update
  and `*_corrected` audit as `_store_change`), then carry on: return `corrected` without writing when they equal
  `new`, else write `new` (with its own record). Never mark the row gone while they stand in the sheet.
- Remove the `# shortcut:` comment above `_rewrite_change`. Keep complexity <= 10.

Tests, each written failing first:
- T2: the write lands and the read-back raises `StorageUnavailable`; the day's total changes; the next pass leaves
  the sheet and the row at the newest amount, row `present`, nothing gone.
- T3: the write raises before landing; the next pass rewrites the row, `corrected`.
- T2b: as T2 with no change of total; the next pass stores the amount without a second write.

Test: `uv run pytest -q tests/integration/test_expenses_itf_pass.py`

## Step 2: owner sync accepts the unfinished values `[worker]`

Files: `src/invoicebot/modules/expenses/book_owner.py`, `tests/integration/test_expenses_itf_pass.py`.

In `_match_bot_rows`, for present bot rows: read `book.unfinished_corrections` once for all held rows. A row that
is not at its place with its own values, but whose unfinished values stand at its place, or (with no equal of its own
values anywhere) on exactly one row, takes them: store the values with the matching `*_corrected` audit (a public
function in `book.py`, shared with step 1) and claim that sheet row. It is not gone and makes no owner row. Keep
#594's `match_concepts` and `_adopt_sheet_concept` behaviour.

Tests, each written failing first:
- T1: the write lands, the read-back raises, then owner sync runs: the ITF row is `present` with the new amount, no
  gone row (no GA-021), no new owner row, and the next ITF total is not inflated.
- T4: the same failure through `correct_income`, then owner sync: the income row is `present` with the new values.
- T6: the write never landed, then owner sync: the row keeps its old values and stays `present`.

Test: `uv run pytest -q tests/integration/test_expenses_itf_pass.py`

## Step 3: a never-written ITF row at 0.00 is not appended `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `tests/integration/test_expenses_itf_pass.py`.

`_pending` leaves out an ITF row (`kind = 'itf'`) with `sheet_row IS NULL` whose amount
(`coalesce(out_pen, out_usd)`) is 0. The row stays `pending` and keeps following the total; it is never marked gone
(`record_itf` would not book that day again). If R-G41 in the specs says otherwise about a zero day, stop and report.

Test T5, failing first: a pending, never-written ITF row drops to 0.00: nothing is appended; the total goes back above
0: the row is appended with that amount.

Test: `uv run pytest -q tests/integration/test_expenses_itf_pass.py`
