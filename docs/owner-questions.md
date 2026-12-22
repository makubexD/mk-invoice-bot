# Questions for the owner: open decisions (2026-12-14)

Message wording questions are in [copy-questions.md](copy-questions.md) and are not repeated here.
Their wording is left to `/admin` (2026-12-14).
Chat texts below are drafts or existing texts shown for context. All names and amounts are invented.
Answer with the number and the letter, for example "1C, 2 yes".

## Summary

| #     | Area            | Decide                                                                                                     | Recommended                          |
| ----- | --------------- | ---------------------------------------------------------------------------------------------------------- | ------------------------------------ |
| **A** |                 | **Blocking: a build waits for you**                                                                        |                                      |
| 1     | People          | Add Telegram to a WhatsApp person, contact cards                                                           | Decided: a, b and c, built           |
| 2     | Gastos          | "A document is missing" screens                                                                            | Decided: built                       |
| 3     | Embarques       | "Resultado" button on the card                                                                             | Decided: A                           |
| 4     | Recibos         | Answer to a plain "hola"                                                                                   | Decided: once a day, built           |
| 24    | Embarques       | Font, sizes and positions of the packing list                                                              | Decided: yes, built                  |
| 38    | All modules     | ERP mail while the send switch is off                                                                      | Decided: B, built                    |
| 74    | Bancos          | Who enters movements that are not expenses (E-D041)                                                        | Decided 2026-12-19/20: A-D, E not    |
| **B** |                 | **A fix or a spec correction waits for you**                                                               |                                      |
| 5     | Captura         | Reply when a file cannot be downloaded                                                                     | Decided: A, built                    |
| 6     | Captura         | SUNAT key: "Te envío el PDF" with two open                                                                 | Decided: A                           |
| 7     | Captura         | Old-date warning with the official PDF                                                                     | Decided: A                           |
| 8     | Captura         | Who approves a portal link                                                                                 | Decided: A                           |
| 9     | Captura         | Promised in the spec, not in the bot                                                                       | Decided: a built, drop three         |
| 10    | Captura, safety | Sheet escaping, kept files, checks on GitHub                                                               | Decided: keep, fix the spec          |
| 11    | Ventas          | Prices in a new version of a lapsed quotation                                                              | Decided: A, built                    |
| 12    | Ventas, Compras | Names and sentences in mails and notices                                                                   | Decided: yes                         |
| 13    | Embarques       | Who gets the reminders; DNI in the history                                                                 | Decided: all, remove                 |
| 14    | Gastos          | Say why a RUC was refused                                                                                  | Decided: yes                         |
| 15    | Catálogo        | Five small card and category fixes                                                                         | Decided: yes                         |
| 16    | Catálogo        | Allowed senders for the mail load                                                                          | Decided: unbuilt                     |
| 19    | All modules     | Alert when a job fails after the reply was sent                                                            | Decided: A, built                    |
| 22    | Captura         | Razón social beside the buyer's RUC                                                                        | Decided: A, built                    |
| 23    | Captura         | An approved portal link that stops working                                                                 | Decided: B, keep                     |
| 25    | Captura         | Shop name for a portal you taught                                                                          | Decided: A, built                    |
| 26    | Captura         | SUNAT line on your own company's invoice                                                                   | Decided: A, built                    |
| 27    | Captura         | A filing failure before the mail                                                                           | Keep it                              |
| 28    | Captura         | "I will add the PDF later"                                                                                 | Decided: A, built                    |
| 29    | Captura         | What the queue limit counts                                                                                | Decided: A, built                    |
| 30    | Captura         | Pause between requests to one portal                                                                       | Decided: A, done                     |
| 31    | Captura         | Second Microsoft sign-in method                                                                            | Decided: A, done                     |
| 32    | Catálogo        | Two names that differ only by an accent                                                                    | Decided: A                           |
| 33    | Ventas          | Money in favour when the mail bounces                                                                      | Decided: A, kept                     |
| 34    | Ventas          | Only some addresses bounce                                                                                 | Decided: A, kept                     |
| 35    | Embarques       | Typed invoice total waiting for the admin                                                                  | Decided: A, built                    |
| 36    | Ventas          | "Corregir correo" keeps the old address                                                                    | Decided: A, built                    |
| 37    | Captura         | What BR-F07 says after a captcha timeout                                                                   | Decided: A, built                    |
| 39    | Embarques       | A forged customer mail adds a payment file                                                                 | Decided: B, built                    |
| 40    | Embarques       | An unverified forwarder in a linked thread                                                                 | Decided: B, built                    |
| 41    | Compras         | A buyer refused the expense still sees Pagar                                                               | Decided: B, built                    |
| 42    | Compras, Ventas | Reply notices have no rate limit                                                                           | Decided: B, built                    |
| 43    | Catálogo        | Seed fields accepted but not stored                                                                        | Decided: B, built                    |
| 44    | Compras         | Credit-note arithmetic (E-D295)                                                                            | Decided: A, kept                     |
| 45    | Compras         | Warehouse mail names no supplier (E-D384)                                                                  | Decided: A, kept                     |
| 46    | Embarques       | A number asked after a passing check does not wait                                                         | Decided: A, built                    |
| 47    | Embarques       | "Known address" means verified or sent (#192)                                                              | Decided: B, built                    |
| 48    | Captura         | Choose what each flow downloads (PDF, XML, both)                                                           | Decided: A, built                    |
| 49    | Ventas          | Company logo on the proforma                                                                               | Decided: A                           |
| 50    | Ventas          | A proforma price of 0                                                                                      | A                                    |
| 50    | Resultados      | How far back gastos without an embarque go                                                                 | A                                    |
| 51    | Gastos          | Two Drive folders with the same month name                                                                 | A                                    |
| 51    | Resultados      | A credit note with no readable number                                                                      | B                                    |
| 52    | All modules     | Cap the replies to one person                                                                              | A                                    |
| 53    | Captura         | Who may supply invoice files through the mailbox                                                           | B, else C                            |
| 54    | Kernel          | A second unknown file while one question waits                                                             | A                                    |
| 55    | Gastos          | Same invoice number twice for one vendor                                                                   | Decided: A, built                    |
| 56    | Captura         | Invoice and credit note sharing one Drive file name                                                        | A                                    |
| 57    | Gastos          | One owner row, same folder name in two months                                                              | A                                    |
| 58    | Bancos          | Reminder names only accounts with older gaps                                                               | Decided 2026-12-19: A, built         |
| 59    | Embarques       | Does a new version clear the BL approval                                                                   | A                                    |
| 60    | Embarques       | An abandoned invoice attempt SUNAT later accepts                                                           | B                                    |
| 61    | WhatsApp        | A second id for a profile that has one                                                                     | A                                    |
| 62    | Guías           | An all-digit plate passes entry, fails the guide                                                           | A                                    |
| 63    | Host            | The webhook watch alerts only on the desktop                                                               | Decided: A, built                    |
| 64    | Recibos         | A skipped laptop file warns on every sweep                                                                 | B                                    |
| 65    | Catálogo        | Renaming a product to another product's name                                                               | Decided 2026-12-20: A, built         |
| 66    | Catálogo        | A size-only name (`1 kg`) is added again each time                                                         | B: leave it, a wrong join costs more |
| 67    | Compras         | The same product on two lines of a sale                                                                    | A                                    |
| 68    | Embarques       | Driver DNI and MTC number are not checked                                                                  | A                                    |
| 69    | Embarques       | A second album file goes to invoice capture                                                                | A                                    |
| 70    | Embarques       | BL stays Conforme after a weight correction                                                                | A                                    |
| 71    | Embarques       | A ticket with no weight erases the old one                                                                 | A                                    |
| 72    | Embarques       | Stale guide buttons on a port operation                                                                    | A                                    |
| 73    | Gastos          | A book row typed over before the bot confirmed it                                                          | Decided 2026-12-20: A, built         |
| 75    | Gastos          | A past ITF start date writes rows over hand-typed ones                                                     | Decided 2026-12-20: B, built         |
| 76    | Recibos         | An approved receipt is never asked its container                                                           | Decided: A, built                    |
| 77    | Embarques       | "Zarpó" accepts a sailing date in the future                                                               | Decided: A, built                    |
| 78    | Estados         | The partner name of a loan is typed                                                                        | A                                    |
| 79    | Estados by mail | Which mailbox the bot takes statements from                                                                | Decided 2026-12-20: A                |
| 80    | Estados by mail | A mailed statement that was already filed                                                                  | Decided 2026-12-20: A                |
| 81    | Estados by mail | Statements that arrived before it was turned on                                                            | Decided 2026-12-20: A                |
| 82    | Estados         | A different PDF for a filed month is read, not saved                                                       | Decided 2026-12-20: B, built         |
| 83    | Estados         | A statement sent with no step open goes to capture                                                         | Decided: A, built                    |
| 84    | Operation       | A bot that started with nothing running looks healthy                                                      | Decided 2026-12-20: A, built         |
| 85    | People          | An admin can link a phone and act as another person                                                        | Decided 2026-12-20: B, built         |
| 86    | Colaborador     | What a collaborator sees on a stale bank, settings or inbox button; supplier names; reactivating a company | Open                                 |
| **C** |                 | **Later or on hold**                                                                                       |                                      |
| 17    | Impuestos       | Tax trail, five points                                                                                     | Decided 2026-12-20: recommended      |
| 18    | Repo            | Make it private and rename it (O1 to O4)                                                                   | Decided: stay public                 |
| 20    | Captura         | Sender text when a resend meets a broken template                                                          | Decided: A, built                    |
| 21    | Captura         | A retaken photo that does not quote the old one                                                            | Decided: A, keep open                |

## A. Blocking: a build waits for you

### 1. People on both channels

**Decided 2026-12-14 and built** (E-D700): a card with several numbers shows a choice; a number without a country
code is proposed as `+51` only for a 9-digit mobile, and confirmed before any access; "Vincular Telegram" is on the
confirmation; "Desvincular Telegram" only while a WhatsApp stays.

### 1b. People on both channels: who may add a Telegram

**Decided** 2026-12-20: the recommended option of a, b and c (E-D747). Built. Point a was replaced by question 85
(E-D781).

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
- **Decided 2026-12-14** (owner): A, built.
- **Source:** [mockups-results-button.md](mockups-results-button.md).

### 4. Recibos: a person writes "hola"

**Decided 2026-12-14: C**, answer once a day. Built (receipts spec E-D504). The answer is the one `/ayuda`
gives and does not newly name `/reembolsos`.

- **Source:** [mockups-receipt-plain-text.md](mockups-receipt-plain-text.md).

### 24. Embarques: font and sizes of the packing list

**Decided 2026-12-14 and built** as [drawn](mockups-export-layout.md) (E-D710): the "Diseño del packing" group in
Ajustes, the three picture settings moved there, the R-E39 change, "Ver PDF" on the cards and the weight totals
shrinking to fit.

| Point                          | Options                              | Recommended and why                                  |
| ------------------------------ | ------------------------------------ | ---------------------------------------------------- |
| a. Choices of font             | the four drawn / others              | The four drawn: already on the server                |
| b. A logo bigger than today's  | no / yes, the line and page move too | No: check the real logo in the sample first          |
| c. Signature size and position | as drawn (it can cover text) / less  | As drawn: the sample PDF shows it before a real list |

- **Source:** your request of 2026-12-14; spec R-E38, R-E39.

### 38. All modules: ERP mail while the send switch is off

`mail.send_enabled: false` stops the invoice mail only. An "Enviar" in Ventas, Compras or Embarques is still a real
email. [Mock-up](mockups-erp-send-switch.md).

```
Bot:  Los envíos de correo están
      apagados: no salió nada.
      Quedó como borrador en Gmail.
```

- **A.** The ERP follows that switch. **B.** The ERP gets its own switch in `erp.yaml`, off unless set. **C.** Keep it
  as it is and leave `mail:` out of a trial.
- **Recommended:** A: one switch, and the trial already has it off. A trial then cannot send ERP mail at all; to
  rehearse real sends from a test account, take B.
- **Source:** [turn-on.md](manual/turn-on.md), trial section.

**Decided 2026-12-15: B, with a recipient list.** Built (K-519, K-520): `mail.send_enabled` and `mail.send_only_to` in `erp.yaml`, off unless set; one address off the list holds the whole mail as a Gmail draft.

## B. A fix or a spec correction waits for you

### 5. Captura: a file the bot cannot download

**Decided 2026-12-14: A.** Built (BR-E11): `No pude descargar tu archivo. Envíamelo otra vez.`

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

**Decided 2026-12-14: A**, the old prices are kept for you to check. R-Q37 and VE-045 are corrected.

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

**Decided 2026-12-14: A.** Built (K-033). A job cut off by a restart still only shows in the log: the bot keeps
no record of the jobs it has not finished.

### 22. Captura: the razón social beside the buyer's RUC

**Decided 2026-12-15: A, built.** The name is the padrón's, shown only beside a RUC the bot is sure it read.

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

**Decided 2026-12-15: B.** Kept as built; a developer adds the portal.

A link you approved cannot be taught again. When its portal keeps failing, the invoices that waited for it stay
waiting. A developer adding the portal to the bot's own list helps only new invoices.

- **A.** Let a newer link from the sender replace a broken approved one (you approve it again). **B.** Keep it: a
  developer adds the portal.
- **Recommended:** B until it happens once.
- **Source:** [spec-gaps.md](spec-gaps.md), specs/06, "BR-F03, D157".

### 25. Captura: the shop name for a portal you taught

When the RUC is not in the store list, the captcha question names the portal by its internal key.

```
Bot:  🔐 El portal de learned-20000000002 pide un captcha. Escríbeme las letras de la imagen (tienes 2 min).
```

- **A.** The razón social from the padrón, else "RUC 20000000002". **B.** Always "RUC 20000000002".
- **Decided (2026-12-15): A, built.**
- **Source:** specs/06, "BR-F18, D208(4)".

### 26. Captura: the SUNAT line on your own company's invoice

Your company's invoice flow no longer downloads from SUNAT SOL, so its "could not get the PDF" message says this even when the
invoice is your company's own.

```
Bot:  • SUNAT: no aplica (solo para facturas de tu empresa)
```

- **A.** Leave the SUNAT line out when the invoice is your company's. **B.** Say "• SUNAT: sin acceso SOL configurado".
- **Decided (2026-12-15): A, built.**
- **Source:** specs/06, "BR-F01, D153".

### 27. Captura: a filing failure before the mail

If the folder or the Excel cannot be written, the bot answers with its general failure text and tells the admins. The
spec's row for "the email can't be prepared" may or may not include that step.

```
Bot:  ❌ No pude terminar el comprobante #12 por un error técnico. Ya avisé al administrador; puedes reintentar
      con /reprocesar 12.
```

- **A.** Keep it: the spec says that row is about the mail only. **B.** Treat filing failures like mail failures.
- **Recommended:** A.
- **Source:** [spec-gaps.md](spec-gaps.md), specs/06, "BR-D03".

### 28. Captura: "I will add the PDF later"

The bot promises this when it files an invoice without its PDF. Nothing adds one afterwards.

```
Bot:  ⚠️ Guardado F001-123 de COMERCIAL EJEMPLO S.A.C., S/ 118.00, pero aún sin PDF; lo agrego cuando llegue.
```

- **A.** Change the text to "…pero sin PDF." **B.** Build it: a PDF that arrives later is added to the filed invoice.
- **Recommended:** A.
- **Source:** [spec-gaps.md](spec-gaps.md), specs/06, "BR-D17".

**Decided 2026-12-15: A.** Built: the text ends "…pero sin PDF."; no late-PDF build.

### 29. Captura: what the queue limit counts

The limit counts the bot's pending tasks, retries due hours later included, and the text calls them invoices.

```
Bot:  Estoy procesando 20 comprobantes tuyos. Envíame este de nuevo cuando te avise que terminé.
```

(Ten invoices with two pending tasks each can show 20 while nothing is running.)

- **A.** Count each invoice once, and only if it has work due now. **B.** Keep it.
- **Recommended:** A.
- **Source:** [spec-gaps.md](spec-gaps.md), specs/06, "BR-S01", and specs/03, §8.

**Decided 2026-12-15: A.** Built (BR-S01): the limit counts each invoice once, only with work due now.

### 30. Captura: pause between requests to one portal

The design asks for at least 10 seconds between requests to the same portal and a realistic browser name. Neither is
built: queued downloads run one right after another.

- **A.** Drop the sentence until a portal blocks the bot. **B.** Build both now.
- **Recommended:** A.
- **Source:** [spec-gaps.md](spec-gaps.md), specs/03, §9.

**Decided 2026-12-15: A.** The sentence is dropped from specs/03, §9.

### 31. Captura: the second Microsoft sign-in method

**Decided 2026-12-15: A.** R-7.9 now says device code only; the work tenant is out of scope (D91).

The requirement asks for a browser sign-in as a fallback. Only the device-code sign-in exists, and the work account it
was meant for is out of scope.

- **A.** Change the requirement to device code only. **B.** Build the fallback.
- **Recommended:** A.
- **Source:** R-7.9.

### 32. Catálogo: two names that differ only by an accent

**Decided 2026-12-15: A.** Built (R-C11): a new or renamed category name is refused when the group has one that
differs only by case or accents; "n" and "ñ" stay different letters. Names already saved are not touched.

### 33. Ventas: money in favour when the mail bounces

**Decided 2026-12-15: A.** Kept as built; no code.

Sending a quotation uses the customer's money in favour. If that mail bounces, the money stays used on it.

```
Bot:  ❗ No se pudo entregar a compras@ejemplo.com: la dirección no existe. La cotización sigue en Borrador.
```

- **A.** Keep it: you fix the address and send again. **B.** Give the money back until a send gets through.
- **Recommended:** A.
- **Source:** [turn-on.md](manual/turn-on.md), "Decided" under `sales`.

### 34. Ventas: only some addresses bounce

**Decided 2026-12-15: A.** Kept as built; no code.

```
Bot:  ⚠️ COT-0001: no se pudo entregar a compras@ejemplo.com. Las otras direcciones del cliente no fallaron, así
      que sigue Enviada. Revisa el correo en su ficha.
```

- **A.** Keep it. **B.** Put it back to Borrador, as when every address bounces.
- **Recommended:** A.
- **Source:** VE-108, [turn-on.md](manual/turn-on.md), "Decided" under `sales`.

### 35. Embarques: a typed invoice total waiting for the admin

**Decided 2026-12-15: A, built.** A number or total typed by someone else does not close the step until the admin
confirms it. Resultados shows the proforma, marked "(proforma)", and does not count the typed total until then.

```
Bot:  Con lo escrito a mano, facturas menos notas dan USD 10,000.00, como la proforma.
      Factura F001-123: USD 10,000.00
      Falta que el administrador lo confirme.
```

- **A.** Keep the wait, and Resultados shows the proforma amount, marked "(proforma)", until confirmed. **B.** Keep
  the wait, and Resultados counts the typed total at once (today). **C.** No wait at all.
- **Recommended:** A.
- **Source:** [turn-on.md](manual/turn-on.md), "Decide" under `exports`; E-D472.

### 36. Ventas: "Corregir correo" keeps the old address

**Decided 2026-12-15: A.** Built: when the card holds exactly one address and it is the one that bounced, the
corrected one replaces it; otherwise it is added and nothing is removed.

It adds the new address to the customer. The one that bounced stays, so the next send goes to both. You can remove it
on the customer card.

```
Bot:  Escribe el correo correcto de Fresh Foods.
You:  compras@ejemplo.com
```

- **A.** Remove the bounced address when you give the new one. **B.** Keep both: you remove the old one yourself.
- **Recommended:** A, only when one address was on the card.
- **Source:** [turn-on.md](manual/turn-on.md), "Decided" under `sales`.

### 37. Captura: what the message says after a captcha timeout

You do not answer a captcha in time. The bot moves on, and if nothing else works it says the portal had no
comprobante, which it never got to check, and gives no link to the portal. BR-F13 shows the same bullet.

Today:

```
Bot:  Se venció el tiempo del captcha;
      sigo con otras opciones.
Bot:  ❗ No pude obtener el XML/PDF de
      F001-123. Intenté:
      • Portal del comercio: no encontré
        el comprobante
      Puedes enviarme el PDF aquí y lo
      completo.
```

Proposed (A):

```
Bot:  Se venció el tiempo del captcha;
      sigo con otras opciones.
Bot:  ❗ No pude obtener el XML/PDF de
      F001-123. Intenté:
      • Portal de Comercio Demo: pedía un
        captcha y no recibí la respuesta
        a tiempo
      Puedes enviarme el PDF aquí y lo
      completo.
      Copia estos datos: RUC 20000000001
      · Factura F001-123 · 05/01/2026 ·
      S/ 118.00
      [🔗 Abrir el portal]
```

- **A.** The new bullet and the portal link, in BR-F07 and BR-F13. **B.** The new bullet, no link. **C.** Keep it.
- **Recommended:** A: it says what happened, and you can finish on the portal yourself.
- **Source:** [spec-gaps.md](spec-gaps.md), BR-F07; D208, D209.

**Decided 2026-12-15: A.** Built (BR-F29): the new bullet, the portal link and the copy-these-data line, in BR-F07 and BR-F13.

### 39. Embarques: a forged customer mail adds a payment file

A mail in an open booking's thread, from the customer's address, saves its files as a "payment" file and offers
"Registrar pago". An address can be forged, so an unverified mail only makes the admins get EM-081; the file is saved
and the offer still goes out (`mail_in.py`, `mail_files.py`).

- **A.** Keep it: the warning is enough. **B.** An unverified mail saves the file but offers no "Registrar pago" until an
  admin confirms. **C.** An unverified mail is not read for payments at all.
- **Recommended:** B: the file is not lost and nobody registers money from a forged mail.
- **Decided (2026-12-15): B, built.** An unverified customer mail saves its file and warns (EM-081), but offers "Es del cliente" to the admin instead of "Registrar pago"; the tap shows the payment button (EM-610, EM-611).
- **Source:** R-E34, R-E35; EM-081.

### 40. Embarques: an unverified forwarder in a linked thread

In a linked thread, a mail from an address on the forwarder list is read even when the mail is not verified. Its files
are saved and read, and the number of offers it can raise has no limit (`mail_in.py`).

- **A.** Keep it. **B.** Read it, but at most a few offers per mail and per day. **C.** Read it only when verified.
- **Recommended:** B: a forged forwarder cannot fill the chat, and a real one is not blocked by a mail provider that
  does not verify.
- **Decided (2026-12-15): B, built.** An unverified forwarder mail raises at most 2 offers, and all unverified mails at most the /admin setting "Avisos al día de correos sin verificar" a day (default 20; migration 0063); the embarques people and the admin are told once when the day's limit is reached (EM-614).
- **Source:** `exports/mail_in.py`.

### 41. Compras: a buyer refused the expense still sees "Pagar"

When the buyer may not change the request's expense, filing an invoice says so (CP-173), but the card still shows
"Pagar" and the next tap says no again (E-D301; `screens_card.py`).

- **A.** Keep it. **B.** Hide "Pagar" for who may not change the expense.
- **Decided (2026-12-15): B, built** (E-D721).
- **Source:** E-D301.

### 42. Compras, Ventas: reply notices have no rate limit

Each supplier or customer reply sends a notice to the creator and the admins. A supplier who replies fifty times sends
fifty notices (`purchases/mail_events.py`, `sales/replies.py`).

- **A.** Keep it. **B.** At most one notice per request per hour, the rest wait for the next. **C.** One daily summary.
- **Decided (2026-12-15): B, built** (E-D720): the window is the /admin setting "Minutos entre avisos".
- **Source:** `purchases/mail_events.py`, `sales/replies.py`.

### 43. Catálogo: seed fields that are accepted and not stored

**Decided 2026-12-15: B, built.** The first-load seed refuses a supplier's `trade_names` and `notes`, and a product's
`pack`, which it used to accept and not keep (`catalog_load/seed.py`).

- **A.** Store them: add the fields. **B.** Refuse them in the seed, so nobody believes they were kept. **C.** Keep it.
- **Recommended:** B now: the catalog has no place for them; A when a screen needs one.
- **Source:** `catalog_load/seed.py`.

### 44. Compras: the credit-note arithmetic

E-D295: owed is the final total with IGV minus payments plus refunds. A note counts only while the supplier owes money
back, and brings that balance to zero at most; the excess stays on the note. It was decided in a spec, never shown to
you.

- **A.** Keep it. **B.** An excess is refunded to the next request of the supplier. **C.** An excess is an error.
- **Decided (2026-12-15): A, kept** (E-D722).
- **Source:** E-D295, R-Q64.

### 45. Compras: the warehouse mail names no supplier

E-D384: the difference mail says "pedido <number>" and not whom the goods were bought from.

- **A.** Keep it. **B.** Name the supplier.
- **Decided (2026-12-15): A, kept** (E-D722).
- **Source:** E-D384.

### 46. Embarques: a number asked after a passing check does not wait

PR #191 point 3. A typed total waits for the admin (#35). A number asked after every check passed does not, yet it
counts each document once in a later correction and in Resultados, so a wrongly typed one can merge or double a
document.

- **A.** Make it wait too. **B.** Keep it.
- **Recommended:** A, with #35.
- **Decided (2026-12-15): A, built.** A number typed after every check passed by someone without the admin's rights waits like a typed total: the invoice step reopens, EM-068 and "Confirmar importes" follow; Resultados shows the proforma until then.
- **Source:** PR #191, point 3; E-D472.

### 47. Embarques: what makes an address "known"

An address counts as known for the booking mail when an earlier message in the thread was verified or was sent by the
company (`mail_out.py`, PR #192).

- **A.** Keep it. **B.** Only after the company has written to it.
- **Recommended:** B: a verified mail proves who wrote it, not that you trust them.
- **Decided (2026-12-15): B, built.** Only an address the company has written to is known (or one on the forwarder list in /admin).
- **Source:** PR #192.

### 48. Captura: choose what each flow downloads

`required_docs` per flow exists in the config file only. The Google flow is meant to need just the PDF, but /admin
shows nothing and BR-F07 always says "XML/PDF". Drawn in [mockups-download-choice.md](mockups-download-choice.md).

```
Bot:  ❗ No pude obtener el PDF de F001-00000123. Intenté: ...
      Puedes enviarme el PDF aquí y lo completo.
```

- **A.** Build it: a per-flow row in Ajustes (Solo el PDF / Solo el XML / El PDF y el XML), defaults as today, BR-F07
  names what the flow needs. Cost: the first capture setting in Ajustes, six readers moved behind one resolver in
  app wiring. **B.** Only make BR-F07 follow the config's `required_docs`; no row in /admin, edit the file.
- **Decided 2026-12-15** (owner, "choose the best options"): A, built as drawn (E-D723, R-A41). One change from the
  drawing: a press on a choice saves it at once, with "Original" to undo, instead of a [Guardar] step.
- **Recommended:** A.
- **Source:** owner request 2026-12-15; [mockups-download-choice.md](mockups-download-choice.md).

### 49. Ventas: the company logo on the proforma

The proforma is your Google Sheet template, copied and filled by the bot, so it cannot use the logo files of the packing
list (R-E50). Mock-up and costs: [mockups-proforma-logo.md](mockups-proforma-logo.md).

- **A.** The logo stays in your template; every copy carries it. Nothing to build.
- **B.** The bot writes the logo into the copy with an `=IMAGE(link)` cell. Needs a public link.
- **C.** The bot draws the proforma PDF itself, like the packing list. Large, and the Sheet stops being the proforma.
- **Recommended:** A. Before relying on it, put the logo in the TRIAL template and check that a copy and its PDF keep it.
- **Decided (2026-12-15): A.** The logo lives in the proforma Sheet template; the bot draws nothing. The copy-and-PDF check on the
  TRIAL template is not done yet: it needs a browser session in the owner's Google account (the Sheets API cannot place a
  picture over cells). If the picture does not survive a copy or the PDF, B comes back to the owner; it is not built unasked.
- **Source:** PR #418 (R-E50).

### 50. Ventas: a proforma price of 0

A line whose price cell reads `0` passes the "missing price" check (VE-027), so a proforma can go out with a line
at 0.00. Ventas has no rule for a 0 price (Compras refuses a typed price that is not above zero, E-D288).

- **A.** Treat 0 as missing: VE-027 stops the send, as for an empty cell.
- **B.** Allow 0 (a free sample line) and send as it is.
- **Recommended:** A now; a free line can be written as a discount line later.
- **Source:** edge review 7 (#446), `sales/proforma.py`.

### 51. Gastos: two Drive folders with the same month name

The month check takes the first folder named like the month (`2026`, `12`, `Compras - Pagos`) and ignores a second
one with the same name, so invoices filed in the second never count.

- **A.** Read every folder with that name and merge their files.
- **B.** Keep the first and tell the owner that there are two (a notice).
- **Recommended:** B: two folders usually mean a mistake the owner should fix by hand.
- **Source:** edge review 7 (#446), `expenses/month_check.py`.

### 73. Gastos: a book row you typed over before the bot confirmed it stays unreported

The bot writes a payment's row, you change that row before the bot reads it back, and the row is "held". Nobody is told:
every sync reads it again, the payment has no confirmed bot row, and the month check counts only your edited row.

| Options                                                       | Recommended and why                                   |
| ------------------------------------------------------------- | ----------------------------------------------------- |
| A. One message naming the row, to fix or accept / B. As today | A: the payment would otherwise look unpaid in silence |

- **Decided 2026-12-20:** A, built. The admin gets GA-056 once per held row (R-G15).
- **Source:** edge review of bank and expenses (12-19).

### 74. Bancos: who enters the movements that are not expenses (E-D041)

**Decided 2026-12-19/20 (owner).** They come from the bank side: ITF is calculated the same day and marked "calculado";
the monthly statement is read line by line, confirms it, adds fees and asks what it does not know; the reminder runs
twice a day until the statement is filed or confirmed as missing.

- **Phases A to D released (2026-12-19/20); phase E not released.** Reviewed in
  [mockups-bank-movements.md](mockups-bank-movements.md), including its eight points to confirm.

### 76. Recibos: an approved receipt is never asked its container

**Decided 2026-12-20 (owner, question 76): A, built.** After "Aprobado", the approver gets the question `/gastos` asks
(GA-041, R-W6), under the same conditions; E-D493 and R-W6 change.

A gasto registered in `/gastos` with a container category (Transporte, Pallets, Fumigación, Agencia de carga, or what
`/admin` marks) is asked which container it belongs to (R-W6). A gasto opened by approving a receipt is not asked,
whatever its category, so it counts as "sin embarque" until you link it from Resultados (R-W7). Purchases made in
Compras are goods and belong to no container by design (R-W8), so they are not part of this.

Mock-up of A: after approving a Transporte or Pallets receipt, the person who approved it also gets the question
`/gastos` asks today, with numbers and no amounts:

```text
¿De qué embarque es?
[EMB-2026-004] [EMB-2026-003] [De ninguno]
```

The answers stay "Listo: es del embarque EMB-2026-004." or "Listo: queda sin embarque.". As in `/gastos`, nothing is
asked without Resultados and Embarques on, without an accepted quotation, or for another category.

| Options                                                  | Recommended and why                                   |
| -------------------------------------------------------- | ----------------------------------------------------- |
| A. Ask the approver after approving / B. As today (R-W7) | A: the cost reaches its container while it is in mind |

- **Blocks:** a small brief in `modules/receipts/approval.py` and the Gastos port; R-W6 gains the receipts case.
- **Source:** spec check of Resultados (R-W6).

## C. Later or on hold

### 17. Impuestos (tax trail, lowest priority)

**Decided** 2026-12-20: every recommended option. Phase A (months and refunds) is built, off until turned on (R-TX1); b was
settled earlier by E-D041 (lines are read).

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

- **Spec:** [tax](../specs/erp/tax/spec.md). **Source:** [mockups-e10-tax-trail.md](mockups-e10-tax-trail.md), "Open points".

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

**Decided 2026-12-14: A.** Built (BR-D29): the sender is told that the resend failed.

### 21. Captura: a better photo sent without quoting

**Decided 2026-12-15: A.** Kept open as built.

The bot could not read a photo, and you send a better one. If your new photo quotes the old one or the bot's
question, the old invoice closes (built). If it does not, the old one stays in `/pendientes`, because the new
photo may be a different invoice.

| Options                                                                       | Recommended and why                        |
| ----------------------------------------------------------------------------- | ------------------------------------------ |
| A. Keep it open / B. Close it when the new reading has its RUC, serie, número | A now: a failed read often lacks all three |

- **Source:** spec 03 §4.

### 50. Resultados: how far back the gastos without an embarque go

The question "¿Qué gasto añado a este embarque?" lists every gasto that has no embarque, newest first, 6 to a page,
with "Más" for the older ones. The spec said "recent" but gave no age or count, so nothing is cut.

| Options                                                            | Recommended and why                                             |
| ------------------------------------------------------------------ | --------------------------------------------------------------- |
| A. All of them, paged / B. Only those of the last N days or months | A now: an old gasto is still reachable and the list stays short |

- **Source:** [spec](../specs/erp/results/spec.md) R-W7, [mock-up](mockups-e8-results.md).

### 51. Resultados: a credit note with no readable number

An export invoice's credit note whose number the bot cannot read is counted once per file. If the same note is filed
twice, the sale is too low until its number is typed (EM-065 asks); two different notes count right. The spec says
nothing about this case. See the [mock-up](mockups-e8-results.md), section 7b.

| Options                                                                             | Recommended and why                                                      |
| ----------------------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| A. Count each file, name the missing numbers / B. Proforma until every note has one | B: never shows a wrong sale; the cost is a provisional result for longer |

- **Source:** [spec](../specs/erp/results/spec.md) R-W9, `docs/spec-gaps.md`.

### 52. All modules: a limit on the replies to one person

A guest-area customer or a receipt user who sends thousands of texts gets an answer to each, and the outbox sends one row
at a time for everyone, so staff notices can wait behind them. A cap needs a choice: which answers count (the "no
access" and "help" kinds, or every answer), how many per hour, and what the person sees past it.

| Options                                                                        | Recommended and why                                                 |
| ------------------------------------------------------------------------------ | ------------------------------------------------------------------- |
| A. Leave it: three or four known people, so nothing to cap / B. Cap per person | A now: no case yet; B when a guest-area customer is let in at scale |

- **Source:** [security notes](security-notes.md), the "no per-person limit on replies" row.

### 53. Captura: who may supply an invoice's files through the mailbox

When the portal has no PDF, capture takes the XML and PDF from a mail in the mailbox without checking the sender. The
XML must match the invoice, so only the PDF can be forged. See the [mock-up](mockups-email-inbox-sender.md).

| Options                                                                                           | Recommended and why                                                        |
| ------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| A. Verified sender only / B. Verified, or an XML match and a PDF named like the invoice / C. Keep | B if Outlook gives a verdict for the mail; else C: A would stall suppliers |

- **Blocks:** a build brief; first check that Graph returns `Authentication-Results` for the owner's account.
- **Source:** `docs/security-notes.md`, input audit, Low row on `email_inbox`.

### 54. Kernel: two files that are not statements, sent in a row while one question waits

The kernel keeps one pending file per focus (`K_FILE`). A second file that is not a statement replaces the first, and
both buttons share the id `k_fq_cap`, so the first button captures the second file and the first is lost (pinned as a
strict xfail in `test_bank_walk_1215.py`).

| Options                                                                                                                                                     | Recommended and why                                                   |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- |
| A. Keep the first question, answer the second file with a notice ("answer the first") and do not keep it / B. Keep a list of pending files, one button each | A: smallest, loses nothing silently; B needs a new pending-file state |

- **Blocks:** a kernel brief; flips the xfail.
- **Source:** edge-review #448 M1, #447, `tests/integration/test_bank_walk_1215.py`.

### 55. Gastos: the same invoice number twice for one vendor

"Adjuntar" then "Factura" files the number it reads or is typed, even when another expense of the same vendor that is
not annulled already has it. The mail-filing and invoice-pick paths skip such a number, and Recibos refuses it
(`invoice_filed`, R-G40), but the specs (R-G13, R-G16) do not say what a manual attach does, so the code is unchanged.

| Options                                                                                       | Recommended and why                                                     |
| --------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| A. Refuse with a notice (new copy GA-xxx) / B. Allow it and pin that in a test / C. Warn only | A: the same number twice means one invoice is counted twice in the book |

- **Decided 2026-12-20:** A, built. A manual attach is refused with GA-055 and the number is asked again (R-G13,
  R-G40).
- **Source:** edge-review #448 and #468, `changes.number_taken`, `screens_attach._file_invoice`.

### 56. Captura: an invoice and a credit note that share one Drive file name

The capture name template has no `tipo`, so an invoice and a credit note of one issuer, date and serie-numero get the
same file name. `put_file` reuses any file with that name and uploads nothing, so the second PDF or XML is not filed and
its completion message links to the first file.

| Options                                                                                                                                            | Recommended and why                                                                                                   |
| -------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| A. Compare md5 as `expenses/drive.save_file` does: same bytes reuse, other bytes file under a distinct name / B. Add `{tipo}` to the name template | A: no rename of files already filed, one rule for both Drive writers; B renames new files only, old pairs stay shared |

- **Blocks:** a build brief in `sinks/google_drive.py` only (capture code, not ERP); tests for PDF and XML, and the link in the completion message.
- **Source:** `docs/security-notes.md` Low row on `sinks/google_drive.py`; the row stays until this is built.

### 57. Gastos: one owner row beside the same folder name in two months

A row typed by hand may name a folder of its own month or the two before (R-G19). The numbers restart at 1 each
month, so a recurring payee can have `1_Alquiler` in October and in November. One row `(1_Alquiler) -- F001-9` dated
2 November then pays both folders: October's missing payment never shows in the October check. `book_owner._linked_expense`
also picks whichever matching expense comes first.

| Options                                                                                                         | Recommended and why                                                       |
| --------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------- |
| A. The row pays the folder of its own month, else the nearest earlier one / B. Leave as is: any matching folder | A: one payment, one folder; the check then shows the real missing payment |

- **Blocks:** a build brief in `month_check._has_row` and `book_owner._linked_expense`.
- **Source:** edge review 9, `expenses/month_check.py`.

### 58. Bancos: the reminder names only the accounts with older gaps

When any account misses an older month, BA-003 lists only those accounts. An account missing only the last closed month
is not named; the text says "además de noviembre" without saying which account.

**Decided 2026-12-19: A**, with question 74 (the reminder names every missing account). Built 2026-12-20 (E4d phase B).

| Options                                                                                   | Recommended and why                           |
| ----------------------------------------------------------------------------------------- | --------------------------------------------- |
| A. Add a line for each account that misses only the last month / B. Keep as is (spec 308) | A: the owner sees which account to go and get |

- **Blocks:** a build brief in `bank/reminder.py` `status_message` (also the "Estados de cuenta" screen).
- **Source:** edge review 9.

### 59. Embarques: does adopting a new version clear the BL approval?

Adopting a Ventas version clears the packing list and maybe the invoice, but not the approved BL draft, and an old
"Conforme" button still approves. R-E29 clears it only for a seal change.

| Options                                                                                   | Recommended and why                                       |
| ----------------------------------------------------------------------------------------- | --------------------------------------------------------- |
| A. Adopting clears the BL approval and the comparison / B. Keep it, compare only on edits | A: the cases may have changed, so the comparison is stale |

- **Blocks:** a build brief in `exports/screens_version.py` `_adopt` and `bl.draft_arg`.
- **Source:** edge review 9.

### 60. Embarques: an abandoned invoice attempt that SUNAT later accepts

After "La haré en SOL" the attempt stops blocking, and for 24 h a late acceptance is still filed and sets
`invoice_ok_at`, even when a newer version with another total was adopted meanwhile (only EM-553 warns).

| Options                                                                           | Recommended and why                                             |
| --------------------------------------------------------------------------------- | --------------------------------------------------------------- |
| A. File it but do not finish the step / B. Recheck against the agreed total first | B: finishes the step only when the total still matches (E-D469) |

- **Blocks:** a build brief in `exports/issue_filed.py` `_record`.
- **Source:** edge review 9.

### 61. WhatsApp: a second id for a profile that already has one

A message whose phone number matches a profile makes the bot learn the new WhatsApp user id and delete every other id of
that profile, a code-linked one included, with no notice. If the carrier gives a staff number to someone else, that
person takes over the profile. Mock-up: [mockups-whatsapp-rebind.md](mockups-whatsapp-rebind.md).

| Options                                                                                                                         | Recommended and why                                                             |
| ------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| A. Hold the message, tell the owner once, replace the ids on a button / B. Hold and approve with the invite code only / C. Keep | A: nobody takes over a profile unseen; a button is the least work for the owner |

- **Blocks:** a build brief (hold, notice, approve and reject buttons, tests); the new copy goes through `docs/copy-questions.md`.
- **Source:** `docs/security-notes.md` Note row on `_identify` and `bind`; the row stays until this is built.

### 62. Guide plates: "123456" passes entry but fails the guide check

`unit.py` `_PLATE` accepts three letters or digits, an optional dash and three digits, so "123456" is stored as a plate.
The guide check (`checks.py` `_PLATE`) wants a letter among the first three characters, so a guide for that plate is
refused at the tap. Nothing is changed.

| Options                                                                                                          | Recommended and why                               |
| ---------------------------------------------------------------------------------------------------------------- | ------------------------------------------------- |
| A. Entry requires a letter in the first three characters / B. The guide check accepts all-digit plates / C. Keep | A: the person hears it at entry, not at the guide |

- **Blocks:** a small brief in either place; no copy change besides the entry's existing error text.
- **Source:** brief 1215-1316 (spec re-check mvp3, R-E43).

### 63. The webhook watch tells no one on a host without a desktop

**Decided** 2026-12-20: A (D240, BR-O11). Built; not deployed. The text below is the question as asked.

`deploy/webhook-watch.sh` runs every 5 minutes from a systemd user timer. When it cannot mend the tunnel or the
Telegram updates it alerts only through `notify-send` (`NOTIFY`), which shows on a logged-in desktop and nowhere
on a headless host. The timer itself is unwatched: if it stops, or the app container is missing (exit 125), nothing
says so. Nothing is changed.

| Options                                                                                                                         | Recommended and why                                     |
| ------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------- |
| A. On failure the script also asks the app to send an admin message / B. Keep the desktop alert only (the host is this desktop) | A: the live host may move to a server without a desktop |

- **Blocks:** a small brief in `deploy/` with a test of the stub; the new copy goes through `docs/copy-questions.md`.
- **Source:** observability passes 7 and 10, left-over low item; brief 1215-1510.

### 64. Laptop receipts: a skipped file warns on every sweep

`pipeline/laptop.py` `_read` logs `receipt <name> skipped` at WARNING each sweep for a file that stays on the drive (too
large, bad HMAC, unparsable), so one stuck file fills the log forever. Warning only the first time needs state that
lives across sweeps: a set held by the task that runs the sweep and passed in, which is a change to the sweep's
signature and its caller, for a log line. Nothing is changed.

| Options                                                                                                 | Recommended and why                                      |
| ------------------------------------------------------------------------------------------------------- | -------------------------------------------------------- |
| A. Keep a set of warned names in the sweep's task / B. Leave it: the line is a signal the file is stuck | B: the file needs a human anyway, and the repeat says so |

- **Blocks:** a small brief in `pipeline/` with a test that the second sweep logs at DEBUG.
- **Source:** brief 1215-1603, item 2; left over from #526.

### 65. Catálogo: renaming a product to another product's name

**Decided 2026-12-20 (owner, question 65): A, built.** "Cambiar nombre" refuses a name whose merge key another
unmerged product (hidden ones too) already answers to, naming it with CA-175 and offering "Unir" (R-C16).

On a product card, "Cambiar nombre" accepts any name of 2 to 80 characters. If another product already has that name
(same merge key), both products then hold an alias with one key, so two products answer to the same text; the matcher
picks the lower id and the other is a twin until someone merges them. Merging is the existing way to join two products
(R-C16), so refusing here is a choice, and the refusal needs a text. Nothing is changed.

| Options                                                                               | Recommended and why                                                      |
| ------------------------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| A. Refuse and say which product has the name, offering "Unir" / B. Allow it, as today | A: a rename that silently makes two products one name is hardly intended |

- **Blocks:** a small brief in `catalog/screens_products.py` with the refusal text through `docs/copy-questions.md`.
- **Source:** brief 1215-1622, point (b); left over from #520.

### 66. Catálogo: a name with only a size or pack is added again each time

A description with no brand or item word (`1 kg`, `X 6`, `!!`) never matches, so every purchase line or load row with
one makes a new product. Matching it by its exact key would stop that, but the key drops filler and pack words, so
`Gaseosa 500 ml`, `Bolsa 500 ml` and `500 ML` all reduce to the same size-only key and would join silently, even in the
first load, which exists so people decide such joins (E-D051, E-D058). Nothing is changed.

| Options                                                                                        | Recommended and why                                          |
| ---------------------------------------------------------------------------------------------- | ------------------------------------------------------------ |
| A. Join an exact size-only key, a doubt in the first load / B. Leave it: such a name is a typo | B: a wrong join costs more than a twin, and the twin is rare |

- **Blocks:** a small brief in `catalog/match.py` with a test.
- **Source:** brief 1215-1622, point (a); review of #537.

### 67. Compras: the same product on two lines of a sale

A sale may hold one product on two lines (Ventas does not stop it). "Pedir a proveedor" then makes two request lines
for that product (`suggest.to_buy`, R-Q52). The supplier is asked for it twice, may price the two lines differently,
and the cost of the sale (`purchases.api.costs`) keeps one price per product, so the later line silently wins. The spec
(R-Q52, R-Q58) does not say what to do. Nothing is changed.

| Options                                                                                                          | Recommended and why                                                     |
| ---------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| A. Join them: one request line per product, quantities added / B. Keep two lines, as today / C. Refuse in Ventas | A: the supplier prices a product once, and the cost is kept per product |

- **Blocks:** a small brief in `purchases/suggest.py` (A) with a test; no new text is needed for A.
- **Source:** brief 1215-1623; left over from #520.

### 68. Embarques: the driver's DNI and the MTC number are not checked

"Datos de unidad" checks container, RUC, DAM and plates (R-E13) and leaves a value that fails out. The driver's DNI
and the carrier's MTC registration are kept as any short text (`unit._plain`), so `12ab`, `1234` or a nine-digit
number is saved and printed on the guide, and the DNI is remembered by licence (R-E14). The spec lists no format for
either. A Peruvian DNI is 8 digits; the MTC number has no single known shape. Nothing is changed.

| Options                                                                                                          | Recommended and why                                                         |
| ---------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------- |
| A. DNI must be 8 digits, as RUC is checked (a failing value is left out); MTC stays free text / B. Check neither | A: the DNI shape is fixed, the MTC shape is not, and a wrong DNI is printed |

- **Blocks:** a small brief in `exports/unit.py` (a `_dni` reader beside `_ruc`) with a test; no new text, a failing
  value is left out and shown as missing as for RUC.
- **Source:** brief 1215-1811; left over from #521.

### 69. Embarques: a second file of an album at a ticket, invoice, guide, BL or DAM goes to capture

"Subir ticket" (and the other kinds that answer with their own screen) takes one file and closes its step. A second
photo or PDF sent right after, as an album does, finds no step open and is capture's: it gets BR-S09 "Estoy leyendo tu
comprobante" and is read as an invoice. Only the kinds with no answer screen (Booking, Otra) keep the step open for the
next file (`screens_files.take`, R-E10). The spec says a file sent while no step is open is handled as today, so this
matches it; a two-page ticket or BL sent as two photos still ends in capture. Nothing is changed.

| Options                                                                                                                    | Recommended and why                                                            |
| -------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| A. Keep the step open for a short while after a filing, so the next file is refused with a hint / B. As today / C. Take it | A: nothing reaches capture by mistake, and the person is told to send one file |

- **Blocks:** a small brief in `exports/screens_files.py` with a test; A needs one new text (copy question).
- **Source:** walk 3 of exports (chat-input screens).

### 70. Embarques: the BL comparison stays "Conforme" after the ticket weight is corrected

The BL comparison rows (`bl_checks`) and the button argument (`draft_arg`, `<op>_<file>_<reseals>`) change only with a seal
change (E-D470, R-E29). A corrected ticket weight, a new agreed version, or pallets, tare or container typed again clear a
BL approval and mark the list stale, but keep `bl_checks`. An old "Conforme" button of the comparison made against the old
weight still matches and approves the BL. R-E27 says cargo weight and tare are checked, E-D470 retires the buttons for
seals only. Nothing is changed.

| Options                                                                                             | Recommended and why                                                                  |
| --------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| A. Any change of a compared value retires the BL buttons (like a seal) / B. As today / C. Warn only | A: the approval then always matches what was compared; the fix is one `reseals` bump |

- **Blocks:** a small brief in `exports/screens_ticket.py`, `screens_version.py` and `screens_unit.py` with tests.
- **Source:** brief 1215-1753 (edge review 13, exports).

### 71. Embarques: a ticket with no readable weight erases the old weight at once

`screens_ticket._save_weight` is called with `weight=None` when the ticket's "Peso Neto" cannot be read. It sets
`ticket_kg` to nothing and `ticket_at` to now before the person has typed the weight asked in EM-040. A packing list already
made is marked undone and a BL approval is cleared; the step "ticket" is not done while "Zarpó" is already offered. If the
person never answers, the old weight is lost. Nothing is changed.

| Options                                                                                  | Recommended and why                                                           |
| ---------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| A. Keep the old weight until a weight is typed (hold the file in the step) / B. As today | A: nothing is destroyed before its replacement is known; the same as `checks` |

- **Blocks:** a small brief in `exports/screens_ticket.py` with a test.
- **Source:** brief 1215-1753 (edge review 13, exports).

### 72. Embarques: a stale "Ya la hice en SOL" or "Cambiar peso" on an operation that went to the port

`screens_guide.gross` and `screens_guide.sol` do not refuse a port operation (`load_mode` is not `branch`), as `_guide`
does. After "Cambiar carga" → "Va al puerto", an old EM-024 button "Ya la hice en SOL" sets `guide_done_at` on an operation
that has no guide and writes an audit row; an old "Cambiar peso" opens the full guide questionnaire after the weight. No
test pins this. Also, the seal-differs buttons (`sealticket`, `sealnoted`) stay silent on a second tap by design (pinned by
`test_exports_ticket_chat.py`), unlike the other stale presses, which show the card. Nothing is changed.

| Options                                                                                                 | Recommended and why                                                |
| ------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------ |
| A. Both guide buttons show the card on a port operation, and the seal answers show it too / B. As today | A: no press ends in silence; two small guards and two test changes |

- **Blocks:** a small brief in `exports/screens_guide.py` and `screens_ticket.py`.
- **Source:** brief 1215-1753 (edge review 13, exports).

### 84. Operation: a bot that is running nothing still looks healthy

**Decided 2026-12-20 (owner, question 84): A, built** (R-9.14, D241). The text below is the question as asked.

Today four startup paths leave the web server up with no channel and no background task: no config or secrets file, no
`DATABASE_URL`, a channel problem (D174) and missing SUNAT validation secrets (D124). `/health` answers 200 `ok` in all
four, so the deploy health check passes and keeps the new image, and the uptime check stays green. `/salud` cannot
answer, because no chat channel is mounted. Apart from that, a module periodic task that fails again and again is told
once by BR-O08 and is not listed by `/salud` (R-9.14 names only the restarting tasks).

`/health` would answer (nothing is named in the public body):

| Case                                      | Today  | A            | B      |
| ----------------------------------------- | ------ | ------------ | ------ |
| No config or secrets file (first install) | 200 ok | 200 ok       | 200 ok |
| No `DATABASE_URL`, D174 or D124           | 200 ok | 503 degraded | 200 ok |
| A module periodic task keeps failing      | 200 ok | 200 ok       | 200 ok |

With A, a deploy with that mistake fails the health check and rolls back to the previous image. The first install keeps
answering 200, as `deploy.sh` needs.

`/salud` mock-up (drafts; the task names are invented):

```text
Se reinician sin parar: outbox. Revisa el diario del servidor.
Fallan varias veces seguidas: catalog_sync, sales_summary. Revisa el diario del servidor.
```

Only the lines that apply are sent. With neither: `Ninguna tarea de fondo se reinicia ni falla seguido.` A periodic
task is listed from its third failure in a row, as BR-O08, and leaves the list after one good run.

| Options                                                                                                               | Recommended and why                                                  |
| --------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------- |
| A. 503 for a fail-closed startup, and `/salud` lists failing periodic tasks / B. Only the `/salud` list / C. As today | A: a broken deploy rolls back by itself instead of answering nothing |

- **Blocks:** a small brief in `app.py`, `kernel/daily.py`, `pipeline/commands.py`; R-9.14 and the BR text change.
- **Source:** brief 1219-2300 (from PR #566).

### 75. Gastos: a past ITF start date writes rows over hand-typed ones

In /admin the ITF start date may be the 1st of any month, including a month already past. With such a date the pass
writes ITF rows for those past days beside any ITF rows typed by hand. Current behavior: allowed, it writes rows for
past days next to any typed by hand.

| Options                                                                 | Recommended and why                                                     |
| ----------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| A. Allow any 1st of a month / B. Refuse a date before the current month | B: past months usually have ITF rows typed by hand; refusing avoids two |

- **Blocks:** a small brief in `expenses/settings.py` and `expenses/itf.py` with tests.
- **Source:** R-G41, E-D728; review of the calculated ITF (12-20).
- **Decided (2026-12-20):** B. /admin refuses a start before the first of the current month (Lima).

### 77. Embarques: "Zarpó" accepts a sailing date in the future

**Decided 2026-12-20 (owner, question 77): A, built.** "Zarpó" refuses a sailing date after today (Lima); R-E30.

The person types the sailing date, the vessel and the arrival date (EM-060). A sailing date after today is saved, and the
operation reads as sailed. Nothing is changed.

| Options                                                                                                             | Recommended and why                                                        |
| ------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| A. Refuse a sailing date after today (Lima) and say "La fecha de zarpe no puede ser posterior a hoy." / B. As today | A: "Zarpó" states a fact; a typed future date is most likely a wrong month |

- **Blocks:** a small brief in `exports/screens_close.py` with a test.
- **Source:** brief 1220-0101 (from PR #582).

### 78. Estados de cuenta: the partner's name of a loan is typed

"Préstamo de socio" asks "¿De qué socio?" and the person types the name. The same partner can end up written two ways
in the book.

| Options                                                    | Recommended and why                                               |
| ---------------------------------------------------------- | ----------------------------------------------------------------- |
| A. As today / B. A list of partners in /admin, with "Otro" | A: the name is offered again for a line with the same description |

- **Blocks:** nothing.
- **Source:** E-D739 (R-G45).

### 79. Estados by mail: which mailbox

The BCP mail reaches the company Gmail, which the bot already watches for replies.

| Options                                            | Recommended and why                                  |
| -------------------------------------------------- | ---------------------------------------------------- |
| A. That mailbox / B. Another one, picked in /admin | A: nothing to connect; B needs a second mail watcher |

- **Decided 2026-12-20: A.** Statements come from the company mailbox of `erp.yaml` `mail`, already watched (R-G49).
- **Blocks:** E4e (`plan-erp-bank-mail.md`).
- **Source:** R-G49.

### 80. Estados by mail: a statement already filed

You asked for it in the app, but the bot already has that month.

| Options                                  | Recommended and why                 |
| ---------------------------------------- | ----------------------------------- |
| A. One line: "ya tenía" / B. Say nothing | A: you asked and are waiting for it |

- **Decided 2026-12-20: A.** The owner gets one line saying the month was already filed, and no second copy is
  made (R-G51, R-G52).
- **Blocks:** E4e.
- **Source:** R-G52.

### 81. Estados by mail: the ones already in the mailbox

| Options                                                        | Recommended and why                                   |
| -------------------------------------------------------------- | ----------------------------------------------------- |
| A. Only mail that arrives from now / B. Also search older ones | A: ask the app again for a missing month, two minutes |

- **Decided 2026-12-20: A.** Only mail that arrives after the sender is set is taken; older mail is not searched
  (R-G50, R-G51).
- **Blocks:** E4e.
- **Source:** R-G51.

### 82. Estados de cuenta: a different PDF for a filed month is read, not saved

A month was filed but its movements were never read. Later someone sends a different PDF of the same account and month,
and the bot can read it. Today the bot writes that PDF's movements and totals, but Drive keeps only the first file.

```
Today                                   B
Persona: [PDF]                          Persona: [PDF]
Bot: Ya tenía Estado BCP 03-2026.pdf.   Bot: Ya tenía Estado BCP 03-2026.pdf y este es distinto.
     Ahora leí sus movimientos: 42.          Guardé este como Estado BCP 03-2026 (2).pdf
                                             y leí sus movimientos: 42.
```

| Options                                                                                  | Recommended and why                                      |
| ---------------------------------------------------------------------------------------- | -------------------------------------------------------- |
| A. As today / B. Save the second PDF next to the first / C. Keep the first, read nothing | B: the numbers in the book come from a file you can open |

- **Decided 2026-12-20: B.** Built (R-G56, E-D749).
- **Source:** brief 1220-0257 (from PR #598).

### 83. Estados de cuenta: a statement sent with no step open goes to invoice capture

A PDF reaches the bank only while "Estados de cuenta" waits for it. After leaving, or after the step times out, the
statement is captured as an invoice. Mock-ups: [mockups-bank-any-time.md](mockups-bank-any-time.md).

| Options                                                                                                            | Recommended and why                                                                      |
| ------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------- |
| A. Recognise it and ask first; unanswered goes to capture / B. File it without asking / C. As today: open the step | A: B can file one of your own invoices, which print your account numbers, as a statement |

- **Decided 2026-12-20: A, built (E-D750).** A PDF that reads as a statement is asked about first. No answer in 15
  minutes, a failed check or a restart sends it to capture. Not deployed.
- **Blocks:** nothing.
- **Source:** owner, live turn-on 2026-12-20.

### 85. People: an admin can link their own phone and act as another person

**Decided** 2026-12-20: B (E-D781). Built. It replaces the "who may link" rule of 1b.

Whoever links a phone to a person can then use the bot as that person. Question 1b limited "Vincular Telegram" to
you, the person, or an admin who holds every area the person has. There are two ways around it, both written in the
history but not refused:

- **Telegram:** an admin gives themself the missing areas on "Permisos", or takes the person's areas away, links, and
  gives them back. A person who uses WhatsApp is told afterwards.
- **WhatsApp:** "Vincular WhatsApp" never had the areas rule, so nothing has to be changed first. It works on a person
  who uses Telegram, and that person is **not told**.

Neither way reaches you or the other admins of the host file. It needs someone who already holds "Permisos".

```text
Today (and A): the admin opens Luis's card
Admin: [Vincular WhatsApp]
Bot:   Pide a Luis que envíe este texto al bot desde su WhatsApp. Sirve una vez y vence en 24 h: inv-…
       (the admin sends it from their own second phone)
Bot:   Luis ya puede escribir al bot desde su WhatsApp.
Luis:  (hears nothing)

B: the admin opens Luis's card
       (no "Vincular WhatsApp" or "Vincular Telegram" button; only you, or Luis themself, have it)

C: same buttons as today, and after the link
Luis:  Vincularon un WhatsApp a tu usuario. Si no fuiste tú, avisa al dueño.
You:   Ana vinculó un WhatsApp a Luis.
```

| Options                                                                                                                                                                                           | Recommended and why                                                                                                                      |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| A. As today: the history is the only record / B. Only you, or the person themself, can link a second Telegram or WhatsApp / C. Who links stays; the person and you are told every time, both ways | B: it closes both ways with one rule, whatever areas are moved. The cost is that admins ask you to link; inviting new people is the same |

- **Blocks:** nothing.
- **Source:** brief 1220-1204 (security audit of PR #611).

### 86. Colaborador: three points the partner desk build left open

Found in the follow-up to the partner desk (PR #664). Nothing is built for these; each waits for your answer.

1. **A stale bank, settings or inbox button.** The spec (R-PD3) says a collaborator who presses one gets PD-070 ("Eso lo hace el dueño: ver eso"). Today the front door answers K-005 ("Aquí puedes usar: /colaborador."), the same as for any button they may not use. A is simpler and never shows the collaborator that those areas exist.
2. **Supplier names.** A collaborator sees product costs but not who sells them: they hold no supplier right, so a product's card has no supplier line. Giving them the right would show every supplier's name and contacts.
3. **Reactivating a company.** An owner can deactivate a company but not bring it back; a deactivated company only shows its card with addresses. Reactivating would need a button on that card.

| Options                                                                                                                                                                                    | Recommended and why                                                                                                                                |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1: A. As today (K-005) / B. PD-070 as the spec says. 2: A. No supplier names / B. Names only, no contacts. 3: A. No reactivation (add a new company) / B. A "Reactivar" button on the card | 1: A, change the spec: one answer for every refused button. 2: A, costs are enough to quote. 3: B is small, but A costs nothing until it is needed |

- **Blocks:** nothing.
- **Source:** brief 1221-1325 (partner follow-ups).

### 87. Mailbox filing: a linked bot row is read by the bot as deleted

The mailbox-filing tool links an invoice to a pending bank row by writing the document numbers into column C. When that row belongs to a bot expense, the concept goes from `(14_Grifo Sur) -- FACTURA PENDIENTE` to `(14_Grifo Sur) -- FE07-35196`. A test with the real expense sync (`tests/integration/test_expenses_book_owner.py`) shows the sync does not revert it. It reads the changed concept as the owner's edit: the bot row becomes `gone` (the bot then tells the person who owns that expense that its row was removed), and the sheet row becomes an owner row. Nothing is written back and the sheet keeps the linked concept. The expense itself still says the invoice is missing.

```
Today (and A): the tool links the row; at the next sync
Bot:   El libro ya no tiene la fila de (14_Grifo Sur). (the row is "gone")
       (the expense still says FACTURA PENDIENTE)

B: the tool does not link a row that a bot expense owns
Tool:  skipped: needs human: bot expense row
       (the invoice is filed by the bot's own flow, as today)

C: after the link the bot is told which expense got its invoice
       (the expense becomes invoiced, the row stays present)
```

| Options                                                                                                                                                                                                                               | Recommended and why                                                                                                         |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| A. As today: the row goes `gone` and the sheet row is an owner row / B. The tool skips pending rows that belong to a bot expense / C. The tool also updates the expense (a bigger change, the tool would touch the expenses database) | B: it is small and keeps the book and the expense saying the same thing. C is the right end state but needs its own design. |

- **Blocks:** the live batch of the mailbox filing link, for rows of bot expenses.
- **Source:** brief 1221-2126 (item 6 of the PENDIENTE link follow-ups, PR #677).
