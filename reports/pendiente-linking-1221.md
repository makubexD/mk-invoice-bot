# How the mailbox filing tool treats a bank outflow already in the book as PENDIENTE (2026-12-21)

Read-only code reading of `origin/main` (ca9b1946). No live writes, nothing run against Drive, Mail or the sheet.
Files read: `modules/expenses/mailbox_dry_run.py`, `mailbox_filing.py`, `mailbox_filing_plan.py`, `book.py`.

## Answer

**The tool does not link an invoice to an existing PENDIENTE row. It always creates a second book row.**

1. **No PENDIENTE logic exists.** A search for "pendiente" in `src/` finds only the `/pendientes` chat command and
   message texts. Nothing in the filing code reads the book's existing rows, matches an amount, or reads a concept.
2. **What `--apply` writes for an invoice** (`_file_book`, `mailbox_filing.py:349`): `book.next_free_row` finds the first
   row below the last non-empty row (columns A to K), then one `sheets.write` puts columns A to G there:
   sheet code, mail date `dd/mm/yyyy`, concept `(<issuer ruc>) -- <doc>`, and the XML total in the PEN or USD out
   column. It never updates or merges with an earlier row. Invoices FE07-35196 and FE07-35199 would therefore each
   add one new row.
3. **What the `duplicate` check compares** (`mailbox_dry_run._in_inventory_document`, line 195, and the in-mail
   `seen` set, line 296). Three tests only:
   - the same `(issuer RUC, document number)` already appears in the Drive **file inventory** (`serie_numero`);
   - or a Drive file with the same proposed name and the same byte size exists;
   - or the same document appears twice in one mail (`same mail`).

   The inventory is the Drive folder listing, **not the Gastos sheet**. The check never looks at the book, an
   amount or a date. Only the idempotency log in the database (`mailbox_filing` log, per message and kind) stops a
   second book row for the same mail, and only for filings this tool made.
4. **Consequence for the Nestle pair.** The old sheet row 13/10/2026 BCP `(02_Nestle -- FACTURA PENDIENTE)` of
   163,114.26 is invisible to the tool. Filing the two invoices would add two rows (21,889.79 and 141,224.48,
   total 163,114.27) next to it. The month's out column would count the amount twice (the bank payment plus the
   two invoices), one cent apart. The same is true of the rows below, which the tool would treat identically:
   - Henry Cajas 6000 and 8078
   - El Sol Logis 728
   - Consorcio B&S 1544.62
   - Carro-Gasolina 224.57

   For a PENDIENTE row with no invoice in the mailbox the tool does nothing. For one that has a mailbox invoice, it
   adds a second row.
5. **Not caused by the tool:** the Drive `duplicate` result for FE07-35196 and FE07-35199 will still be correct
   (they are not in Drive yet). It just says nothing about the book.

## What this means for the filing

- Each applied invoice files its PDF and its book row together. The tool has no switch to file the PDF without
  the book row (I found none): `book_skip` only applies when the XML total, currency, issuer or document is
  missing. So filing at all creates the double count described above.
- To avoid the double count today, either:
  - **(a)** the owner or a person edits the old PENDIENTE row afterwards (replace its concept by the invoice
    numbers and remove the new rows), or
  - **(b)** a change adds a check for an existing book row (same issuer, or an amount within a tolerance, or a
    `PENDIENTE` concept) before `_file_book`, and either skips the row or updates it in place. That is new
    behaviour and needs a spec decision (it touches R-9.16 and the idempotency log); I have not built it.
- The undo command `mailbox-unfile` blanks exactly the rows the tool wrote, so a filed batch can be reversed.

## Open points for the coordinator

- Pick (a) or (b), or have the PDFs put in Drive by hand. I won't apply anything until told.
- A tolerance of one cent is a guess about reissue; the real link between the bank row and the invoices is only the
  sum of the two totals, which needs a person's confirmation.
