# ERP exports follow-ups before `exports` is turned on

Four open points of PRs #188 and #189. Specs: `specs/erp/mvp3/spec.md`, `specs/erp/results/spec.md`. Branch
`erp/exports-followups`. Every step amends its rule and adds a dated decision. The DeepSeek worker is not used.

## Step 1: a seal change retires the BL's buttons `[inline: no DeepSeek worker]`

Files: `modules/exports/bl.py`, `screens_bl.py`, `reminders.py`, `specs/erp/mvp3/spec.md` (R-E29, E-D470),
`tests/integration/test_exports_bl_chat.py`.

- `bl.draft_arg(operation_id, held)` is the one argument of every button about a draft: operation, file and how many
  times a seal changed under it. `resealed` counts the change; `_current` accepts only the argument of now; the BL
  reminder's "Ya lo aprobé" uses the same.
- Cases: after a seal change the older "Aprobar igual" and its second ask approve nothing and show the card; the
  comparison opened again offers buttons that work.
- Test: `uv run pytest -q tests/integration/test_exports_bl_chat.py tests/integration/test_exports_reminders.py`.

## Step 2: closing asks first `[inline: no DeepSeek worker]`

Files: `modules/exports/screens_close.py`, `texts_es.py`, `specs/erp/mvp3/spec.md` (R-E30, E-D471),
`tests/integration/test_exports_close.py` (and any test that closes by filing the DAM).

- After "Zarpó" a filed DAM is kept and EM-069 asks, with "Cerrar operación" and "Volver". Anyone who works on
  `embarques` may close. The button names its DAM file; an older one only shows the card. To be asked again, the DAM
  is filed again.
- Cases: filing leaves the operation open; "Cerrar operación" closes it and says EM-061; a second press and an older
  DAM's button close nothing.
- Test: `uv run pytest -q tests/integration/test_exports_close.py tests/integration/test_exports_flow.py`.

## Step 3: a total typed by hand waits for the admin `[inline: no DeepSeek worker]`

Files: `migrations/versions/0045_exports_typed_totals.py`, `modules/exports/records.py`, `invoice.py`,
`screens_invoice.py`, `screens_card.py`, `texts_es.py`, `specs/erp/mvp3/spec.md` (R-E2, R-E25, E-D472),
`tests/integration/test_exports_credit.py`.

- `exports_files.typed_unconfirmed` is set when someone who may not accept types a number or total in a correction:
  a credit note's, or the
  new invoice's after it (the same step, the same hole).
- While such a total is counted and the sum matches the proforma, the invoice step stays open: EM-068 names the typed
  totals; the admin gets "Confirmar importes" there and on the card.
- The admin's confirm names the newest file, clears the marks and sums again. A total the admin types needs none.
- Cases: holder types the note's total, sum matches: step open, no confirm button; admin confirms from the card: step
  done by the admin; a holder cannot confirm; the admin typing settles at once; a mismatch still says EM-052.
- Test: `uv run pytest -q tests/integration/test_exports_credit.py tests/integration/test_exports_card.py`.

## Step 4: gastos of a cancelled sale move to another container `[inline: no DeepSeek worker]`

Files: `modules/expenses/containers.py`, `modules/results/screens_costs.py`, `specs/erp/results/spec.md` (R-W7,
E-D473), `tests/integration/test_results_costs.py`.

- `unlinked` and `link` take `dropped`, the cancelled quotations: a gasto linked to one is offered and may be moved.
  The audit keeps the old container.
- Cases: a gasto of a cancelled sale is offered and linking moves it; one of a live container is neither.
- Test: `uv run pytest -q tests/integration/test_results_costs.py`.
