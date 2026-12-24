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
6. Cancel, or an edit that changes the natural key or the flow, after the early row exists: the bot does not delete
   or rewrite the row. Default: it tells the admins which `Clave` to check and remove by hand (BR-D30), unless another
   live invoice now holds that `Clave`.
7. The early write fails or hangs (Google down, sign-in expired). Default: log it and go on; the row is written at
   delivery as today. It never parks or fails the invoice.
8. A PDF that never arrives: the row stays `PDF pendiente` and the invoice stays `MANUAL_REQUIRED`. Default: leave it.
9. Cancel after the early row, then the receipt is sent again with a better photo: Drive reuses the file by name, so
   Foto keeps the first photo. Default: accept it; an admin replaces the file by hand.

## Design

- The invoice keeps its state (`FETCHING_DOCS`, `WAITING_CAPTCHA`, `MANUAL_REQUIRED`). Early filing is not `DONE`, so
  fetch, uploads, retention and housekeeping work as today.
- A new job step `file_pending` runs the flow's Drive and Sheets sinks with no PDF. Nothing is unlinked, so the later
  delivery uploads the same photos: Drive reuses names and Sheets upserts by `Clave` (R-6.3). Same row, Foto intact.
- One worker runs one job at a time, and `file_pending` is queued before `fetch`, so it runs first. Only chat commands
  and buttons can change the invoice while it runs.
- `invoices.pending_row_key` and `pending_row_flow` are written **before** the sinks run, so a cancel during the Google
  calls still sees them. The row is an **orphan** when the invoice is cancelled, its key differs, or its flow writes to
  another sheet (`spreadsheet_id` and `tab` differ).
- Known limits: a `FAILED` invoice keeps its row, with no BR-D30; `/reprocesar` does not retry a failed early write;
  housekeeping can delete a cancelled invoice's queued notice; a date edit that SUNAT confirms twice (or a live
  template using `razon_social`) can leave a second set of Drive files.

## Step 1: specs and platform map `[inline: judgment, spec wording]`

Files: `specs/02-requirements.md`, `specs/05-open-questions.md`, `docs/platform-map.md`.

- Add D251 (the design above; next free number is checked with `grep -oh 'D25[0-9]' specs/*.md`), the nine questions
  with their defaults, and the known limits.
- Note under R-5.9 that it is built for flows with `deliver_without_docs` and SUNAT code 1 (D251).
- Platform map: the early filing flow and the `file_pending` step.

Test: none (docs only).

## Step 2: record the early row `[worker]`

Files: `migrations/versions/0088_pending_row_key.py`, `src/invoicebot/store/invoices.py`,
`tests/integration/test_pending_row_store.py`.

- Migration, expand only, after `0087`: add `invoices.pending_row_key TEXT` and `invoices.pending_row_flow TEXT`.
- `pending_row(conn, invoice_id) -> tuple[str, str] | None` (key, flow) and
  `set_pending_row(conn, invoice_id, row: tuple[str, str] | None) -> None`. Neither commits.

Cases: a new invoice reads `None`; a set row reads back; a second set replaces it; setting `None` clears it.

Test: `uv run pytest -q tests/integration/test_pending_row_store.py`

## Step 3: texts, rule and SUNAT predicate `[inline: user-facing copy]`

Files: `specs/06-business-rules.md`, `src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`, `src/invoicebot/sunat/verdict.py`,
`src/invoicebot/pipeline/fetch.py`.

- `PENDING_PDF_CELL = "PDF pendiente"` in `messages_es.py`.
- BR-D30 in spec 06 and in the catalog, shaped like BR-F31 (an admin notice): the early row's `Clave` no longer
  matches a live invoice (cancelled by the sender, or the key or sheet changed). Text:
  `⚠️ La fila con Clave {clave} en «{flow_label}» ya no corresponde a un comprobante vigente. Si está en la hoja, bórrala junto con sus archivos en Drive. Si el comprobante se volvió a enviar, no la borres.`
- Move `_SUNAT_ACCEPTED` from `fetch.py` to `verdict.py` as `accepted(estado_cp: int | None) -> bool`; the Perunio
  gate uses it (one home for "code 1").

