# Mailbox filing: file and undo approved gaps (R-9.16)

The live filing tool closes the gap window of the expenses mail filing. It is tooling only: it sends nothing, writes
no outbox message, creates no expense row, and nothing is deployed with it. Every example below uses synthetic values.

The tool has three commands: `mailbox-dry-run` reports, `mailbox-file` files an approved batch, and `mailbox-unfile`
undoes one applied batch. Both writing commands are dry runs unless `--apply` is given, and both refuse to create a
Drive root folder, a spreadsheet or a book tab.

## 1. Dry run (`mailbox-dry-run`)

Run the read-only report for the gap window first:

```sh
invoicebot mailbox-dry-run --since 2026-11-01 --csv-folder <drive-folder-id>
```

It reads the mailbox since that date, classifies each attachment and records one row per attachment in the
`mailbox_dry_run` table under a new run id. It also writes `mailbox_dry_run.csv` to the Drive folder (`message_id`,
`date`, `sender_domain`, `attachment_kind`, `proposed_folder`, `proposed_name`, `status`, `reason`). Each row is `ok`,
`needs-human` or `duplicate`; only `ok` rows are ever filed. The dry run writes no Drive files and no book rows.

Find the run id you are about to approve in the database (each run has its own `created_at`):

```sql
SELECT DISTINCT run_id, created_at
FROM mailbox_dry_run
ORDER BY created_at DESC;
```

Review the CSV, pick the messages whose `ok` rows you approve, and note the run id. Approve a message id only after
checking its sender: the sender header can be forged, so a domain match alone is not proof the mail is genuine.

## 2. Batch file shape

A batch file is UTF-8 text with one approved message id per line:

```
synthetic-message-id-1
synthetic-message-id-2
```

- Blank lines and spaces around an id are ignored.
- At most 500 ids, no duplicates; each id is 1 to 200 characters of letters, digits, `_` and `-`.
- The file is at most 64 KiB.
- A bad file exits 2 and is refused whole before anything runs, and a missing or non-regular file exits 2.

List only message ids whose `ok` rows the owner approved from that run.

## 3. File a batch (`mailbox-file`)

Dry run first (the default; prints what it would do and writes nothing):

```sh
invoicebot mailbox-file --run-id 00000000-0000-4000-8000-000000000001 --batch approved.txt
```

Then apply it. Stop the bot (or at least the expenses module) while `--apply` runs: the book lock is in-process and
`put_file` reuses a same-named file, so a concurrent run could interleave writes.

```sh
invoicebot mailbox-file --run-id 00000000-0000-4000-8000-000000000001 --batch approved.txt --apply
```

Each message is re-fetched and classified again. A row is filed only when it is `ok` now **and** its (kind, folder,
name) equals an `ok` row stored for that run in `mailbox_dry_run`. From that:

- **Drive:** the invoice PDF (or the statement PDF) is put in the row's folder path below `facturas_folder_id`
  (`Empresa/Facturas/<year>` or `Empresa/EECC/<year>`). The XML is read for the invoice number and total, not filed.
- **Book:** invoices also get one row in columns A to G of `modules.expenses.book` (the active account's `sheet_code`,
  the mail date as `dd/mm/yyyy`, `(<issuer ruc>) -- <doc>`, and the XML total in the out column of its currency).
  Statements (`EECC`) are filed to Drive only, with no book row. An invoice with no XML total, currency, issuer or
  document, or with no active account for its currency, still files the PDF and skips the book row with reason
  `no book row`.
- `--apply` refuses to start when the book's tab is missing: it prints `mailbox-file: the book tab is missing` and
  exits 1.
- Before the first write, `--apply` prints `batch id: <uuid>`. Keep it: it is the id for undo if the run fails
  halfway.

Output format:

- Without `--apply`, the first line is `dry run: nothing was written`.
- One line per outcome: `<message_id> <action> <reason>`.
- A summary line with counts per action (`filed`, `would-file`, `skipped`, `refused`).

