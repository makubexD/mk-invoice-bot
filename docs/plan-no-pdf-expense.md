# A confirmed receipt with no PDF becomes an expense with its photo (D260 point 3)

Brief: `backlog/claimed/1228-1825-expenses-1228-1746-confirmed-receipt-no-pdf-becomes-expense.md`. Owner decision
2026-12-28 ("Go ahead with your recommendations"). The worker is off: every step is inline.

## Design

- **Two sides.** Capture's end state does not change: the chain still ends in `MANUAL_REQUIRED` (BR-F07). Capture's
  one change is the sender's message (step 1), made as a capture change: a variant of BR-F07's text for a receipt
  SUNAT confirmed. Gastos reads through `kernel/capture_lookup.py` and never edits `pipeline/` or `rules/`.
- **"No PDF anywhere" is where the chain ends today**: an invoice in `MANUAL_REQUIRED` whose last SUNAT answer is
  code 1, parked there by BR-F07 (`invoices.rule_id = 'BR-F07'`, so not a buyer or document mismatch), with no
  `pdf` file row, and a photo that is still a file on disk. Code 0, no answer, another rule or no photo never qualify.
- **The early row is capture's own.** An early-filed receipt (R-5.9) has a pending row in its flow's Google sheet.
  That is capture's sheet, not Gastos's book (`expenses_book`), and `in_gastos` reads only Gastos's: the same double
  already exists for every `DONE` receipt, so this plan adds none (the "never a second row" proof is about Gastos's
  book).
- **A row can change under the capture invoice** before it opens: [Anular] (`CANCELLED`), [Reintentar]
  (`FETCHING_DOCS`) or the PDF arriving (`DONE`). Step 3 re-checks before it opens.
- **The mark is the existing one**: the expense is opened with `invoice_state = 'missing'` (card, folder and book
  concept already say the invoice is pending, GA-618). The photo is filed on it as a document of kind `other` with
  the fixed label `Foto del comprobante` (`PHOTO_LABEL`), which tells "photo stands in" from a plain missing invoice.
- **A later PDF** (the same capture invoice finishing `DONE`, a mail, a Perunio download) reaches the same expense:
  a mail or another invoice already attaches to an expense missing its invoice (R-G63, `mail_filing`); the new part
  is the same capture invoice becoming `DONE` after its row was opened. Filing the PDF sets `invoice_state = 'filed'`
  and clears the mark. Never a second expense or book row: the receipt row is keyed by the invoice id.
- **Month check (R-G19)**: recommended answer, an expense marked by the photo label is listed by name and does not
  block closing the month. The owner has not spoken on it; the PR puts it first in its notes.

## Step 1: the sender's message for a confirmed receipt with no PDF `[inline: capture change, user-facing copy]`

Files: `src/invoicebot/pipeline/manual_message.py`, `src/invoicebot/pipeline/fetch.py`,
`src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`, `specs/06-business-rules.md`,
`tests/unit/test_manual_message.py`.

`_exhausted` passes whether SUNAT's last answer is code 1 (`sunat_answer` + `accepted`). With code 1, `manual_message`
returns a new text (BR-F07b, catalogued next to BR-F07) that says the receipt was registered with its photo and that a
PDF can still be sent; it does not ask for the PDF as a task and keeps [Reintentar] and "Te envío el PDF". The
state, the rule id (`BR-F07`) and the gap raising do not change.

Test: `uv run pytest -q tests/unit/test_manual_message.py tests/unit/test_catalog_texts.py tests/unit/test_rules_parity.py tests/unit/test_text_samples.py`
Cases: code 1 gives the new text; code 0 or no answer gives BR-F07's text unchanged.

## Step 2: lookup takes the photo-only receipt `[inline: design of the capture read side]`

Files: `src/invoicebot/kernel/capture_lookup.py`, `tests/integration/test_capture_lookup.py`.

`_COMPANY_SQL` takes `state = DONE`, or `state = MANUAL_REQUIRED` with `rule_id = 'BR-F07'`,
`sunat_status_json->>'estado_cp' = '1'`, no `files` row of kind `pdf` and a `files` row of kind `photo` with a
`local_path`. The photo path is kept only when `is_file()`, as `delivered()` does; one that is gone leaves the
receipt out. `CompanyReceipt` gets `photo_path: Path | None`, set only for
the second case (first photo, by id); `pdf_path` stays None for it. A `DONE` receipt is unchanged.

Test: `uv run pytest -q tests/integration/test_capture_lookup.py`
Cases: DONE with PDF (unchanged, no photo_path); MANUAL_REQUIRED code 1 with photo (taken, photo_path set, pdf None);
MANUAL_REQUIRED code 0 (not taken); MANUAL_REQUIRED with no SUNAT answer (not taken); MANUAL_REQUIRED code 1 with no
photo or a photo gone from disk (not taken); MANUAL_REQUIRED code 1 with another rule id or a pdf row (not taken); a claim holding the receipt (not taken).

## Step 3: Gastos keeps its own copy of the photo `[inline: touches the copy folder's rules, R-G61]`

Files: `src/invoicebot/modules/expenses/drive.py`, `src/invoicebot/modules/expenses/capture_take.py`,
`tests/unit/test_expenses_drive.py`, `tests/integration/test_expenses_capture_take.py`.

