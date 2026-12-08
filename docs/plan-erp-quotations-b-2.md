# Plan: ERP sales, part 2: replies, money and the summary (E5b `erp-sales`)

Spec: `specs/erp/mvp2b/spec.md`, R-Q17, R-Q24, R-Q37 to R-Q45, R-Q47, and the sales lines of R-Q5, with §5 "Ventas"
and E-D137, E-D139 to E-D143, E-D150, E-D152 to E-D154. Lane `quotations`.

## Preconditions

`docs/plan-erp-quotations-b.md` finished and merged, with its own preconditions (E5a built, admin A5 and A6 merged).
If not, stop and say so. This plan adds no migration.

Before `sales` is turned on: P1 to P8 of the spec (P2: the Gastos sheet up to date) and the `mk-sunat-api` release
with the exchange rate.

The rules for every step, and what is left to E5c, are those of part 1: read its "Preconditions" section first.

**Amendment, 2026-12-08 (coordinator).** E5a's mail steps (its steps 1 and 11 to 14) are still not built, and neither
are part 1's steps 6, 13, 14 and 17. This overrides the first paragraph above for this run:

- Build now: steps 4 to 12.
- Leave for later: steps 1, 2, 3 and 13, and these parts of the others: "Aceptó y pagó", the reply's attachment as
  evidence and VE-093 (step 4); the reply event, "Aceptada" and `accepted_at` (step 5); "Recordar cliente" (step 9).
  Offer no button for a part that is left out.
- "Registrar pago" is on the card in every state but Anulada while payment is Pendiente or Parcial and every line is
  priced, since payment is never a gate (R-Q35).
- Step 10 adds no VE-085: the `quotations-c-2` lane adds it. Nothing here edits `modules/purchases`; `modules/expenses`
  changes only where `sales` cannot call it otherwise.
- `sales` stays out of the host config. This partial set is reviewed and merged without `Plan-Done`.

## Step 1: a customer's mail reaches `sales` `[inline: untrusted input, judgment]`

Files: `src/invoicebot/kernel/registry.py`, `mail_watch.py`, `src/invoicebot/modules/catalog/api.py`, `parties.py`,
`src/invoicebot/modules/sales/mail_events.py`, `specs/erp/mvp2b/spec.md`, their tests.

- The module mail handler gains an optional hook for a message in no registered thread: it says whether it takes it.
  The watch records it as seen in the same transaction (R-Q10). The company's own mail and delivery reports are never
  offered.
- `catalog.api` gains a read-only customer lookup by address on the card (`emails`, compared without case), with the
  contact's name when one matches. R-Q18 says no other catalog change, so amend it and record it in §6 with "the
  catalog lookups". Two customers with the address: take none and log the message id.
- Cases: claimed once; unknown sender left for E7; own mail; two customers; hidden customer left.

Test: `uv run pytest -q tests/integration/test_kernel_mail_watch.py tests/integration/test_catalog_api_emails.py`

## Step 2: the draft from a customer's mail `[inline: untrusted input, screens]`

Files: `src/invoicebot/modules/sales/requests.py`, `handler.py`, `tests/integration/test_sales_requests.py`.

- R-Q24: read lines with the typed-line parser, unread ones skipped silently; store `sales_mail_requests`; VE-014 to
  the creator of that customer's last quotation (if they still hold `ventas`), else the owner, with "Revisar
  borrador", "Ver correo" (VE-016), "No es una solicitud" (VE-017). The filled text fits 1024 characters.
- "Revisar borrador" creates the record with `request_message_id` and the customer's thread, registers it, and goes
  through line matching. Later mail in that thread before then does not make a second request.
- Cases: each button; both pressed twice or by two people; no line read; a long mail; send then goes as a reply
  (VE-037); no number used when dismissed (E-D137).

Test: `uv run pytest -q tests/integration/test_sales_requests.py`

## Step 3: the customer's reply `[inline: untrusted input, judgment]`

Files: `src/invoicebot/modules/sales/replies.py`, `mail_events.py`, `handler.py`,
`tests/integration/test_sales_replies.py`, `module.py`.

- R-Q38: PDF and image attachments (by content, capped in size and number) saved in `2_Pagos` under their cleaned
  names; a `reply` event; VE-044 (VE-523 per file) as a `reply` notice to the creator and the admin, with "Aceptó y
  pagó", "Aceptó, sin pago" (VE-047), "Otra cosa" (VE-046: "Nueva versión", "Responder", "Listo").
- A reply to a lapsed quotation, or one past its date: VE-045, "Nueva versión" (VE-050) and "Otra cosa" (R-Q37).
  Prices of the new version are the person's to review.
