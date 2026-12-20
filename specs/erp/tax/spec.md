# E10 `tax`, phase A: tax months and export IGV refunds

Source: `docs/mockups-e10-tax-trail.md` sections 1 to 3 (approved 2026-12-20 with every recommended answer) and the
E10 row of `docs/plan-erp.md`. The module ships off. Every name and number here and in the tests is invented. The
texts are the `IM-` catalog in `src/invoicebot/modules/tax/texts_es.py`, their one home.

## Requirements

- **R-TX1** The module `tax`, command `/impuestos`, answers only people of the `admin` area. It needs `expenses`
  (the bank book) and Drive; without them it does not start.
- **R-TX2** The bot never pays, declares or files anything with SUNAT and never works out a tax amount: a guide's
  amount is the one the admin types. Nothing is matched by guess: every payment, credit and file is the admin's tap.
- **R-TX3** A tax month is a year and month from the first month setting up to the current one. IM-001 lists this
  year's months that have data, newest first, with the refunds in progress, and offers the two latest closed months,
  "Otro mes" and "Devoluciones".
- **R-TX4** A month's state comes only from what is attached and marked: a guide with an amount and no payment is
  "por pagar"; paid without a proof is "falta la constancia"; guide, payment and proof is "completo"; paid without a
  guide is "falta la guía". No sum is compared with the guide. An amount
  typed with no guide file is "por pagar" and says the guide is missing.
- **R-TX5** "Marcar pago" lists the bank book's soles outflows dated from the month's first day on, newest first,
  that are not yet marked. A month can have more than one payment. A book row is marked once, as a payment or a
  refund credit.
- **R-TX6** "Adjuntar archivo" takes a PDF, JPG or PNG within the media size limit, as the guide or the proof, and
  saves it in the Drive folder set in /admin. A file that is not one of those types is refused.
- **R-TX7** "Devoluciones" lists the refund requests. A request is the month, the amount in soles and the day filed
  (today unless typed). One live request per month.
- **R-TX8** A filed request can be approved, rejected or marked paid; an approved one can be rejected or marked
  paid. "Marcar abono" lists the book's soles inflows from the request's month on. A refund is income and is never
  subtracted from the tax paid.
- **R-TX9** The 08:00 summary has a line for each month with a guide amount and no payment, for the admin.
- **R-TX10** `/correo`'s card offers "Un mes de impuestos" while the module is on: the mail's files are saved as the
  month's guide or proof. A mail whose files were not saved goes back on the list, and filing it
  again reuses the files already in Drive.
- **R-TX11** The folder and the first month are set in /admin, and every text is editable there.
- **R-TX12** The expense categories "Impuestos" and "Bancos" replace "Impuestos y bancos" (mock-ups section 5). The
  old category is no longer offered. Expenses already in it keep it and show its name, and no book row is changed.

## Decisions

- **E-D770** The payments and credits are the bank book rows (`expenses_book_rows`), as the mock-ups say, not the
  statement lines: a statement arrives after its month ends, and a book row marked here raises no bank question.
- **E-D771** The book is read through the `expenses` door; `tax` stores only the row ids it marked. A row that later
  leaves the book (`gone`) no longer counts as a payment or credit.
- **E-D772** Detracciones (section 4) and exchanges are not built (owner, 2026-12-20). The category split is R-TX12.
- **E-D773** The first month defaults to 2026-01. Older months are not offered.
- **E-D774** One summary line for each unpaid month; there is normally one.
- **E-D775** The guide's amount is typed with "Escribir importe", also offered right after a guide is attached
  in the chat. A guide from the mail waits for that button.
- **E-D776** A mail filed into a tax month is marked seen: the inbox's "linked" state is for expenses.
- **E-D777** Refund files are not offered from `/correo`.
- **E-D782** The split hides "Impuestos y bancos" instead of renaming it: old expenses belong to either side, and
  only a person can tell which. An expense is moved with "Cambiar categoría". The change is made by a migration,
  because the chat does not manage expense categories.
