# Questions for the owner: open decisions (2026-12-14)

Message wording questions are in [copy-questions.md](copy-questions.md) and are not repeated here.
Their wording is left to `/admin` (2026-12-14).
Chat texts below are drafts or existing texts shown for context. All names and amounts are invented.
Answer with the number and the letter, for example "1C, 2 yes".

## Summary

| #     | Area            | Decide                                            | Recommended                  |
| ----- | --------------- | ------------------------------------------------- | ---------------------------- |
| **A** |                 | **Blocking: a build waits for you**               |                              |
| 1     | People          | Add Telegram to a WhatsApp person, contact cards  | Approve the mock-ups         |
| 2     | Gastos          | "A document is missing" screens                   | Decided: built               |
| 3     | Embarques       | "Resultado" button on the card                    | Once sailed                  |
| 4     | Recibos         | Answer to a plain "hola"                          | Decided: once a day, built   |
| 24    | Embarques       | Font, sizes and positions of the packing list     | Approve the mock-ups         |
| **B** |                 | **A fix or a spec correction waits for you**      |                              |
| 5     | Captura         | Reply when a file cannot be downloaded            | New short text               |
| 6     | Captura         | SUNAT key: "Te envío el PDF" with two open        | Decided: A                   |
| 7     | Captura         | Old-date warning with the official PDF            | Decided: A                   |
| 8     | Captura         | Who approves a portal link                        | Decided: A                   |
| 9     | Captura         | Promised in the spec, not in the bot              | Decided: a built, drop three |
| 10    | Captura, safety | Sheet escaping, kept files, checks on GitHub      | Decided: keep, fix the spec  |
| 11    | Ventas          | Prices in a new version of a lapsed quotation     | Old prices, you check        |
| 12    | Ventas, Compras | Names and sentences in mails and notices          | Decided: yes                 |
| 13    | Embarques       | Who gets the reminders; DNI in the history        | Decided: all, remove         |
| 14    | Gastos          | Say why a RUC was refused                         | Decided: yes                 |
| 15    | Catálogo        | Five small card and category fixes                | Decided: yes                 |
| 16    | Catálogo        | Allowed senders for the mail load                 | Decided: unbuilt             |
| 19    | All modules     | Alert when a job fails after the reply was sent   | Add the alert                |
| 22    | Captura         | Razón social beside the buyer's RUC               | Build as drawn               |
| 23    | Captura         | An approved portal link that stops working        | Keep it                      |
| **C** |                 | **Later or on hold**                              |                              |
| 17    | Impuestos       | Tax trail, five points                            | Parked                       |
| 18    | Repo            | Make it private and rename it (O1 to O4)          | Decided: stay public         |
| 20    | Captura         | Sender text when a resend meets a broken template | New short text               |
| 21    | Captura         | A retaken photo that does not quote the old one   | Keep it open                 |

## A. Blocking: a build waits for you

### 1. People on both channels

**Decided 2026-12-14 and built** (E-D700): a card with several numbers shows a choice; a number without a country
code is proposed as `+51` only for a 9-digit mobile, and confirmed before any access; "Vincular Telegram" is on the
confirmation; "Desvincular Telegram" only while a WhatsApp stays.

### 1b. People on both channels: who may add a Telegram

Built as the spec says (E-D215, E-D684): any admin may link a Telegram to a database person, also one who holds
areas that admin does not, and could open the link from a second account and act as them. Only the admin is told.

| Question                                          | Options                    | Recommended and why                                 |
| ------------------------------------------------- | -------------------------- | --------------------------------------------------- |
| a. Who may link a Telegram                        | any admin / only the owner | Only the owner, or an admin holding all their areas |
| b. Tell the person on WhatsApp that it was linked | yes, new text / no         | Yes: their messages move to that Telegram           |
| c. A Telegram card number with a code but no `+`  | ask to type it / take it   | Check one live card first; today it asks (AD-757)   |

### 2. Gastos: marking a missing document

**Decided** 2026-12-14: build as drawn, with the recommended option of every point (E-D699). Built.

Today an expense only expects its invoice. Add a way to say a guía or another paper is still missing?

