# Roadmap: a captured company receipt opens its expense (E4f)

The owner sees the ERP modules as an extension of the company's own capture flow (2026-12-24). When capture delivers
a factura or boleta whose buyer is the company (`invoices.ruc_adq` = `cfg.owner.ruc`), Gastos opens the expense,
writes the book row, puts the invoice PDF in the order folder and links the bank line that paid it, without
`/gastos`. Capture keeps filing to its own Drive folder and sheet. Nothing in `pipeline/` or `rules/` is edited, and
no foreign key points to a capture table.

The book is the owner's real book. A wrong row or a wrongly linked bank line is the worst outcome; one question too
many is cheap.

Spec: `specs/erp/mvp4a/spec.md`, rules R-G57 to R-G68, decisions E-D838 to E-D860 and texts GA-612 to GA-658.

## Phases

| Phase | Plan                           | What it adds                                                                                                                                                                                                                               | Done when                                                                                                                                                                              |
| ----- | ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1     | `plan-erp-capture-gastos-1.md` | Groundwork, nothing a person sees: the rules, migration `0090`, the tip on rows, the lookup of company receipts, Gastos's own copy of the PDF, the currency read, the pure rules and the store                                             | Merged alone, main is green and no message, row or screen differs                                                                                                                      |
| 2     | `plan-erp-capture-gastos-2.md` | One bank line: exact total, or above it by a tip. New vendor and category asked. No question only under R-G60's conditions. "No es ese pago". A receipt whose statement is not in yet waits for it. "Already in Gastos" reads the book too | The live case (factura FF02-2830, S/ 112.80, line 115.80) is sent again and ends as expense `09_<name>` of 2026/10, with the PDF, the row ending `[+3 DE PROPINA]` and the line linked |
| 3     | `plan-erp-capture-gastos-3.md` | No bank line: a cash button on the waiting texts. The captured PDF goes on an expense that already waits for it, alone when certain, else after one tap                                                                                    | A receipt paid in cash ends with an expense and its PDF, and so does a receipt of a vendor with a waiting expense                                                                      |
| 4     | `plan-erp-capture-gastos-4.md` | Several candidate lines: list them and let the person pick. From phase 3: a payment of another amount or day is picked from that list, and a tip can be set on an expense that already exists                                              | Two equal payments on one day are told apart with one tap                                                                                                                              |
| 5     | `plan-erp-capture-gastos-5.md` | A receipt in dollars paid from a soles account, or the reverse                                                                                                                                                                             | A USD factura paid in soles is linked, and the invoice and payment amounts both show                                                                                                   |
| 6     | `plan-erp-capture-gastos-6.md` | "No es un gasto de la empresa": a button that drops one receipt, remembered per vendor when the owner asks for it                                                                                                                          | A dropped receipt is never asked again                                                                                                                                                 |

