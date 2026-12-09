# Plan: ERP purchases, what is not built yet (E5c)

Spec: `specs/erp/mvp2b/spec.md` (R-Q51 to R-Q78). `purchases` stays off, no deploy, no real mail. Every step is
inline (no worker). A step that adds or first uses a `CP-` text updates `texts_es.py`, the spec's table and
`tests/unit/test_purchases_texts.py`. New ids start at `CP-194` and `E-D375`; each rule decided here gets its `E-D`.

Checked against the code: all eight items of `docs/turn-on.md` §9 are missing, and so are the payment mail with its
proof (R-Q64), "Es la factura" from the thread (R-Q57, R-Q67), "Avisar en su hilo" (R-Q68, R-Q69), "Pedir el
original"'s mail (R-Q59) and the unanswered-request summary line (R-Q73).

Steps 5 and 7 of `docs/plan-erp-quotations-c-2.md` (refunds, credit notes) were skipped because their only way in was
CP-046, which nothing sent. Step 12 here sends it, so they are built (Steps 13 to 15), with card rows as a second way
in so that "Más tarde" loses nothing.

## State

- Done: Steps 1 to 17. Branch `erp/purchases-rest`; only the finish is left.
- Brief (`../brief-purchases-rest.md`): run to the end with no GO. Finish with `py-code-reviewer`,
  `py-security-auditor`, the full suite, merge `origin/main`, PR, merge on `pr-ready` 0. Other lanes are in
  `modules/admin`, `modules/exports` and receipts/expenses: stay inside purchases and its seams.
