# Plan: the payment proof from the company's own mail reply (brief 1231-1308)

Goal: an expense whose invoice came from a mail, and whose bank payment has no proof, takes the proof from a message
the company's own mailbox SENT in that mail's thread (image or PDF), instead of asking for it in chat. Tests run only
their own files plus ruff, mypy, lint-imports.

## Findings that shape the build (read from code, nothing run)

1. **A chat proof is not read today.** `capproof` goes `screens_attach._ask_file` -> `take` -> `_file_other`, which
   files the file as is; only `kind == "invoice"` gets `_fields`. So the brief's "the reading a proof sent by chat gets"
   does not exist: amount, currency and day of a proof image are never read. Matching them needs a NEW proof reader
   (OCR text through `FileReader`, then a strict parse of amount, currency, day). That is the largest and riskiest step.
2. **Tax already does it.** `modules/tax/mail.py` `is_proof_mail` / `_file_proof` (R-TX15) files the company's own
   SENT reply with a PDF, JPG or PNG as the month's proof, by the provider's `ReadMail.sent` mark. The November tax
   thread needs nothing; no split-out brief.
3. **The chain back to the thread exists in data:** expense -> its capture -> `inbox_mail_invoices` (0106:
   `message_id`, `position`, `capture_id`) -> `inbox` mail row (0051: `message_id`, `thread_id`). Each hop's column
   names and the import direction (`.importlinter`: expenses must not import inbox) are to be confirmed in step 1;
   the lookup likely goes through a kernel seam such as `capture_lookup`.
4. **Ports are ready:** `CompanyMail.thread_headers` (labels, no download) and `attachments`. Use `ReadMail.sent`,
   never the From text, and download only SENT messages that carry files.
5. **Logo trap:** a pasted screenshot is an inline `image.png`, exactly what the Urbina reply carries, so "skip inline
   images" would drop the real proof. A signature or logo is told apart by size and by identical bytes repeated across
   the thread's messages, never by inline-ness. A logo never reaches the "ask once" path.
6. **Dedup:** reuse `mailbox_filing_log` (message_id, kind, name, state <> 'undone') for "one proof is never filed on
   two payments", unless step 1 shows it does not fit.

## Step 1: spike and spec rows `[inline: reads three modules and decides the seam]`

Confirm the chain and the import seam; read `mailbox_filing.py`, `mail_filing.py`, `company_mail.attachments` on
inline parts. Write the spec rows (`specs/erp/`: new R-G and GA ids) and the `docs/platform-map.md` change. Test: none.

## Step 2: the proof reader `[inline: new reading, judgment on false matches]`

`modules/expenses/proof_reading.py`: text of a file -> amount, currency, day or None. Test cases: exact match,
other amount, other day, unreadable, logo only.

## Step 3: the thread lookup and the match `[inline: new flow across two modules]`

Find the SENT messages with files after the invoice's mail, drop logos, read, compare with the payment. Exact:
file it and say it in one line (reuse `_save` / `GA-057` path). Different or unreadable: ask once with the file shown,
"¿Es la constancia de ...?". Test cases: supplier's mail ignored, proof already sent by chat, not found keeps the
"Enviar constancia" offer, one proof never on two payments.

## Step 4: the two triggers `[inline: periodic task and offer hook]`

Look before `capture_proof.offer` sends "Enviar constancia" (found first means no chat ask), and a periodic sweep of
open expenses with a mail origin and a waiting `payment_proof`, so proofs that arrive later and G-2026-12-09 are
taken. Test: proof that arrives after the expense.

## Not in this plan

The live proof on G-2026-12-09 (file in `09_Urbina Consultores`) needs a deploy; it is lane-recon's.
