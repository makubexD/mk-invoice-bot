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
`date`, `sender_domain`, `attachment_kind`, `proposed_folder`, `proposed_name`, `status`, `reason`, `issuer`, `doc`,
`total`, `currency`). Each row is `ok`, `needs-human` or `duplicate`; only `ok` rows are ever filed. An invoice whose
XML buyer is not the company RUC (`owner.ruc`) is `needs-human` with reason `buyer mismatch` and is never filed;
`--apply` runs the same check, so a buyer change after approval is refused as `changed`. The dry run writes no Drive
files and no book rows.

Find the run id you are about to approve in the database (each run has its own `created_at`):

```sql
SELECT DISTINCT run_id, created_at
FROM mailbox_dry_run
ORDER BY created_at DESC;
```

Review the CSV, pick the messages whose `ok` rows you approve, and note the run id. Approve a message id only after
checking its sender: the sender header can be forged, so a domain match alone is not proof the mail is genuine.
Before approving, also check the row's issuer, total and currency: the book row is built from them, and the mail may
be forged. `--apply` re-reads the same message and binds only the kind, folder and name, so the amounts you approved
are the ones in the unchanged mail.

## 1b. A PDF with no XML, and the guía (owner rule, 2026-12-22)

For the owner's own company the documents are the invoice PDF, plus the guía if one applies. An XML is never needed
and never asked for. So a mail whose invoice PDF has no XML is read from the PDF, only when it is unambiguous; the
title is the first eight non-blank lines, whitespace collapsed. The row is `ok` with reason `read from pdf`, and the
CSV columns `issuer`, `doc`, `total` and `currency` show what was read, so you check them before `--apply`, as for an
XML row. Unreadable stays `needs-human`, reason `pdf unreadable: <field>` (`text` when the PDF has none):

- **Credit or debit note:** the folded text (whitespace collapsed) holds `nota de credito`, `nota credito`,
  `nota de debito`, `nota debito` or `documento que modifica`, or a document number has a series starting `FC`, `FD`,
  `BC` or `BD`: `credit note`.
- **Total label:** a candidate line begins with a label (`importe total`, `total a pagar`, `importe a pagar` or
  `total general`, whitespace collapsed; a leading `:` or `-` is allowed) then one symbol-bearing money and nothing
  else; text before the label refuses the whole read. A candidate without that money, a `-S/` or `(S/` money, an
  apostrophe thousands separator (`1'180.00`) or candidates that differ is `total`; all candidates agreeing is the
  total. A label line carrying a not-total word (`igv`, `isc`, `detraccion`, `anticipo`, `cuota`, `pendiente`,
  `retenido`, `percibido`, `detraido`, `saldo`, `neto` and the like) is not a candidate.
- **Deductions:** when any line holds `detrac`, `retenc`, `percep`, `anticipo` or `neto`, a `total a pagar` or
  `importe a pagar` line is not a candidate; only `importe total` and `total general` are.
- **Competitors:** any other line with `total`, `importe` or `monto` (not `sub total`, not a deduction or tax-only
  line) and a money competes and must agree in amount and currency; a line with a total word and a money-less amount
  (any `\d{2,}` run without a symbol, like `TOTAL 1,180.00` or `TOTAL 1038`) refuses, a total-word line whose money
  is on the next non-blank line competes, a total-word line whose next non-blank line holds neither a money nor a
  bare amount (and is not itself a total, not-total or non-competing line) refuses too, and an `igv` line with a total
  word and a money competes, except a plain tax line (`total igv`, `igv total`, or `igv` with an optional rate like
  `18%` or `(18.00%)`, then an optional `:` and exactly one money). `en soles` and `en dolares` lines are not
  dropped: they compete too.
- **Currency:** a line with folded `moneda` reads only the text right after `moneda` and an optional `:` up to two
  spaces or the end; dollars (`dolar`, `dolares`, `usd`, `us$`, `dollar`, `dollars`) or soles (`sol`, `soles`, `pen`)
  as whole words there that disagrees with the read currency refuses as `total`.
- **Number:** the number and kind come only from the title: exactly one distinct document number there, and the title
  must hold `factura` or `boleta` as a word agreeing with its series kind; else `number`. A title with the word `serie`
  is `number` too (series and number apart). Any other document number anywhere in the full text, or a title line
  holding the number with `anticipo`, `relacionado`, `referencia` or `modifica`, is `number`.
