# Reimbursements: a person sends a receipt, the admin approves and pays it back

Adds to `specs/erp/mvp0` and `specs/erp/mvp4a`. The module is still `receipts` and the area still `recibos`.

## 1. Owner's decisions

2026-12-07: the company's RUC as buyer; none of the owner's personal or work flows; a person sees and corrects only
their own; everything free, with no server access.

2026-12-08: a receipt is a claim the admin approves. Approved, it is a normal expense (R-G8 to R-G10) marked "por
reembolsar"; the book row comes only with the transfer proof (R-G15). This replaces the per-person folder and the
"Recibos" tab.

## 2. Requirements

| ID    | Requirement                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ----- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-U1  | A new business area `recibos` ("Recibos"). It is given at an invite, at the approval of a request to join, or from "Permisos", and removed from "Permisos". A cover never passes it on. It is not capture's "Facturas", which stays ungrantable (R-K11).                                                                                                                                                                        |
| R-U2  | The module `receipts` needs `expenses`. Without it, or while `receipts` is off, a receipt user is answered K-019 and nothing is stored as a receipt. It has no setting of its own.                                                                                                                                                                                                                                              |
| R-U3  | A database person who holds `recibos` reaches capture with: a photo or document; a press of a capture button; the commands `/estado`, `/pendientes`, `/cancelar`, `/reprocesar`; and a text that is not a command and not a document key. Anything else is answered K-018 (K-005 when they also have another module's commands). A text that capture stores and answers with nothing gets that same answer once a day (E-D504). |
| R-U4  | Capture reads their document with exactly one flow: tipos 01 and 03, no fetchers, no required documents, no mail, no paid service. Only the company's RUC (`owner.ruc`) routes to it; another buyer is refused, never asked about.                                                                                                                                                                                              |
| R-U5  | Withdrawn (2026-12-08): no per-person folder and no "Recibos" tab.                                                                                                                                                                                                                                                                                                                                                              |
| R-U6  | A person sees only their own receipts, in `/reembolsos` and in capture's commands. The owner and config admins see all.                                                                                                                                                                                                                                                                                                         |
| R-U7  | Removing `recibos` stops new receipts at once. Claims already sent stay with the admin. The sender is still told their outcome (E-D503).                                                                                                                                                                                                                                                                                        |
| R-U8  | A receipt user's welcome and help are K-018; their Telegram Menú lists `/reembolsos`, its guide `/guia_recibos` (R-K41), then capture's `/estado`, `/cancelar`, `/reprocesar`, `/pendientes`, in that order.                                                                                                                                                                                                                    |
| R-U9  | When capture has read and checked the document it files nothing. The bot keeps the file and the reading as a claim, closes capture's invoice and asks RC-003 "¿La pagaste tú?" with two buttons.                                                                                                                                                                                                                                |
| R-U10 | After the answer the bot asks RC-006 "¿Para qué fue?". One typed line, required, at most 200 characters. The buttons keep working if the person did not answer in time, and `/reembolsos` offers them again. Nothing reaches the admin before the line is in.                                                                                                                                                                   |
| R-U11 | The owner and config admins get the file, then a card with who, vendor, document, total and reason, with [Aprobar] [Rechazar].                                                                                                                                                                                                                                                                                                  |
| R-U12 | Before approval nothing is numbered, filed in the company's folders or written in a book.                                                                                                                                                                                                                                                                                                                                       |
| R-U13 | [Aprobar] asks the expense category; with none to offer it answers RC-042 and the claim stays pending. The claim then becomes an expense (R-G8 to R-G10) of the vendor with the document's RUC, added to the catalog when it is new, with the file as its invoice and no payment. The claim is marked "por reembolsar" to the sender, and the expense's history says so. The sender is told.                                    |
| R-U14 | [Rechazar] asks for a short reason, which may be skipped. Nothing is filed. The sender is told, with the reason, and may send the document again.                                                                                                                                                                                                                                                                               |
| R-U15 | "Por reembolsar": `/reembolsos` lists, for the owner and config admins, the claims waiting for approval and those waiting for repayment, and the morning summary counts both. The admin repays from the expense's "Registrar pago" (R-G14) with the transfer proof, saved in `Comprobantes/`, and only then the book row.                                                                                                       |
| R-U16 | Once the payments of the expense reach its invoice total the claim is closed and the sender is told. If the expense is annulled instead, the claim is rejected and the sender is told.                                                                                                                                                                                                                                          |
| R-U17 | A document another claim holds, or that another person's capture invoice holds, is flagged on the card. A document already approved, or already on an expense of that vendor, cannot be approved.                                                                                                                                                                                                                               |
| R-U18 | "No la pagué yo": the same two questions and the same card, marked as not paid by the sender. Approved, it is an ordinary expense with no repayment mark, paid by the company as any other.                                                                                                                                                                                                                                     |
| R-U19 | Every message goes through the outbox. Outside WhatsApp's 24-hour window it waits, free, for the person's next message; no paid template is used for a file.                                                                                                                                                                                                                                                                    |
| R-U20 | The kept file is deleted 30 days after the claim is rejected or closed.                                                                                                                                                                                                                                                                                                                                                         |

## 3. Texts

K-018 and K-019 are the kernel's. The `RC-` texts are the module's and are edited in `/admin` "Textos".

| ID     | Text                                                                                                                         |
| ------ | ---------------------------------------------------------------------------------------------------------------------------- |
| K-018  | Envíame la foto o el PDF de tu comprobante a nombre de la empresa.                                                           |
| K-019  | Los recibos todavía no están listos. Avísale a quien te invitó.                                                              |
| RC-003 | {documento} de {proveedor} por {total}. ¿La pagaste tú?                                                                      |
| RC-004 | Sí, la pagué                                                                                                                 |
| RC-005 | No la pagué yo                                                                                                               |
| RC-006 | ¿Para qué fue? Escríbelo en una línea.                                                                                       |
| RC-007 | Enviado para aprobación. Te aviso cuando lo revisen.                                                                         |
| RC-008 | Eso ya está resuelto.                                                                                                        |
| RC-009 | {persona} pide reembolso\n{documento} de {proveedor}\nTotal: {total}\nPara: {motivo}{aviso}                                  |
| RC-010 | {persona} envía un comprobante que no pagó\n{documento} de {proveedor}\nTotal: {total}\nPara: {motivo}{aviso}                |
| RC-011 | Ojo: ya lo envió {persona}.                                                                                                  |
| RC-012 | Ojo: este documento ya está registrado.                                                                                      |
| RC-013 | Aprobar                                                                                                                      |
| RC-014 | Rechazar                                                                                                                     |
| RC-015 | ¿En qué categoría va el gasto?                                                                                               |
| RC-016 | No se puede aprobar: ese documento ya está registrado.                                                                       |
| RC-017 | Aprobado: {gasto}. Por reembolsar a {persona}.                                                                               |
| RC-018 | Aprobado: {gasto}.                                                                                                           |
| RC-019 | Aprobaron {documento}. Queda pendiente tu reembolso de {total}.                                                              |
| RC-020 | Aprobaron {documento}.                                                                                                       |
| RC-021 | ¿Por qué lo rechazas? Escríbelo en una línea.                                                                                |
| RC-022 | Sin motivo                                                                                                                   |
| RC-023 | Rechazaron {documento}.{motivo}                                                                                              |
| RC-024 | Rechazado.                                                                                                                   |
| RC-025 | Te reembolsaron {total} por {documento}.                                                                                     |
| RC-026 | No hay comprobantes pendientes.                                                                                              |
| RC-027 | Tus comprobantes pendientes:                                                                                                 |
| RC-028 | Comprobantes por aprobar y por reembolsar:                                                                                   |
| RC-029 | Por reembolsar: {n}                                                                                                          |
| RC-030 | Comprobantes por aprobar: {n}                                                                                                |
| RC-031 | No se pudo guardar en la carpeta. Inténtalo en un momento.                                                                   |
| RC-032 | {persona}: {documento} de {proveedor}, {total}. Para: {motivo}\nPaga desde el gasto, con el comprobante de la transferencia. |
| RC-033 | Falta tu respuesta                                                                                                           |
| RC-034 | En revisión                                                                                                                  |
| RC-035 | Por reembolsar                                                                                                               |
| RC-036 | Comprobantes por reembolsar                                                                                                  |
| RC-037 | Por aprobar                                                                                                                  |
| RC-038 | Registrar pago                                                                                                               |
| RC-039 | Más categorías                                                                                                               |
| RC-040 | Ojo: quien lo envió escribió datos a mano. Compáralos con el archivo.                                                        |
| RC-041 | Ojo: SUNAT no confirmó este documento.                                                                                       |
| RC-042 | Aún no hay categorías. Crea una en Catálogo → Categorías y vuelve a tocar «Aprobar». El comprobante sigue por aprobar.       |

Capture's own replies (`BR-`) are not editable in `/admin`, as for everyone.

## 4. Decisions

| ID     | Decision                                                                                                                                                                                                                                                                                                                                                                                          |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| E-D240 | Capture is not edited. For a receipt user's messages and jobs it runs with a copy of the configuration in which that person exists and has only the R-U4 flow. `pipeline/` and `rules/` stay untouched.                                                                                                                                                                                           |
| E-D241 | `recibos` is an area, so invite, approval and "Permisos" work unchanged and a person can be receipts only. An invite link may carry it, like the other business areas (R-K22).                                                                                                                                                                                                                    |
| E-D242 | Withdrawn with R-U5.                                                                                                                                                                                                                                                                                                                                                                              |
| E-D490 | The reading is capture's own. The wiring takes over at capture's filing step: it copies the file, records the claim and closes capture's invoice as done, in one transaction. The flow has no destinations.                                                                                                                                                                                       |
| E-D491 | Only the owner and config admins approve, because a database admin does not hold `recibos`.                                                                                                                                                                                                                                                                                                       |
| E-D492 | Repaying is the expense's own "Registrar pago". The module only watches the expense's payments, so the proof, the account and the book row have one path.                                                                                                                                                                                                                                         |
| E-D493 | The admin picks the category at approval. The R-W6 container question is not asked; the expense's card sets it.                                                                                                                                                                                                                                                                                   |
| E-D494 | The invoice file keeps its own extension, so a photo is saved as `Factura_<serie-número>.jpg` (R-G10 names the PDF case).                                                                                                                                                                                                                                                                         |
| E-D495 | On rejection capture's invoice is cancelled, so the same person can send the document again.                                                                                                                                                                                                                                                                                                      |
| E-D496 | The morning summary's two counts go out with `gastos`'s lines, to the owner and config admins only. `recibos` is not a summary area, so a sender gets no summary and keeps capture's `/pendientes`.                                                                                                                                                                                               |
| E-D497 | The file and the card are two messages on both channels: a WhatsApp document carries no buttons.                                                                                                                                                                                                                                                                                                  |
| E-D499 | The expense's month, and so its folder, is the month of approval (R-G8), not the document's date.                                                                                                                                                                                                                                                                                                 |
| E-D500 | A sender is asked about one claim at a time: the next RC-003 goes out when the one before is submitted, or after the focus timeout.                                                                                                                                                                                                                                                               |
| E-D501 | The card also flags a type, issuer, number or total the sender typed (RC-040), and a document SUNAT was asked about and did not confirm (RC-041). It warns and does not block: the admin has the file.                                                                                                                                                                                            |
| E-D502 | A sender who no longer holds `recibos` is not asked RC-003 (they could not answer: K-002). The claim waits in `asking`, unseen by admins (they decide only sent claims), until the area is granted again and the question goes out. The spec was silent; decided 2026-12-09.                                                                                                                      |
| E-D503 | A person who lost `recibos` but is still with the bot is told the outcome of a claim they sent: RC-019, RC-020, RC-023 and RC-025 pass the area check of E-D277. A person removed from the bot gets nothing. Decided 2026-12-14 (coordinator; the owner may overrule).                                                                                                                            |
| E-D504 | A receipt user's plain text that nothing in capture takes (no question, correction or command) is answered as `/ayuda`: K-018, or K-005 with another area's commands. At most once a day in the owner's zone; the same answer given that day to `/ayuda` or in the welcome counts. The owner chose it on 2026-12-14. A reason typed after the "¿Para qué fue?" question timed out is such a text. |

## 5. Known limits

- A claim whose sender lost `recibos` stays `asking` and invisible to admins; for a removed person it stays for good, and capture's invoice is not cancelled (E-D502). Letting admins see and decide `asking` claims is an owner decision.
- If `recibos` is removed after RC-003 was queued but before it was sent, the outbox drops it (E-D277) with the claim already marked asked, so a re-grant does not ask again; the sender finds it under /reembolsos.
- The same person sending the same document twice is stopped by capture's own duplicate answer; the admin is not told.
- A document the owner captured is only flagged on the card, never blocked.
- An approved, unpaid reimbursement shows in the monthly check as an expense with no payment (R-G19).
- A repayment smaller than the invoice total leaves the claim open.
- A person who corrects the buyer, or answers capture's doubtful-buyer question, can send a document whose paper shows
  another buyer. The admin sees the file before approving.
- A sender is not shown the transfer proof.
- A person who also has a module with file steps loses a photo sent while one of those steps is open.
- `/reprocesar` on several failed receipts is not counted against the per-sender queue limit.
- A sender may have any number of open claims; `/reembolsos` shows the oldest ten.
- A claim the sender never answers keeps its file. A photo capture was still reading when `recibos` was removed
  still becomes one.
- A vendor SUNAT does not know is added by name only, again at each approval, so the "already on an expense" check
  cannot match it.
