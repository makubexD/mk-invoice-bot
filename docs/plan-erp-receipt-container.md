# Plan: ask the container after approving a receipt (question 76)

Owner, 2026-12-20: option A. After "Aprobado", the approver gets the question `/gastos` asks (GA-041, R-W6), under
the same conditions. No new text. E-D493 and R-W6 change.

Paths are under `src/invoicebot/modules/`.

## Step 1: the question can be asked from outside Gastos `[worker]`

Files: `expenses/container_question.py` (new), `expenses/screens_container.py`, `expenses/screens_new.py`,
`expenses/api.py`.
Move `_offered`, `ask` and their constants to `container_question.py`, which does not import `api` (that would be a
cycle); `screens_container` and `screens_new` use it. `api` gains `ask_container(ctx, slot: SeamSlot, expense)`,
which asks with the slot's `screens.Seams`, as `env_from` reads it.
Test: `uv run pytest -q tests/integration/test_expenses_container_question.py`

## Step 2: receipt approval asks it `[worker]`

Files: `receipts/approval.py`, `tests/integration/test_receipts_flow.py`.
After the `APPROVED` / `APPROVED_TO_REPAY` reply in `_category`:
`await expenses_api.ask_container(ctx.hand_over("expenses"), seams.expenses, expense)` (use the module's name
constant if there is one). Cases, with Resultados and Embarques on and one accepted quotation:

- Approve with a container category (Transporte): after "Aprobado", GA-041 with the container's number and
  "De ninguno". Pressing the number replies GA-042 and links the gasto to it.
- Approve with another category: no GA-041.
- Container category, Resultados off: no GA-041.

Test: `uv run pytest -q tests/integration/test_receipts_flow.py`

## Step 3: specs and the owner question `[worker]`

Files: `specs/erp/receipts/spec.md`, `specs/erp/results/spec.md`, `docs/owner-questions.md`.

- E-D493 reads: "The admin picks the category at approval. After a gasto of a container category, the approver gets
  the R-W6 container question (owner, 2026-12-20, question 76)."
- R-W6 also covers a gasto opened by approving a receipt (R-U13).
- In `docs/owner-questions.md`, only question 76: mark its section decided (A) and built, and its table row, the way
  other decided questions there are marked.

Test: `uv run pytest -q tests/unit/test_receipts_module.py`