- First answer wins (R-Q39): lock the event; the second gets VE-048 with "Ver comprobante" (VE-079) and "Corregir".
- Cases: each answer; two people; a zip ignored; a name with `/` and `..`; the same attachment name twice; reply to
  a cancelled quote saved with no buttons.
- The mail hook writes only the event, with the attachment ids; files are saved after its commit, and a failure
  sends a notice at once (R-Q3) and is retried. VE-044 and VE-045 cut `{snippet}` so the text fits 1024 characters.
- On every answer, re-read state and date under the lock: lapsed since the notice → the VE-045 path; cancelled → no
  change. Cases: both.
- The version made from VE-045 goes through the price screen with today's cost and rate before the send card
  (VE-050).
- Attachment ids, names and saved file ids live in `sales_events.attachments`; the retry runs from `module.py`.

Test: `uv run pytest -q tests/integration/test_sales_replies.py`

## Step 4: asking for a customer payment `[inline: screens, money]`

Files: `src/invoicebot/modules/sales/screens_pay.py`, `handler.py`, `tests/integration/test_sales_pay_ask.py`, `src/invoicebot/modules/sales/texts_es.py`, `tests/unit/test_sales_texts.py`, `specs/erp/mvp2b/spec.md`.

- R-Q40: from "Aceptó y pagó" or "Registrar pago": VE-054, VE-055 (active accounts and VE-158, the default first with
  VE-157), VE-056 when the currencies differ, evidence (the reply's attachment, else VE-057 or VE-058; VE-078 with
  VE-525 or VE-526), VE-059 with "Confirmar", "Cambiar fecha" (VE-060), "Cambiar". Nothing saved before "Confirmar".
- Chat evidence is taken the way expenses takes a payment proof. Cash is offered only for a PEN or USD quotation,
  the book's two columns: record in §6 as "the payment edges". 10 rows at most.
- Cases: each path; bad amount and date; a date in the future refused; both channels' files; leave and nothing is
  stored.
- Several reply attachments: ask which is the evidence with a new text VE-093, added to §5; its bytes are read again, capped, through the mail port.

Test: `uv run pytest -q tests/unit/test_sales_texts.py tests/integration/test_sales_pay_ask.py`

## Step 5: confirming a payment `[inline: money rows, judgment]`

Files: `src/invoicebot/modules/sales/payments.py`, `records.py`, `screens_pay.py`,
`tests/integration/test_sales_payments.py`, `module.py`, `evidence.py`.

- R-Q41, one transaction: receipt, share, pay state, audit, `add_income` (pending row, `ref` the receipt), and for a
  reply answer the event and "Aceptada" with `accepted_at`. After commit: save `2_Pagos/<number>_pago_<pp>.<ext>` and
  append the row, retried as expenses does.
- Row concept VE-301 or VE-302, date, amount in the account's currency, the account's sheet code or the cash code.
- Owed = current version's total minus shares. Answer VE-061 ("Sigue debiendo", "Cerrar con nota", "Corregir
  monto") or VE-062; `payment` notice VE-089, never to who registered it.
- Cases: partial and full; two currencies; cash; double "Confirmar" one receipt; Drive down keeps the receipt;
  a `ventas` holder without `gastos` (E-D154); an event already answered → VE-048, nothing saved.
- Keep the evidence bytes until they are in Drive: stage them as expenses does (`sales_shares.file_id` null until
  filed) and file them from a periodic retry in `module.py`; a receipt is never left without evidence (R-Q17).
  Case: Drive down, then up → filed once.

Test: `uv run pytest -q tests/integration/test_sales_payments.py`

## Step 6: more than owed `[inline: money rows, judgment]`

Files: `src/invoicebot/modules/sales/split.py`, `payments.py`, `screens_pay.py`,
`tests/integration/test_sales_split.py`.

- R-Q42: VE-063 before saving: "Repartir" (only when the same customer owes elsewhere in the same currency, recorded
  in "the payment edges"), "Queda a favor", "Corregir monto". Split: oldest first, VE-064, VE-066, VE-065
  "Confirmar" and "Cambiar"; one receipt, a share each, the evidence in each `2_Pagos`, one book row naming every
  number. Favor: `favor_amount`, VE-067.
- Cases: two and three quotations; parts that do not add up; a part above what that one owes refused; the other paid
  meanwhile (locks taken in one order); favor.

Test: `uv run pytest -q tests/integration/test_sales_split.py`

## Step 7: less than owed `[inline: money state, judgment]`

Files: `src/invoicebot/modules/sales/payments.py`, `screens_pay.py`, `tests/integration/test_sales_close.py`.

- R-Q43: "Sigue debiendo" changes nothing. "Cerrar con nota": VE-069, pay state "Cerrada con nota", `close_note`,
  VE-070 with the gap; no book row.
