# Plan: ERP purchases, part 2: money, invoices and the summary (E5c `erp-purchases`)

Spec: `specs/erp/mvp2b/spec.md`, R-Q64, R-Q65, R-Q67 to R-Q73, R-Q75, the purchase side of R-Q47 and the purchase
lines of R-Q5, with §5 "Compras" and E-D139, E-D144, E-D145, E-D149, E-D154, E-D159, and mvp4a R-G4, R-G8 to R-G16.
Lane `quotations`.

## Preconditions

`docs/plan-erp-quotations-c.md` finished and merged, with its own preconditions (E5a and E5b built, admin A4). If
not, stop and say so. This plan adds no migration.

Before `purchases` is turned on: P1 to P8 of the spec (P2: the Gastos sheet up to date; P8: `expenses` and `bank`
enabled).

The rules for every step are those of part 1: read its "Preconditions" section first.

**Amendment, 2026-12-08 (coordinator).** The mail work is not built (E5a steps 1 and 11 to 14), so part 1 left out
later versions (R-Q62, R-Q63). This overrides the first paragraph above for this run:

- Build now: steps 2 and 3 whole.
- Build now without the mail parts:
  - 1: no `Folders.read_file` and no proof `file_id` (only "Enviar" reads them). `expenses` hands its own seams, with
    their settings and locks, to a door the composition root makes.
  - 4: no "Enviar" or CP-205; a new text confirms the payment without the question. No version has a PDF, so none is
    filed as `quote`.
  - 6: invoice lines only; the credit note comes with step 7.
  - 8: "Ya la tengo" and "Buscar en SUNAT"; no "Es la factura" and no XML in the thread (R-Q57).
  - 9 and 10: no "Avisar en su hilo".
  - 11: no "Recordar proveedor".
  - 13: CP-402 to CP-405; no CP-401 or "Recordar".
  - 14: typed prices instead of a reply; E5c is not marked done.
- Leave for later: steps 5 and 7 (their only way in is CP-046, on a later version) and step 12 (it edits `sales`,
  where another lane is working).
- `purchases` stays out of the host config. This partial set is reviewed and merged without `Plan-Done`.

**Amendment, 2026-12-08 (coordinator), after #172.** Step 12 is built now, with the stale "Pedir a proveedor" press
left open by #173 (it opens the sale's card). `modules/sales` changes only where cancelling needs it; another lane is
fixing sales payments. Reviewed and merged without `Plan-Done`.

## Step 1: what a payer needs from `expenses` `[inline: money rows, cross-module]`

Files: `src/invoicebot/modules/expenses/api.py`, `screens.py`, `module.py`,
`src/invoicebot/kernel/storage.py`, `src/invoicebot/erp_google/drive.py`,
`tests/integration/test_expenses_api_payer.py`, `tests/unit/test_erp_google_drive.py`, `specs/erp/mvp2b/spec.md`,
`src/invoicebot/erp_seams.py`,
`src/invoicebot/kernel/wiring.py`,
`tests/integration/expenses_fakes.py`,
`tests/integration/test_bank_intake.py`,
`src/invoicebot/sinks/google_drive.py`,
`tests/unit/test_sinks_drive_files.py`,
`src/invoicebot/modules/purchases/module.py`.

- `create_expense`, `add_payment`, `file_document` and `add_refund` need things only `expenses` makes today: its
  environment with the one process-wide lock, the account and payment types, staging a proof, and the book sync after
  commit. E5a or E5b may have opened this for `add_income`: use that. Otherwise expose it through `expenses.api`, so
  that a caller can never write an expense whose proof is lost or whose row is never synced.
- Add to the api, only where missing: what CP-055 and CP-056 show (folder name, the proof's file name, the row's
  text, the next `Pago_` number), and a read-only lookup by expense ids of invoice state and folder name with no
  `gastos` right, for Por pagar and the summary of a `compras` holder.
- Record both in §6 as "the payer's door". If a call cannot be made from outside without copying `expenses` code,
  stop and say so.
- The lock is made inside `expenses`' `build` today: make it in the composition root instead, pass the same one to both
  modules through `ModuleDeps`. Without the
  seams `expenses` needs, `purchases` is not built and the log names what is missing.
- Add a size-capped `Folders.read_file(file_id)` (and to every test double): CP-205 attaches a proof whose staged copy
  is gone once uploaded.
- The door also gives a payment's proof `file_id` by `expense_payment_id`, none until it is uploaded; Step 4's
  "Enviar" reads that.
- Cases: an expense created from another module has its proof filed and its row in the sheet; the lookup returns no
  amounts; a person without `gastos` is refused by the writing calls.