- **Issuer and buyer:** exactly two distinct RUCs in the text (a RUC is eleven digits, even glued to its label; eleven
  digits split by spaces, dots or hyphens count as a RUC-like group only when, with the separators removed, they start
  `10`, `15`, `17` or `20` and hold no money shape `\d+\.\d{2}`, otherwise they are ignored; a split group is never
  returned as issuer or buyer, the issuer must be a plain eleven-digit RUC); the first party RUC is the issuer and
  the second must be the buyer's RUC (if the first party RUC is on a `transportista`, `transporte`, `transportes`,
  `ose`, `proveedor de servicios electronicos`, `cliente` or `adquiriente` line the read is refused as `issuer`,
  never swapped with the second; a RUC on a `pse`, `autorizado` or `resolucion` line still counts toward three or
  more but is never the issuer or the buyer; a `representacion` line's RUC is a party RUC like any other). One or
  none is `issuer`; three or more, or a buyer that is not the company's, is `buyer`.
- **Guía title:** a guía's title says `guia de remision` or `guia remision`; a word `factura` or `boleta`, or a
  document number, anywhere in the text makes it `guia or invoice`.
- **Guía number:** exactly one distinct `EG01-5`, `EV01-5`, `T001-5` or `V001-5` style number in the title, never
  all zeros; a title naming a `transportista` refuses, and a title line holding a guía number with `anticipo`,
  `relacionad`, `referencia`, `modifica` or `remitente` refuses too (a plain `GUIA DE REMISION REMITENTE` or
  `GUIA DE REMISION ELECTRONICA REMITENTE` title line with only its own number still reads); none or several is
  `guia number`.
- **Guía row:** when the mail has exactly one distinct invoice, the guía gets its own row (`attachment_kind` `guia`,
  same folder as the invoice, name `Guia_<invoice number>_<guía number>.pdf`, status `ok`) and is filed beside the
  invoice. The invoice's book concept then names both: a new row reads `(<issuer ruc>) -- F001-123, EG01-5`; a
  pending row it links lists all numbers sorted, like any link (section 3b), so `EG01-5, F001-123`. Several distinct
  invoices in the mail: `needs-human`, `guia: several invoices`; none: `guia: no invoice`; the one invoice is already
  in the old Drive inventory: `guia: invoice already filed`.
- **XML mails are unchanged.** A mail with an XML still reads the XML; the PDF is read only when no XML pairs with it.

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

Then apply it. `--apply` takes a Postgres advisory lock, so while another tool run holds it the command refuses to
start (exit 1, `mailbox-file: another run holds the book lock`) before any Drive, Mail or Sheets call. It also
refuses to start while a bot book writer holds the lock shared (exit 1); rerun it a moment later. While a `--apply`
run holds the lock, a bot book write raises `BookLocked` (a retryable `StorageUnavailable`): nothing is written and
the owner may see the usual "try again" failure. Stopping the bot is no longer needed. While `--apply` runs, the
bot's book reads that need the lock fail with a retryable error; the daily run and the book sync may then alert
admins (a storage-unavailable alert) and the daily month check waits until the next day, so avoid starting `--apply`
near the daily run or the sync. A dry run does not take the lock.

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
- A summary line with counts per action (`filed`, `would-file`, `skipped`, `refused`, `failed`).

Exit codes: 0 done, 2 for bad arguments, settings or batch file, 1 when Drive, Mail or the database failed, another
run holds the book lock, or any outcome is `failed` (the failure line prints the exception class name only). A failed
outcome does not stop the batch: the other messages still run. Rerunning the same command is safe only for rows that
failed before the `intent` row was committed: done rows are skipped as `already filed`, and those failed ones are
attempted again. A failed Drive upload ends its file log row `undone` (file absent) or `done` with its
`drive_file_id` (file found); it stays `intent` only when the Drive lookup also failed or the process was killed, and
a failed book row write also stays `intent`. A row that stays in state `intent` is reported by later runs as
`skipped interrupted`, and undo skips it too. Recover it by hand first (Recovery in section 4). Process logs and the
terminal carry ids, actions and counts only; never RUCs, names or amounts.

## 3b. Pending rows (link instead of a second row)