- Cases: both; a second press; a closed quote offers no "Registrar pago" and is not in Por cobrar.

Test: `uv run pytest -q tests/integration/test_sales_close.py`

## Step 8: correcting a payment `[inline: money rows, judgment]`

Files: `src/invoicebot/modules/sales/correct.py`, `screens_pay.py`, `tests/integration/test_sales_correct.py`.

- R-Q44: VE-075 then the steps of R-Q40; on "Confirmar" change receipt, shares, pay state and the row through
  `correct_income`: VE-076, or VE-077 when not uniquely found. Registrar and admin only. New evidence is saved under
  the next number; the old file stays. A split receipt asks its split again.
- Cases: amount, date, account; row not found; another person refused; a split receipt; favor appearing and going.

Test: `uv run pytest -q tests/integration/test_sales_correct.py`

## Step 9: Por cobrar and "Recordar cliente" `[inline: screens, outbound draft]`

Files: `src/invoicebot/modules/sales/screens_owed.py`, `handler.py`, `tests/integration/test_sales_owed.py`.

- R-Q45: owed = pay state Pendiente or Parcial, and Aceptada or any state but Anulada with a share. VE-071 oldest
  first (VE-522), VE-072 empty, the count in VE-104. A row: VE-073, "Registrar pago", "Recordar cliente", "Volver".
- "Recordar cliente": a Gmail draft reply in the thread with VE-205 and the signature; VE-074 with its link; sends nothing. Rows by part 1's rights rule (own and covered; the admin all).
- Cases: each membership rule; paging; no thread yet (a new draft to the card's address); no address VE-039.

Test: `uv run pytest -q tests/integration/test_sales_owed.py`

## Step 10: "Anular" `[inline: money state, judgment]`

Files: `src/invoicebot/modules/sales/screens_cancel.py`, `handler.py`, `tests/integration/test_sales_cancel.py`.

- R-Q47: draft VE-080; sent VE-081 ("Solo anular"); no money VE-084; money VE-082 ("Devolución", "Queda a favor",
  "Otro" with VE-069), VE-083. No mail, no book row. The number stays taken. Refused while a send is pending. No
  VE-085 in E5b.
- Cases: each path; a draft with a payment; second press; a cancelled quote leaves the lists' actions and Por cobrar.

Test: `uv run pytest -q tests/integration/test_sales_cancel.py`

## Step 11: lapse `[inline: time rules, judgment]`

Files: `src/invoicebot/kernel/registry.py`, `summary.py`, `src/invoicebot/modules/sales/lapse.py`, `module.py`,
`screens_card.py`, `tests/integration/test_sales_lapse.py`.

- The summary source gains an optional "before the summary" step, run once a day before any person's summary
  (E-D150). Sales marks "Enviada" quotes past 23:59 of `valid_until` (owner's zone) "Vencida", stamps `lapsed_at`,
  audits; no message. It runs whatever the `lapsed` route is.
- Opening one: VE-053, "Nueva versión", "Dejar vencida".
- Cases: the last day still valid, the next lapsed; a restart repeats nothing; accepted, draft and cancelled left.

Test: `uv run pytest -q tests/integration/test_sales_lapse.py tests/integration/test_kernel_summary.py`

## Step 12: the summary lines `[inline: owner rule, no worker]`

Files: `src/invoicebot/modules/sales/summary.py`, `module.py`, `tests/integration/test_sales_summary.py`.

- VE-401 / VE-402 drafts (names for the admin only; check what a non-admin's line says and record it if §5 leaves it
  open), VE-403 / VE-404 lapsed that day (left out when `lapsed` is `off`), VE-405 owed, VE-406 yesterday's counts,
  left out only when all three are 0, whatever the notice routes (R-Q3's `off` removes no such line). Pending rows
  open the card or Por cobrar.
- Cases: singular and plural; own records for a non-admin; VE-406 with the default route `now`; `lapsed` off; more
  than 9 entries "y {n} más".

Test: `uv run pytest -q tests/integration/test_sales_summary.py`

## Step 13: both channels, the docs and the finish `[inline: owner rule, no worker]`

Files: `tests/integration/test_sales_money_flow.py`, `docs/architecture.md`, `docs/runbook.md`, `docs/plan-erp.md`.

- One flow on Telegram and one on WhatsApp payloads: customer mail → draft → send → reply → payment → correction →
  Por cobrar. Runbook: turning `sales` on (P1 to P8, the exchange-rate release). Mark E5b done in the roadmap.
- Finish: `py-code-reviewer` and `py-security-auditor` on the whole diff. Say in the PR body that `sales` is off.

Test: `uv run pytest -q tests/integration/test_sales_money_flow.py`