Test: `uv run pytest -q tests/integration/test_expenses_api_payer.py tests/unit/test_erp_google_drive.py`

## Step 2: what is owed `[inline: money arithmetic, judgment]`

Files: `src/invoicebot/modules/purchases/money.py`, `records.py`, `tests/unit/test_purchases_owed.py`,
`specs/erp/mvp2b/spec.md`.

- One function: final gross − paid out + refunds in, in the request's currency (R-Q64). A credit note is reachable
  only from CP-046 (R-Q63), where the supplier owes money back, so it counts only toward that return and moves the
  balance up to zero at most; any excess stays on the note and changes nothing. So a note for an already lowered
  quotation is never counted twice. Record in §6 as "the credit-note arithmetic" and name it in the PR body for the
  owner.
- Cases: nothing paid; partial; full; lowered total after full payment, then a refund, then instead a note; a note
  larger than the return; a note when nothing is to be returned changes nothing.

Test: `uv run pytest -q tests/unit/test_purchases_owed.py`

## Step 3: asking for a supplier payment `[inline: screens, money]`

Files: `src/invoicebot/modules/purchases/screens_pay.py`, `handler.py`, `order.py`,
`tests/integration/test_purchases_pay_ask.py`.

- R-Q64, from every "Pagar", for `compras` and `gastos`: CP-049 (owed, CP-514 or CP-515), the amount typed, CP-050
  (default account first, "Otra cuenta", "Efectivo"), CP-081 when the currencies differ, CP-051 or CP-052 (CP-059
  with CP-517 or CP-518). Nothing is saved before the last answer.
- "Efectivo" only for a PEN or USD request, the book's two columns (as sales' "the payment edges").
- Cases: each path; bad amount; an Excel as proof; leave halfway; without `gastos` no "Pagar" anywhere and a forged
  button refused; "Pagar" on a cancelled request.

Test: `uv run pytest -q tests/integration/test_purchases_pay_ask.py`

## Step 4: the payment opens and feeds the expense `[inline: money rows, judgment]`

Files: `src/invoicebot/modules/purchases/payments.py`, `screens_pay.py`, `module.py`,
`tests/integration/test_purchases_payments.py`,
`src/invoicebot/modules/purchases/texts_es.py`,
`tests/unit/test_purchases_texts.py`,
`specs/erp/mvp2b/spec.md`.

- R-Q65, one transaction under the request's lock, doing the Drive reads as `expenses` does: with no
  `expense_id` yet (read under the lock) `create_expense` (supplier, its short name, the first line's product category, invoice expected), otherwise
  `add_payment`; the `purchases_payments` row with `expense_payment_id`; `expense_id` on the request. The expense's
  payment and book row take the account's amount and currency; the request is credited in its own.
- A cancelled expense, or one the payer may not change: nothing saved and a new text says why.
- Stage the proof before the commit, as `expenses` does, so a crash cannot leave a payment with no evidence.
  After commit: sync the row, and file the final version's PDF as `quote` once
  (`expense_filed_at`), retried from `module.py`; a later final version is filed too.
- CP-053 or CP-054 with "Enviar" (mail CP-205 with the proof attached) and "Solo guardar"; CP-055 or CP-056 with
  "Ver gasto" and "Listo"; `payment` (CP-087) to the creator and the admins, never to who paid.
- "Enviar" reads the proof back from Drive; not there yet, a new text says to try in a moment.
- Cases: an invoice first and then a payment give one expense; two payments, one expense, `Pago_` numbers and two rows; two currencies; cash; double press one payment;
  Drive down then up; no PDF files none; the mail sent once.

Test: `uv run pytest -q tests/integration/test_purchases_payments.py`

## Step 5: "Llegó devolución" `[inline: money rows, judgment]`

Files: `src/invoicebot/modules/purchases/refunds.py`, `screens_pay.py`, `handler.py`,
`tests/integration/test_purchases_refunds.py`.

- R-Q70: CP-068, CP-069 (accounts as Step 3, CP-081 when they differ), the proof; `add_refund` on the request's
  expense and a `purchases_payments` row `in`, in one transaction, the proof staged before its commit; CP-070 with the row. A request with no expense
  offers no refund.
- Cases: partial and full; cash; double press; owed after it.

Test: `uv run pytest -q tests/integration/test_purchases_refunds.py`

## Step 6: reading a supplier's XML `[inline: untrusted XML, security]`

Files: `src/invoicebot/extract/ubl.py`, `src/invoicebot/filetext/__init__.py`, `src/invoicebot/kernel/files.py`,
`tests/unit/test_extract_ubl.py`, `tests/unit/test_filetext.py`.

- `FileText` gains the invoice's lines (description, quantity, amount with IGV when the line states its tax, else
  none) and, for a UBL credit note, kind `nota_credito` with number, total, currency and issuer. Add new functions
  beside capture's; what capture reads from an invoice must not change.
