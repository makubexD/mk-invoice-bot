# Live filing: the first batch (decision page, 2026-12-21)

Nothing here has been written to Drive, the sheet or the book. Every number comes from read-only reports already
stored in the database. No supplier names, RUCs or amounts appear on this page.

## 1. The gap window

The book's last entry is **30 November 2026**. The mail dry run looked at mail from **25 October to 21 December
2026** and found **39 attachments** in 3 months:

| Month    | Attachments seen | Would be filed (`ok`) | Need a person (`needs-human`) |
| -------- | ---------------: | --------------------: | ----------------------------: |
| December |                3 |                     0 |                             3 |
| November |               27 |                     0 |                            27 |
| October  |                9 |                     2 |                             7 |
| **All**  |           **39** |                 **2** |                        **37** |

- **Already in the book:** the 2 files that would be filed are not in the book yet. The book holds only 7 rows from
  25 October on, all written by the bot, and none matches them.
- **Why 37 are exceptions:**
  - **35 have no XML.** The mail carries only a PDF, so the tool cannot read the issuer, the number or the total
    and will not guess. Example: a subscription receipt from a software company, sent as a PDF alone.
  - **2 have an XML the tool cannot read.** They are the XML copies that travel with the two `ok` invoices.
    Example: both are from 25 October, the same day as the two good ones. The PDFs are fine and the XML is the
    broken part.
  - Several of the 35 are probably not invoices at all (a tax-office notice, forwarded personal mail). A person has
    to look.
- **Real example of an `ok` row:** a 25 October invoice from a hotmail sender, PDF plus XML, proposed folder
  `Empresa/Facturas/2026`, standard name `Factura_<series-number>.pdf`.
- **The older sheet check (#654) for the same months:** October has 3 rows only in the database and 4 files with no
  row. The 35 "no XML" files are the likely cause of the 4. Months before the gap (August 2024 to September 2026)
  show many old loose files and rows; they are history, not part of this decision.
- **Bank statements (#660):** the missing-statement report has been merged but **not run live yet**, so I give no
  count here.

**One thing is missing: amounts.** The dry run that produced these numbers is older than the change that adds issuer,
total and currency to the report (#665). Its report has no amounts. Before anyone approves, the report must be run
again with the current build; it is read-only and takes minutes.

## 2. The proposed first batch

- **Which:** newest month first, as the plan says. December and November have nothing `ok`, so the first batch is
  **October: 2 invoices** (both dated 25 October, both in this run).
- **Total amount:** not known yet (see above). It will be on the new report. With only 2 invoices, you can add
  them up by eye.
- **What it writes, where:**
  - Drive: the 2 PDFs into `Empresa/Facturas/2026`. The XML is read, not filed.
  - Book: 1 row each in columns A to G of the expenses book (date, issuer and number, amount in the right currency
    column).
  - Nothing is sent, nothing is created in the bot's own tables except the filing log, and no folder, sheet or tab is
    created.
- **How it runs:** a dry run first (writes nothing), then `--apply` only after you say so. Each mail is re-read at
  the moment of filing and is refused if it changed since the report.
- **How to undo:** `mailbox-unfile` with the batch id the apply prints. It moves exactly those PDFs to the Drive
  trash (nothing is deleted for good) and blanks exactly those book rows, unless someone edited a row since, in which
  case it leaves that row alone and says so. Do it before the next daily book sync.
- **Check afterwards:** the sheet-versus-database comparison for October (`reconcile-compare`) and the exceptions
  list (`reconcile-exceptions`). Expected: the 2 invoices appear as matched, and October's exceptions are unchanged
  or smaller.
- **Stop threshold:** stop and undo if **any** of the following happens: one filing is `refused` or `failed`, the
  total written differs from the total you approved, or the October exceptions grow instead of shrink. With a
  2-invoice batch, one surprise is already too many.

## 3. What you must approve

**Question: may I run the first batch now?**

- **A (recommended): re-run the read-only report with the current build first, then file the 2 October invoices once
  you have seen the amounts.** Costs one extra short step. You approve with the totals in front of you, as the
  runbook asks.
- **B: file the 2 invoices now, from the older report, without amounts.** Faster, but the book rows would be built
  from amounts you have not seen. I advise against it.
- **C: file nothing yet and first decide what to do with the 35 PDF-only mails** (ask the senders for the XML, enter
  them by hand, or ignore them). Choose this if the 35 matter more to you than the 2.

My recommendation is **A**. Whatever you choose, the 35 PDF-only mails need a separate decision; this tool will never
file them by itself.