Test: `uv run pytest -q tests/unit/test_rules_parity.py tests/unit/test_messages_es.py tests/unit/test_sunat_verdict.py tests/integration/test_pipeline_fetch.py`

## Step 4: the BR-D30 notice `[worker]`

Files: `src/invoicebot/pipeline/orphan_row.py`, `tests/integration/test_orphan_row.py`.

`release_orphan_row(conn, admins, invoice_id: int, row: tuple[str, str], flow_label: str) -> None`, in the caller's
transaction. It always clears the invoice's pending row. When another invoice, not `CANCELLED` or `FAILED`, holds
`natural_key = key` and its flow writes to the same sheet, it sends nothing and hands the row over: that holder gets
`set_pending_row(row)` if it has none, so its own cancel, edit and delivery checks cover the row. Otherwise it queues
BR-D30 to every admin with `queue_admin_alert` (`pipeline/outgoing.py`), as BR-F31 does. Never to the sender. The
same-sheet test is one function here, given the flows.

Cases: two admins get one message each, with the `Clave` and the flow label in it; no admins queues nothing; another
live invoice with that key in the same sheet queues nothing and takes the pending row; one in another sheet still
notifies; a cancelled holder of the key still notifies; a rolled-back transaction queues nothing.

Test: `uv run pytest -q tests/integration/test_orphan_row.py`

## Step 5: the early filing handler `[inline: design, shares delivery internals]`

Files: `src/invoicebot/pipeline/file_pending.py`, `src/invoicebot/pipeline/deliver_google.py`,
`src/invoicebot/pipeline/steps.py`, `tests/integration/test_pipeline_file_pending.py`.

- `steps.py`: `FILE_PENDING_STEP = "file_pending"`.
- `deliver_google.py`: make the input loader (taking the accepted states), the sink lookup and the sink runner public.
  The sink runner takes an optional cell override applied after the Drive links, before the row is written.
- `make_file_pending_handler(context, flow_resolver: FlowResolver = as_configured) -> Handler`:
  - The **whole body** is inside `try` / `async with asyncio.timeout(60)` / `except Exception`, as
    `pipeline/portal_probe.py` does: log `step failed` with the error type and invoice id, and complete the job. No
    retry, no park, `AuthRequired` included.
  - First, in one transaction with the invoice row locked:
    - With a stored `pending_row` that is orphaned (invoice `CANCELLED`, or its current key or sheet differs): call
      `release_orphan_row` (step 4), with the stored flow's label.
    - Go on only when all hold: `job.crashes == 0`; state in `FETCHING_DOCS`, `WAITING_CAPTCHA`, `MANUAL_REQUIRED`; the
      flow has `deliver_without_docs`, and `pdf` in the `required_docs` of `flow_resolver`'s flow; the stored SUNAT
      answer is `accepted`; no PDF is stored.
    - Store `(key, flow)` as the pending row.
  - Then run the sinks with the PDF cell set to `PENDING_PDF_CELL`. No state change, no message, no unlink, no write
    after.

Cases (fake Google, real Postgres):

- Code 1, `MANUAL_REQUIRED`, flag on: one row, PDF cell `PDF pendiente`, Foto link set, state unchanged, photos on
  disk, pending row stored, no outbox message.
- Flag off; `pdf` not in the resolved `required_docs`; code 3; never asked; a PDF already stored; state `DELIVERING`;
  `crashes=1`: no Google call in each.
- Sheets fails; `AuthRequired`; a sink that hangs past the cap (patched short); the loader raises: the job completes,
  the state is unchanged.
- Cancel during a fake sink call: the pending row is already stored.
- Then a PDF is stored, state `DELIVERING`, and the deliver handler runs: still one row (one append, one update), PDF
  cell holds the link, Foto link intact, state `DONE`.
- Runs again after the key changed, and after the flow changed (to another sheet, without the flag): BR-D30 names the old
  `Clave` and flow; a flow change that keeps the sheet sends none; a key change with code 0 notifies too.
- `CANCELLED` with a pending row: BR-D30, no Google call; running it twice sends one notice.