- Same hardened parser, root check and size cap as today; cap the number of lines and each text.
- Cases: invoice lines; a line with no tax; a credit note; another root; over the caps; entity and DTD refused;
  capture's existing tests unchanged.

Test: `uv run pytest -q tests/unit/test_extract_ubl.py tests/unit/test_filetext.py`

## Step 7: "Nota de crédito" `[inline: money records, untrusted files]`

Files: `src/invoicebot/modules/purchases/credit_notes.py`, `handler.py`,
`tests/integration/test_purchases_credit_notes.py`,
`src/invoicebot/modules/purchases/texts_es.py`,
`tests/unit/test_purchases_texts.py`,
`specs/erp/mvp2b/spec.md`.

- R-Q71: CP-071 (PDF or XML); number and amount from an XML of the supplier's RUC, else asked (CP-072 and a new text
  for the number); `file_document` kind `other`, label `Nota de crédito {doc}`, the row in
  `purchases_credit_notes` and `money_back`; CP-073. No book row.
- An XML in another currency than the request's: ask the amount in the request's currency (CP-072).
- Cases: XML; PDF; another issuer's XML refused; the same number twice; owed after it.

Test: `uv run pytest -q tests/integration/test_purchases_credit_notes.py`

## Step 8: the supplier's invoice, by any way in `[inline: untrusted input, money records]`

Files: `src/invoicebot/modules/purchases/invoice.py`, `screens_invoice.py`, `replies.py`, `handler.py`,
`tests/integration/test_purchases_invoice.py`, `specs/erp/mvp2b/spec.md`,
`src/invoicebot/modules/purchases/texts_es.py`,
`tests/unit/test_purchases_texts.py`.

- R-Q67, three ways, one function: "Es la factura" on a PDF or XML in the thread; "Ya la tengo" (CP-075, photo, PDF
  or XML); "Buscar en SUNAT" (CP-076, `fetch_document`, type 01; CP-077 for not found or not downloadable, CP-078
  for unavailable or blocked).
- The XML branch of R-Q57: a type 01 XML issued by the supplier's RUC, before or after an order: CP-019 with
  "Es la factura" and "Otra cosa". It is never filed on its own.
- A PDF or photo gives no number or total: ask both (CP-076 and a new text), recorded in §6 as "a typed invoice".
- No expense yet: open one with no payment first (E-D159). `file_document` kind `invoice` under the lock, as
  `expenses`' own attach screen does, then the sync, which clears FACTURA PENDIENTE (R-G16). A mail or SUNAT pair
  of PDF and XML is filed the way R-G20 files a pair. Save number, total and XML lines on the request.
- Filing needs `gastos` as paying does, since it writes an expense: the buttons show only to such a holder. Record in
  §6 as "who files the invoice".
- An invoice already recorded on the request, or on the expense by R-G20, is not filed again.
- A supplier with no RUC gets no "Buscar en SUNAT".
- Cases: each way; each SUNAT error; an XML of another RUC is another file; before any payment; second press; a
  `compras`-only creator sees no filing button.

Test: `uv run pytest -q tests/integration/test_purchases_invoice.py`

## Step 9: the invoice check and merma `[inline: money comparison, judgment]`

Files: `src/invoicebot/modules/purchases/check.py`, `screens_invoice.py`, `handler.py`,
`tests/unit/test_purchases_check.py`, `tests/integration/test_purchases_merma.py`.

- R-Q68: line by line when every XML line matches a product of the final version by exact name or alias, else by
  total with IGV; another currency than the request's always differs. Equal: CP-060. Different: CP-061 with
  "Avisar en su hilo" (CP-063, mail CP-212), "Registrar merma" (CP-065, CP-066), "Ver documentos" (CP-067); `merma`
  (CP-088) to the admins.
- "Registrar merma" writes `purchases_merma` with who and when; no invoice, payment or row changes.
- Cases: equal by lines and by total; a quantity short; one line unmatched falls back to the total; a cent apart
  differs; merma pressed twice.

Test: `uv run pytest -q tests/unit/test_purchases_check.py tests/integration/test_purchases_merma.py`

## Step 10: the assembly check `[inline: new setting kind, judgment]`

Files: `src/invoicebot/modules/purchases/assembly.py`, `settings.py`, `check.py`,
`tests/integration/test_purchases_assembly.py`.

