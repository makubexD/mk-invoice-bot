# Plan: a receipt from abroad straight from the company mail

Brief `1231-1936-expenses-1231-1935`. Owner rule: a paper already in the company mail is the bot's to process, with
no manual download. Live case: the Anthropic subscription (US$ 100.00 a month), `inbox_mail` id 7, two PDFs
(`Invoice-...pdf`, `Receipt-...pdf`). Today R-G78 only takes the file through "Nuevo gasto".

Two phases, one PR each. Phase A is the card button; phase B is the listed address that asks by itself. The brief stays
in `backlog/claimed/` until phase B is merged. No deploy; the live proof (January's mail) is after a deploy, by the
owner's lane.

## Decisions to settle at step 1 (read the code first, write the answer into this file)

- **Proof bytes.** A draft keeps no bytes: its `proof` is `{channel, attachment}`, read again at write time
  (`screens_proof.py`, `screens_attach.py`). A mail proof is a second form of `proof`: the message id and the file
  name. Every reader of `proof` and `kept` handles both; a re-fetch checks the bytes are the ones read.
- **Hand-off.** Focus belongs to one module and inbox may not import expenses screens (lint-imports). The card button
  lives in inbox and hands a mail reference to an expenses API that opens the draft (as `Linking` does for files).
- **Mail adapter.** Only inbox holds it today; expenses gets it through a seam, not an import.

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
