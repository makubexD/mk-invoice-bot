# A confirmed receipt with no PDF becomes an expense with its photo (D260 point 3)

Brief: `backlog/claimed/1228-1825-expenses-1228-1746-confirmed-receipt-no-pdf-becomes-expense.md`. Owner decision
2026-12-28 ("Go ahead with your recommendations"). The worker is off: every step is inline.

## Design

- **Two sides.** Capture's end state does not change: the chain still ends in `MANUAL_REQUIRED` (BR-F07). Capture's
  one change is the sender's message (step 1), made as a capture change: a variant of BR-F07's text for a receipt
  SUNAT confirmed. Gastos reads through `kernel/capture_lookup.py` and never edits `pipeline/` or `rules/`.
- **"No PDF anywhere" is where the chain ends today**: an invoice in `MANUAL_REQUIRED` whose last SUNAT answer is
  code 1, parked there by BR-F07 (`invoices.rule_id = RULE_EXHAUSTED`, BR-F07; that also holds a portal's wrong or invalid XML, which is fine: no PDF was
  obtained), with no
  `pdf` file row, and a photo that is still a file on disk. Code 0, no answer, another rule or no photo never qualify.
- **The early row is capture's own.** An early-filed receipt (R-5.9) has a pending row in its flow's Google sheet.
  That is capture's sheet, not Gastos's book (`expenses_book`), and `in_gastos` reads only Gastos's: the same double
  already exists for every `DONE` receipt, so this plan adds none (the "never a second row" proof is about Gastos's
  book).
- **A row can change under the capture invoice** before it opens: [Anular] (`CANCELLED`), [Reintentar]
  (`FETCHING_DOCS`) or the PDF arriving (`DONE`). Step 3 re-checks before it opens.
- **Decisions taken from the Opus review (recommended answers, the PR says so):** (a) a photo-only row never settles
  to an expense that awaits an invoice (R-G63) and no receipt's PDF auto-files on a photo-backed expense
  (`_AWAITING` excludes it): its own capture invoice is the only way its PDF arrives (a sender's upload to the
  `MANUAL_REQUIRED` invoice, [Reintentar], a mail or Perunio all end on that invoice); (b) capture writes no currency,
  so a photo-only row is asked once (GA-612) like any receipt with no currency; the owner taps for line 135;
  (c) [Anular] stays; voiding the capture invoice does not cancel an expense Gastos already made (the owner cancels it
  in Gastos); (d) the SUNAT answer can change after the message was chosen: the lookup uses the answer at lookup
  time and the plan accepts the difference; (e) a ticket with several photos files the first; (f) a PDF that returns
  as a separate capture invoice of the same document is `known` and is not attached (shortcut, noted in the PR).
- **The mark is the existing one**: the expense is opened with `invoice_state = 'missing'` (card, folder and book
  concept already say the invoice is pending, GA-618). The photo is filed on it as a document of kind `other` with
  the fixed label `Foto del comprobante` (`PHOTO_LABEL`), which tells "photo stands in" from a plain missing invoice.
- **A later PDF** (the same capture invoice finishing `DONE`, a mail, a Perunio download) reaches the same expense:
  a mail or another invoice already attaches to an expense missing its invoice (R-G63, `mail_filing`); the new part
  is the same capture invoice becoming `DONE` after its row was opened. Filing the PDF sets `invoice_state = 'filed'`
  and clears the mark. Never a second expense or book row: the receipt row is keyed by the invoice id.
- **Month check (R-G19)**: recommended answer, an expense marked by the photo label is listed by name
  (`month_check.py`) and does not block closing the month (`ops/reconcile_month_done.py`, step 8). The owner has not spoken on it; the PR puts it first in its notes.

## Step 1: the sender's message for a confirmed receipt registered with its photo `[inline: capture change, user-facing copy]`

Files: `src/invoicebot/pipeline/manual_message.py`, `src/invoicebot/pipeline/fetch.py`,
`src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`, `specs/06-business-rules.md`,
`tests/unit/test_manual_message.py`, `tests/integration/test_pipeline_fetch.py`.