Test: `uv run pytest -q tests/integration/test_pipeline_file_pending.py tests/integration/test_pipeline_deliver_google.py`

## Step 6: register the step `[worker]`

Files: `src/invoicebot/app.py`, `tests/unit/test_app_wiring.py`.

`_google_deliver_handler` returns both handlers built on one `GoogleDeliverContext`, `(deliver, file_pending)`, or
`None`; `file_pending` gets `flow_resolver=effective_flow`, as fetch does. `_deliver_registry` registers
`FILE_PENDING_STEP` only when there is a Google deliverer. Update the existing callers in the test.

Cases: a Google flow registers `file_pending`; no Google sink registers none.

Test: `uv run pytest -q tests/unit/test_app_wiring.py tests/unit/test_app.py`

## Step 7: queue the step `[worker]`

Files: `src/invoicebot/pipeline/validate.py`, `config/example.yaml`, `tests/integration/test_pipeline_validate.py`.

- `_start_fetching`: enqueue `FILE_PENDING_STEP` **before** `FETCH_STEP`, in the same transaction, when the invoice's
  flow has `deliver_without_docs` **or** it has a `pending_row` (an edit may have moved it). The handler does the other
  checks.
- `example.yaml`: keep `false`, and say in the comment: files the row once SUNAT answers code 1, before the PDF (D251).

Cases: flag on queues `file_pending` with a lower job id than `fetch`; flag off queues none; flag off with a pending row
queues it.

Test: `uv run pytest -q tests/integration/test_pipeline_validate.py`

## Step 8: config check `[worker]`

Files: `src/invoicebot/config/models.py`, `tests/unit/test_config_models.py`.

A flow with `deliver_without_docs: true` and no `google_sheets` sink is rejected at load, with the flow named.

Cases: true with a Sheets sink loads; true without one raises; false without one loads.

Test: `uv run pytest -q tests/unit/test_config_models.py`

## Step 9: BR-D30 from cancels and delivery `[inline: touches three large modules]`

Files: `src/invoicebot/pipeline/actions.py`, `src/invoicebot/pipeline/route.py`,
`src/invoicebot/pipeline/deliver_google.py`, `tests/integration/test_pipeline_file_pending.py`.

- `_invalid_ok` (`actions.py`), which queues `fetch` itself: when there is a `pending_row`, enqueue
  `FILE_PENDING_STEP` before `FETCH_STEP`.
- `cancel_invoice`: after `set_state` (which holds the row lock), when the invoice has a `pending_row`, enqueue
  `FILE_PENDING_STEP` in the same transaction.
- `route.py`: the same where routing moves an invoice to `CANCELLED` (BR-E04 duplicate and the refusals BR-R05, BR-R07,
  BR-R08 and unmatched buyer).
- The delivery's `DONE` transaction: when the pending row is orphaned (key or sheet differs), call
  `release_orphan_row`; always clear it.

Cases: the sender's cancel of a filed invoice queues the step, and running it sends BR-D30; cancelling an unfiled one
queues nothing; a BR-E04 and a routing refusal after filing queue it; delivering under a changed key sends BR-D30 with
the old `Clave`; under the same key sends none and clears the pending row; cancel, resend, deliver sends no notice when
the job runs after the resend holds the key; cancel, resend, cancel the resend sends one BR-D30; an edited key answered
code 2 and accepted by the sender sends BR-D30 with the old `Clave` and files no early row.

Test: `uv run pytest -q tests/integration/test_pipeline_file_pending.py tests/integration/test_pipeline_deliver_google.py tests/integration/test_pipeline_actions.py tests/integration/test_commands.py tests/integration/test_pipeline_route.py`

## After merge (host steps, only on the owner's GO)

Set `deliver_without_docs: true` in the live flow A and reload the config. Then confirm with one new receipt that
SUNAT accepts: the row shows `PDF pendiente`, and after the PDF arrives the same row has its link.
Before turning it on, check that the live flow A `path` and `filename` use no `razon_social`. Before rolling back to an
older image, set the flag back to `false` and let the queue drain: an old image fails unknown steps.
