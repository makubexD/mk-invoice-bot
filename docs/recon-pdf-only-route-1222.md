# The 35 mails with a PDF and no XML: which route? (decision page, 2026-12-22)

**Closed (D242).** The owner ruled that XML is never needed or asked for outside flow B, so option A and its message
are void. Mailbox filing now reads a PDF with no XML (`docs/mailbox-filing.md`). The rest is kept as history.

Nothing here is built, and nothing has been written to Drive, the sheet or the book. The counts come from the read-only
mail dry run summarised in `docs/live-filing-first-batch-1221.md`. No sender names, RUCs, amounts or mail content from
the live mailbox appear on this page; every example below is invented.

## 1. The problem

- The dry run found **35 attachments** in mail from 25 October to 21 December 2026 that are a PDF with **no readable
  XML** beside them.
- Without the XML the tool cannot read issuer, number or total, and it will not guess (R-9.16). So `mailbox-file` never
  files them: they stay `needs-human`.
- They block the **bulk** filing, not the first batch of 2 October invoices (`docs/plan-reconciliation.md`, "Order and
  gates" item 5).
- Several of the 35 are probably not invoices at all (a tax-office notice, forwarded personal mail). Nobody has looked
  at them one by one yet; that look is the first cost of every option below.

## 2. The three options

### A. Ask the sender for the XML

- **What you do:** for each mail that is a real invoice, send the sender a short message asking for the XML. The ready
  text is in section 4. You send it from your own mailbox; the bot sends nothing.
- **What the bot does:** nothing new until the XML arrives. A reply with the XML is an ordinary mail with PDF and XML,
  so the next `mailbox-dry-run` reads it as `ok` and the usual approval applies.
- **Cost to you:** one short message per invoice, then waiting. Some senders (small suppliers, foreign software
  companies) do not issue an XML at all, so some mails will never resolve this way.
- **Risk:** low. Nothing is filed until you approve the new `ok` rows, with their amounts in front of you.

### B. Enter each invoice by hand through the existing flows

- **What you do:** for each real invoice, send the PDF to the bot in the Gastos flow you already use: "Nuevo gasto" reads
  amount, currency, date and payee with capture's OCR and asks for what it cannot read (R-G4); on an existing expense
  "Adjuntar" saves the PDF as its invoice (R-G13).
- **What the bot does:** what it does for any expense: folder, book rows, the clearing rewrite (R-G9 to R-G16).
  **Nothing new is built.**
- **Cost to you:** a few minutes per invoice, typed or tapped in the chat. For 35 files that is an afternoon, less
  after the non-invoices are set aside.
- **Risk:** double entry. If the same invoice was already paid and entered as an expense, "Adjuntar" on that expense is
  the right move, not a new expense. R-G20 already looks in the mailbox for the invoice of an open expense whose vendor has a
  RUC, so some of these may fill themselves in; check the expense list before typing.

### C. Ignore them as history

- **What you do:** nothing, apart from deciding that these 35 stay in the mailbox and are not part of the book.
- **What the bot does:** nothing. The exceptions report keeps listing them as "falta el XML" until you mark the batch
  closed (see section 3), so they stop counting against the stop threshold.
- **Cost to you:** none now. The risk is on the accountant's side: if any of the 35 is a real purchase invoice, the
  book misses it for that month.
- **Risk:** medium for the tax trail, nil for the bot.

## 3. The one screen an option needs: "falta el XML" in the exceptions report

Today `reconcile-exceptions` writes a CSV with the columns `kind`, `month`, `reference`, `action` and kinds such as
`orphan_row`, `orphan_file`, `only_sheet`, `only_db` and `amount`. It does not mention the PDF-only mails at all, so
they are invisible after the dry run's CSV is archived. Options A and C both need them listed somewhere stable; B does
not.

**Proposal (only if you pick A or C):** one new exception kind, `pdf_only_mail`, taken from the dry run's `needs-human`
rows with reason "no XML". It is a row in the same CSV, with no new chat screen and no new button.

```text
kind,month,reference,action
pdf_only_mail,2026-10,"synthetic-message-id-1 · pdf · 2026-10-25","Pedir el XML al emisor, o ingresar a mano, o descartar"
pdf_only_mail,2026-11,"synthetic-message-id-2 · pdf · 2026-11-03","Pedir el XML al emisor, o ingresar a mano, o descartar"
```

The monthly total line of the report gains one count:

```text
Excepciones de Octubre: 4 · de ellas 1 sin XML
```

No sender, amount or subject is stored in the row; only the message id, the kind and the date, so the report stays safe
to keep. You open the mail from the id to decide.

**Decision "closed as history" (option C only):** one more `action` value, written by hand in the same CSV or in the
approval file, that makes `reconcile-exceptions` stop counting that message. It is not built until you pick C.

## 4. The ready message for option A (Spanish, for you to send)

```text
Hola, buenos días. Recibimos su factura (adjunto el PDF) pero sin el archivo XML.
¿Podría enviarnos el XML de este comprobante, por favor? Lo necesitamos para registrarlo en nuestra contabilidad.
Gracias.
```

Short, no amounts, no personal data. For a foreign company that issues no XML, use option B for that mail.

## 5. What I recommend

**A mix, in this order, with nothing built before you answer:**

1. **Triage first** (you, about 15 minutes): open the 35 and sort them into "real invoice from a Peruvian supplier",
   "real invoice from abroad or without XML", and "not an invoice". This is needed whichever option you pick, and it
   probably removes a good part of the 35.
2. **First group, A:** ask the Peruvian suppliers for the XML with the message above. Their replies come back to the
   normal filing path.
3. **Second group, B:** enter by hand the invoices that will never have an XML.
4. **Third group, C:** close the non-invoices as history.

Build only after the triage: the `pdf_only_mail` exception kind in section 3 (small, report only) and, if you choose C
for any of them, the "closed" action.

## 6. What I need from you

**Question: which route for the 35 PDF-only mails?**

- **A:** ask the senders for the XML (message in section 4).
- **B:** enter each invoice by hand through "Nuevo gasto" / "Adjuntar".
- **C:** ignore them as history.
- **Mix (recommended):** triage, then A for Peruvian suppliers, B for the rest of the real invoices, C for the
  non-invoices.

**Second question: should I add the `pdf_only_mail` exception kind to `reconcile-exceptions`?** Yes is recommended if
the answer above includes A or C; it is a small report-only change and does not touch the filing tool.

Whatever you choose, the first batch of 2 October invoices (`docs/live-filing-first-batch-1221.md`) does not depend on
this decision.
