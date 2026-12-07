# Plan: Gastos ready to turn on

Make the `expenses` module safe to turn on: rehearse the runbook's "Turn it on" with fakes and example data, audit
it, fix what breaks or misleads, and make the steps exact. Nothing is enabled or deployed and nothing calls Google.
`modules/bank` and `/admin` stay untouched (other lanes). Tests use
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/invoicebot_expenses_test`.

## Step 1: The config check refuses what cannot work `[inline: no worker in this lane]`

Files: `scripts/check_erp_config.py`, `tests/unit/test_expenses_settings.py`.

The check prints `ok` for three setups that fail only after the restart. With `expenses` in `enabled`, refuse:

- no `modules.expenses` section;
- no active account in `modules.bank.accounts` (a payment would ask "which account" with no button);
- `account` or `mailbox_account` missing from `google.accounts` of the `config.yaml` beside `erp.yaml` (checked only
  when that file exists, so the example file still passes alone).

Cases, each exit 1 with a line starting `modules.expenses:`: enabled and no section; enabled with no accounts;
enabled with only inactive accounts; unknown `account`; unknown `mailbox_account`; `config.yaml` without `google`.
Exit 0: all names known; no `config.yaml` beside the file; not enabled and no accounts.

Test: `uv run pytest -q tests/unit/test_expenses_settings.py`

## Step 2: No month report from a book that was not read `[inline: judgment, small]`

Files: `src/invoicebot/modules/expenses/daily.py`, `src/invoicebot/modules/expenses/module.py`,
`tests/integration/test_expenses_turn_on.py`.

`daily.run` goes on when the book read fails, and the month check then runs on whatever rows the database holds (none
on the first day), reports every folder unpaid and is saved, so it never runs again. `daily.run` returns whether the
book was read (not failed and not skipped); the month check runs only then, and the next day tries again.

Cases: sheet read fails → no `expenses_checks` row, no GA-023; next run with the sheet back → one GA-023.

Test: `uv run pytest -q tests/integration/test_expenses_turn_on.py`

## Step 3: Bank lines only when bank is on `[inline: judgment, small]`

Files: `src/invoicebot/modules/expenses/month_check.py`, `specs/erp/mvp4a/spec.md` (E-D190),
`tests/integration/test_expenses_turn_on.py`, and any month-check test that expects lines (it enables `bank`).

The runbook says to write the accounts under `modules.bank` and leave `bank` off. Then `month_lines` either raises (a
list with only Gastos' five keys fails `BankSettings`, so the month check never completes) or reports "falta el
estado de cuenta" for every account, which nobody can file. The month check asks for bank lines only when `bank` is in
`enabled`.

Cases: `bank` off with the five-key list → GA-023 sent, no bank line; `bank` off with the full list → no bank line.

Test: `uv run pytest -q tests/integration/test_expenses_turn_on.py tests/integration/test_expenses_month_check.py`

## Step 4: The rehearsal `[inline: the test finds what to fix]`

Files: `tests/integration/test_expenses_turn_on.py`.

One flow on a Telegram payload, with fake Drive, Sheets, media and reader: an `erp.yaml` made from the example passes
the check; the app wiring builds the module and its two tasks; a book whose last row is weeks old; a new expense with
a payment proof; the folder, the proof, one row right under the last one; the accountants' copy equals the book with
row 4 hidden; the daily run records the old rows, reports none gone and checks the month before once; turned off, the
command and an old button write nothing.

Test: `uv run pytest -q tests/integration/test_expenses_turn_on.py`

## Step 5: Exact runbook steps `[inline: user-facing copy]`

Files: `docs/runbook.md` ("Gastos").

- Before turning on: the book is up to date (else the first month check lists every folder since it stopped, once);
  the spreadsheet's locale shows column B as `dd/mm/yyyy`; nothing in A to K below the last row.
- "Turn it on": one sequence with every command (config, check, sign in both accounts, copy tokens, one restart,
  Menú, the log lines that show it started).
- "Turn it off": publish the Menú too.
- What the first day does; the bank line only with `bank` on.

Test: `uv run python scripts/check_erp_config.py`

## Step 6: Security audit findings `[inline: judgment]`

Files: as the audit names them, under `src/invoicebot/modules/expenses/` and its seams, each with its test.

Fix what the `py-security-auditor` run on `modules/expenses` confirms. What is not fixed goes in the PR body.

Test: the tests of the files touched.
