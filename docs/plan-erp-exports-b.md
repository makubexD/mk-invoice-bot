# Plan: ERP exports, part 2: documents and closing (E6b `erp-exports-b`)

Spec: `specs/erp/mvp3/spec.md`, R-E21 to R-E30 and the E6b parts of §2 to §5. Lane `exports`.

## Preconditions

`docs/plan-erp-exports-a.md` finished and merged. If not, stop and say so. Its rules for every step apply: read its
"Preconditions" section first. Before `exports` is used for documents: P4 (the packing list template).

## Step 1: the migration and the net weight `[inline: schema, cross-module]`

Files: `migrations/versions/<next>_exports_documents.py`, `modules/catalog/api.py`, `products.py`, `rights.py`,
`tests/integration/test_schema.py`, `tests/integration/test_catalog_api_exports.py`.

- `exports_documents`, `exports_weights` and the products' `net_weight_kg`; `catalog.api` reads and sets it
  (`embarques` may set only this), with an audit row.
- Cases: 0 and 1,000 kg refused; a merged product keeps the surviving weight, else takes the other's.
- Test: `uv run pytest -q tests/integration/test_schema.py tests/integration/test_catalog_api_exports.py`.

## Step 2: the weighbridge ticket `[inline: untrusted document]`

Files: `modules/exports/ticket.py`, `screens_ticket.py`, `handler.py`, `steps.py`,
`tests/unit/test_exports_ticket.py`, `tests/integration/test_exports_ticket_chat.py`.

- R-E21: the weight beside "Peso Neto" (with or without separators, kg only), else EM-040; the checks of `checks.py`;
  EM-041, EM-042.
- Cases: `22,100 kg` and `22100` read; a tare-sized or absent value is asked; the seal question's both answers; a third
  seal stored; the guide's weight is untouched.
- Test: `uv run pytest -q tests/unit/test_exports_ticket.py tests/integration/test_exports_ticket_chat.py`.

## Step 3: the weights spread `[inline: arithmetic of a customs document]`

Files: `modules/exports/packing.py`, `screens_packing.py`, `handler.py`, `tests/unit/test_exports_packing.py`,
`tests/integration/test_exports_weights.py`.

- The pure spread of R-E23 with `Decimal`, and the questions of R-E22 (EM-043, EM-044).
- Cases: half up: nets 7200, 1872, 2240, 2000 with 22100 give 11953.13, 3107.81, 3718.75 and the last takes the rest so the sum
  is 22100.00; one line; a line without product is asked and kept on the operation; a catalog line is asked once ever;
  net above the ticket gets EM-044; a line in a unit other than the product's export unit is asked and not saved in the
  catalog; "Corregir" asks every weight again.
- Test: `uv run pytest -q tests/unit/test_exports_packing.py tests/integration/test_exports_weights.py`.

## Step 4: the packing list file `[inline: Drive template]`

Files: `modules/exports/packing_file.py`, `screens_packing.py`, `module.py`, `settings.py`, `erp_seams.py`,
`config/erp.example.yaml`, `docs/runbook.md`, `tests/integration/test_exports_packing_file.py`.

- Copy the template, `write_named`, `export_tab_pdf`, save in `4_Documentos`. Read how sales' `proforma.py` and
  `drive.py` do it and keep the same retry behaviour; do not import them.
- Check the paper size `export_tab_pdf` asks for: R-E23 needs one letter page. If it is fixed to another size, add the
  size to the port with the proforma's as the default.
- The runbook lists the named ranges.
- Cases: unused rows are blank; more lines than the range gets EM-046; a retry replaces the unsent file and never makes
  a second; a missing named range is a clear failure, EM-064.
- Test: `uv run pytest -q tests/integration/test_exports_packing_file.py`.

## Step 5: the invoice `[inline: money document check]`

Files: `modules/exports/invoice.py`, `screens_invoice.py`, `handler.py`, `steps.py`,
`tests/unit/test_exports_invoice.py`, `tests/integration/test_exports_invoice_chat.py`.

- R-E24: EM-047 to EM-049; the document number read, else EM-065.
- Cases: all `✓`; two proforma lines merged into one is `✗`; an extra line in XML is `✗`; another currency; a photo
  that reads nothing is `?` and only the admin may "Está bien"; a stale "Está bien" after a new upload does nothing.
- Test: `uv run pytest -q tests/unit/test_exports_invoice.py tests/integration/test_exports_invoice_chat.py`.

## Step 6: credit notes `[inline: money documents]`

Files: `modules/exports/screens_invoice.py`, `invoice.py`, `handler.py`, `tests/integration/test_exports_credit.py`.

- R-E25: EM-050 to EM-052.
- Cases: note and new invoice that add up; that do not; a note with no new invoice; the total asked when unread
  (EM-067).
- Test: `uv run pytest -q tests/integration/test_exports_credit.py`.

## Step 7: sent by hand, versions closed, the reminder `[inline: state and time rules]`

Files: `modules/exports/screens_send.py`, `reminders.py`, `screens_version.py`, `handler.py`,
`tests/integration/test_exports_sent.py`.

- R-E26: EM-053, EM-054, "Ya los envié" calls `close_versions`. Adopting a version (R-E20) remakes an unsent packing
  list and re-runs the invoice check.
- Cases: versions closed after sending, from both modules; the reminder at 18:00 then each morning; none once sent; a
  new version before sending remakes the list and marks the invoice unchecked.
- Test: `uv run pytest -q tests/integration/test_exports_sent.py`.

## Step 8: the BL comparison `[inline: untrusted document, judgment]`

Files: `modules/exports/bl.py`, `screens_bl.py`, `handler.py`, `tests/unit/test_exports_bl.py`.

- R-E27's values from the operation, the proforma and the ticket, through `checks.py`; each line's cases looked for in
  the rows near its description.
- Cases: all `✓`; weight off by 90 kg; one line's cases wrong; a description not found is `?`, never `✗`.
- Test: `uv run pytest -q tests/unit/test_exports_bl.py`.

## Step 9: approval, correction and reminder `[inline: approval rights]`

Files: `modules/exports/screens_bl.py`, `reminders.py`, `steps.py`, `handler.py`,
`tests/integration/test_exports_bl_chat.py`.

- R-E27 and R-E28: EM-055 to EM-059.
- "Ya lo aprobé", "Zarpó" and the final BL stop the reminder.
- Cases: a draft with nothing read gets EM-056; a non-admin sees the comparison and no "Conforme"; "Aprobar igual" asks twice and audits; a new draft clears
  the approval; an old "Conforme" press on a replaced draft does nothing; the reminder every 4 hours inside the window.
- Test: `uv run pytest -q tests/integration/test_exports_bl_chat.py`.

## Step 10: seal change, sailing and closing `[inline: state rules]`

Files: `modules/exports/screens_close.py`, `screens_card.py`, `steps.py`, `handler.py`,
`tests/integration/test_exports_close.py`.

- R-E29 and R-E30: EM-060 to EM-063.
- Cases: a new seal remakes the list and clears the approval but keeps versions closed; the DAM closes; a closed
  operation takes a file and offers no step; reminders gone.
- Test: `uv run pytest -q tests/integration/test_exports_close.py`.

## Step 11: both channels, docs and finish `[inline: finish]`

Files: `tests/integration/test_exports_flow.py`, `docs/architecture.md`, `docs/runbook.md`, `docs/plan-erp.md`.

- Extend the flow to closing, on both channels.
- Full gate of `CLAUDE.md`, then `py-code-reviewer` and `py-security-auditor` on the whole diff.
- Test: `uv run pytest -q tests/integration/test_exports_flow.py`.
