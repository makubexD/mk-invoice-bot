# Plan: mailbox gap-window dry run (R-9.16)

Brief: `backlog/claimed/1220-2207-...-mailbox-dry-run-selfcontained.md`. Branch `feat/mailbox-dry-run-1220`.

A one-off command, built like `ops/reconcile_inventory.py` (#655) but living in `modules/expenses/mailbox_dry_run.py`
(import-linter: `ops` may not import the kernel or a module, and the kernel and modules are what the rules live in; only
`cli.py` composes them): it reads the mailbox from a date, says per
attachment what filing _would_ do, and writes the report to the `mailbox_dry_run` table and to a CSV in a private
Drive folder. It files nothing: no label, send, sheet or book write, no Drive folder created.

## Decisions

- **Read-only by construction.** The scan takes only the `fetchers.email_inbox.Mailbox` port (`search`, `attachments`,
  `download`) and a `ReportSink` (one `put_file`). It never receives `CompanyMail`, a filing Drive client or a book
  client. `expenses/drive.ensure_expense_folder` creates folders and is never called: the folder is a _path string_.
- **Why `Mailbox` and not `MailSearch`:** `MailSearch` returns no message id and is capped at 20 messages. The scan
  needs the id and the whole window. The scan asks for `SEARCH_TOP_DRY_RUN = 500` newest messages from `since`, and
  when it gets that many the report's last row says `capped`, so a silent cut is visible.
- **Kinds and rules reused, not copied:** type by bytes `expenses/mail_filing.accepted`; invoice XML read through the kernel `FileReader` seam (a module may not import `extract`);
  statement name through an injected `StatementRule` callable `(file name) -> (year, proposed name) | None`, built in
  `cli.py` from a new `bank.api.statement_rule(accounts)` over `bank/names.parse_file_name` + `statement_file_name` (expenses
  reaches the bank only through its api, R-G2); invoice name
  `expenses/names.invoice_file_name`. Folder is the old tree's shape: `Empresa/Facturas/<year of the mail>` for an invoice and
  `Empresa/EECC/<year>` for a statement (the tree `reconcile_inventory` walks).
- **Status:** `ok` (kind known, name proposed, nothing like it filed), `duplicate` (the same `(supplier_ruc,
serie_numero)`, else the same `(name, size_bytes)`, is in `reconcile_inventory`; there is no hash column and the
  merged 0078 is not edited, so this is the limit), `needs-human` (a PDF with no XML beside it, an XML that does not
  parse, a statement name that matches no account, two XMLs with the same number in one mail, a file over the cap).
- **Privacy.** The CSV and table hold sender _domain_ only, message id and proposed names; fixtures are synthetic. The
  live run needs a deploy and the real mailbox: it is not part of this brief (one line in the PR).

## Step 1: table `mailbox_dry_run` `[worker]`

Files: `migrations/versions/0079_mailbox_dry_run.py` (check the head on origin/main first), `tests/integration/test_schema.py`.
Columns: `run_id uuid`, `message_id text`, `received date`, `sender_domain text`, `attachment_kind text`,
`proposed_folder text`, `proposed_name text`, `status text CHECK (ok|needs-human|duplicate)`, `reason text`,
`created_at timestamptz default now()`, primary key `(run_id, message_id, proposed_name, reason)`. Plain SQL, expand only.
Test: `uv run pytest -q tests/integration/test_schema.py`.

## Step 2: classifier `[worker]`

File: `src/invoicebot/modules/expenses/mailbox_dry_run.py` and `src/invoicebot/modules/bank/api.py` (`statement_rule`) (pure part: `Row`, `classify(files, statement_rule, inventory)`), tests in
`tests/unit/test_mailbox_dry_run.py`. Cases and results:

1. PDF + matching UBL XML, number not in inventory: row kind `invoice`, folder `Empresa/Facturas/<year of the mail>`, name `Factura_F001-123.pdf`, `ok`.
2. Same, number in inventory by `(ruc, serie_numero)`: `duplicate`, reason `inventory`.
3. Same, no ruc match but same `(name, size_bytes)`: `duplicate`.
4. PDF with no XML beside it: `needs-human`, reason `no xml`.
5. XML that does not parse: `needs-human`, reason `xml unreadable`.
6. Two XMLs with the same number in one mail: second is `duplicate`, reason `same mail`.
7. PDF named like a statement of a known account: kind `statement`, folder `Empresa/EECC/<year>`, name from `statement_file_name`, `ok`.
8. Statement name of no account: `needs-human`, reason `unknown account`.
9. Statement already in inventory by name+size: `duplicate`.
10. A file of another type (image, zip) or over `MAX_BYTES`: no row for a type, `needs-human` `too big` for size.
11. `sender_domain` is the domain of the From address, `""` when the header has no plain address.
    Test: `uv run pytest -q tests/unit/test_mailbox_dry_run.py`.

## Step 3: scan, sink and CSV `[worker]`

Same module: `async def scan(mailbox, conn, sink, *, since, run_id, statement_rule)`; `CSV_COLUMNS = (message_id, date,
sender_domain, attachment_kind, proposed_folder, proposed_name, status, reason)`; rows into `mailbox_dry_run`; CSV
through `escape_formula` (as 0078's), put once with `sink.put_file`. Loads `reconcile_inventory` rows with a read query.
Test: step 5.

## Step 4: CLI `[worker]`

`src/invoicebot/cli.py`: `mailbox-dry-run --since YYYY-MM-DD --csv-folder <id>`, wired like `reconcile-inventory`
(same Secrets, Drive and mailbox setup). Unit test in `tests/unit/test_cli_mailbox_dry_run.py`: argument parsing
and `--since` required, as the neighbour test does.

## Step 5: integration tests `[worker]`

`tests/integration/test_mailbox_dry_run_db.py`, a fake `Mailbox` with synthetic threads, real Postgres. Cases:

1. A run over four messages (invoice, duplicate, statement, lonely PDF) writes four rows with the statuses of step 2 and one CSV with the same rows.
2. **No writes:** the fake mailbox and sink record every call; only `search`, `attachments`, `download` and one `put_file` happened; row counts of `expenses`, `expense_files`, `bank_statements` (if present) and the book tables are equal before and after.
3. A message before `--since` is skipped.
4. 500 messages found: last row reason `capped`.
5. A second run with a new `run_id` keeps the first run's rows.
   Test: `uv run pytest -q tests/integration/test_mailbox_dry_run_db.py`.

## Step 6: review `[inline: judgment]`

`py-code-reviewer` (Opus, high) and `py-security-auditor` (file parsing, Drive upload); own tests only. Then PR, merge
on pr-ready 0, one line in the PR: the report run waits for the deploy.