Before filing an invoice, the tool looks in the book for a payment row still marked pending: its concept ends in
`FACTURA PENDIENTE` (written `(NN_Name -- FACTURA PENDIENTE)`) and it has the same sheet code as the invoice, an out
amount within 0.05 of the invoice total (or of the sum of the invoices of the same issuer and currency in the run), a
date from 45 days before the mail date up to the mail date, and columns H to K empty.

- **One match:** the tool rewrites column C only, replacing `FACTURA PENDIENTE` with the document numbers (sorted,
  comma separated), and keeps the payment date and amount. The first invoice of a group writes; the others are
  logged as followers and write nothing to the sheet.
- **No match:** a new row is appended as before.
- **Needs human:** several matches, a row an earlier invoice of the run already took, or an unreadable date means
  nothing is filed for that message, and the outcome is `skipped` with reason
  `needs human: N pending rows match`. A group where part was already filed as a link holds the rest with reason
  `linked group partly filed: needs human`.
- **Dry run:** each invoice shows
  `link row N: <old concept> -> <new concept>; total check <invoice total> vs <row amount>`. Check the total check
  line by eye.
- **Undo:** a link is undone by writing the old concept back into column C only, while the row still holds what the
  tool wrote and H to K are empty. Followers show undone `with leader`.
- **Known limit:** the tool never touches the expenses database. If the pending row belongs to a bot expense, the
  sheet now names the documents while the expense still says missing. Whether the bot sync reverts the concept is an
  open question for the owner.

## 4. What the statuses mean

Each outcome's action is `filed`, `would-file` (dry run), `skipped`, `refused` or `failed`, with a reason:

| Reason                    | Action    | Meaning                                                                                                                                 |
| ------------------------- | --------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| `ok`                      | `filed`   | The file (and its book row when planned) was written.                                                                                   |
| `read from pdf`           | `filed`   | Dry run: an invoice PDF with no XML was read from its text and is `ok`; the issuer, doc, total and currency were read.                  |
| `guia of invoice`         | `filed`   | Dry run: a guía PDF with exactly one invoice in its mail is `ok` and is filed beside it; its number goes on the invoice's book concept. |
| `pdf unreadable: <field>` | `skipped` | Dry run `needs-human`: an unpaired PDF's text lacks `number`, `total`, `issuer`, `buyer` or `text`; nothing is filed.                   |
| `guia: several invoices`  | `skipped` | Dry run `needs-human`: a guía PDF in a mail with several invoices; nothing is filed.                                                    |
| `guia: no invoice`        | `skipped` | Dry run `needs-human`: a guía PDF in a mail with no invoice; nothing is filed.                                                          |
| `no book row`             | `filed`   | The PDF was written; the invoice's book row was skipped for lack of data or account.                                                    |
| `already filed`           | `skipped` | A done log row already exists for that message, kind and name; filing is idempotent.                                                    |
| `exists`                  | `skipped` | A file of that name is already in the target folder and is not in the log; it is never adopted.                                         |
| `interrupted`             | `skipped` | An `intent` row from a crash is still live for that file; it stays blocked until a person looks.                                        |
| `changed`                 | `refused` | The fresh `ok` rows differ in (kind, folder, name) from the run's stored `ok` rows; the message is refused whole.                       |
| `unknown`                 | `refused` | The run has no stored `ok` row for that message; it is not what the owner approved.                                                     |
| `gone`                    | `refused` | The message is no longer found in the mailbox, including one older than the search window.                                              |
| `unreadable`              | `refused` | The message could not be read.                                                                                                          |
| `failed`                  | `failed`  | A Drive, Sheets or Mail call failed for that item; the batch goes on and the command exits 1.                                           |
| `edited`                  | `skipped` | Undo only: the book row was changed after filing, so it is not cleared.                                                                 |
| `other folder`            | `skipped` | Undo only: the row's folder differs from the folder the dry run planned for that message; the file is not trashed.                      |
| `other book`              | `skipped` | Undo only: the row's book or tab differs from the configured ones; the book row is not cleared.                                         |

### Recovery after a crash or a `failed` outcome

A failed Drive upload ends its file log row `undone` (the file is absent) or `done` with its `drive_file_id` (the
file is found); Drive may briefly miss a file it just created, so check before deciding. A row stays in state
`intent` only when that Drive lookup also failed, when a failed book row write left it so, or when the process was
killed. List the live intent rows of the batch:

```sql
SELECT id, message_id, kind, name, folder
FROM mailbox_filing_log
WHERE batch_id = <batch> AND state = 'intent';
```

For each row, check Drive for the file at `folder`/`name`, or the book for the row. Then do one of three things:

- **Nothing is in Drive or the book for that row:** set the log row to undone:
  `UPDATE mailbox_filing_log SET state = 'undone', undone_at = now() WHERE id = <id>;`
- **A file or row is there and you do not want it:** trash the file or clear the book row by hand, then set the log
  row to undone as in the first case:
  `UPDATE mailbox_filing_log SET state = 'undone', undone_at = now() WHERE id = <id>;`
- **The write did happen and you want to keep it:** set the log row to done, and set `drive_file_id` to the Drive
  file id (file row) or `sheet_row` to the row number (book row) in the same UPDATE:
  `UPDATE mailbox_filing_log SET state = 'done', done_at = now(), drive_file_id = '<file id>' WHERE id = <id>;`
  (or `sheet_row = <row number>` instead of `drive_file_id` for a book row). Without that id, undo can never reach
  the row and reports it as interrupted or edited.

Only then rerun the command. Until the row leaves state `intent`, later runs skip it as `interrupted`.

## 5. Undo a batch (`mailbox-unfile`)

Dry run first (the default):

```sh
invoicebot mailbox-unfile --batch-id 00000000-0000-4000-8000-000000000002
```

Then apply it. `--apply` takes the same Postgres advisory lock as `mailbox-file` and refuses to start while another
tool run holds it (exit 1, `mailbox-unfile: another run holds the book lock`) or while a bot book writer holds it
shared (exit 1); rerun it a moment later. While a `--apply` run holds the lock, a bot book write raises `BookLocked`
(a retryable `StorageUnavailable`): nothing is written and the owner may see the usual "try again" failure.
Stopping the bot is no longer needed (see the caveat about the daily run and the book sync in section 3). Run undo
before the next book sync: the daily sync reads the rows this tool wrote as the owner's rows
(R-G17), so an undo after it blanks a row that was already imported.

```sh
invoicebot mailbox-unfile --batch-id 00000000-0000-4000-8000-000000000002 --apply
```

Undo works through the `mailbox_filing_log` rows of that batch, newest first:

- **Drive file:** trashed through `trash_file` (moved to the trash, never permanently deleted) using only the
  `drive_file_id` the log recorded. The log holds only files this tool created. Undo trashes only what the log says
  it created; a file that was already in the folder (`exists`) was never adopted and is never touched. A trash of a
  file that was already deleted from Drive shows as `gone` and the log row is stamped `undone`. A row whose folder
  differs from the folder the dry run planned for that message is skipped with reason `other folder`, and its file
  is not trashed. If the dry-run row of the run was deleted, undo skips every file row with a folder as `other
folder` and nothing is trashed, so keep dry-run rows until undo is done.
- **Book row:** columns A to K are read. Columns A to G are cleared only when every cell still equals the value the
  log recorded, and columns H to K (notes) must all be empty. A row edited meanwhile or carrying a note is skipped
  with reason `edited` and left as it is. A row whose book or tab differs from the configured ones is skipped with
  reason `other book`. The file and book rows of one message are undone separately: when a book row is kept as
  edited, the file of the same message is still trashed.
- Each undone log row is stamped `undone`. A second undo finds no live row and does nothing.
- An `intent` row from a crash is skipped with reason `interrupted`.

Output: without `--apply` the first line is `dry run: nothing was written`; then one line per log row
`<message_id> <action> <reason>` with actions `undone`, `would-undo`, `skipped` or `failed`; then the counts. Exit
codes are the same as `mailbox-file`: 0 done, 2 for bad arguments or settings, 1 when Drive, Mail or the database
failed, another run holds the book lock, or any outcome is `failed`. A failed outcome does not stop the undo;
rerunning the same command is safe, as undone rows are no longer live and failed rows are attempted again.

## 6. What it never does

- Nothing is sent: no channel message, no outbox message, no mail.
- No expense row and no `expenses_book_rows` row is written; the daily book sync reads the new sheet rows as the
  owner's rows (R-G17).
- No Drive root folder, spreadsheet or book tab is created, and no file is permanently deleted.
- Privacy: the terminal and process logs show ids, actions and counts only. The log table in the owner's database
  holds ids, folder paths, proposed names and the cell values written.
