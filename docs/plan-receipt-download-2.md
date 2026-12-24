# Receipt download, phase 2: file a confirmed receipt before its PDF (R-5.9)

Roadmap: `docs/plan-receipt-download.md`. Done when: the sheet row exists before the PDF, and a PDF that arrives later
is attached to the same row.

## Questions for the owner

Each has a default, which the steps build. Change the plan before `/next` if you want another answer.

1. SUNAT codes: only code 1 files early (as D250), not code 3. Default: code 1.
2. A code 1 that arrives on a later SUNAT re-check, after validation: file then? Default: no.
3. Switch: the existing `deliver_without_docs` of a flow (today read by nothing) turns it on. It ships `false`.
4. Sender message at early filing? Default: none. The sender still gets the PDF request (BR-F07, BR-F13) and then the
   normal completion message.
5. Marker: the PDF cell says `PDF pendiente`. No new column.
6. Cancel, or an edit that changes the natural key, after the early row exists: the bot does not delete or rewrite the
   row. Default: it tells the admins which `Clave` to remove by hand (BR-D30).
7. The early write fails (Google down, sign-in expired). Default: log it and go on; the row is written at delivery as
   today. It never parks or fails the invoice.
8. A PDF that never arrives: the row stays `PDF pendiente` and the invoice stays `MANUAL_REQUIRED`. Default: leave it.

## Design

- The invoice keeps its state (`FETCHING_DOCS`, `WAITING_CAPTCHA`, `MANUAL_REQUIRED`). Early filing is not `DONE`, so
  fetch, uploads, `/reprocesar`, retention and housekeeping work as today.
- A new job step `file_pending` runs the flow's Drive and Sheets sinks with no PDF. Nothing is unlinked, so the later
  delivery uploads the same photos: Drive reuses names and Sheets upserts by `Clave` (R-6.3). Same row, Foto intact.
- One worker runs one job at a time, and `file_pending` is queued before `fetch`, so it runs first.
- `invoices.pending_row_key` records the `Clave` written early. It is what BR-D30 compares.
- Known limits: a cancel other than the sender's (BR-E04 duplicate after an edit, BR-D06 cap) sends no BR-D30; a crash
  between the sheet write and recording the key loses the record.

## Step 1: specs and platform map `[inline: judgment, spec wording]`

Files: `specs/02-requirements.md`, `specs/05-open-questions.md`, `docs/platform-map.md`.

- Add D251 (the design above; next free number is checked with `grep -oh 'D25[0-9]' specs/*.md`), the eight questions
  with their defaults, and the two known limits.
- Note under R-5.9 that it is built for flows with `deliver_without_docs` and SUNAT code 1 (D251).
- Platform map: the early filing flow and the `file_pending` step.

Test: none (docs only).

## Step 2: record the early row `[worker]`

Files: `migrations/versions/0088_pending_row_key.py`, `src/invoicebot/store/invoices.py`,
`tests/integration/test_pending_row_store.py`.

- Migration, expand only, after `0087`: `ALTER TABLE invoices ADD COLUMN pending_row_key TEXT`.
- `pending_row_key(conn, invoice_id) -> str | None` and `set_pending_row_key(conn, invoice_id, key: str) -> None`.
  Neither commits.

Cases: a new invoice reads `None`; a set key reads back; a second set replaces it.

Test: `uv run pytest -q tests/integration/test_pending_row_store.py`

## Step 3: texts, rule and SUNAT predicate `[inline: user-facing copy]`

Files: `specs/06-business-rules.md`, `src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`, `src/invoicebot/sunat/verdict.py`,
`src/invoicebot/pipeline/fetch.py`.

- `PENDING_PDF_CELL = "PDF pendiente"` in `messages_es.py`.
- BR-D30 in spec 06 and in the catalog, shaped like BR-F31 (an admin notice): the early row's `Clave` no longer
  matches a live invoice (cancelled by the sender, or the key changed). Text:
  `⚠️ La fila con Clave {clave} ya no corresponde a un comprobante vigente. Bórrala de la hoja, junto con sus archivos en Drive.`
- Move `_SUNAT_ACCEPTED` from `fetch.py` to `verdict.py` as `accepted(estado_cp: int | None) -> bool`; the Perunio
  gate uses it (one home for "code 1").

Test: `uv run pytest -q tests/unit/test_rules_parity.py tests/unit/test_messages_es.py tests/unit/test_sunat_verdict.py tests/integration/test_pipeline_fetch.py`

## Step 4: the BR-D30 notice `[worker]`

Files: `src/invoicebot/pipeline/orphan_row.py`, `tests/integration/test_orphan_row.py`.

`notify_orphan_row(conn, admins: Mapping[str, Profile], invoice_id: int, clave: str) -> None`: queue BR-D30 to every
admin through the outbox, in the caller's transaction, addressed the way BR-F31's notice is. Never to the sender.