```text
Gastos · Proveedor de ejemplo · S/ 120.00
[Falta un documento]                        <- new
Bot:  ¿Qué documento de G-2026-12-07 falta?
      [Guía] [Otro documento] [Volver]
Bot:  Anotado: falta guía.
```

| Point                                                                                  | Options                  | Recommended and why                                           |
| -------------------------------------------------------------------------------------- | ------------------------ | ------------------------------------------------------------- |
| a. List expected names under "Adjuntar"                                                | yes / only offer "Guía"  | Yes: else it stays "falta" unless the file has that very name |
| b. A "Ya no falta" button                                                              | yes / no                 | Yes: undoes a mistake                                         |
| c. Where to start                                                                      | card / also after saving | Card only: less to ask                                        |
| d. A second "falta guía" while one is open                                             | refuse / allow           | Refuse: avoids double taps                                    |
| e. Words "Falta un documento", "Ya no falta"                                           | accept / change          | Accept: short and clear                                       |
| f. A mailed file clears a paper by its name; a mailed guía does not clear "falta guía" | leave / change           | Leave until the screens are used                              |

- **Source:** [mockups-expected-document.md](mockups-expected-document.md), "Open points"; mvp4a E-D063, E-D699.

### 3. Embarques: "Resultado" button on the card

Today only `/resultados` opens a container's result.

- **A.** After sailing: a row in "Más", and a button on the closed card. Label "Resultado", no "Volver" back to the card.
- **B.** A fourth button on the open card from day one.

```text
EM-011 (closed card)
Embarques · RK-2026-012
[Archivos] [Resultado]
```

- **Recommended:** A. With B, WhatsApp hides the next-step button inside a list.
- **Blocks:** the button (E-D464).
- **Source:** [mockups-results-button.md](mockups-results-button.md), "Open points"; spec-gaps row E-D464.

### 4. Recibos: a person writes "hola"

**Decided 2026-12-14: C**, answer once a day. Built (receipts spec E-D504). The answer is the one `/ayuda`
gives and does not newly name `/reembolsos`.

- **Source:** [mockups-receipt-plain-text.md](mockups-receipt-plain-text.md).

### 24. Embarques: font and sizes of the packing list

Approve [the mock-ups](mockups-export-layout.md): a "Diseño del packing" group in Ajustes with a few fixed choices
and a sample PDF? The logo, header art and signature settings move there from Embarques (R-E39 changes). Nothing is
built until you answer.

| Point                          | Options                              | Recommended and why                                  |
| ------------------------------ | ------------------------------------ | ---------------------------------------------------- |
| a. Choices of font             | the four drawn / others              | The four drawn: already on the server                |
| b. A logo bigger than today's  | no / yes, the line and page move too | No: check the real logo in the sample first          |
| c. Signature size and position | as drawn (it can cover text) / less  | As drawn: the sample PDF shows it before a real list |

- **Source:** your request of 2026-12-14; spec R-E38, R-E39.

## B. A fix or a spec correction waits for you

### 5. Captura: a file the bot cannot download

An expired or broken upload gets no reply. What should the sender read?

- **A.** `No pude descargar tu archivo. Envíamelo otra vez.` (new)
- **B.** Reuse the "No puedo procesar este archivo" message.
- **C.** Nothing.
- **Recommended:** A. It says what happened and what to do.
- **Blocks:** the reply. **Source:** spec-gaps row R-1.11, R-8.2.

### 6. Captura: SUNAT key, then "Te envío el PDF"

With a second invoice open, a PDF sent without quoting gets "Tienes varios comprobantes esperando archivos".

- **A.** The PDF goes to the invoice where the button was pressed.
- **B.** Keep it and change the wording to say "reply to the question".

```text
Tú:   [📎 Te envío el PDF]  (and then the PDF)
Bot:  (files it on that invoice)
```

- **Decided (coordinator, 2026-12-14, the owner may overrule):** A. Built.
- **Recommended:** A. You already said which invoice by pressing the button.
- **Source:** R-S12.

### 7. Captura: old invoice read from the official PDF

The spec says no "⚠️ Revisa" when the official PDF gave the data. The bot still shows it for an old date.

