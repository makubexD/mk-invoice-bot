# Plan: money in favour after a correction (left open by PR #174)

Branch `erp/sales-fixes-2` from `main`. `sales` is off and not deployed, so no stored data needs repair and there is no
migration.

The bug: total 1,000; receipt A pays 600; receipt B pays 600 with "Queda a favor" (share 400, 200 in favour);
correcting A to 300 leaves the quotation owing 300 with 200 still in favour.

The rule (E-D343): money in favour is only what is above what is owed. A correction that leaves a quotation owing moves
its favour back into the share of the receipt that brought it.

## Step 1: A correction folds the favour back `[inline: the owner ruled out the worker]`

Files: `src/invoicebot/modules/sales/payments.py`, `tests/integration/test_sales_correct.py`,
`specs/erp/mvp2b/spec.md`.

- After `rewrite`, for every quotation shared before or now: while it owes and holds favour, move the smaller of the
  two from the favour into the share of a receipt whose amount is above the sum of its shares (oldest first), set the
  pay state and write a `favor_applied` audit row. Receipts and book rows keep their amounts.
- `rewrite` takes the old receipt's own extra from its shares as they are now, not as the caller read them: another
  correction may have moved favour into them while this one waited for the quotation's lock.
- Spec: R-Q44 says so; decision E-D343.

Cases (total 1,000; A = 600, then B = 600 with "Queda a favor"):

- A corrected to 300: B's share is 600, no favour, "partial".
- A corrected to 500: B's share is 500, 100 in favour, "paid".
- A corrected to 300, then B rewritten with the receipt as read before that: no favour is left over or negative.

Test: `uv run pytest -q tests/integration/test_sales_correct.py tests/integration/test_sales_payments.py tests/integration/test_sales_split.py tests/integration/test_sales_cancel.py`