- Declare `purchases.assembly` (pairs: service product, assembled product; none by default) with the list kind admin
  A4 built (R-A21). If that kind is not there, stop and say so.
- R-Q69: an invoiced assembly service against the assembled product's quantity in the final versions of every
  purchase of the same sale; fewer assembled shows CP-062 with the value at the bought price with IGV and the three
  buttons (mail CP-211). Only invoices with XML lines can be checked.
- Cases: fewer, equal, more; two purchases of one sale; a cancelled one left out; no pair, no check; units follow the
  products' factor.

Test: `uv run pytest -q tests/integration/test_purchases_assembly.py`

## Step 11: Por pagar `[inline: screens, outbound mail]`

Files: `src/invoicebot/modules/purchases/screens_owed.py`, `handler.py`,
`tests/integration/test_purchases_owed.py`.

- R-Q72: confirmed requests owing above zero, and paid ones whose expense holds no invoice (Step 1's lookup; an
  expense marked "Sin factura" is not missing one), oldest first, CP-504 or CP-505; CP-092 empty; the count in
  CP-106. A missing invoice opens CP-074: "Ya la tengo", "Buscar en SUNAT", "Recordar proveedor" (CP-079, mail
  CP-210), "Esperar". No daily message.
- Cancelled requests are never listed.
- Cases: each membership rule; an invoice filed by R-G20 drops out; paging; own and covered only.

Test: `uv run pytest -q tests/integration/test_purchases_owed.py`

## Step 12: "Anular", on both sides `[inline: money state, edits another module]`

Files: `src/invoicebot/modules/purchases/screens_cancel.py`, `api.py`, `handler.py`,
`src/invoicebot/modules/sales/screens_cancel.py`, `src/invoicebot/modules/sales/texts_es.py`, `tests/unit/test_sales_texts.py`,
`tests/integration/test_purchases_cancel.py`,
`tests/integration/test_sales_cancel.py`,
`src/invoicebot/modules/purchases/texts_es.py`,
`tests/unit/test_purchases_texts.py`,
`specs/erp/mvp2b/spec.md`.

- R-Q75: CP-080 "Solo anular", "Volver"; no payment CP-084; with payments CP-082 (CP-151, CP-153, CP-154 with a
  typed note), CP-083. No mail, no row. The note goes into the audit as a row whose subject is the expense's number,
  so its history shows it. Refused while a send is live. `costs` drops it.
- R-Q47: cancelling a sale with purchases not cancelled shows VE-085 with VE-171 rows from `requests_of` and VE-172;
  a picked one runs `api.cancel`, with its own questions and rights. Nothing is cancelled by itself (E-D156).
  Add the three texts and drop their exclusion.
- Cases: each path; second press; more than 9 purchases; a seller without `compras` gets no rows but is told (a new
  text if §5 has none).

Test: `uv run pytest -q tests/unit/test_sales_texts.py tests/integration/test_purchases_cancel.py tests/integration/test_sales_cancel.py`

## Step 13: the summary lines and reminders `[inline: time rules, outbound mail]`

Files: `src/invoicebot/modules/purchases/summary.py`, `module.py`, `handler.py`,
`tests/integration/test_purchases_summary.py`.

- CP-401 unanswered (sent at least `purchases.unanswered_hours` before the summary, no reply event, R-Q73), CP-402
  (CP-516), CP-403, CP-404, CP-405 (left out when both are 0, whatever the routes). The admin's cover every record,
  others their own.
- Pending rows open the card or Por pagar's screen; an unanswered one offers "Recordar" (CP-079, mail CP-209,
  "Enviar"). Nothing is sent without the tap.
- Cases: before and after the hours; a reply removes it; own records only; more than 9 "y {n} más"; the filled
  summary with Ventas, Compras and Gastos fits 1024 characters.

Test: `uv run pytest -q tests/integration/test_purchases_summary.py`

## Step 14: both channels, the docs and the finish `[inline: owner rule, no worker]`

Files: `tests/integration/test_purchases_flow.py`, `docs/architecture.md`, `docs/runbook.md`, `docs/plan-erp.md`.

- One flow on Telegram and one on WhatsApp payloads: sale → request → reply → prices → order → payment → invoice →
  Por pagar empty. Diagrams of the request's states and the payment into the expense. Runbook: turning `purchases`
  on (P1 to P8). Mark E5c done in the roadmap.
- Finish: `py-code-reviewer` and `py-security-auditor` on the whole diff. Say in the PR body that `purchases` is off
  and name "the credit-note arithmetic".

Test: `uv run pytest -q tests/integration/test_purchases_flow.py`
