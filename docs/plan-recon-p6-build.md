# Plan: reconciliation phase 6 build, the `old_book_archived` switch

Roadmap: `docs/plan-reconciliation.md` (Phase 6, steps 4 to 6; E-D798 to E-D803, owner answers 2026-12-22). The flag
stays OFF; the owner flips it later. No deploy.

Design (settles E-D801 with the least code): the flag is `BookSettings.old_book_archived` (default false), so every
old-book writer already receives it through its `book` argument and the guard sits at the write seam without touching
callers. A bot row stops depending on the old-book write like this: with the flag on, `book.append_pending` marks a
pending row `present` with `sheet_row` NULL and writes nothing. That row state is the "not placed in the old book"
marker, so no migration is needed: the flag is one way, so a `present` bot row with no `sheet_row` can only come from
after the flip. (E-D801 asked for a separate marker column; it would have no reader, so it is left out and the PR says
so.) The accountants' copy is rebuilt from the database when the flag is on. `month_message` sends no GA-030 when on
(E-D803). Gate (E-D800): the flag needs `generated_book` set (checked at config load) and the last monthly check
matched (checked on the first sync that sees the flag; if not matched, the old book keeps being written and a warning
is logged).

## Step 1: setting and config gate `[worker]`

Files: `src/invoicebot/modules/expenses/settings.py`, `tests/unit/test_expenses_settings.py` (extend or the existing
settings test file; find it with grep). Add `old_book_archived: bool = False` to `BookSettings`. In `ExpenseSettings`
add an after-validator: `book.old_book_archived` without `generated_book` raises `ValueError`. Tests (docstring starts
with `R-G39`/`E-D800`): default is false; flag with `generated_book` loads; flag without `generated_book` is refused.
Test: `uv run pytest -q tests/unit/test_expenses_settings.py`.

## Step 2: the guard at the write seam `[worker:high: reasoning: the guard must cover every writer listed in E-D801 and keep flag-off behavior identical]`

Files: `src/invoicebot/modules/expenses/book.py`, `src/invoicebot/modules/expenses/book_owner.py`,
`tests/integration/test_expenses_archive_switch.py` (new). With `book.old_book_archived`: `append_pending` marks each
pending row `present` (state change plus the audit `_CONFIRMED`, as `_mark_present`, no sheet read or write, no
`sheet_row`); `rewrite_expense` (book.py ~364), the new-row writer at book.py ~911 and the owner amount edit at
book_owner.py ~695 write nothing to the sheet (they update the database row only where they did before, and return
the same result types). Flag off: no behavior change. Tests (R-G39, E-D800, E-D801; use the fake sheets already used
by `tests/integration/test_expenses_book.py`): flag on, a pending bot row becomes `present` and the fake sheet got no
write; flag on, an expense whose concept changed is not rewritten in the sheet; flag on, the owner amount edit writes
no cell; flag off, `append_pending` writes the row as today (one case). Test:
`uv run pytest -q tests/integration/test_expenses_archive_switch.py tests/integration/test_expenses_book.py`.

## Step 3: matched-check gate on first sync `[inline: design decision on where the stored check is read]`

Files: `src/invoicebot/modules/expenses/sync.py`, plus the test of step 2. In `sync.run`, when the flag is on, read the
latest `expenses_checks` row; if its `result->'books'->>'match'` is not true (or no row), log a warning and run with
the flag treated as off (`book.model_copy(update={"old_book_archived": False})`); the owner turns the flag on only
after a matched check, and a later mismatch does not undo a flip once rows were held. Decide the exact rule when the
step starts.

## Step 4: accountants' copy from the database `[worker]`

Files: `src/invoicebot/modules/expenses/copy.py`, `tests/integration/test_expenses_copy.py` (extend). With
`book.old_book_archived`, `refresh` builds the copy rows as: the old book's header rows (rows 1 to
`book.first_row - 1`, columns A to M, read from the old book) then, for each `present` row ordered by `row_date, id`,
`[sheet_code, date_text, concept, in_pen, out_pen, in_usd, out_usd, None, None, None, tag, None, None]`; same file,
tab, hidden row and digest logic. Flag off: unchanged. Tests (R-G39): flag on, a database row appears in the copy and
the old book is not read below the header; flag on, a row added after the flip appears in the copy; flag off keeps
copying the old book. Test: `uv run pytest -q tests/integration/test_expenses_copy.py`.

## Step 5: no GA-030 when archived `[worker]`

Files: `src/invoicebot/modules/expenses/books_check.py`, `tests/integration/test_expenses_month_message.py` (extend).
`compare` returns None when `env.settings.book.old_book_archived` (E-D803). Tests (E-D803): flag on, the monthly
message has no GA-030 line; flag off, it has. Test: `uv run pytest -q tests/integration/test_expenses_month_message.py`.
