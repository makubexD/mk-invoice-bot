# Plan: tell the admins of a held book row (owner question 73, Gastos)

A book row changed on the sheet before the bot confirmed it is held: never written again, and today nobody is told.
The admins get GA-056 once per row.

## Step 1: GA-056, spec and owner question `[inline: user-facing copy]`

Files: `texts_es.py`, `specs/erp/mvp4a/spec.md` (R-G15, GA-056 row), `tests/unit/test_expenses_texts.py`,
`docs/owner-questions.md`. Test: `uv run pytest -q tests/unit/test_expenses_texts.py`.

## Step 2: record the hold and send the notice `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `after.py`, `sync.py`, `tests/integration/test_expenses_sync.py`.

- `book.py`: add `HELD = "book_row_held"`. In the held branch of `settle_earlier_attempt`, write that audit action
  (`_audit`, detail `book_row`, `sheet_row`) only if `k_audit` has none for the row yet.
- `after.py`: add `report_held(task)` next to `report_gone`, same shape: rows with `origin = 'bot'`,
  `state = 'pending'`, a `book.HELD` audit and no `book_row_held_reported` audit get `task.notify(conn, task.owner,
  "GA-056", row=row.sheet_row, date=row.date_text, concept=row.concept, amount=_amount_text(row))` and that audit.
- `after.after_message` and `sync.py` call `report_held` right after `report_gone`.

Cases (integration, `test_expenses_sync.py`):

1. A written row is changed before the read-back; the next sync sends GA-056 to the owner once, its text holding the
   sheet row number, date, concept and amount; a further sync sends nothing.
2. The same, but the values are restored before that next sync: no GA-056, the row ends `present`.
3. The write lands and the read-back raises `StorageUnavailable`: no GA-056 in that run, nor in the next (the row
   is confirmed).

Test: `uv run pytest -q tests/integration/test_expenses_sync.py tests/integration/test_expenses_book_append.py
tests/integration/test_expenses_after.py`.