`_exhausted` passes whether SUNAT's last answer is code 1 (`sunat_answer` + `accepted`) and a pending row exists
(`pending_row`, capture's own fact that the receipt was registered). Then `manual_message` returns a second text of
the same rule BR-F07 (same rule id, so the WhatsApp template slot `manual_required` is unchanged): it says capture
registered the receipt with its photo and a PDF can still be sent; it does not ask for the PDF as a task and says
nothing of Gastos. [Reintentar] and [Anular] stay; "Te envío el PDF" is BR-F13's and is not claimed. State, rule id
and gap raising do not change.

Test: `uv run pytest -q tests/unit/test_manual_message.py tests/unit/test_catalog_texts.py tests/unit/test_rules_parity.py tests/unit/test_text_samples.py tests/integration/test_pipeline_fetch.py`
Cases: code 1 with a pending row gives the new text; code 1 without a pending row, code 0 and no answer give BR-F07's
text unchanged.

## Step 2: lookup takes the photo-only receipt `[inline: design of the capture read side]`

Files: `src/invoicebot/kernel/capture_lookup.py`, `tests/integration/test_kernel_capture_lookup.py`.

`_COMPANY_SQL` takes `state = DONE`, or `state = MANUAL_REQUIRED` with `rule_id = RULE_EXHAUSTED` (imported from
`pipeline.manual_message`), `sunat_status_json->>'estado_cp' = '1'`, no `files` row of kind `pdf` and a `files` row
of kind `photo` with a `local_path`. The first photo is kept only when `is_file()`; a gone one leaves the receipt out.
`CompanyReceipt` gets `photo_path: Path | None`, set only for the second case; `pdf_path` stays None. Also
`state_of(conn, invoice_id, data_dir)` returning capture's current `(state, has_pdf, has_photo)` for the refresh of
step 4 (read-only).

Test: `uv run pytest -q tests/integration/test_kernel_capture_lookup.py`
Cases: DONE with PDF (unchanged); MANUAL_REQUIRED code 1 with photo (taken, photo_path set, pdf None); code 0, no
SUNAT answer, no photo or a photo gone from disk, another rule id, a pdf row, a claim holding it (each not taken);
`state_of` for DONE, CANCELLED and a deleted invoice.

## Step 3: Gastos keeps its own copy of the photo `[inline: touches the copy folder's rules, R-G61]`

Files: `src/invoicebot/modules/expenses/drive.py`, `src/invoicebot/modules/expenses/capture_take.py`,
`tests/integration/test_expenses_drive.py`, `tests/integration/test_expenses_capture_take.py`.

`drive.keep_captured_photo` and `read_captured_photo` write and read `<id>.jpg` or `<id>.png` (by the source's
suffix, as `wiring/receipts.py` does) in the same folder with the same staging, link check and sweep
(`_CAPTURED_NAME` matches the image names too). `capture_take` keeps the photo copy when `pdf_path` is None and
`photo_path` is set; the row is saved `waiting` with no currency read. When both copies exist the PDF wins.

Test: `uv run pytest -q tests/integration/test_expenses_drive.py tests/integration/test_expenses_capture_take.py`
Cases: a photo-only receipt is saved `waiting` and its copy exists; a vendor in `dropped` saves no copy; the sweep
removes the copy of a closed row and keeps one of an open row; a symlinked folder writes nothing; both copies: read
returns the PDF.

## Step 4: refresh a waiting photo row from capture, and keep it out of the awaiting-invoice match `[inline: lifecycle]`

Files: `src/invoicebot/modules/expenses/capture_take.py`, `src/invoicebot/modules/expenses/capture_store.py`,
`src/invoicebot/modules/expenses/capture_task.py`, `tests/integration/test_expenses_capture_take.py`,
`tests/integration/test_expenses_capture_task.py`.

In `take`, for each photo-only row still `waiting`, `asked` or `ready` (no expense yet), read `state_of`: a deleted
or `CANCELLED` invoice forgets the row as `_forget_gone` does (the person who tapped is told when the row was
`ready`/`asked`); `DONE` with a PDF swaps the copy for the PDF's, so the receipt goes on as an ordinary one; any other
state (fetching, delivering, parked again) leaves the row as it is this run. `capture_task._decide_waiting` skips the
awaiting-invoice settlement for a photo-only row, and `_AWAITING` and `_open._already_there` exclude expenses that
carry the `PHOTO_LABEL` document (`PHOTO_LABEL` lives in `names.py`).

Test: `uv run pytest -q tests/integration/test_expenses_capture_take.py tests/integration/test_expenses_capture_task.py`
Cases: cancelled invoice forgets the row; deleted invoice forgets it; back to fetching keeps it untouched; DONE with
PDF swaps the copy and the row opens as ordinary; a photo-only row next to an expense awaiting an invoice is not
settled to it and is asked as usual; a second receipt of a vendor with a photo-backed expense is not held behind it.

## Step 5: opening files the photo, once, and says so `[inline: user-facing copy, GA text]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `src/invoicebot/modules/expenses/texts_es.py`,
`src/invoicebot/modules/expenses/names.py`, `specs/erp/mvp4a/spec.md`,
`tests/integration/test_expenses_capture_open.py`.

For a row with only a photo copy `_create` opens the expense with `invoice_state = 'missing'` (as GA-618 does today),
`_file_invoice` files the photo as a document of kind `other` labelled `PHOTO_LABEL` through `api.file_document`
(kind `other`, jpg/png and image mime are accepted, `api.py:144,188`), skipped when the expense already carries that
document, so a re-run adds no second photo. The closing text is a new GA text (numbered from the catalog at build
time): the receipt was registered with its photo, the invoice is pending, a PDF can still arrive.

Test: `uv run pytest -q tests/integration/test_expenses_capture_open.py`
Cases: a photo-only receipt opens one expense, `invoice_state` missing, one `other` document with the label, one book
row, the bank line links as for any expense, the new text sent once; the opening re-run after `_tell` found no sheet
row yet adds no second photo, expense, row or message; a receipt with a PDF opens as before (GA-617).

## Step 6: a later PDF of the same capture invoice attaches `[inline: new path in the capture task]`

Files: `src/invoicebot/kernel/capture_lookup.py`, `src/invoicebot/modules/expenses/capture_late.py` (new),
`src/invoicebot/modules/expenses/capture_task.py`, `src/invoicebot/modules/expenses/capture_take.py`,
`tests/integration/test_expenses_capture_late.py` (new), `tests/integration/test_expenses_capture_task.py`.

`capture_late.attach` runs from `capture_task.run` inside the same per-item guard as the other steps: for each `done`
row whose expense is not cancelled, still has `invoice_state = 'missing'` and carries the `PHOTO_LABEL` document, when
capture's invoice is now `DONE` with a kept PDF, keep the copy and file it as the invoice through
`invoices.file_candidate` (so the book concept, the folder's PENDIENTE suffix and GA-019 follow, as for any invoice),
all within one call; the sweep also keeps copies of such `done` rows (`open_rows` or a sibling query). Filing sets
`invoice_state = 'filed'`; the photo document stays. `InvoiceAlreadyFiled` and a cancelled or merged expense are left
alone.

Test: `uv run pytest -q tests/integration/test_expenses_capture_late.py tests/integration/test_expenses_capture_task.py`
Cases: PDF arrives: the expense is filed, the concept and folder lose the pending mark, still one expense and one book
row; not arrived: nothing happens and nothing is sent; filed by another path meanwhile: left alone; a cancelled
expense does not break the task; running twice files once; the copy survives the next run's sweep until filed.

## Step 7: the month check names it `[inline: owner question, recommended answer]`

Files: `src/invoicebot/modules/expenses/month_check.py`, `tests/integration/test_expenses_month_check.py`.

`Findings.missing_invoices` (line 179 at writing) lists the photo-backed expense by name as "con foto, sin PDF".

Test: `uv run pytest -q tests/integration/test_expenses_month_check.py`
Cases: a photo-backed missing expense is named as such; a plain missing-invoice expense behaves as before.

## Step 8: the month does not wait for it `[inline: owner question, recommended answer]`

Files: `src/invoicebot/ops/reconcile_month_done.py`, `src/invoicebot/cli.py`,
`tests/integration/test_reconcile_month_done.py`.

`_WITHOUT_DOCUMENT_SQL` counts a linked bank line whose expense has `invoice_state = 'missing'`; add a `NOT EXISTS` on
a document labelled with the photo label, passed in from `cli.py` the way `pending_mark` is (ops cannot import an ERP
module). `MonthDone.ok` then ignores such expenses and still counts every other missing invoice.

Test: `uv run pytest -q tests/integration/test_reconcile_month_done.py`
Cases: a photo-backed expense does not fail `ok`; a plain missing invoice still does.

## Step 9: specs and diagrams `[inline: spec text and diagrams]`

Files: `specs/05-open-questions.md`, `specs/erp/mvp4a/spec.md`, `specs/06-business-rules.md`,
`docs/architecture.md`, `docs/platform-map.md`.

D260 point (3) becomes "Built"; R-G57 takes `MANUAL_REQUIRED` code 1 with a photo as well as `DONE`; the new GA text;
R-G19's note; the decisions (a) to (f) above. Check BR-F07, R-5.5 and R-5.9 for any sentence that says such a receipt
is never an expense. Update "Decision flow of a company receipt" (flowchart and table) and the platform map.

Test: `uv run pytest -q tests/unit/test_rules_parity.py tests/unit/test_text_samples.py`

## RECON NOTE (goes in the PR)

After the merge and a deploy, on live: capture #114 sits in `MANUAL_REQUIRED` (BR-F07) with code 1 and its photo, so
the Gastos task takes it by itself (`created_at` after the table's `since`). It has no currency, so the owner gets one
GA-612 question for bank line 135 and answers it; then the expense opens with the photo and the pending mark. The
recon session checks: one expense with the photo and the pending-invoice mark, bank line 135 linked, GA text received;
then a PDF sent later (upload to the invoice, or [Reintentar]) attaches to the same expense. Before relying on "capture's
early row is not Gastos's book", check on the host that flow A's `google_sheets` target is not `expenses.book.spreadsheet_id`.