Cases: two admins get one message each, with the `Clave` in it; no admins queues nothing; a rolled-back transaction
queues nothing.

Test: `uv run pytest -q tests/integration/test_orphan_row.py`

## Step 5: the early filing handler `[inline: design, shares delivery internals]`

Files: `src/invoicebot/pipeline/file_pending.py`, `src/invoicebot/pipeline/deliver_google.py`,
`src/invoicebot/pipeline/steps.py`, `tests/integration/test_pipeline_file_pending.py`.

- `steps.py`: `FILE_PENDING_STEP = "file_pending"`.
- `deliver_google.py`: make the input loader (taking the accepted states), the sink lookup and the sink runner public.
  The sink runner takes an optional cell override applied after the Drive links, before the row is written.
- `make_file_pending_handler(context: GoogleDeliverContext) -> Handler`:
  - Invoice `CANCELLED` with a `pending_row_key`: notify BR-D30. Done.
  - Otherwise file only when all hold: state in `FETCHING_DOCS`, `WAITING_CAPTCHA`, `MANUAL_REQUIRED`; the flow has
    `deliver_without_docs` and `pdf` in `required_docs`; the stored SUNAT answer is `accepted`; no PDF is stored.
  - Run the sinks with the PDF cell set to `PENDING_PDF_CELL`. No state change, no message, no unlink.
  - Any exception from the sinks, `AuthRequired` included: log `step failed` with the error type and invoice id, and
    complete the job. No retry, no park.
  - After the write, one transaction: notify BR-D30 for an earlier different key, store the new key, and notify for
    it too when the invoice is by now `CANCELLED`.

Cases (fake Google, real Postgres):

- Code 1, `MANUAL_REQUIRED`, flag on: one row, PDF cell `PDF pendiente`, Foto link set, state unchanged, photos on
  disk, key stored, no outbox message.
- Flag off; code 3; never asked; a PDF already stored; state `DELIVERING`: no Google call in each.
- Sheets fails: the job completes, the state is unchanged, no key stored. Same with `AuthRequired`.
- Then a PDF is stored, state `DELIVERING`, and the deliver handler runs: still one row (one append, one update), PDF
  cell holds the link, Foto link intact, state `DONE`.
- Runs again after the key changed: a second row, and BR-D30 names the first `Clave`.
- `CANCELLED` with a key: BR-D30, no Google call.

Test: `uv run pytest -q tests/integration/test_pipeline_file_pending.py tests/integration/test_pipeline_deliver_google.py`

## Step 6: queue and register the step `[worker]`

Files: `src/invoicebot/pipeline/validate.py`, `src/invoicebot/app.py`, `config/example.yaml`,
`tests/integration/test_pipeline_validate.py`.

- `_start_fetching`: when the invoice's flow has `deliver_without_docs`, enqueue `FILE_PENDING_STEP` **before**
  `FETCH_STEP`, in the same transaction. The handler does the other checks.
- `app.py`: register `file_pending` next to `deliver` in `_deliver_registry`, built from the same
  `GoogleDeliverContext`, only when a Google deliverer exists.
- `example.yaml`: keep `false`, and say in the comment: files the row once SUNAT answers code 1, before the PDF
  (D251).

Cases: flag on queues `file_pending` with a lower job id than `fetch`; flag off queues no `file_pending`.

Test: `uv run pytest -q tests/integration/test_pipeline_validate.py tests/unit/test_app.py`

## Step 7: config check `[worker]`

Files: `src/invoicebot/config/models.py`, `tests/unit/test_config_models.py`.

A flow with `deliver_without_docs: true` and no `google_sheets` sink is rejected at load, with the flow named.

Cases: true with a Sheets sink loads; true without one raises; false without one loads.

Test: `uv run pytest -q tests/unit/test_config_models.py`

## Step 8: BR-D30 from cancel and delivery `[inline: touches two large modules]`

Files: `src/invoicebot/pipeline/actions.py`, `src/invoicebot/pipeline/deliver_google.py`,
`tests/integration/test_pipeline_file_pending.py`.

- `cancel_invoice`: when the invoice has a `pending_row_key`, enqueue `FILE_PENDING_STEP` in the same transaction.
- The delivery's `DONE` transaction: when `pending_row_key` is set and differs from the delivered key, notify BR-D30.

Cases: cancelling a filed invoice queues the step, and running it sends BR-D30; cancelling an unfiled one queues
nothing; delivering under a changed key sends BR-D30 with the old `Clave`; under the same key sends none.

Test: `uv run pytest -q tests/integration/test_pipeline_file_pending.py tests/integration/test_pipeline_deliver_google.py`

## After merge (host steps, only on the owner's GO)

Set `deliver_without_docs: true` in the live flow A and reload the config. Then confirm with one new receipt that
SUNAT accepts: the row shows `PDF pendiente`, and after the PDF arrives the same row has its link.
