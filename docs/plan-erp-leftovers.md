# ERP leftovers (from #139 and #140)

Stay out of `/admin` and `modules/expenses`. Enable and deploy nothing. Example data only. Each step is test
first. `TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_sunat_test`.

## Step 1: a filed statement keeps its row `[inline: coordinator forbids mk-exec]`

Files: `src/invoicebot/modules/bank/intake.py`, `tests/integration/test_bank_intake.py`,
`specs/erp/mvp4a/spec.md`.

Once the month's file is in Drive, any failure of the filing transaction saves the row alone in a second
transaction, then fails as before (K-001, R-K14). Resending then answers "already filed". E-D200.

Test: `uv run pytest -q tests/integration/test_bank_intake.py`

## Step 2: the shutdown log says what happened `[inline: coordinator forbids mk-exec]`

Files: `src/invoicebot/app.py`, `src/invoicebot/modules/bank/intake.py`, `tests/unit/test_app_erp_settle.py`,
`tests/integration/test_bank_intake.py`.

`_erp_settled` says the jobs were still running when the wait ended, not that they were abandoned. The bank
logs that a statement was saved in its extra time; it already logs the lost case.

Test: `uv run pytest -q tests/unit/test_app_erp_settle.py tests/integration/test_bank_intake.py`

## Step 3: no second issue for a RUC-10 issuer `[inline: coordinator forbids mk-exec]`

Files: `src/invoicebot/pipeline/gaps.py`, `src/invoicebot/github/transport.py`,
`src/invoicebot/github/issue_text.py`, `tests/unit/test_github_transport.py`, specs (D236).

The `create_issue` row carries a random `ref`. A person's issue holds it in a second hidden marker, and the
retry searches for that. A hash of the fingerprint would not do: a DNI can be brute-forced from it.

Test: `uv run pytest -q tests/unit/test_github_transport.py tests/unit/test_github_issue_text.py`

## Step 4: split and digit-preceded person RUCs `[inline: coordinator forbids mk-exec]`

Files: `src/invoicebot/gaps/privacy.py`, `tests/unit/test_gaps_privacy.py`, specs (D236).

The plain `10` + 9 digits rule stays as it is. A RUC with `-`, `.`, `_` or a space around the DNI, or one
that ends a longer run of digits, is also hidden, only when its check digit is right.

Test: `uv run pytest -q tests/unit/test_gaps_privacy.py tests/unit/test_github_issue_text.py`

## As run

- E-D181 in the commit messages is E-D200: the admin lane took E-D181 first.
- Review fixes touched files no step names: the check digit moved to `src/invoicebot/ruc.py` (`gaps` may not
  import `extract`), with its importers and `.importlinter`; `tests/integration/test_pipeline_gaps.py` and
  `tests/synthetic_rucs.txt` too.
