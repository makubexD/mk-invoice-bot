# Plan: choose which pending bank line to answer (Option A, brief 1221-2200)

Mock-up: `docs/mockups-bank-pick-line.md`. Owner decision: month buttons under the pending list; **Saltar** leaves the
line open (no answer stored, no `later`), skipped lines come back after the others.

Design: stateless. A month button (`gas_pend_YYYY-MM`) asks the first unanswered unknown line of that month (any
account, `open_lines` order) to the presser, without stamping it asked. **Saltar** (`gas_lin_skip:KEY`) asks the next
unanswered unknown line of the same month after KEY in that order, wrapping to the first, so skipped lines return
after the others. "Unanswered unknown line" is what `unknown.ask_next` already means: `_unanswered(line)` and
`_kind_of(line) == "other"` and the account is in the expenses settings. Run tests with `uv run pytest -q <file>`,
plus ruff, mypy and lint-imports.

## Step 1: texts for the month list and Saltar `[worker]`

Files: `src/invoicebot/modules/expenses/texts_es.py`.
Add to the texts dict `"GA-602": "Elige el mes a responder:"`, `"GA-603": "No hay más movimientos de ese mes."`,
`"GA-604": "Saltar"`, and to `PIECES` the entry `"skip": "GA-604"` (next to `"later"`). Check how GA-601 and GA-587 are
declared (any second table such as a value-word map or a catalog test) and mirror it. Test: the existing unit test that
covers the expenses texts (find it with `grep -ln texts_es tests/unit`), run it.

## Step 2: pure helpers and the Saltar button `[worker]`

Files: `src/invoicebot/modules/expenses/unknown.py`, `tests/unit/test_expenses_unknown.py`.
In `unknown.py`: add `"skip"` to `_CHOICES`; append `Button(id=button_id("skip", key), title=texts[PIECES["skip"]])`
to the plain question's buttons (`_question_buttons`, after "later"; the remembered-answer buttons stay as they are);
add `def month_counts(lines, codes) -> dict[tuple[int, int], int]` counting the unanswered unknown lines per
`(year, month)`, keeping `lines` order of first appearance; add `def first_of_month(lines, codes, year, month) ->
OpenLine | None`; add `def next_in_month(lines, codes, key) -> OpenLine | None`: the unanswered unknown lines of
key's `(year, month)`, the first one after `key` in order, else the first one that is not `key`, else None. Docstrings
cite R-G45. Unit tests (docstring starts `R-G45:`), using small `OpenLine` builders: counts per month in order; lines
of codes not in `codes` and answered lines are not counted; first_of_month returns the first or None;
next_in_month picks the next, wraps from the last to the first, returns None when key is the only one, ignores other
months; the plain question now has seven buttons ending with `gas_lin_skip:KEY` titled "Saltar"; the remembered
question has the same three buttons as before.

## Step 3: month buttons and the skip handler `[worker]`

Files: `src/invoicebot/modules/expenses/screens_unknown.py`, `tests/integration/test_expenses_pending_lines.py`.
In `_pending`: when `arg` is `YYYY-MM` (regex, month 1-12) ask the first line of that month (`first_of_month` over the
open lines of settings accounts) to `ctx.person` through an after-commit job like `_pending_job`, calling
`unknown.send_question(..., mark=False)`; no list, no stamping; none found: reply `_STALE`. Any other non-empty
arg is ignored like a bad arg today (just return). When the list is shown, pass `buttons=` to `ctx.reply` with one
button per month from `unknown.month_counts` (at most the 6 oldest months; add a `# shortcut:` comment), id
`gas_pend_YYYY-MM`, title `f"{names month, capitalised} ({n})"` using `bank_api.month_name(month).capitalize()` cut
with `invoicebot.modules.expenses.format.cut`; the body gets the line GA-602 appended through the existing record or
lines text (keep the first reply's text equal to today's plus a final line with GA-602: adapt the existing tests'
expected text). In `_line`: choice `skip` asks `next_in_month` of the open lines to `ctx.person` the same way (mark
False, nothing stored); no next line: reply GA-603. Add `skip` handling without breaking the "another button drops the
name being asked" focus reset. Integration tests (own docstrings `R-G45:`; use `_matched`, `_stored`, `chat.press`):
(a) lines in Oct and Nov: the list reply has buttons `gas_pend_2026-10` and `gas_pend_2026-11` titled "Octubre (n)"
and "Noviembre (n)"; (b) `chat.press("gas_pend_2026-11")` replies with the question of the first Nov line, nothing is
stamped asked on it, the Oct line keeps its stamp; (c) a month with no open line replies GA-571; (d) `gas_lin_skip:` on
Nov line 1 asks Nov line 2 and stores nothing on line 1 (`_stored` unchanged); (e) skip on the last Nov line asks line
1; (f) skip when it is the only line of its month replies GA-603 and stores nothing. Update the existing list tests'
expected texts and buttons for the extra GA-602 line and month buttons.