- Tests: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/invoicebot_purchases_test`
  (the name must end in `_test`). All of purchases: `uv run pytest -q -n 3 tests/integration/test_purchases_*.py`.
- Built to reuse: `thread_mail.py` (`of`, `compose`, `post`, `already_sent`, one constant per mail kind),
  `confirm_send.py` (`Proposed`, `hold`: preview, then "Enviar"; Steps 4, 11 and 16 use it), `mails.follow_up`,
  `tests/integration/test_purchases_thread_mail.asked_and_priced`. In tests, `mail.fail["send_draft"]` makes a send
  fail; `_seed` can be called only once per test.
- Step 6: `ReadMail.verified` is the mailbox's own authentication result; require it before a file is read (settles
  E-D374's open point). Step 10: keep the proof's channel attachment in the focus and read it again with
  `seams.media.read`. Step 16: the new migration comes after `origin/main`'s head (0046 on 2026-12-08); re-check
  when merging.
- Next free ids: CP-198, E-D381. Step 8: `quote_files.py` saves the PDF (`records.waiting_file`, `file_id`). A file button is `<request>_<event>_<place>` (`price`, and `mailinv` for Step 9); the event keeps names by place.

## Step 1: mails in the supplier's thread `[inline: never send twice, judgment]`

Files: `modules/purchases/{thread_mail,mail_events,mail_records,texts_es}.py`, `kernel/mail_send.py` (add `thread_of`
only), spec, `tests/integration/test_purchases_thread_mail.py`.

- A send's record is `<request id>:<kind>`. Only the `request` kind moves the request (state, `sent_at`, bounce back
  to "Borrador"), exactly as today.
- Another kind: `sent` says CP-064 (or the step's own text) and audits; `failed` says CP-192; `bounced` says a new
  text once and changes nothing (E-D371).
- One helper sends a reply in the request's thread to the supplier's quote address, from `after_commit`; no thread or
  no address means the button is not offered.
- Cases: the request kind unchanged; a follow-up sent, failed, bounced; its bounce leaves "Enviada" and `sent_at`.

Test: `uv run pytest -q tests/integration/test_purchases_thread_mail.py tests/integration/test_purchases_bounce.py`

## Step 2: "Confirmar pedido" by mail `[inline: money state, outbound mail]`

Files: `modules/purchases/{order,compare,texts_es}.py`, spec, `tests/integration/test_purchases_order.py`.

- R-Q60: CP-033 offers "Confirmar pedido" (CP-204), "Ver correo" and "Solo pagar"; without a thread, only "Solo
  pagar". R-Q61: a row of the comparison leads to the same CP-033.
- Cases: confirm sends one mail; double press; no thread; chosen from the comparison, rivals rejected.

Test: `uv run pytest -q tests/integration/test_purchases_order.py tests/integration/test_purchases_compare.py`

## Step 3: "Pedir cambios" and "Pedir el original" `[inline: outbound mail, screens]`

Files: `modules/purchases/{changes,compare,order,replace,handler,texts_es}.py`, spec,
`tests/integration/test_purchases_changes.py`.

- R-Q62: CP-039, one typed line (capped), CP-040 with "Enviar" (CP-206) and "Ver correo"; from CP-033, the card and
  the comparison (CP-041). R-Q59: "Pedir el original" sends CP-208 on that tap, CP-028.
- Cases: each way in; a second press sends nothing; a request with no thread offers none.

Test: `uv run pytest -q tests/integration/test_purchases_changes.py tests/integration/test_purchases_replace.py`

## Step 4: reminding a supplier `[inline: time rules, outbound mail]`

Files: `modules/purchases/{reminders,screens_card,screens_owed,summary,handler,texts_es}.py`, spec,
`tests/integration/test_purchases_reminders.py`.

- R-Q73: a request sent at least `unanswered_hours` ago with no reply is a summary line (CP-401) with "Recordar".
- "Recordar proveedor" on the card and CP-074: CP-079 with CP-209 (no reply) or CP-210 (invoice missing), "Enviar".
- Cases: before and after the hours; a reply ends the line; nothing sent without the tap.

Test: `uv run pytest -q tests/integration/test_purchases_reminders.py tests/integration/test_purchases_summary.py`

## Step 5: "Ver hilo" `[inline: untrusted input, screens]`

Files: `modules/purchases/{thread_view,screens_card,handler}.py`, spec, `tests/integration/test_purchases_thread.py`.

- R-Q74: after the commit, the thread's last messages (date, who, start of text), capped to one message of the chat.
- Cases: three messages; a long one cut; mailbox down says so; another person's request opens the home.

Test: `uv run pytest -q tests/integration/test_purchases_thread.py`

## Step 6: a reply's files `[inline: untrusted input, security]`

Files: `modules/purchases/{mail_events,texts_es}.py`, spec, `tests/integration/test_purchases_replies.py`.

- A button that reads a file needs the supplier's address (E-D374) and `ReadMail.verified`; each PDF or XML gets its
  own CP-019 whose buttons carry the event and the file's place.
- PDF: "Escribir precios", "No es cotización"; after an order "Es la factura", "Escribir precios", "Otra cosa". XML:
  "Es la factura", "Otra cosa". Narrows E-D372. Unverified: told, with no button that reads it.
- Cases: verified and not; PDF before and after an order; XML; five at most.

Test: `uv run pytest -q tests/integration/test_purchases_replies.py`

## Step 7: the supplier's PDF as the quotation `[inline: untrusted file, money records]`

Files: `modules/purchases/{screens_prices,versions,quote_files,records,module,mail_records,texts_es}.py`, spec,
`tests/integration/test_purchases_quote_files.py`.

- R-Q58: prices typed from a PDF make a version with its reference (the file's name) and source; after the commit the
  PDF is read from the mail, checked to be a PDF, and saved under `1_Cotizacion/Proveedores/` with ` (2)` names;
  CP-026. A failure is told once and tried again by the module's task.
- Cases: saved once; name taken; not a PDF; Drive down then up.

Test: `uv run pytest -q tests/integration/test_purchases_quote_files.py tests/integration/test_purchases_prices.py`

## Step 8: the quotation filed in the expense `[inline: money records]`

Files: `modules/purchases/{quote_files,payments}.py`, spec, `tests/integration/test_purchases_quote_files.py`.

- R-Q65: the final version's PDF goes into the request's expense with `file_document` (kind `quote`) once
  (`expense_filed_at`), whether the PDF or the expense comes first.
- Cases: pay after the PDF; PDF after paying; two payments file one.

Test: `uv run pytest -q tests/integration/test_purchases_quote_files.py tests/integration/test_purchases_pay.py`

## Step 9: "Es la factura" from the thread `[inline: untrusted file, money records]`

Files: `modules/purchases/{screens_invoice,replies}.py`, spec, `tests/integration/test_purchases_invoice.py`.

- R-Q67: after the commit the file is read from the mail and filed by the same path as the other ways in; an XML of
  another issuer is refused (CP-178), a PDF asks the total.
- Cases: XML; PDF; another issuer; a second press; already invoiced.

Test: `uv run pytest -q tests/integration/test_purchases_invoice.py`

## Step 10: the payment mail `[inline: outbound mail with a file]`

Files: `modules/purchases/{screens_pay,pay_mail,handler,texts_es}.py`, spec, `tests/integration/test_purchases_pay.py`.

- R-Q64: with a thread, the saved payment answers CP-053 or CP-054 with "Enviar" (CP-205, the proof attached) and
  "Solo guardar"; the proof is read again from the chat on that tap. The payment is saved either way.
- Cases: send; only keep; cash; no thread keeps CP-170/171; a proof no longer readable.

Test: `uv run pytest -q tests/integration/test_purchases_pay.py`

## Step 11: "Avisar en su hilo" `[inline: outbound mail]`

Files: `modules/purchases/{screens_invoice,assembly,handler,texts_es}.py`, spec,
`tests/integration/test_purchases_invoice.py`.

- R-Q68, R-Q69: CP-061 and CP-062 gain "Avisar en su hilo": CP-063, then CP-212 or CP-211 on "Enviar".
- Cases: both mails; no thread; second press.

Test: `uv run pytest -q tests/integration/test_purchases_invoice.py`

## Step 12: later versions `[inline: money state, judgment]`

Files: `modules/purchases/{screens_versions,screens_prices,records,screens_card,handler,texts_es}.py`, spec,
`tests/integration/test_purchases_versions.py`.

- R-Q63: "Escribir precios" on an accepted request makes n+1 and CP-042 against the final one: "Es la final" (CP-043
  or CP-044; costs follow, its PDF is filed), "Pedir otro cambio", "Rechazar" (CP-045). New total below what was
  paid: CP-046.
- Cases: each answer; a second press; an old version's button; the sale's cost; CP-046's amount.

Test: `uv run pytest -q tests/integration/test_purchases_versions.py`

## Step 13: "Llegó devolución" `[inline: money rows, judgment]`

Files: `modules/purchases/{screens_refund,payments,screens_card,handler}.py`, spec,
`tests/integration/test_purchases_refunds.py`.

- R-Q70: CP-068, CP-069 (accounts as paying, CP-081), the proof; `add_refund` and a payment row `in` in one
  transaction; CP-070. From CP-046 and from the card of a request with an expense and money paid not yet returned.
- Cases: partial and full; cash; double press; more than was paid; a cancelled request; rights.

Test: `uv run pytest -q tests/integration/test_purchases_refunds.py`

## Step 14: reading a credit note's XML `[inline: untrusted XML, security]`

Files: `extract/ubl.py`, `filetext/__init__.py`, `kernel/files.py`, `tests/unit/{test_extract_ubl,test_filetext}.py`.

- A UBL credit note reads as kind `nota_credito` with number, total, currency and issuer, by the same hardened
  parser; what capture reads does not change.
- Cases: a credit note; another root; DTD refused; over the caps.

Test: `uv run pytest -q tests/unit/test_extract_ubl.py tests/unit/test_filetext.py`

## Step 15: "Nota de crédito" `[inline: money records, untrusted files]`

Files: `modules/purchases/{screens_credit,records,screens_card,handler,texts_es}.py`, spec,
`tests/integration/test_purchases_credit_notes.py`.

- R-Q71: CP-071; number and amount from the supplier's XML, else asked; `file_document` kind `other`, the row and
  `money_back` (E-D295); CP-073; no book row. From CP-046 and from the card of an invoiced request.
- Cases: XML; PDF; another issuer; the same number twice; owed after it.

Test: `uv run pytest -q tests/integration/test_purchases_credit_notes.py`

## Step 16: a changed sale `[inline: edits another module, judgment]`

Files: `modules/purchases/{api,sale_changes,changes,records}.py`, `modules/sales/mail_events.py`, a new migration,
spec, `tests/integration/test_sales_purchases.py`.

- R-Q66: when version 2 or later of a sale is sent, `sales` calls `sale_changed`; a confirmed purchase whose
  quantities differ tells its creator CP-047 with "Pedir cambio" (CP-048, CP-207 on "Enviar") and "Más tarde".
- Cases: more, fewer, removed; equal says nothing; not confirmed says nothing; purchases off.

Test: `uv run pytest -q tests/integration/test_sales_purchases.py`

## Step 17: both channels and the docs `[inline: owner docs]`

Files: `docs/turn-on.md` §9, `docs/runbook.md` if it names Compras, this plan's State,
`tests/integration/test_purchases_channels.py`.

- Every new screen fits both channels' button and text limits. §9 says how to turn `purchases` on.

Test: `uv run pytest -q tests/integration/test_purchases_channels.py`
