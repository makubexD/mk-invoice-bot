# Plan: filing approval CSV shows amounts, buyer RUC checked (R-9.16 follow-up of #663)

Goal: the approver sees issuer, total and currency in the dry-run CSV, and an invoice whose buyer RUC is not the
company's own RUC is `needs-human` (so it is never filed). Fresh rows at apply time use the same check, so a buyer
change after approval makes the identity differ and the message is refused as `changed`. No sends, never run
`--apply`, no migration (the CSV is built from the same rows the run stores). Synthetic values only.

Design: `classify`, `read_mail` and `scan` take `buyer_ruc: str`. In `_invoice_rows`, after the XML is readable and
before pairing, `text.buyer != buyer_ruc` gives a `needs-human` row with reason `buyer mismatch`. `MailSource` gets
`buyer_ruc`, passed to `read_mail` in `mailbox_filing.py`. The CSV gets columns `issuer`, `doc`, `total`, `currency`
(escaped like the others; empty when unknown).

## Step 1: CSV columns and buyer check in the dry run `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_dry_run.py`, `tests/unit/test_mailbox_dry_run.py`.
Change: add `issuer`, `doc`, `total`, `currency` after `reason` in `CSV_COLUMNS` and `_csv_cells` (total as plain
`str(Decimal)`). Add keyword-less parameter `buyer_ruc: str` (last positional) to `classify`, `read_mail` and `scan`,
and the buyer check above (reason text `buyer mismatch`; a missing buyer also mismatches). Update every existing
call in the test file with a `buyer_ruc` value that matches its fixtures' buyer.
Cases (docstring starts `R-9.16`): CSV header has the four new columns; an ok row's CSV line shows its issuer, doc,
total and currency; a needs-human row has them empty; XML with another buyer gives needs-human `buyer mismatch` and
no PDF is filed for it; XML with no buyer gives needs-human `buyer mismatch`; matching buyer stays `ok`.
Test: `uv run pytest -q tests/unit/test_mailbox_dry_run.py`

## Step 2: pass the buyer RUC through filing `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_filing.py`, `tests/unit/test_mailbox_filing_plan.py`,
`tests/integration/test_mailbox_filing.py`, `tests/integration/test_mailbox_dry_run_db.py`.
Change: `MailSource` gets `buyer_ruc: str`; `_file_message` passes it to `read_mail`. Fix the two integration
callers (`MailSource(...)` and `scan(...)`) to pass the fixtures' buyer.
Cases: apply on a message whose fresh XML has another buyer than the stored `ok` row is refused `changed`, nothing
written; matching buyer files as before.
Test: `uv run pytest -q tests/integration/test_mailbox_filing.py tests/integration/test_mailbox_dry_run_db.py tests/unit/test_mailbox_filing_plan.py` (needs postgres up).

## Step 3: wire the company RUC in both commands `[worker]`

Files: `src/invoicebot/cli.py`, `src/invoicebot/cli_mailbox_filing.py`, `tests/unit/test_cli_mailbox_filing.py`,
`tests/unit/test_cli_mailbox_dry_run.py`.
Change: `_run_mailbox_dry_run` passes `cfg.owner.ruc` to `scan_mailbox`; `_mail_source` takes the config's owner RUC
and sets `MailSource.buyer_ruc` (look at how its caller gets `context.cfg`). Fix existing tests' fakes.
Cases: the dry-run command passes the owner RUC to the scan; the filing command builds a source with it.
Test: `uv run pytest -q tests/unit/test_cli_mailbox_filing.py tests/unit/test_cli_mailbox_dry_run.py`

## Step 4: runbook `[worker]`

Files: `docs/mailbox-filing.md`.
Change: in section 1, list the new CSV columns, say a buyer other than the company RUC is `needs-human` and never
filed, and tell the approver to check issuer, total and currency (booked from mail that may be forged).
Test: `npx prettier --check docs/mailbox-filing.md`
