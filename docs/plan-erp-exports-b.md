# Plan: ERP exports, part 2: documents and closing (E6b `erp-exports-b`)

Spec: `specs/erp/mvp3/spec.md`, R-E21 to R-E30, R-E37 to R-E39 and the E6b parts of §2 to §5. Lane `exports`.

## Preconditions

`docs/plan-erp-exports-a.md` finished and merged (#183). Its rules for every step apply: read its "Preconditions"
section first. Before `exports` is used for documents: P4.

Layout reference for steps 6 and 7, local and private:
`~/WorkspaceMaku/GhProjectsPublished/mk-invoice-erp-private/mockups/packing-list-test/draw.py`. Its positions are
points from the top left on a letter page. Keep the layout, written cleanly. Never copy its texts, numbers, images,
header curves or sample files into the repository: it is public.

## Step 1: exports on the shared screen table `[inline: refactor]`

Files: `modules/exports/screens.py`, `handler.py`.

- `kernel.screens.ScreenTable`, as `docs/plan-erp-code-health.md` ("Done") asks. No behaviour change, no test edited.
- Test: `uv run pytest -q tests/integration/test_exports_*.py tests/unit/test_exports_*.py`.

## Step 2: the migration and the net weight `[inline: schema, cross-module]`

Files: `migrations/versions/<next>_exports_documents.py`, `modules/catalog/api.py`, `products.py`, `rights.py`,
`tests/integration/test_schema.py`, `tests/integration/test_catalog_api_exports.py`.

- `exports_documents` (with `packing_sheet_id`), `exports_weights`, `exports_images` and the products'
  `net_weight_kg`; `catalog.api` reads and sets it (`embarques` may set only this), with an audit row.
- Cases: 0 and 1,000 kg refused; a merged product keeps the surviving weight, else takes the other's.
- Test: `uv run pytest -q tests/integration/test_schema.py tests/integration/test_catalog_api_exports.py`.

## Step 3: the weighbridge ticket `[inline: untrusted document]`

Files: `modules/exports/ticket.py`, `screens_ticket.py`, `handler.py`, `steps.py`,
`tests/unit/test_exports_ticket.py`, `tests/integration/test_exports_ticket_chat.py`.

- R-E21: the weight beside "Peso Neto" (with or without separators, kg only), else EM-040; the checks of `checks.py`;
  EM-041, EM-042.
- Cases: `22,100 kg` and `22100` read; a tare-sized or absent value is asked; the seal question's both answers; a third
  seal stored; the guide's weight is untouched.
- Test: `uv run pytest -q tests/unit/test_exports_ticket.py tests/integration/test_exports_ticket_chat.py`.

## Step 4: the weights spread `[inline: arithmetic of a customs document]`

Files: `modules/exports/packing.py`, `screens_packing.py`, `handler.py`, `tests/unit/test_exports_packing.py`,
`tests/integration/test_exports_weights.py`.

- The pure spread of R-E23 with `Decimal`, and the questions of R-E22 (EM-043, EM-044).
- Cases: half up: nets 7200, 1872, 2240, 2000 with 22100 give 11953.13, 3107.81, 3718.75 and the last takes the rest
  so the sum is 22100.00; one line; a line without product is asked and kept on the operation; a catalog line is asked
  once ever; net above the ticket gets EM-044; a line in a unit other than the product's export unit is asked and not
  saved in the catalog; "Corregir" asks every weight again.
- Test: `uv run pytest -q tests/unit/test_exports_packing.py tests/integration/test_exports_weights.py`.

## Step 5: the list's data and its Sheet rows `[inline: parser of typed input]`

Files: `modules/exports/packing_data.py`, `texts_es.py`, `tests/unit/test_exports_packing_data.py`.

- A frozen `PackingList` (parties, shipment facts, page words, lines), `to_rows` and `from_rows`, pure; the page
  words EM-301 to EM-328 with their text kinds (EM-301 and EM-304 multi-line). `from_rows` raises one error naming
  the cell (`B12`) and its row's name. Limits (lines 500, description 120, other values 90, remarks 200) live here.
  `with_lines` and `with_seals` change only those cells (E-D453).
- Cases: a round trip is equal; a removed row, an empty required value, text in a number, a negative or zero
  quantity or weight, a too long description, a seller of "-", an empty page word, 501 lines are each refused and
  named; "-" in another word is empty; a typed gross total unlike the lines is kept and reported as a difference, not
  refused; a freshly spread list reports none; `with_seals` keeps an edited word.
- Test: `uv run pytest -q tests/unit/test_exports_packing_data.py`.

## Step 6: reportlab, the fonts and the first page `[inline: layout judgment, new dependency]`

Files: `pyproject.toml`, `uv.lock`, `deploy/Dockerfile`, `.github/workflows/ci.yml`,
`modules/exports/packing_pdf.py`, `tests/unit/test_exports_packing_pdf.py`.

- Add reportlab with the `py-add-package` skill, pinned; a mypy override with its reason if it has no types.
- `fonts-crosextra-carlito` and `fonts-liberation` in the final image stage and in every CI job that runs tests. The
  fonts are found by file name under `/usr/share/fonts` and `~/.local/share/fonts`; a missing one is an error that
  names it. On this machine Carlito goes in `~/.local/share/fonts`, no sudo.
- `draw(list, images) -> bytes`, pure and synchronous, the one-page layout of the reference with every word from
  `list`, column titles wrapped to their columns, images optional.
- Cases (text read back with pypdfium2, synthetic data): one letter page; every word and value is on it; no image
  still draws; half up in the totals (`2.675` shows `2.68`); an empty word prints nothing.
- Test: `uv run pytest -q tests/unit/test_exports_packing_pdf.py`.

## Step 7: any number of lines `[inline: layout judgment]`

Files: `modules/exports/packing_pdf.py`, `tests/unit/test_exports_packing_pdf.py`.

- R-E38's page split; letterhead and images on every page, column titles repeated, closing block on the last only.
- Cases: 1, 11, 12, 25, 40 and 80 lines: every line appears once and in order; totals and "Signature & Stamp" only on
  the last page; the last page has at least one line; "Page i of n" only when n > 1.
- Look at a rendered page of 3, 12 and 40 lines beside the reference's `compare_18.png` before committing.
- Test: `uv run pytest -q tests/unit/test_exports_packing_pdf.py`.

## Step 8: the Sheet port `[inline: Google API]`

Files: `kernel/storage.py`, `erp_google/drive.py`, the fake folders under `tests/`,
`tests/unit/test_erp_google_drive.py`.

- `Folders.create_spreadsheet(folder_id, name) -> str`: an entry of that name already there is returned.
- Cases: created with the spreadsheet type; a second call makes no second file; 403 refused, 503 retryable.
- Test: `uv run pytest -q tests/unit/test_erp_google_drive.py`.

## Step 9: the images from /admin `[inline: untrusted image, cross-module]`

Files: `kernel/live_settings.py`, `modules/admin/` (the settings step and handler), `modules/exports/images.py`,
`module.py`, `texts_es.py`, `tests/unit/test_exports_images.py`, `tests/integration/test_admin_image_setting.py`.

- R-E39: an image setting kind with callbacks (admin never imports exports); three settings in "Embarques". Size is
  checked before decoding; Pillow checks and re-encodes as PNG, off the event loop. The change is audited.
- Cases: PNG and JPEG stored; a PDF, a GIF, a file over 3 MB, 4001 pixels and broken bytes refused, the old image
  kept; text sent instead of a file is refused; a non-admin cannot reach it.
- Test: `uv run pytest -q tests/unit/test_exports_images.py tests/integration/test_admin_image_setting.py`.

## Step 10: making the list in the chat `[inline: Drive, state]`

Files: `modules/exports/packing_file.py`, `screens_packing.py`, `module.py`, `docs/runbook.md`,
`tests/integration/test_exports_packing_file.py`.

- R-E23 and R-E37: prefill from the operation, the agreed version, the customer card and the texts in use; create the
  Sheet (its first tab, whatever its name), write, draw in a thread, save in `4_Documentos`; EM-045, EM-083, EM-084.
  Retry behaviour as sales' `proforma.py` and `drive.py`; do not import them. The runbook says how P4 is done.
- Cases: first list makes one Sheet and one PDF; "Nuevo PDF" prints an edit made in the Sheet; a bad cell gets EM-083
  and the old PDF stays; a difference warns; a retry replaces the unsent file and never makes a second; a sent list
  becomes `_2`; "Corregir" keeps an edited word; Drive down gets EM-064.
- Test: `uv run pytest -q tests/integration/test_exports_packing_file.py`.

## Step 11: the invoice `[inline: money document check]`

Files: `modules/exports/invoice.py`, `screens_invoice.py`, `handler.py`, `steps.py`,
`tests/unit/test_exports_invoice.py`, `tests/integration/test_exports_invoice_chat.py`.

- R-E24: EM-047 to EM-049; the document number read, else EM-065.
- Cases: all `✓`; two proforma lines merged into one is `✗`; an extra line in XML is `✗`; another currency; a photo
  that reads nothing is `?` and only the admin may "Está bien"; a stale "Está bien" after a new upload does nothing.
- Test: `uv run pytest -q tests/unit/test_exports_invoice.py tests/integration/test_exports_invoice_chat.py`.

## Step 12: credit notes `[inline: money documents]`

Files: `modules/exports/screens_invoice.py`, `invoice.py`, `handler.py`, `tests/integration/test_exports_credit.py`.

- R-E25: EM-050 to EM-052.
- Cases: note and new invoice that add up; that do not; a note with no new invoice; the total asked when unread
  (EM-067).
- Test: `uv run pytest -q tests/integration/test_exports_credit.py`.

## Step 13: sent by hand, versions closed, the reminder `[inline: state and time rules]`

Files: `modules/exports/screens_send.py`, `reminders.py`, `screens_version.py`, `handler.py`,
`tests/integration/test_exports_sent.py`.

- R-E26: EM-053, EM-054; "Ya los envié" calls `close_versions`. While `sales_api.sending` says a version's mail is on
  its way it answers EM-039 and changes nothing (open from #183). Adopting a version (R-E20) writes the new lines in
  the Sheet of an unsent list (EM-085, "Nuevo PDF") and re-runs the invoice check.
- Cases: versions closed after sending, seen from both modules; a send on its way: EM-039, versions open, not marked
  sent; the reminder at 18:00 then each morning; none once sent; a new version before sending rewrites the Sheet's
  lines and marks the invoice unchecked.
- Test: `uv run pytest -q tests/integration/test_exports_sent.py`.

## Step 14: the BL comparison `[inline: untrusted document, judgment]`

Files: `modules/exports/bl.py`, `screens_bl.py`, `handler.py`, `tests/unit/test_exports_bl.py`.

- R-E27's values from the operation, the proforma and the ticket, through `checks.py`; each line's cases looked for in
  the rows near its description.
- Cases: all `✓`; weight off by 90 kg; one line's cases wrong; a description not found is `?`, never `✗`.
- Test: `uv run pytest -q tests/unit/test_exports_bl.py`.

## Step 15: approval, correction and reminder `[inline: approval rights]`

Files: `modules/exports/screens_bl.py`, `reminders.py`, `steps.py`, `handler.py`,
`tests/integration/test_exports_bl_chat.py`.

- R-E27 and R-E28: EM-055 to EM-059.
- "Ya lo aprobé", "Zarpó" and the final BL stop the reminder.
- Cases: a draft with nothing read gets EM-056; a non-admin sees the comparison and no "Conforme"; "Aprobar igual"
  asks twice and audits; a new draft clears the approval; an old "Conforme" press on a replaced draft does nothing; the
  reminder every 4 hours inside the window.
- Test: `uv run pytest -q tests/integration/test_exports_bl_chat.py`.

## Step 16: seal change, sailing and closing `[inline: state rules]`

Files: `modules/exports/screens_close.py`, `screens_card.py`, `steps.py`, `handler.py`,
`tests/integration/test_exports_close.py`.

- R-E29 and R-E30: EM-060 to EM-063.
- Cases: a new seal is written in the Sheet, offers the new PDF, clears the approval and keeps versions closed; the
  DAM closes; a closed operation takes a file and offers no step; reminders gone.
- Test: `uv run pytest -q tests/integration/test_exports_close.py`.

## Step 17: both channels, docs and finish `[inline: finish]`

Files: `tests/integration/test_exports_flow.py`, `docs/architecture.md`, `docs/runbook.md`, `docs/plan-erp.md`.

- Extend the flow to closing, on both channels.
- Full gate of `CLAUDE.md`, then `py-code-reviewer` and `py-security-auditor` on the whole diff.
- Test: `uv run pytest -q tests/integration/test_exports_flow.py`.
