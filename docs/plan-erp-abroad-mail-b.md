# Plan: a receipt from abroad registers by itself (phase B)

Brief `1231-1936-expenses-1231-1935`, phase B. Phase A (#925, merged) gives the card button and the first "Sí". This
phase makes every later receipt from the same address automatic, as the owner asked ("I want to do in automatic"). It
replaces the plan's earlier step 7 ("nothing registers with no tap"), which was the brief's first text.

Lane-recon's points, all taken: the first "Sí" lists the address (the owner does nothing more); the Anthropic receipt
may be registered with phase A before phase B exists, so phase B picks the address up from the mail already linked to
that expense; the statement's line links with no second row; own decision next to E-D893; full-tier review with the
security auditor, because it files with no tap. The live proof of phase A is `inbox_mail` id 7, and January's mail
proves phase B. No deploy here.

## Security rules, written first

- The sender is trusted only when the mailbox VERIFIES it (DMARC or DKIM pass) AND its address is listed on that vendor.
  An unproven or unlisted sender only ever asks (phase A's button or GA-744).
- File text, file names and the subject are hostile data: they are read only by the reader, shown escaped, and never
  decide who the seller is, which account or category is used, or which address is listed.
- "Could not read all of it" means ask: any of number, amount paid, currency, date missing or in doubt goes to the
  question, never a guess.
- The address is listed only by an admin's "Sí" (the first time) or by the admin's Catálogo control; an automatic
  registration never lists or widens anything. A vendor has at most the 9 addresses of E-D890.
- Automatic registration needs ALL of: verified and listed sender; paid receipt (R-G80's choice); a number not yet
  registered for that vendor; the currency of the last receipt; an amount within the limit of the last one (decision
  below); the vendor's last account and category still valid; expenses on and `mail_invoices` on.
- One failure never blocks others: each mail is decided alone, inside its own transaction; an error on one mail leaves it
  listed and asks, and the scan goes on to the next.
- Drive or mailbox failing midway (file fetch, filing, link): nothing half-done. The expense, the link and the listed-mail
  state are written in one transaction after the bytes are read and the digest checked; a filing that fails after the
  save is retried by the existing filing queue, not by a second expense.
- Idempotent: the same mail seen twice, or the same number from two mails, saves one expense (the number check and a
  unique key on mail entry id).

## Decisions to settle at step 1

- **Limit "near the last one".** Proposal: within 20 % of the last automatic or confirmed amount, same currency. A
  subscription changes little; a larger step asks with GA-744. Written in the spec as a config value, not a constant.
- **Where the last account and category live.** The vendor's last expense (by date) from a mail or any source; read from
  it, never stored twice. No last expense means ask.
- **The statement's line and the book day.** The bank charges 1 to 3 days after the receipt. The row is booked on the
  receipt's paid date and marked "waiting for the bank". When a statement line has the same amount and currency, on the
  same account, 0 to 4 days after, and exactly one such row and one such line exist (R-G44's own rule), it links with no
  question and the row's day becomes the bank's day. Two candidates or none: the existing difference question, as today.
  No second row, no manual step. Step 1 checks this against the reconciliation code and changes the window if it finds a
  reason.
- **Picking up the address from phase A.** At the first "Sí" the address is listed in the same transaction. For a mail
  already linked to an expense (the Anthropic one), a one-time idempotent pass lists the address of each mail linked by
  `abroad_mail`: the admin's "Sí" was already the act of listing it, so the pass needs no new question; it writes an
  audit line. Decide at step 1 whether the pass is a migration (preferred: data only, expand-safe) or a start-up task.
- **Where it runs.** On the inbox scan of a new listed mail; expenses receives the mail through the existing `MailDoor`
  port, as in phase A. Expenses never imports inbox.
- **The message.** One message per registered receipt: seller, number, amount, date, account and category, and the
  button or words that correct it ("Corregir" opens the expense). Failure of the send never undoes the registration.

## Points added after lane-recon's read (each has its own test)

1. **Duplicates in the book.** `changes.number_taken` reads only expenses, and a hand-typed book row
   (`expenses_book_rows.concept`) can hold the number (November's GNMRPTKA-0001). A number found in a book row's text
   for that vendor asks, never registers.
2. **Only new mail.** Automatic applies only to a mail received after its address was listed. Older mail, "Buscar
   facturas" and the pick-up pass (step 4) only offer the button.
3. **Shared senders.** The seller is the listed vendor. If the paper names another seller, or none, ask. An address
   listed on two vendors asks. Step 1 checks whether the catalog already forbids the same address on two vendors.
4. **Drift.** "Near the last one" compares with the last amount a PERSON confirmed (a first "Sí", a GA-744 answer or a
   "Corregir"), never the last automatic one, so 20 % cannot compound.
5. **Month end.** A receipt of 31/01 charged on 02/02 moves the row's day to another month. Step 1 settles the expense
   number, the Drive folder and a closed month. If a closed month or a renumbering is involved, the link is offered as
   a question and the row is not moved.
6. **Unproven sender.** R-G80 refuses it (GA-761) and that stays: it never opens a GA-744 and never registers. The mail
   stays listed with its warning. (Steps 5's "asks" is for every other doubt.)
7. **Correction.** The one message offers "Corregir" (amount, day, account, category) and "Anular". Annulling records
   that the mail was refused, so it never registers again by itself; the mail stays linked to the annulled expense and
   is not offered as new. Spec says exactly this.

## Step 1: Read and settle `[inline: design, no spec can hold it yet]`

Files: this plan. Answer the decisions above with file and line references (catalog `vendor_mail.py`, `mail_door.py`,
`mail_receipt.py`, the reconciliation matcher, the newest migration number). Test: `plan-next --check`.

## Step 2: Spec `[inline: worker unavailable]`

Files: `specs/erp/mvp4a/spec.md`, `specs/erp/inbox/spec.md`. New decision E-D894 next to E-D893, new rows next to R-G80
and R-I24: the address listed at the first "Sí"; the automatic conditions; the limit; the message; the statement link
and the book day; "anything else asks, never silence". Test: `git diff --check`.

## Step 3: List the address at the first "Sí" `[inline: worker unavailable]`

Files: `src/invoicebot/modules/catalog/vendor_mail.py` (open E-D888/E-D890 to a vendor with no RUC for this act),
`src/invoicebot/modules/expenses/mail_door.py`, `screens_abroad_mail.py`. Tests: first "Sí" lists the address and it
shows in Catálogo; a tenth address is refused and the expense still saves; an unverified sender lists nothing.

## Step 4: Pick up the address of mails already linked `[inline: worker unavailable]`

Files: a data migration or start-up pass (decided at step 1), with its test. Cases: the linked Anthropic mail lists its
address; run twice changes nothing; a mail linked by hand (not `abroad_mail`) lists nothing.

## Step 5: The automatic decision `[inline: design, security]`

Files: new `src/invoicebot/modules/expenses/mail_auto.py` (one pure function `decide(mail, reading, last) -> Auto | Ask(reason)`),
and its caller on a new listed mail. Tests, every case with its result: all conditions hold registers; unverified
sender asks; unlisted sender asks; number already registered asks and saves nothing; currency differs asks; amount
beyond the limit asks; date or amount unreadable asks; unpaid Invoice only asks; no last expense asks; two PDFs of one
number make one expense; hostile file text does not change account, category or seller; Drive fails midway leaves the
mail listed and nothing saved; mailbox fetch fails leaves the mail listed and other mails still run.

## Step 6: Registration and message `[inline: worker unavailable]`

Files: `mail_auto.py`, `texts_es.py` for expenses, `docs/platform-map.md`. Registers in one transaction with the link and
the listed-mail state; sends the one message with the way to correct it. Tests: the message text and button; a failed
send keeps the expense; the same mail twice saves one.

## Step 7: The statement's line `[inline: worker unavailable]`

Files: the reconciliation matcher and its test. Cases: line 1, 2, 3 days after links and sets the bank day; 5 days after
does not; two candidate rows ask; a line already linked is not taken twice; no second row in any case.

## Step 8: Review and merge `[inline: review]`

Full tier review with the security auditor, own `TEST_DATABASE_URL`, CI, merge on `pr-ready 0`. Then move the brief to
`backlog/done/`.