Exit codes: 0 done, 2 for bad arguments, settings or batch file, 1 when Drive, Mail or the database failed or any
outcome is `failed` (the failure line prints the exception class name only). A failed outcome does not stop the batch:
the other messages still run. Rerunning the same command is safe — done rows are skipped as `already filed` and the
failed ones are attempted again. Process logs and the terminal carry ids, actions and counts only; never RUCs, names
or amounts.

## 4. What the statuses mean

Each outcome's action is `filed`, `would-file` (dry run), `skipped` or `refused`, with a reason:

| Reason          | Action    | Meaning                                                                                                           |
| --------------- | --------- | ----------------------------------------------------------------------------------------------------------------- |
| `ok`            | `filed`   | The file (and its book row when planned) was written.                                                             |
| `no book row`   | `filed`   | The PDF was written; the invoice's book row was skipped for lack of data or account.                              |
| `already filed` | `skipped` | A done log row already exists for that message, kind and name; filing is idempotent.                              |
| `exists`        | `skipped` | A file of that name is already in the target folder and is not in the log; it is never adopted.                   |
| `interrupted`   | `skipped` | An `intent` row from a crash is still live for that file; it stays blocked until a person looks.                  |
| `changed`       | `refused` | The fresh `ok` rows differ in (kind, folder, name) from the run's stored `ok` rows; the message is refused whole. |
| `unknown`       | `refused` | The run has no stored `ok` row for that message; it is not what the owner approved.                               |
| `gone`          | `refused` | The message is no longer found in the mailbox, including one older than the search window.                        |
| `unreadable`    | `refused` | The message could not be read.                                                                                    |
| `failed`        | `failed`  | A Drive, Sheets or Mail call failed for that item; the batch goes on and the command exits 1.                     |
| `edited`        | `skipped` | Undo only: the book row was changed after filing, so it is not cleared.                                           |

## 5. Undo a batch (`mailbox-unfile`)

Dry run first (the default):

```sh
invoicebot mailbox-unfile --batch-id 00000000-0000-4000-8000-000000000002
```

Then apply it. Stop the bot (or at least the expenses module) while `--apply` runs, for the same reason as
`mailbox-file`: the book lock is in-process and `put_file` reuses a same-named file.

```sh
invoicebot mailbox-unfile --batch-id 00000000-0000-4000-8000-000000000002 --apply
```

Undo works through the `mailbox_filing_log` rows of that batch, newest first:

- **Drive file:** trashed through `trash_file` (moved to the trash, never permanently deleted) using only the
  `drive_file_id` the log recorded. The log holds only files this tool created, so undo trashes only what the log says
  it created; a file that was already in the folder (`exists`) was never adopted and is never touched. A trash of a
  file that was already deleted from Drive shows as `gone` and the log row is stamped `undone`.
- **Book row:** columns A to K are read. Columns A to G are cleared only when every cell still equals the value the
  log recorded, and columns H to K (notes) must all be empty. A row edited meanwhile or carrying a note is skipped
  with reason `edited` and left as it is.
- Each undone log row is stamped `undone`. A second undo finds no live row and does nothing.
- An `intent` row from a crash is skipped with reason `interrupted`.

Output: without `--apply` the first line is `dry run: nothing was written`; then one line per log row
`<message_id> <action> <reason>` with actions `undone`, `would-undo`, `skipped` or `failed`; then the counts. Exit
codes are the same as `mailbox-file`: 0 done, 2 for bad arguments or settings, 1 when Drive, Mail or the database
failed or any outcome is `failed`. A failed outcome does not stop the undo; rerunning the same command is safe, as
undone rows are no longer live and failed rows are attempted again.

## 6. What it never does

- Nothing is sent: no channel message, no outbox message, no mail.
- No expense row and no `expenses_book_rows` row is written; the daily book sync reads the new sheet rows as the
  owner's rows (R-G17).
- No Drive root folder, spreadsheet or book tab is created, and no file is permanently deleted.
- Privacy: the terminal and process logs show ids, actions and counts only. The log table in the owner's database
  holds ids, folder paths, proposed names and the cell values written.
