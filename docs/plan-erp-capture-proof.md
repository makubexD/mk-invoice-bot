# Capture asks for the payment proof, and every expense folder has `Comprobantes`

Roadmap: `docs/plan-erp-capture-gastos.md`. The second polish (`docs/plan-erp-capture-polish-2.md`, PR #746) is
live and its proof passed on 2026-12-26 (capture #112, folder `07_Comida_<vendor>`). The owner then asked
(2026-12-26): "we should have a min structure of folders as the others with a folder in this case called
Comprobantes and request that in the chat. Is not mandatory and must not block the flow. If its available it's fine.
Otherwise can be uploaded later, make sure to send reminders about that to upload that."

## What was found (2026-12-26)

- **The owner's own folders.** In `Facturas/<yyyy>/<mm>/Compras - Pagos` each expense folder made by hand holds the
  invoice at its own level (`Factura_<serie-número>.pdf`) and a subfolder `Comprobantes` with the payment vouchers
  (`Pago_01.jpg`, `Pago_02.jpg`); some also hold `Guias` or a quotation folder. The folder the bot made for capture
  #112 holds only the invoice.
- **The bot already knows the subfolder.** `drive.SUBFOLDERS` maps a payment proof to `Comprobantes` and names the
  file `Pago_<pp>.<ext>` (R-G9, R-G10). It is created only when a proof is saved into it, and an expense opened from
  a capture has a payment with no proof (`capture_open._create`, `proof_ext=None`), so the subfolder never appears.
- **"Expected documents" already exist (R-G11).** A document can be expected and not yet filed; it is then a "falta"
  of the expense: on its card, in "Pendientes", in the daily reminder (R-G21, GA-018) and in the summary's count
  (GA-039, GA-040). "Adjuntar" fills the oldest expected document of its kind (`changes._file`), and "Ya no falta"
  (GA-054) drops one. Only a guía or a named document can be expected today (`changes._EXPECTABLE`).
- **The reminder on live is a count.** The notice "gastos con documentos pendientes" has the routes now, summary and
  off; live has no stored choice, so it uses the default, summary: one line in the 08:00 summary ("{n} gastos sin
  documento."). With the route "now" each person gets GA-018 once a day, listing each expense and what it lacks.

## Design notes

- **The proof is an expected document.** When capture opens an expense paid from a bank account, it also expects a
  payment proof. Nothing new is stored: the reminder, the card, "Pendientes", "Adjuntar" and "Ya no falta" then work
  for it as they do for a guía. No migration, no new config key, no new job.
- **The chat asks with a button, never with an open question.** After the closing message (GA-617, GA-618 or
  GA-652) one text says the proof can be sent, with the button "Enviar constancia". Only a tap opens the file step.
  So a person who ignores the text and sends the next receipt photo still gets it read as a receipt: an open file
  step would take that photo as the proof (R-G26).
- **Not mandatory.** The expense, its book row and its bank link are complete before the text is sent. No tap, no
  file and "Ya no falta" all leave the expense as it is.
- **Later.** "Adjuntar", then "Constancia de pago", on the expense's card files the proof at any time and ends the
  reminder. The button of the first text keeps working until the proof is filed or dropped.
- **Cash.** A receipt paid in cash expects no proof and is not asked (R-G62, E-D850: the receipt is the evidence).
- **`Comprobantes` is made with the folder,** for every expense, captured or typed, paid or not: the owner's "min
  structure". The other subfolders (`Guias`, `Cotizaciones`) stay as they are, made at their first file.
- **Words.** The bot's Spanish calls the payment proof "constancia de pago" and uses "comprobante" for the invoice
  (GA-002, GA-116, GA-631). The folder keeps the owner's name, `Comprobantes`.

## Left out

- **A receipt that joins an expense already waiting (R-G63)** is not asked: that expense was typed by hand, and a
  payment typed by hand already came with its proof.
- **Expenses typed by hand** expect no proof by themselves, and "Falta agregar" (GA-050) keeps its two rows. A
  payment added by hand always has its proof (R-G4, R-G14).
- **Expenses opened before this plan** (capture #112's among them) expect none. Their proof is filed with
  "Adjuntar"; that also makes their `Comprobantes` subfolder.
- **The proof is not tied to the payment row** (`expenses_payments.proof_document_id` stays empty for it), as for
  any proof filed with "Adjuntar" today. Nothing reads that link for an expense opened from a capture.
- **Reading the proof** (amount, date, account) is not done: the payment is already known from the bank line.
- **"Registrar pago" is not the way to send it.** It adds a second payment with its own proof and leaves the
  expected one open. The manual says so (step 10).
- **An XML sent as the proof** is filed as any file "Adjuntar" takes; that is so today.

## Questions for the owner (the plan builds the defaults)

1. **The text and the button.** Default: "Si tienes la constancia de pago del gasto {number} (el voucher o la
   captura), toca el botón y envíamela. No es obligatoria: el gasto ya quedó registrado y puedes mandarla después."
   with the button "Enviar constancia".
2. **Cash.** Default: a receipt paid in cash is not asked and not reminded.
3. **How the reminder looks.** Default: host step 2 switches the notice of pending documents from the daily summary
   to its own daily message (GA-018), which names each expense and what it lacks. That also changes how a missing
   invoice or guía is reminded. The other answer is to keep the count in the summary.
4. **How a reminder ends without a proof.** Default: "Ya no falta" on the expense's card, then "Constancia de
   pago". No reminder ends by itself. GA-018 lists the ten oldest expenses and then "y {n} más", so proofs that are
   never sent nor dropped push newer expenses out of the list.

## Step 1: the rules and the texts `[inline: spec wording]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`,
`src/invoicebot/modules/expenses/format.py`.

- R-G10: replace "A subfolder is created the first time the bot saves into it." with "`Comprobantes/` is created
  with the expense's folder when Drive allows, else at its first file; the other subfolders the first time the bot
  saves into them."
- R-G11: after "the person may add a guía or another named document as expected" add "; an expense opened from a
  capture and paid from a bank account also expects its payment proof (R-G69)".
- R-G12: where it says when "Ya no falta" shows, name the payment proof beside the guía and the named document.
- New row R-G69, "The proof of a captured payment": what the design notes say (expected at the opening unless the
  payment is in cash; GA-664 with "Enviar constancia" after the closing message; a tap asks GA-011 and files the
  file as `Comprobantes/Pago_<pp>.<ext>`, then shows the card; a tap on a proof already filed or dropped answers as
  an old button; the daily reminder is R-G21's; "Ya no falta" drops it).
- New decision E-D863 (owner, 2026-12-26): the owner's words above, the reading of them, the four defaults taken as
  "owner asked for the recommended answer", and "Left out".
- Text rows GA-664 (question 1's text), GA-665 ("Enviar constancia", a label) and GA-666 ("constancia de pago", the
  word of a missing proof, of the same kind as the guía's word).
- `texts_es.py`: the three texts, each in its kind table, `PIECES["capture_send_proof"] = "GA-665"` and
  `PIECES["doc_payment_proof"] = "GA-666"`.
- `format._DOCUMENT_WORDS` gains the entry that maps the name `"constancia de pago"` to that piece, as the guía's.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py`

## Step 2: `Comprobantes` is made with the folder `[worker]`

Files: `src/invoicebot/modules/expenses/drive.py`, `tests/integration/test_expenses_drive.py`.

In `ensure_expense_folder`, before each return, ensure the child folder `SUBFOLDERS["payment_proof"]` of the folder
that is returned (`folders.ensure_folder`, which makes it only when it is missing). The return value does not
change. The subfolder is best effort: a `StorageUnavailable` from that one call is caught and logged as a warning,
and the folder is returned as if it had worked. So the folder is always recorded with its suffix flag (a retry would
find the suffixed folder and record it as not suffixed, and it would keep "FACTURA PENDIENTE" for good), and the
first proof makes the subfolder anyway (`save_file`). Update the docstring. A test that asserts the exact
`ensure_folder` calls or an expense folder's children (this file's own, about line 142, among them) gains
`Comprobantes` and changes nothing else. The fake fails the next call of a kind; the test of the failure makes it
fail only the subfolder's call.

Cases (R-G10):

- A new expense's folder holds one child folder `Comprobantes`.
- A folder found under its plain name, made by hand with no subfolder, gets `Comprobantes`.
- A folder found that already holds `Comprobantes` still holds exactly one.
- A folder created with the pending suffix holds `Comprobantes` too.
- When the subfolder's call raises `StorageUnavailable`: `sync_files` does not raise, the folder is recorded with
  its suffix flag, one warning is logged, and filing the invoice later still renames the folder to its plain name.
- A proof saved afterwards lands in `Comprobantes` and there is exactly one such subfolder, whether the subfolder
  was made with the folder or not.

Test: `uv run pytest -q tests/integration/test_expenses_drive.py`

## Step 3: a payment proof can be expected `[worker]`

Files: `src/invoicebot/modules/expenses/changes.py`, `src/invoicebot/modules/expenses/screens_expected.py`,
`tests/integration/test_expenses_changes.py`, `tests/integration/test_expenses_expected_channels.py`.

- `changes._EXPECTABLE` gains `"payment_proof"`; `changes._MISSING_LABELS` gains
  `"payment_proof": "constancia de pago"`; `expect_document`'s docstring names the three kinds.
- `screens_expected.document_title` returns `texts[PIECES["payment_proof"]]` for an expected payment proof, as it
  returns the guía's title for a guía. `_ask_kind` (GA-050) keeps its two rows.

Cases (R-G11, R-G69):

- `expect_document(..., "payment_proof", None)` returns True and adds one expected document; a second call returns
  False and adds none; the audit holds one `document_expected` row of that kind.
- `lacking` of an expense with its invoice filed and an expected proof is `("constancia de pago",)`; with its
  invoice missing it is `("factura", "constancia de pago")`.
- Filing a `payment_proof` document (`changes.file_document`) on that expense fills the expected one: the expense
  has one `payment_proof` document, it has the file, and `lacking` no longer names it.
- `drop_expected` on it returns True and `lacking` no longer names it.
- A cancelled expense lacks nothing.
- `expect_document` still refuses `"quote"` and `"invoice"` with `ValueError`.
- Channels: the card of an expense with an expected proof names the missing proof with GA-666's word and shows "Ya
  no falta"; GA-054 lists the row "Constancia de pago"; picking it drops the expectation and the card no longer
  shows the "falta".

Test: `uv run pytest -q tests/integration/test_expenses_changes.py tests/integration/test_expenses_expected_channels.py`

## Step 4: a second file of a kind takes the next number `[worker:low]`

Files: `src/invoicebot/modules/expenses/api.py`, `tests/integration/test_expenses_api.py`.

`api._file_name` counts the documents of the kind that are not expected. An expected document that was filled keeps
`expected = true`, so it is not counted, and a second file gets the same place: only an equal extension makes the
name move on. Count instead the documents of the kind that have a file name (refunds apart, as today).

Cases (R-G10):

- An expected proof filled with a JPEG, then a PDF filed as a proof: `Pago_01.jpg` and `Pago_02.pdf`.
- The same with a guía expected and filled, then a second guía of another extension: the second takes place 2.
- Two proofs with no expected document: `Pago_01` and `Pago_02`, as today.
- A refund's proof is still numbered apart from the payments' proofs.

Test: `uv run pytest -q tests/integration/test_expenses_api.py`

## Step 5: an expense opened from a capture expects its proof `[worker]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `tests/integration/test_expenses_capture_open.py`.

In `_create`, after `api.create_expense` and in the same transaction, when the payment's account is not cash
(`CASH_CODE`), call `changes.expect_document(conn, expense.id, "payment_proof", None, actor=_person(task, row),
now=task.now())`. Update `_create`'s docstring.

Cases (R-G69):

- A receipt opened on a bank line: the expense has one expected, unfiled `payment_proof` document and
  `changes.missing` names "constancia de pago".
- A receipt opened in cash (R-G62): no expected document.
- A receipt opened by hand on a chosen payment (R-G65): one expected proof, as for a line found by the bot.
- An opening that fails after the expense is created (`LineTaken`) leaves no expense and no expected document.

Test: `uv run pytest -q tests/integration/test_expenses_capture_open.py`

## Step 6: a button that asks for the proof's file `[worker]`

Files: `src/invoicebot/modules/expenses/screens_attach.py`, `tests/integration/test_expenses_attach_channels.py`.

A new `@screen("capproof")`. It loads the expense with `allowed_expense(ctx, row_id(arg), "change")`, which answers
by itself when there is none or the person may not change it; the screen then returns. When the expense no longer
expects a payment proof it answers `stale(ctx, seams, msg)`. Else it calls `_ask_file` with `_state_for(expense)`
and `"kind": "payment_proof"`, so the next file is filed by the existing step.

Cases (R-G69):

- A tap on an expense that expects its proof answers GA-011 and opens the step `adj_archivo`; a JPEG sent then is
  saved as `Comprobantes/Pago_01.jpg`, the expected document has the file, `changes.missing` no longer names the
  proof, and the person gets the expense's card.
- A second tap, after the proof is filed, answers as an old button and files nothing.
- A tap after "Ya no falta" dropped the proof answers as an old button.
- A tap by a person who may not change the expense is answered as `allowed_expense` answers it, and opens no step.
- A button id that names no expense is answered GA-017 and opens no step.
- "Volver" at GA-011 shows the card and leaves the expectation open.

Test: `uv run pytest -q tests/integration/test_expenses_attach_channels.py`

## Step 7: the chat offers the button after the closing message `[worker]`

Files: `src/invoicebot/modules/expenses/capture_proof.py` (new), `src/invoicebot/modules/expenses/capture_open.py`,
`tests/integration/test_expenses_capture_proof.py` (new), `tests/integration/test_expenses_capture_open.py`.

- `capture_proof.offer(task, conn, expense_id, person)`, shaped as `capture_tip.offer`: when the expense has an
  expected, unfiled `payment_proof` document, `task.notify` GA-664 to `person` with one button,
  `screens.button("capproof", task.texts[PIECES["capture_send_proof"]], str(expense_id))`, and `number` the
  expense's number. Otherwise nothing is sent.
- `capture_open._told` calls it right after the closing message, before the tip's offer.
- In `test_expenses_capture_open.py`, each list of the messages sent after an opening paid from the bank gains
  GA-664 right after the closing message, and nothing else of those assertions changes. The other capture test
  files take the same change in steps 8 and 9, so the three steps go in one pull request.

Cases (R-G69), in the new test file:

- After GA-617 for a receipt paid from the bank, the person gets GA-664 with the button whose id names the expense.
- The same after GA-618 (no invoice filed) and after GA-652 (paid in another currency).
- A receipt paid in cash gets its closing message and no GA-664.
- A receipt opened by hand and paid above its invoice gets, in this order, the closing message, GA-664, GA-643.
- No focus is open for the person after GA-664 (a photo sent next still goes to capture).
- An expense whose proof was dropped before the closing message gets no GA-664.

Test: `uv run pytest -q tests/integration/test_expenses_capture_proof.py tests/integration/test_expenses_capture_open.py`

## Step 8: the other capture tests expect GA-664, part 1 `[worker:low]`

Files: `tests/integration/test_expenses_capture_task.py`, `tests/integration/test_expenses_capture_drop_flow.py`,
`tests/integration/test_expenses_capture_flow.py`, `tests/integration/test_expenses_capture_pick_flow.py`.

Tests only. The rule of step 7: GA-664 follows the closing message of every opening whose payment is not cash. Each
assertion on the list of messages sent, or on the last message sent, after such an opening takes it; an opening in
cash keeps its list. No test is removed or loosened.

Test: `uv run pytest -q tests/integration/test_expenses_capture_task.py tests/integration/test_expenses_capture_drop_flow.py tests/integration/test_expenses_capture_flow.py tests/integration/test_expenses_capture_pick_flow.py`

## Step 9: the other capture tests expect GA-664, part 2 `[worker:low]`

Files: `tests/integration/test_expenses_capture_other_flow.py`, `tests/integration/test_expenses_capture_channels.py`.

The same change as step 8 in these two files. Then search `tests/` once more for a list that holds the closing
texts (`GA-617`, `GA-618`, `GA-652`) and name any file still left in this step's commit message.

Test: `uv run pytest -q tests/integration/test_expenses_capture_other_flow.py tests/integration/test_expenses_capture_channels.py`

## Step 10: the platform map, the manual and the roadmap `[inline: doc wording]`

Files: `docs/platform-map.md`, `docs/manual/erp-modules.md`, `docs/manual/live-run.md`,
`docs/plan-erp-capture-gastos.md`.

- Platform map: the closing message is followed by the proof's text; the folder's structure; the expected proof in
  the reminder.
- Manual: where the proof goes, how to send it later ("Adjuntar", not "Registrar pago", which adds a second
  payment), how to end its reminder, and that the reminder's route is the
  chat setting of pending documents.
- Roadmap: a section "After the second polish (2026-12-26)" with the owner's words, what was built, and the four
  answers recorded as "owner asked for the recommended answer".

Test: `uv run pytest -q tests/unit/test_expenses_texts.py`

## After merge (host steps, each with the owner's GO)

1. Deploy the merge commit and read the journal.
2. Question 3's default: set the notice of pending documents to "now" in the chat settings, and check the setting in
   effect.
3. The live proof is the next receipt the owner sends that is paid from the bank. Expected: the closing message,
   then GA-664; the expense's folder holds `Comprobantes`; a tap and a photo of the voucher save `Pago_01`; without
   them, the next morning's reminder names the expense with "constancia de pago" (when it is among the ten oldest
   pending ones).
4. Capture #112's expense is older than the plan: its voucher goes in with "Adjuntar", then "Constancia de pago".
