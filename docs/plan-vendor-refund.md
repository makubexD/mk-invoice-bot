# Plan: a vendor's refund on an ordinary expense (brief 1230-1830, E-D871)

Goal: an expense that reads "pagado de más" gets a chat path to record the money the vendor sent back (R-Q16
`add_refund`), and a statement inflow equal to that overpaid amount is proposed as that refund. Code only in
`modules/expenses/`. Spec: R-G77 and E-D885 in `specs/erp/mvp4a/spec.md` (E-D885 closes E-D871). The purchases flow is
not touched, so its CP-135 text is not shared (purchases imports expenses, not the other way): the expenses texts get
their own GA ids (GA-731 and up). Tests run only their own files plus ruff, mypy, lint-imports and the texts style check.

Order: the card path and the later link (points 1, 3, 4 of the brief) first; the statement proposal (point 2) last.

## Step 1: overpaid candidates and the card button `[inline: new expenses flow, owner's worker is off]`

Files: `modules/expenses/refunds.py` (new: `overpaid_by_amount`, the SQL of `changes.paid_over`'s definition), `screens_card.py`
(button "Llegó devolución" when `changes.paid_over` and the person may change), `texts_es.py` (GA-731, PIECES key).
Test: `tests/integration/test_expenses_refund.py` (b) no button on an expense not overpaid, button on an overpaid one.

## Step 2: the refund flow from the card `[inline: new expenses flow, owner's worker is off]`

Files: `modules/expenses/screens_refund.py` (new: amount with the overpaid amount as one tap, account via `FLOWS`,
day, proof with a skip button, write with `add_refund` under the expense lock, capped at the overpaid amount),
`texts_es.py`. Test (a) card button → payment in, one book row in, state no longer overpaid; (f) a person without
the right cannot record it; a typed amount over the overpaid amount is refused.

## Step 3: the statement line links to a recorded refund `[inline: proof by test]`

Test only: (c) a statement of the same account, amount and day ± 3 links to the row of step 2 with no question;
after the refund the month check no longer lists GA-514.

## Step 4: the statement inflow proposal `[inline: new expenses flow, owner's worker is off]`

Files: `modules/expenses/refunds.py` (the proposal), `unknown.py` (send the proposal in place of the plain question),
`screens_unknown.py` (yes / no), `texts_es.py`. A "no" is remembered so the line is not proposed twice (an expand-only
migration). Test (d) one overpaid candidate: yes links and writes one row, no falls back to R-G45; (e) two candidates:
R-G45 only; a different amount: R-G45 only.

## Step 5: spec and platform map `[inline: docs]`

Files: `specs/erp/mvp4a/spec.md` (R-G77, E-D885), `docs/platform-map.md`.
