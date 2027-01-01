# Plan: a receipt from abroad straight from the company mail

Brief `1231-1936-expenses-1231-1935`. Owner rule: a paper already in the company mail is the bot's to process, with
no manual download. Live case: the Anthropic subscription (US$ 100.00 a month), `inbox_mail` id 7, two PDFs
(`Invoice-...pdf`, `Receipt-...pdf`). Today R-G78 only takes the file through "Nuevo gasto".

Two phases, one PR each. Phase A is the card button; phase B is the listed address that asks by itself. The brief stays
in `backlog/claimed/` until phase B is merged. No deploy; the live proof (January's mail) is after a deploy, by the
owner's lane.

## Decisions settled at step 1

- **Mail adapter.** Expenses already holds the mailbox: `Seams.company_mail` (`screens.py`, R-G79), and
  `CompanyMail.attachments(message_id)` (`kernel/mail.py`) gives the bytes. No new seam for the bytes.
- **Hand-off.** `ask_at`/`set_focus` open focus on `ctx.module`, so the draft must be opened by an expenses screen with
  expenses' own ctx (a typed date at GA-744, `stale` and `_back` all test `focus.module`). The card button is built by
  an expenses api function (as `open_expense()` is): `gas_abroadmail_<entry id>`; inbox only displays it. The press
  opens a `flow="new"` draft and calls `advance()`.
- **Inbox entry from expenses.** Expenses may not import inbox (`inbox-private`). A small port defined in expenses
  (`MailDoor`: read the pending entry by id as message id, sender, verified; take it off the list and record the link
  inside the expense's transaction) is implemented by inbox and wired in `modules/__init__.py` like `containers=`.
  The link rides inbox's existing `start_link`/`finish_link` state, so R-I11 sees it: no migration in phase A.
- **Proof bytes.** A mail proof is `{"mail": <entry id>, "name": <file name>, "sha256": <digest>}`. `payment_of`
  re-fetches, runs the extension and `agrees` checks, and compares the digest. The other readers of `proof` only test
  `is None`. A proof that expired for a mail asks to press the mail's button again, not GA-002.
  Verified is checked at the press and again at create.
- **When the button shows.** R-I10 downloads a file only after a tap, so the button shows when the sender is verified,
  the mail has a PDF and expenses is on. The receipt is read and chosen after the tap; "no readable receipt" and an
  unpaid Invoice answer in chat and leave the mail listed.
- **"No es del exterior" on a mail draft.** It ends the draft with a line saying so and leaves the mail listed; a mail
  never goes down the ordinary proof path.

## Step 1: Read and settle `[inline: design, no spec can hold it yet]`

Files: this plan. Answer the three decisions above with file and line references. Test: `plan-next --check`.

## Step 2: Spec `[inline: worker unavailable]`

Files: `specs/erp/mvp4a/spec.md`, `specs/erp/inbox/spec.md` (the one that holds R-I7). New rows: "Registrar como gasto"
on a verified sender's card (R-I7 check); of several PDFs the paid receipt is the one read and filed, one expense; an
"Invoice" with no "Amount paid" is not offered as paid; never registered with no tap; the seller is asked with GA-004
unless a row allows the sender's name. Test: `git diff --check`.

## Step 3: Mail proof in the draft `[inline: worker unavailable]`

Files: `src/invoicebot/modules/expenses/screens_proof.py`, `screens_attach.py`, `screens_new.py`, `api.py`, the seam for
the mail files. Test: `tests/unit/test_expenses_mail_proof.py` (new): a mail proof read again gives the same bytes; other
bytes are refused; the extension and `Recibo_<number>` name come out right.

## Step 4: Choose the receipt of a mail `[inline: worker unavailable]`

Files: `src/invoicebot/modules/expenses/reading.py` (tell "Amount paid" from the fallback), the new chooser.
Test cases: Invoice plus Receipt of one number, the Receipt wins and one expense; an unpaid Invoice alone, not offered; no
readable receipt, nothing offered and the mail stays listed.

## Step 5: The card button `[inline: worker unavailable]`

Files: `src/invoicebot/modules/inbox/screens.py`, `texts_es.py` (new ids), `docs/platform-map.md`. Shown only when the
sender is verified. Press opens GA-744 through `advance()` with `flow="new"`; the existing GA-746 stops a registered
number. The mail leaves the list, and the link is recorded, in the expense's transaction. Test:
`tests/integration/test_inbox_abroad_mail.py` (new): verified sender offered and registered; unverified sender has no
button; number already registered saves nothing; no readable receipt leaves the mail listed.

## Step 6: Review and merge phase A `[inline: review]`

Review per the repo's tier, CI, merge on `pr-ready 0`.

## Step 7: Phase B, the listed address `[inline: design, after phase A is merged]`

Write `docs/plan-erp-abroad-mail-b.md` when phase A is merged: open the admin control of E-D888/E-D890 to a vendor with
no RUC; each new mail from a listed address asks once with one "Sí", last time's account and category proposed; nothing
registers with no tap. Check the newest migration number on origin/main first, and whether it rides on
`modules.inbox.mail_invoices` (off by default).
