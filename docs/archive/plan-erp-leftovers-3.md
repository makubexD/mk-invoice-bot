# ERP leftovers 3: the held summary, and one rounding of the bank book

From PR #166 (held daily summary, R-Q8) and PR #165 (first load of the bank book). `modules/sales` is not touched.

**Left as is, on purpose**

- Held messages of a switched-off module, and the sweep and revoke races (PR #166): outside this request.
- GA-030 saves only `match`: nothing reads more.
- The generated book warns about a foreign tab on every sync: it is the only sign that the tab is stale.
- A difference between the sum of rounded rows and the book's own sum of sub-cent cells is real and still printed.
- The switch to the new book (R-G39) and the owner's two questions.

## Step 1: A held daily summary needs the areas it speaks of `[inline: access rule, user said no worker]`

Files: `src/invoicebot/kernel/summary.py`, `src/invoicebot/kernel/held.py`, `src/invoicebot/kernel/front_door.py`,
`src/invoicebot/queue/held.py`, `specs/erp/mvp2b/spec.md` (E-D276), `tests/integration/test_kernel_held.py`, and the
tests that compare the summary's button id.

The summary's "Ver pendientes" id names what its lines speak of: `k_pend:ventas,compras`, plus `admin` when it has the
saved-invoices line. The id travels with the held copy, so no migration. A press of `k_pend` with or without the names
shows the list. On release, a held K-012 is dropped (`AREA_LOST`) when it names something the person no longer holds
(`admin` means the role owner or admin). A held K-012 that names nothing is dropped.

Cases:

- Summary of ventas, ventas revoked before the person writes: dropped.
- Summary of ventas and compras, one of them revoked: dropped.
- Areas kept, or one more gained: released.
- Summary with the saved-invoices line, person no longer admin: dropped.
- Old held summary with the bare `k_pend`: dropped.
- A module message in the same release follows the old prefix rule.

Test: `uv run pytest -q tests/integration/test_kernel_held.py tests/integration/test_kernel_summary.py tests/integration/test_quotations_seams_flow.py tests/integration/test_expenses_summary.py`

## Step 2: The first load rounds the book's total as it rounds a row `[inline: two lines, user said no worker]`

Files: `src/invoicebot/modules/expenses/book_owner.py`, `src/invoicebot/modules/expenses/book_load.py`,
`tests/integration/test_expenses_book_load.py` (or the load's own test file).

`book_load._total_cell` rounds half-even and a row rounds half-up, so one row of `10.125` prints a one-cent difference.
Both use one function in `book_owner`.

Case: a book with one row of `10.125` and a total cell of `10.125` loads with no difference.

Test: `uv run pytest -q tests/integration/test_expenses_book_load.py`