- **A.** Keep the age warning and correct the spec. **B.** Remove it.
- **Decided (coordinator, 2026-12-14, the owner may overrule):** A. Spec corrected.
- **Recommended:** A. An old invoice needs a look however it was read.
- **Source:** R-S14.

### 8. Captura: who approves a taught portal link

The spec says the owner. The bot lets any admin.

- **A.** Owner only. **B.** Any admin (correct the spec).
- **Decided (coordinator, 2026-12-14, the owner may overrule):** A. Built.
- **Recommended:** A. It decides which websites the bot opens.
- **Source:** R-10.2.

### 9. Captura: promised in the spec, missing in the bot

**Decided** 2026-12-14: a is built; b, c and d are dropped and removed from the specs.

| Item                                                                | Options      | Recommended and why          | Row          |
| ------------------------------------------------------------------- | ------------ | ---------------------------- | ------------ |
| a. Report XML and photo differences also for mailed or uploaded XML | built        | Decided 2026-12-14: build    | R-2.7        |
| b. Routing by the sender's profile                                  | build / drop | Drop until a rule needs it   | R-3.1        |
| c. Portal address templates such as `{ruc_emisor}`                  | build / drop | Drop until a portal needs it | R-5.8        |
| d. "Forward to me" and e-mail draft options                         | build / drop | Drop: nothing uses them      | R-7.2, R-7.7 |

- **Blocks:** closing these spec rows. **Source:** [spec-gaps.md](spec-gaps.md), the rows named.

### 10. Captura and safety: three small calls

**Decided** 2026-12-14: a and b stay as they are and the specs say so; c is done (every outside contributor's run
needs approval); d, R-8.2 is corrected.

| Question                                                                                                         | Options                                | Recommended and why                          | Row    |
| ---------------------------------------------------------------------------------------------------------------- | -------------------------------------- | -------------------------------------------- | ------ |
| a. ERP sheet rows skip the leading `'` that invoice rows get (both are written as plain text, so nothing is run) | add it / leave and correct the spec    | Leave: the mark may show in the cells        | R-6.6  |
| b. Flow B (work meal) PDF and XML stay on the server after sending                                               | keep / delete and fetch back on resend | Keep and correct the spec: resend needs them | R-9.7  |
| c. GitHub approval for outside pull requests is asked only the first time                                        | all outside runs / first time only     | All outside runs: the repo is public         | R-9.17 |

**10d**, spec against spec: a failed job does not tell the sender which step failed (R-8.2), and BR-S03 gives that
detail only to the admin. **Recommended:** keep the bot as it is and correct R-8.2, because the sender cannot act on it.

- **Source:** spec-gaps rows R-6.6, R-9.7, R-9.17, and R-8.2, BR-S03.

### 11. Ventas: new version of a lapsed quotation

On 2026-12-07 you said a new version takes today's prices. The bot copies the old prices and asks you to check them.

- **A.** Keep the copy, correct the spec and reword VE-045, which promises "precios de hoy". **B.** Build today's suggested prices.
- **Recommended:** A for now. There is no automatic SUNAT dollar rate yet (R-Q15), so suggestions would be incomplete.

```text
Bot:  Copié la v1 como borrador, válida 15 días desde que se envíe. Revisa los precios.
```

- **Blocks:** R-Q37. **Source:** spec-gaps row R-Q37.

### 12. Ventas and Compras: the spec and the bot say different things