`drive.keep_captured_photo` and `read_captured_photo` write and read `<id>.jpg` or `<id>.png` in the same folder
with the same staging, link check and sweep (`_CAPTURED_NAME` also matches the image names). `capture_take`
keeps the photo copy when `pdf_path` is None and `photo_path` is set; the saved row is `waiting` as for a PDF, with
no currency read (the currency stays capture's, else None).

Test: `uv run pytest -q tests/unit/test_expenses_drive.py tests/integration/test_expenses_capture_take.py`
Cases: a photo-only receipt is saved `waiting` and its copy exists; a vendor in `dropped` saves no copy; the sweep
removes the copy of a closed row and keeps one of an open row; a symlinked folder writes nothing.

## Step 4: opening files the photo and says so `[inline: user-facing copy, GA text]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `src/invoicebot/modules/expenses/texts_es.py`,
`specs/erp/mvp4a/spec.md` (the GA text list), `tests/integration/test_expenses_capture_open.py`.

When the row has only a photo copy: `_create` opens the expense with `invoice_state = 'missing'` (as GA-618 does
today), `_file_invoice` files the photo as a document of kind `other` labelled `PHOTO_LABEL` through
`api.file_document` (the same transactional path), and the closing message is a new text GA-6xx (numbered at build
time from the catalog) that says the receipt was registered with its photo and a PDF can still be sent; it does not
ask for the PDF as a task. [Reintentar] and "Te envío el PDF" are capture's and are unchanged.

Before `_create`, the opening re-reads capture's state of the invoice (`capture_lookup`): when it no longer
qualifies (voided, back to fetching, parked for another reason) the row is forgotten and no expense is made; when it
is now `DONE` with a kept PDF the PDF copy is kept and the receipt opens as an ordinary one. Check that
`api.file_document` accepts kind `other` with `jpg`/`png` and an image mime, and extend it only if it does not.

Test: `uv run pytest -q tests/integration/test_expenses_capture_open.py`
Cases: capture voids the invoice after the row waits (no expense); capture sends it back to fetching (no expense);
the PDF arrives before the opening (opens with the PDF, GA-617); a photo-only receipt opens one expense, `invoice_state` missing, one `other` document with the label, one
book row, the bank line links as for any expense, the new text is sent once; a receipt with a PDF opens as before
(GA-617); opening again after a failure makes no second expense, row or message.

## Step 5: a later PDF of the same capture invoice attaches `[inline: new path in the capture task]`

Files: `src/invoicebot/kernel/capture_lookup.py`, `src/invoicebot/modules/expenses/capture_task.py`,
`src/invoicebot/modules/expenses/capture_late.py` (new), `tests/integration/test_expenses_capture_late.py` (new).

`capture_lookup.delivered_pdfs(conn, invoice_ids, data_dir)` returns, among given invoice ids, those now `DONE` with
a kept PDF (read-only). `capture_late.attach` runs from the task: for each `done` row whose expense still has
`invoice_state = 'missing'` and carries the `PHOTO_LABEL` document, when its capture invoice now has a PDF, keep the
copy and file it as the expense's invoice with `api.file_document(kind="invoice", ...)` (same arguments as
`_file_invoice`). That sets `invoice_state = 'filed'`, which clears the mark everywhere it is derived. No new row.

Test: `uv run pytest -q tests/integration/test_expenses_capture_late.py`
Cases: PDF arrives, the expense is filed, the missing mark is gone, still one expense and one book row; the PDF
has not arrived (nothing happens, nothing is sent); an expense whose invoice was filed by another path meanwhile
(left alone, `InvoiceAlreadyFiled` swallowed as in `_file_invoice`); running twice files once. The task's sweep keeps the copy of a row that is about to be filed (it is in `open_ids`
until the row is `done`; read `capture_store.open_rows` before relying on it).

## Step 6: the month check lists it and does not block `[inline: owner question, recommended answer]`

Files: `src/invoicebot/modules/expenses/month_check.py`, `tests/integration/test_expenses_month_check.py`.

At `month_check.py` where `invoice_state == "missing"` is read (line 179 at writing): an expense carrying the
`PHOTO_LABEL` document is named in the check's list as "con foto, sin PDF" and is not counted among what blocks
closing. Read the code first; if missing invoices do not block today, only the naming is added.

Test: `uv run pytest -q tests/integration/test_expenses_month_check.py`
Cases: a photo-backed missing expense is listed by name and the month can close; a plain missing-invoice expense
behaves as before.

## Step 7: specs and diagrams `[inline: spec text and diagrams]`

Files: `specs/05-open-questions.md`, `specs/erp/mvp4a/spec.md`, `specs/06-business-rules.md`,
`docs/architecture.md`, `docs/platform-map.md`.

D260 point (3) becomes "Built"; R-G57 (line 150 of the mvp4a spec) takes `MANUAL_REQUIRED` code 1 with a photo as
well as `DONE`; the new GA text; R-G19's note. Check BR-F07, R-5.5 and R-5.9 for any sentence that says such a
receipt is never an expense. Update "Decision flow of a company receipt" (flowchart and table) and the platform map's
flow, module and gap lists.

Test: `uv run pytest -q tests/unit/test_rules_parity.py tests/unit/test_text_samples.py`

## RECON NOTE (goes in the PR)

After the merge and a deploy, on live: capture #114 sits in `MANUAL_REQUIRED` with code 1 and its photo, so the
Gastos task takes it by itself on its next run (no tap), subject to the receipt's date being after the table's
`since`. The recon session checks: one expense with the photo and the pending-invoice mark, bank line 135 linked,
GA text received; then a PDF sent later attaches to the same expense. If #114 was purged of its photo, resend it.
