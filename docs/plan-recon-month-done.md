# Plan: reconciliation month "definition of done" check (protocol stage 6)

Brief `1222-1822`. A month of the guided reconciliation is done when four things hold. This plan adds one read-only CLI
command, `reconcile-month-done --month YYYY-MM`, that prints four pass/fail lines with counts only (no names, amounts
or ids) and exits 0 only when all four pass. No deploy, no writes.

## What main already offers

| #   | Condition                                             | Main today                                                                                                            | Covered |
| --- | ----------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- | ------- |
| 1   | open statement lines are 0 or parked                  | Bank screens ask about each unmatched line; `skip` parks it. No count per month, no command.                          | No      |
| 2   | each line has its document or a no-document reason    | `expenses_expenses.invoice_state` (`missing`, `filed`, `not_applicable`). Per-expense only, no per-month count.       | No      |
| 3   | month totals match the statement                      | GA-030 monthly check (`bank/checks.py`) compares statement totals with the sheet book, but only inside the live chat. | Partly  |
| 4   | the sheet-vs-database report shows no unexplained row | `reconcile-compare` stores findings in `reconcile_compare`; `reconcile-exceptions` writes a CSV. No pass/fail.        | Partly  |

So the command is a counter over tables that already exist. Its totals line compares each filed statement's totals with
the sum of its stored `bank_lines` (the sheet-book comparison stays GA-030's, which needs the live sheet).

## The four lines

Month is `YYYY-MM`. Each line prints `<name>: pass|fail (<count>)`.

1. `open_lines`: `bank_lines` of the month with `book_row_id IS NULL AND (answer IS NULL OR answer` in bank's `OPEN_ANSWERS`). Lines with `answer = 'skip'`
   count as parked. Pass at 0.
2. `without_document`: lines of the month whose `book_row_id` points to a row with an `expense_id` whose
   `expenses_expenses.invoice_state = 'missing'`; cancelled expenses are excluded; plus linked present hand rows (no expense) whose concept carries the pending mark. Pass at 0.
3. `totals`: filed `bank_statements` of the month whose `total_in`/`total_out` is NULL, or differs from the sum of its
   `bank_lines` `amount` per `direction` ('in', 'out'), or that has no lines. Count of such statements, plus one for
   each expected active account with no filed statement. An expected account is an active account whose first month
   (`first_month`) is not after the tested month and whose month is not closed without a statement
   (`bank_closed_months`). A statement whose lines were read and has no lines with zero totals passes. Pass at 0.
   A month with no filed statement fails once per expected active account (not count 1).
4. `compare_findings`: rows of `reconcile_compare` with `month = <month>`. Pass at 0.

Exit code: 0 when all four pass, 1 when any fails, 2 for a bad `--month`, no `DATABASE_URL`, an unreadable `erp.yaml` or `modules.bank`, or a database that cannot be read.

## Step 1: counting function `[worker]`

Files: `src/invoicebot/ops/reconcile_month_done.py` (new), `tests/integration/test_reconcile_month_done.py` (new).

`async def month_done(conn, month: str, *, open_answers, account_firsts) -> MonthDone` where `account_firsts` maps each
active account code to its first `(year, month)` and `MonthDone` is a frozen dataclass with four `Check(name, count)`
entries and `ok`. Only SELECTs. `render(done) -> list[str]` returns the four lines `name: pass (0)` or
`name: fail (3)`. Module docstring states its one job and cites R-9.16.
Integration tests (real Postgres, synthetic rows, docstrings start with `R-9.16`), cases and results:

- empty month: `open_lines` pass 0, `without_document` pass 0, `totals` fail 1 (no statement), `compare_findings` pass 0.
- one unmatched line with no answer: `open_lines` fail 1; same line with `answer='skip'`: pass 0.
- a matched line whose expense has `invoice_state='missing'`: `without_document` fail 1; `filed` and `not_applicable`: pass.
- statement totals equal to line sums: `totals` pass 0; one total off by 0.01: fail 1; NULL total: fail 1.
- a `reconcile_compare` row for the month: `compare_findings` fail 1; a row for another month: pass 0.
- a month where all four pass: `ok` is true.
  Test: `uv run pytest -q tests/integration/test_reconcile_month_done.py`.

## Step 2: unit test of `render` `[worker]`

Files: `tests/unit/test_reconcile_month_done_render.py` (new). Build a `MonthDone` by hand: all pass renders four lines
`name: pass (0)`; one failing count 3 renders `name: fail (3)`; `ok` is false when any check fails. Docstrings start with
`R-9.16`. Test: `uv run pytest -q tests/unit/test_reconcile_month_done_render.py`.

## Step 3: CLI wiring `[worker]`

Files: `src/invoicebot/cli.py`, `tests/unit/test_cli_reconcile_month_done.py` (new).

Copy the `reconcile-history` pattern: `_add_reconcile_month_done_parser` with required `--month`, add the command name to
the `_database_command` set and its dispatch (next to `reconcile-history`), `_reconcile_month_done` validates the month
with the existing `_month` helper (exit 2) and `DATABASE_URL` (exit 2), then runs the check in one connection, always
rolls back, prints each line of `render` with `show`, returns 0 when `ok` else 1.
Unit tests follow `tests/unit/test_cli_reconcile_history.py` (it fakes the pool): bad month exits 2; no `DATABASE_URL`
exits 2; all pass returns 0 and shows four lines; one fail returns 1. Test: `uv run pytest -q
tests/unit/test_cli_reconcile_month_done.py tests/unit/test_cli_reconcile_history.py`.

## Step 4: docs `[worker]`

Files: `docs/reconciliation-runbook.md`, `docs/plan-reconciliation.md`. Add the command to the runbook where the
per-month steps are, with the four lines and what each fail means; one line in the stage 6 row of the roadmap table.
No private values. Test: `uv run ruff format --check` is not needed; read the diff.

## Step 5: finish `[inline: review and PR]`

Ruff, ruff format, mypy, lint-imports, own tests; `py-code-reviewer` on the diff; PR; `pr-ready`; merge on 0.