- **Decided (owner, 2026-12-14):** yes, the spec version for a, b and c. Built (#350).

| Question                                    | Spec version (recommended)                                    | Why                          |
| ------------------------------------------- | ------------------------------------------------------------- | ---------------------------- |
| a. Who the customer mail greets             | the contact who wrote, else the short name                    | A person, not a company      |
| b. "Anulada" and "ya lo registró" sentences | own sentences, not button titles                              | Reads naturally and editable |
| c. Reason when a mail bounces               | "la dirección no existe" when so, not "el servidor … rechazó" | You know to fix the address  |

```text
a. Estimado(a) PERSONA DE EJEMPLO: adjuntamos nuestra cotización COT-2027-001...
b. Asistente ya lo registró a las 10:15: aceptó, sin pago.
c. (the bounce notice with) la dirección no existe
```

The other option for each is to keep the bot as it is and correct the spec.

The spec version of 12b and 12c puts CP-519, VE-512 and VE-514 to VE-518 to use, so it also answers
[copy question 27](copy-questions.md) for CP-519. For 12a, answer it together with copy question 1 (the greeting word).

- **Blocks:** these three fixes. **Source:** spec-gaps, "Copy review" (VE-202, VE-203, VE-205; VE-083, VE-048; VE-513, CP-520).

### 13. Embarques: reminders and driver data

| Question                                                                   | Options                 | Recommended and why                                        | Row          |
| -------------------------------------------------------------------------- | ----------------------- | ---------------------------------------------------------- | ------------ |
| a. "BL sin aprobar" and "sin packing list" reminders skip the other admins | all admins / owner only | All admins, as R-E4 is built (the load owner keeps EM-054) | R-E26, R-E28 |
| b. The history keeps the driver's licence and DNI                          | remove values / keep    | Remove: personal data nobody needs there                   | R-E1         |

- **Decided** 2026-12-14 by the coordinator, you may overrule: all admins get both reminders, and the
  history names the licence and DNI without their values (rows already stored stay as they are).

### 14. Gastos: a refused RUC

The bot repeats "No tengo a..." with no reason. Should it say why, as Catálogo does?

```text
Bot:  SUNAT no tiene el RUC 20XXXXXXXXX. Revísalo y envíamelo de nuevo.
```

- **Options:** yes / no. **Recommended:** yes, you can tell a typing mistake from a fault.
- **Decided 2026-12-14** (coordinator; the owner may overrule): yes, built as GA-048 and GA-049.

### 15. Catálogo: five small fixes

- **Decided (coordinator, 2026-12-14, the owner may overrule):** all five as recommended. Built (E-D698).

| Question                                                | Options                    | Recommended and why        | Row   |
| ------------------------------------------------------- | -------------------------- | -------------------------- | ----- |
| a. A RUC saved by Gastos cannot become a supplier       | add a button / leave       | Add: today there is no way | R-C6  |
| b. A wrong customer e-mail cannot be removed            | add a button / use history | Add: quotations go to it   | R-C10 |
| c. "aceites" can be created next to "Aceites"           | same name / different      | Same: it is a duplicate    | R-C11 |
| d. Two identical category names look alike when picking | show the group / leave     | Show the group             | R-C11 |
| e. A contact with no role gets the role "no"            | add "Sin cargo" / leave    | Add it                     | R-C9  |

```text
a. Ese RUC ya es Proveedor de ejemplo (gastos).  [Hacer proveedor]
b. [Correos]  compras@example.com  [Quitar]
d. [Aceites · Alimentos] [Aceites · Embalaje]
e. ¿Cargo de PERSONA DE EJEMPLO?  [Ventas] [Despacho] [Otro] [Sin cargo]
```

- **Blocks:** these fixes. **Source:** spec-gaps rows R-C6, R-C9, R-C10, R-C11.

### 16. Catálogo: allowed senders for the mail load

**Decided** 2026-12-14: C, left unbuilt; the spec says so.

Should the first catalog load read mail only from senders you list (E-D697)?

- **A.** Yes, a list in the settings. **B.** Only suppliers already in the catalog. **C.** Leave unbuilt.
- **Recommended:** C. The bulk now comes from the reviewed file (E-D691). If you use the mail loader again, choose A:
  today nothing but the search text limits who is read.
- **Blocks:** R-C29. **Source:** spec-gaps row R-C29.

### 19. All modules: a job that fails after the reply

After answering you, the bot saves files to Drive and Sheets. If that job fails, or a restart cuts it off, only the
server log says so. No rule words an alert for it.

- **A.** Alert the admins with a new text. **B.** Keep the log line only.

```
Bot:  ⚙️ No terminé un trabajo pendiente de {módulo}. Mira el registro del bot.
```

- **Recommended:** A. You would otherwise believe the file was saved.
- **Source:** [spec-gaps.md](spec-gaps.md), Observability, "After commit".

### 22. Captura: the razón social beside the buyer's RUC

The spec shows the buyer's company name after the RUC when the bot asks for a flow or refuses an invoice. The bot
shows the RUC only. The name would come from the padrón the bot already keeps; with no name, the text stays as today.

```
Bot:  Este comprobante está a nombre del RUC 20000000002 (COMERCIAL EJEMPLO S.A.C.). ¿En qué flujo lo registro?
```

- **A.** Build as drawn. **B.** Show names for company RUCs only, not RUCs that start with 10 (a person's own name,
  which would also be kept with the sent message and in the backups).
- **Recommended:** A, with no name when the bot is unsure it read the RUC right. Then the name shown is the one
  printed on the invoice the sender just sent.
- **Source:** [mockups-buyer-name.md](mockups-buyer-name.md).

### 23. Captura: an approved portal link that stops working

A link you approved cannot be taught again. When its portal keeps failing, the invoices that waited for it stay
waiting. A developer adding the portal to the bot's own list helps only new invoices.

- **A.** Let a newer link from the sender replace a broken approved one (you approve it again). **B.** Keep it: a
  developer adds the portal.
- **Recommended:** B until it happens once.
- **Source:** [spec-gaps.md](spec-gaps.md), specs/06, "BR-F03, D157".

## C. Later or on hold

### 17. Impuestos (tax trail, lowest priority)

**Parked** (2026-12-14).

`/impuestos` would show each month's tax as paid or unpaid, with its papers, and the pending IGV refunds.

```text
Impuestos 2026
Nov · por pagar S/ 1,240.00 (guía recibida)
[Noviembre] [Devoluciones]
```

| Point                         | Options                       | Recommended and why                           |
| ----------------------------- | ----------------------------- | --------------------------------------------- |
| a. First month                | January of build year / older | January: older rows stay in the book          |
| b. Bank fees from statements  | read lines / your rows        | Your rows: small amounts                      |
| c. Track detracciones balance | now / later                   | Later: ask the accountants what they can send |
| d. Who enters refund requests | you / from mail               | You: three taps                               |
| e. Build                      | at once / in parts            | In parts: months and refunds first            |

- **Blocks:** E10 (no spec yet). **Source:** [mockups-e10-tax-trail.md](mockups-e10-tax-trail.md), "Open points".

### 18. Make the repo private and rename it to mk-invoice-erp

**Decided** 2026-12-14: the repo stays public for now.

On 2026-11-20 you chose to wait until Meta is verified and development is done. On 2026-12-09 you approved the
preparation. The preparation is merged and the repo is still public. The history scan was clean; run it again just
before the switch.

| Item                                    | Options                                                   | Recommended and why                                           |
| --------------------------------------- | --------------------------------------------------------- | ------------------------------------------------------------- |
| O1. GitHub Actions minutes once private | pay or set a limit / skip some checks / lighter PR checks | Lighter PR checks plus a limit: use far exceeds the free tier |
| O2. Where the public privacy page lives | separate public repo / static host                        | Separate public repo: free                                    |
| O3. Secret scanning is lost             | accept / add a local check before each push               | Add the local check                                           |
| O4. Go-ahead                            | go / wait                                                 | Wait for Meta, as you first chose                             |

- **Blocks:** the last step of E9 (the switch).
- **Source:** [plan-erp-closing.md](plan-erp-closing.md), "Owner items".

### 20. Captura: a resend that meets a broken Excel template

You press a resend button and the Excel template of the flow is wrong. The bot raises the template gap, but tells
you nothing: the existing text promises an automatic retry, and a resend is not retried.

> Borrador: No pude reenviar {serie}-{numero}: la plantilla de Excel está mal configurada. Vuelve a intentar cuando
> la corrijan.

| Options                            | Recommended and why               |
| ---------------------------------- | --------------------------------- |
| A. New short text / B. Stay silent | A: a pressed button should answer |

- **Source:** spec-gaps row BR-D02 (resend).

### 21. Captura: a better photo sent without quoting

The bot could not read a photo, and you send a better one. If your new photo quotes the old one or the bot's
question, the old invoice closes (built). If it does not, the old one stays in `/pendientes`, because the new
photo may be a different invoice.

| Options                                                                       | Recommended and why                        |
| ----------------------------------------------------------------------------- | ------------------------------------------ |
| A. Keep it open / B. Close it when the new reading has its RUC, serie, número | A now: a failed read often lacks all three |

- **Source:** spec 03 §4.
