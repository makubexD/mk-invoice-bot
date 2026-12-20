# Statement retry and matching leftovers (#605)

The rule for every case: never write over a row the owner typed. Each test fails before its fix.

## Step 1: a bot row never takes an owner-accounted line `[worker]`

Files: `src/invoicebot/modules/expenses/book_owner.py`, `tests/integration/test_expenses_book_owner.py`.

`_equals` returns only lines whose digest is `_unheld` (same preference for the stored concept as now), so
`_match_present` and `_settle_unsure` mark the bot row gone when every equal line is accounted for by a present
owner row. The `fallback` search of `_settle_unsure` applies the same filter. `_choose_equal` drops the then dead
`_unheld` part of its key. Update the docstrings.

Cases:
- two present owner rows and one present bot row, all identical; the bot's line is emptied: both owner rows stay
  `present`, the bot row is `gone`.
- the same with one owner row: it stays `present`, the bot row is `gone`.

Test: `uv run pytest -q tests/integration/test_expenses_book_owner.py tests/integration/test_expenses_itf_pass.py`

## Step 2: no ITF writes on stale places or deleted tabs `[worker]`

Files: `src/invoicebot/modules/expenses/sync.py`, `src/invoicebot/modules/expenses/reconcile.py`,
`tests/integration/test_expenses_reconcile.py`.

- `_sync_book` returns True only when `sync_owner_rows` ran and was not `skipped` (False when skipped or refused).
  `sync.run` calls `_sync_itf` and `_match_statements` only then: stored `sheet_row`s are stale otherwise.
- `_retry_confirmations` skips a link whose row's tab (`book.book_of(row, env.settings.book)`) is not in
  `env.sheets.tabs(spreadsheet_id)` (casefold; one `tabs` call per spreadsheet per run). No state change.

Cases:
- a linked calculated ITF row, the owner sync skipped, the owner's identical line at the row's stored place:
  `sync.run` leaves that line unchanged.
- a linked calculated ITF row whose tab was deleted (the fake's `read` of a missing tab raises `StorageRefused`, as
  the Google adapter does): `reconcile.run` raises nothing and writes nothing for it.

Test: `uv run pytest -q tests/integration/test_expenses_reconcile.py tests/integration/test_expenses_itf_rows.py`

## Step 3: spec `[inline: spec wording]`

`specs/erp/mvp4a/spec.md`: R-G17 and R-G43 say the three behaviors.