Phases 1 to 6 are built (phases 1 to 5 on 2026-12-25, phase 6 on 2026-12-26; phase 4 is PR #741, merged); each
plan's last section says what its finish review changed. Phase 2's
"Done when" waits for its host steps and the owner's photo. Phase 3 is built on its plan's proposed texts and
defaults, which the owner accepted on 2026-12-25 (below); its "Done when" waits for its host steps. Phase 3
replaces the answer to question 8 below: a receipt paid in cash no longer needs `/gastos`, it has a button (R-G62).
Phase 4 is built on its plan's proposed texts and defaults (below): GA-615 is reworded and GA-636 to GA-646 are
new, as is GA-647 from its finish review, and the owner has not read them yet. Its "Done when" is proved by the test suite's worked example until the
live book has two payments that fit one receipt. Phase 5 is built on its plan's proposed texts and defaults
(below): GA-648 to GA-652 are new, and the owner has not read them yet. Its "Done when" is proved by the test
suite's worked example until the owner has a receipt in dollars paid from the soles account, or the reverse.
Its finish review also closed a gap of phase 4: a bank line of 0.00 is no longer listed in "Elegir el pago" or
picked from it (R-G65), because the database refuses a payment of 0 and the opening then failed on every run.
Phase 6 is built on its plan's proposed texts and defaults (below): GA-653 to GA-658 are new, and the owner has not
read them yet. Its "Done when" is proved by the test suite's worked example until the owner is asked about a receipt
that is not an expense. Its finish review keeps a dropped receipt out of its expense's daily search whatever
it was last told (R-G20), and drops a remembered vendor's receipt that is still open when the task decides it.

Still open after phase 6:

- The `/gastos` race of phase 2: an expense written with `/gastos` for the same payment during an opening's Drive
  call is not seen.
- The tip button (R-G66) is offered only by the capture flow. An invoice filed by the daily search (GA-020) or by
  hand on an expense paid above its total gets no "Es propina".
- A payment the bank's unknown-line question is asking about is not in "Elegir el pago" until that question is
  answered (R-G65).
- GA-627 has no "Elegir el pago". When the book row it names is another purchase and the receipt was not paid in
  cash, the expense is written with `/gastos`.
- A sender who loses `gastos` after a list was sent leaves it unanswered: the owner is not told again while the
  lines that fit stay the same.
- Still open from phase 2's finish review: measure the minute task once receipts wait for long (each one reads the
  open lines again under the module's lock, and a receipt told GA-616 reads its PDF copy again). Phase 4 adds no
  read to it.
- A book row typed by hand in the other currency that cites the receipt's number does not count as "already in
  Gastos": the amount cannot be compared, and a number alone may be another vendor's. Its bank line is not listed
  either, so the receipt waits at GA-615 with no further message, as one does whose GA-627 row is its own purchase
  typed by hand. "No es un gasto" closes such a receipt too, though the words do not fit it.
- A receipt whose own currency's statement is not in yet cannot reach "Pagos en otra moneda": the other currency's
  lines are offered only once GA-615 is said.
- A payment the bank's unknown-line question is asking about is not in GA-649 until that question is answered
  "gasto" or "después" (R-G65's limit, more likely here because the bot never holds a line of another currency
  itself).
- A receipt without its PDF copy that an expense paid in the other currency holds is told GA-616, whose only
  button is "No es un gasto": it waits until that expense gets its invoice.
- The owner is not told when another person drops a receipt.
- There is no screen that lists the remembered vendors: "Deshacer" on GA-657 is the only door.
- A receipt told or asked before the deploy has no button, because each text is said once (host step 3 of
  `plan-erp-capture-gastos-6.md` has them told again).
- A "Sí, adjuntarla" that fails on Drive while the receipt is being dropped still says GA-635 after GA-654.
- `/gastos` asks its own short name for a new vendor (GA-028) and saves what is typed with no confirmation: only
  the captured flow repeats a typed name back (`plan-erp-capture-polish.md`). A vendor saved under a wrong name is
  still renamed in the catalog.
- "Abrir libro" opens the book, not the exact row: the text names the row.
- A ticket whose amount in words is on a line that does not start with "SON" gives no currency, and is asked
  about as before. So is one whose text writes a second currency anywhere, such as an exchange rate in dollars.
- A "sí" or "ok" written at GA-659, instead of a tap on "Sí, guardar", is taken as another name and repeated
  back: nothing is saved without the tap, but the name written before is gone (finish review, 2026-12-26).
- A tab pasted into the label GA-662 or GA-663 by an admin passes the edit check and is refused when the link
  is built, so the closing messages wait, reported as degraded, until the label is fixed. The fix belongs in
  `kernel/text_check.check_edit` (security review, 2026-12-26, Low).

## Decisions taken (phase 1 writes them into the spec)

1. An expenses periodic task asks a read-only kernel lookup for the company's delivered receipts. They are chosen by
   the buyer's RUC, never by a flow name.
2. Each receipt is handled once, in `expenses_captured`, keyed by capture's invoice id. Receipts that arrived before
   the task first ran are never taken. One document delivered as two invoices is handled once.
3. The expense takes the month of its payment date. R-G8 is unchanged for `/gastos`.
4. A confirmed tip is kept with the expense (its own table, so a rolled-back image still reads expenses), ends the
   row's concept and is not "pagado de más".
5. The document is written as every Gastos document is, `FF02-2830`, without leading zeros.
6. Capture stores no currency. Gastos reads it from the receipt's PDF. Unknown means every account is looked at, a
   person confirms, and the expense takes the line's currency. It is never assumed to be soles.
7. A receipt is left alone when it has a claim of its own (every state, a refused one too: a refusal files
   nothing), when another receipt's claim holds its document (every state but `rejected`), when an expense or a book
   row already has it, or while an expense of its vendor waits for an invoice.
8. Gastos keeps its own copy of the PDF from the moment it takes the receipt until it is done, because capture's copy
   lasts 30 days. `invoice forget` and `reset` remove it.
9. The receipt's sender is asked and told when they hold `gastos`, else the owner. One open question per person.
10. These expenses do not ask the container question in this phase.

## Questions the owner answered

The owner answered all twelve on 2026-12-24, each as the default written below. Phases 1 and 2 build these
defaults. The Spanish texts GA-612 to GA-627 were read and accepted the same day.

1. **Open with no question?** Default yes, only when all of this holds: the vendor is in the catalog (a supplier or
   vendor, not hidden) and its last category still listed; the currency was read from the PDF; exactly one outgoing
   line has the exact total within 3 days; that line is unanswered or answered "Es un gasto"; no other waiting
   receipt fits it; the statements are in, for every account of that currency, of each month those 3 days before
   and after touch (a receipt of the 29th to the 31st also waits for the next month's statement, one of the 1st to
   the 3rd also needs the month before). The risk that stays: a receipt really paid in cash, whose
   amount equals an unrelated unlinked payment, or a second equal receipt that arrives after the first was opened, links
   the wrong line. The bot cannot undo an expense that has a payment; it is fixed by hand. GA-617 names the payment so
   that it is seen. Answering "no" means every receipt takes one tap.
2. **An expense of the vendor already waits for its invoice.** Default: no second one is opened. With nothing paid on
   it, this stops every receipt of that vendor; with about the receipt's total paid, only receipts of that amount. The
   bot says which expense once and waits.
3. **A receipt someone claimed for reimbursement** is left to the claim. Its own claim counts in every state: a
   claim you refused, or whose expense was annulled, does not send the receipt to Gastos by another door (use
   `/gastos` if it is a company expense after all). The same document claimed from another photo counts in every
   state but `rejected`. A claim made after Gastos took the receipt does not stop Gastos; approving it is then
   refused as already filed.
4. **Tip.** Default: accepted up to 15% above the total (setting `tip_limit_percent`).
5. **A question that is ignored** is not repeated, and it holds back that person's later receipt questions until it is
   answered, refused with "No es ese pago", or the receipt reaches Gastos another way. "Después" does not release it.
   The monthly check still lists the unlinked bank line.
6. **The number's form.** The approved label showed `FF02-00002830`. The bot writes every number without the zeros and
   its duplicate checks depend on it. Zeros in the book would be a separate change that rewrites every row the bot
   wrote. Default: no.
7. **Container.** Captured expenses do not ask it. The expense card cannot set it later; only Resultados → container
   costs can, by the owner. Default: no question.
8. **Cash, or no bank payment.** The bot says once that it waits for the statement, then once that it finds no payment.
   The receipt and its PDF copy wait with no time limit; it needs `/gastos`. An account whose first statement is of a
   later month keeps the receipt at the first notice. Default: accept.
9. **Same number, other vendor.** A book row carries no RUC. A row with the same number and about the same amount from
   another vendor makes the receipt count as already there, with no message. Default: accept.
10. **A PDF with no readable currency** (a scanned one, or none kept) is always asked, never opened alone. Default: yes.
11. **When a statement arrives** the unknown-line question may be asked about the payment before the receipt's
    question. Answer "Es un gasto" and the receipt question follows. Default: keep that order.
12. **The payment is already in the book, typed by hand.** A row of that amount near the receipt's date, written by
    hand and not citing the receipt, takes the bank line, so the bot finds no payment. Default: it says so (GA-627,
    naming the row) and does not tell the person to use `/gastos`, which would write the payment twice. It does not
    attach the receipt to that row: a hand row has no expense folder.

### Phase 3 (2026-12-25)

The owner read the texts GA-615, GA-623, GA-627 and GA-628 to GA-635 and accepted them as built ("Yes"). For the
plan's eight questions (`plan-erp-capture-gastos-3.md`, "Questions for the owner") the owner asked for the
recommended answer to be taken for each, so every default stands:

1. The cash button is on the first notice too (GA-623), before the statement arrives.
2. A cash payment is the receipt's total on the receipt's date; a cash tip is not written.
3. After "No es ese pago", GA-615 with the cash button follows once the statements are in.
4. "Sí, adjuntarla" on an expense paid above the total files the invoice; the difference shows as paid over and is
   not written as a tip.
5. Cash only: there is no "which account paid" answer (E-D851).
6. GA-627 names a book row and GA-616 an expense number to a sender who holds `gastos`, also when another person
   wrote them. GA-631 goes to the sender only when they created the expense, else to the owner (R-G23).
7. Told (E-D849): a receipt is asked, never opened alone, while the book has a row that could be its payment.
8. Told: GA-615 no longer sends a cash receipt to `/gastos`.

### Phase 4 (2026-12-25)

For the plan's ten questions (`plan-erp-capture-gastos-4.md`, "Questions for the owner") the owner asked for the
recommended answer to be taken, so every default is built. The owner may still overrule any of them, and any of
the texts GA-615 and GA-636 to GA-646, which were built as the plan proposed them.

1. The list of lines that fit takes no question slot: it can arrive while another receipt's question is open, as
   the cash button and GA-631 do.
2. "Ninguno de esos" refuses every line shown, for that receipt, for good, as "No es ese pago" does.
3. "Elegir el pago" looks at open lines up to 31 days before or after the receipt's date, of any amount.
4. A pick by hand of a line that does not fit is confirmed with one more tap (GA-642).
5. A payment by hand below the total opens the expense as paid in part; nothing more is asked.
6. The tip button has no percent limit: the text names the amount and the person decides.
7. "Elegir el pago" is on GA-615 only, not on GA-623 or GA-627.
8. Told: with several lines that fit, a cash button of an older message no longer answers; "Ninguno de esos" leads
   to GA-615 and its cash button once the statements are in, as "No es ese pago" does.
9. A payment the bank question is asking about is not in "Elegir el pago" until that question is answered: the
   other way two questions could write one line.
10. Told: GA-627 has no "Elegir el pago". When the row it names is another purchase and the receipt was not paid in
    cash, the expense is written with `/gastos`.
11. From the finish review, not asked before (E-D858): "Elegir el pago" shows every unregistered payment of the
    bank, so only an admin gets it. A person who holds `gastos` and is not an admin is told GA-647, the same text
    with the cash button alone, and still gets the list of the payments that fit their own receipt. Default: admins
    only, as the bank's own questions are (R-G44). What it costs: when such a person's receipt was paid with
    another amount or on another day, nobody gets a button for it, the owner included, and the expense is written
    with `/gastos`. Say so to open it to everyone who holds `gastos`.

### Phase 5 (2026-12-25)

For the plan's ten questions (`plan-erp-capture-gastos-5.md`, "Questions for the owner") the owner asked for the
recommended answer to be taken, so every default is built. The owner may still overrule any of them, and any of
the texts GA-648 to GA-652, which were built as the plan proposed them.

1. The bot never proposes a payment in another currency: it has no rate for the payment's day, and the bank's rate
   is not SUNAT's. The person picks it.
2. The door is a row "Pagos en otra moneda" on the first page of "Elegir el pago" and on GA-641. GA-615 is not
   reworded.
3. That list shows the nearest day first, up to 31 days before or after the receipt.
4. Every pick is confirmed with a text that names both amounts and the rate they imply (GA-651). There is no limit
   on the rate: the person reads it.
5. The book row is the payment, in its own currency's column, with the usual concept. The invoice's amount in the
   other currency is not written in the book; the card and the closing text show it.
6. No tip across currencies: "Es propina" is not offered, because what was paid above the invoice is not known.
7. An expense that waits for its invoice and was paid only in the other currency holds the receipt and is asked
   with GA-631, never filed alone, when it was paid within 31 days of the receipt's date and no other receipt holds
   it. What it costs: such an expense holds every receipt of that vendor in the other currency and of those days
   until the question is answered ("No, es otro gasto" frees it), one question for each such expense; a receipt
   that would have opened alone from its own currency's statement is asked first; and a receipt without its PDF
   copy is told GA-616 and waits, with no button.
8. Admins only, as "Elegir el pago" is (phase 4, question 11).
9. Told: the closing text of such an expense is GA-652, GA-617 with the invoice's total added.
10. Told: a row typed by hand in the other currency that cites the receipt's number does not close the receipt. It
    stays at GA-615 until phase 6.

### Phase 6 (2026-12-26)

For the plan's ten questions (`plan-erp-capture-gastos-6.md`, "Questions for the owner") the owner asked for the
recommended answer to be taken, so every default is built. The owner may still overrule any of them, and any of
the texts GA-653 to GA-658, which were built as the plan proposed them.

1. The button says "No es un gasto": the longer "No es un gasto de la empresa" does not fit a button, and the answer
   says the whole sentence.
2. It is the last button on every message about a receipt that has no expense yet. On the first question (GA-612,
   GA-613) it takes the place of "Después", which stays on the category and name questions.
3. The receipt's sender may tap while they hold `gastos`, and an admin. The owner is not told when another person
   drops a receipt; the receipt's row keeps who did.
4. No confirmation: one tap drops the receipt, and a mistake is fixed with `/gastos`.
5. For good: a dropped receipt is not asked about again, also when the same document is sent again. A bank payment
   that fit it is free again.
6. Only an admin is offered "Ninguno es un gasto", on the answer to their own drop. It also drops that vendor's
   waiting receipts, and later ones are taken with no message. What it costs: a real expense of that vendor is then
   never proposed, and one written by hand gets its invoice only through the daily search (R-G20).
7. "Deshacer" takes the vendor back for the receipts that arrive later; the ones already dropped stay dropped. There
   is no list of remembered vendors.
8. Told: the vendor is remembered by its RUC. Its catalog entry and `/gastos` work as before.
9. Told: what stays open after this last phase is in "Still open after phase 6" above.
10. Told: the receipts that wait at the deploy were told before the button existed. Host step 3 of the plan counts
    them and, with the owner's GO, has them told again.

## After the first live run (2026-12-26)

On 2026-12-26 the owner sent one real receipt through the whole flow (capture #110, a restaurant factura paid by
card with a tip) and it ended well. The run showed five things to fix, and the owner took all five.
`plan-erp-capture-polish.md` builds the four that are code; the fifth is its host step 3. It is built (2026-12-26),
and its last section says what its finish review changed.

1. A typed vendor name was saved at once. It is now repeated back (GA-659) and saved by "Sí, guardar" (R-G60).
2. The receipt's currency was not read from a ticket. A second, narrow reading of the kept PDF now gives it (R-G58).
3. The category question named no receipt. It is now GA-661, with the receipt's kind, number and issuer (R-G60).
4. The closing message showed two raw addresses. GA-617, GA-618 and GA-652 now carry two links, "Abrir carpeta"
   and "Abrir libro" (R-G60, R-G67).
5. The test category "PRUEBA" is first in the live list: the plan's host step 3 hides it, with the owner's GO.

For the plan's seven questions ("Questions for the owner") the owner's word of 2026-12-25 stands: the recommended
answer is taken, so every default is built. The owner may still overrule any of them, and any of the texts GA-659
to GA-663, which were built as the plan proposed them.

1. Only a typed name is confirmed. "Usar ese nombre" saves at once: the button is under the name it saves.
2. The name is changed by writing another one. There is no "Cambiar" button.
3. GA-659 and GA-661 are as the plan wrote them.
4. "Abrir libro" opens the book, and the text names the row. A link to the row itself is left out.
5. The currency is also read from the amount in words, only when the PDF's text holds both RUCs, the number and
   the total and names one currency.
6. Told: `/gastos` still saves a typed short name with no confirmation.
7. Told: the learned link of an issuer becomes a file in the ops repo only when it is approved, which takes a
   second receipt of that issuer with another number. Live cannot open that file yet: its `config.yaml` has no
   `gaps` section, and turning it on needs the GitHub App of D45, which only the owner can create (the plan's host
   step 6).

What is left is in the plan's "After merge (host steps)": the deploy, the undo of run #110 and the owner's photo,
sent again.

## After the first live run, part 2 (2026-12-26)

The first polish went live (PR #745) and its proof passed the same day (capture #111, expense G-2026-10-08). The
owner then raised four points. `plan-erp-capture-polish-2.md` builds two of them (2026-12-26), sets one right with a
host step and leaves one as it is. It is built and reviewed (2026-12-26); only its host steps are left.

1. **Built: a folder may say what was bought (R-G9, R-G27).** A category may have a folder label in
   `expenses.folder_labels`, and its folders are then `<NN>_<label>_<short name>`. Live gets one, the food category
   as "Comida" (host step 4).
2. **Built: a book row goes where its date belongs (R-G15, E-D862).** The bot inserts its row right above the first
   dated row that follows the last row dated on or before it, in one request, and renumbers the stored rows under
   it. A row later than the whole book is written at the end, as before.
3. **Host step: the number.** The proof got 08 and left 07 unused. Host step 6 undoes the proof and sets the
   month's counter back, so the receipt comes back as 07.
4. **Left as it is: "Abrir libro" opens the book, not the row.** The link needs the tab's numeric id, asked of
   Google inside the closing message's transaction. The owner said a limit is fine. The text still names the row.

Also left out: a screen to edit a category's folder label (the operator sets it in the config); code to move the
rows the bot wrote before (host step 5 puts them in date order once); moving a row whose date is corrected later
(it stays where it is, R-G16).

For the plan's seven questions ("Questions for the owner") the owner's word of 2026-12-25 stands: the recommended
answer is taken, so every default is built. The owner may still overrule any of them.

1. Only the folders of a category with a label get a word first. Live starts with one, "Comida".
2. Folders that exist keep their names.
3. Every row the bot writes goes by date (expenses, fees, ITF, movements, money in), not only an expense's.
4. The place is above the first dated row that comes after the last row dated on or before the new one. A row
   dated before the whole book, or after all of it, goes to the end.
5. The 15 rows the bot wrote out of order (838 to 852) are put in date order once, by hand, with the owner's GO
   (host step 5).
6. Told: "Abrir libro" still opens the book and not the row.
7. Told: the receipt comes back as number 07.

The finish review (2026-12-26) changed one thing and left three known limits:

- Changed: the Sheets adapter finds a tab by its title ignoring case in every request that needs the tab's id
  (the insert, growing a full tab, hiding a row, exporting a tab), as the reads and writes do. Asked by its exact
  title, a tab renamed only in case would have refused every insert and stopped the rows after it.
- A "Fila N" button (GA-022) keeps the row number it was sent with. After a bot row is inserted above, a press
  says the row is gone (GA-021) though it is in the book, or, of two equal rows, rewrites the twin. Nothing wrong
  is written. Marked `shortcut:` in `after.py`.
- The mail filing's undo (`mailbox_filing_log`) keeps its own row numbers, so after an insert above a filed row
  it skips that row as edited. The log is empty on live.
- The whole tab is read to place each row, with no cap on its size, as the append read it before.

What is left is in the plan's "After merge (host steps)": the deploy, the rehearsal of the insert on a copy of the
book, the label, the 15 rows, the undo of run #111 and the owner's photo, sent again.

## After the second polish (2026-12-26)

The second polish went live (PR #746) and its proof passed the same day (capture #112, folder
`07_Comida_<vendor>`). The owner then asked (2026-12-26): "we should have a min structure of folders as the others
with a folder in this case called Comprobantes and request that in the chat. Is not mandatory and must not block the
flow. If its available it's fine. Otherwise can be uploaded later, make sure to send reminders about that to upload
that." `plan-erp-capture-proof.md` builds it (R-G69, E-D863). It is built (2026-12-27); only its host steps are
left.

1. **Built: every expense folder has `Comprobantes` (R-G10).** The subfolder is made with the folder, for every
   expense, captured or typed, paid or not. `Guias` and `Cotizaciones` are still made at their first file.
2. **Built: the proof is an expected document (R-G11, R-G69).** An expense opened from a capture and paid from a
   bank account expects its payment proof. It is then a missing document of the expense, "constancia de pago": on
   the card, in "Pendientes", in the summary's count and in the daily reminder. Nothing new is stored: no
   migration, no config key, no job.
3. **Built: the chat asks with a button (GA-664, "Enviar constancia").** It follows the closing message (GA-617,
   GA-618 or GA-652) and comes before the tip's offer. It opens no question, so a photo sent next is still read
   as a receipt. A tap asks for the file and saves it as `Comprobantes/Pago_<pp>.<ext>`; a tap on a proof already
   filed or dropped answers as an old button.
4. **Built: not mandatory, and later.** The expense, its book row and its bank link are complete before the text
   is sent. "Adjuntar", then "Constancia de pago", files the proof at any time.

Left out: a receipt that joins an expense already waiting (R-G63) is not asked; expenses typed by hand expect no
proof by themselves; expenses opened before this plan (capture #112's among them) expect none, and their proof goes
in with "Adjuntar"; the proof is not tied to the payment row and is not read. "Registrar pago" is not the way to send
it: it adds a second payment.

For the plan's four questions ("Questions for the owner") the owner's word of 2026-12-25 stands: the owner asked for
the recommended answer, so every default is built. The owner may still overrule any of them.

1. The text and the button: owner asked for the recommended answer. GA-664 as the plan words it, with "Enviar
   constancia".
2. Cash: owner asked for the recommended answer. A receipt paid in cash is not asked and not reminded.
3. How the reminder looks: owner asked for the recommended answer. A host step switches the notice of pending
   documents from the daily summary to its own daily message (GA-018), which names each expense and what it lacks.
   That also changes how a missing invoice or guía is reminded.
4. How a reminder ends without a proof: owner asked for the recommended answer. "Ya no falta" on the expense's
   card, then "Constancia de pago". No reminder ends by itself; GA-018 lists the ten oldest expenses and then "y
   {n} más".

The finish review (2026-12-27) changed one thing outside the plan's steps. The inbox's "Vincular" read the 200 oldest
pending expenses and then kept those without invoice; expenses waiting only for a proof could fill those 200 and hide
a newer one that awaits its invoice. It now reads every open expense. The review also made the warning of a
`Comprobantes` subfolder not made name its failure. Not changed: an XML sent as the proof is filed as it is (the
plan's "Left out").

What is left is in the plan's "After merge (host steps)": the deploy, the notice's setting, the live proof with the
next receipt paid from the bank, and the voucher of capture #112's expense.

## After phase 2 merges (host steps)

The session operator runs these with the owner's GO. They are in the phase 2 plan. Phase 1 needs no host step of its
own: deploying it runs `0090`, which only adds tables, so a rolled-back image still works. Phases 3 to 6 each
have their own in their plan's "After merge (host steps)", to run after these.
