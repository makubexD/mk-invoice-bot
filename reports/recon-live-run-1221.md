# Reconcile live run, read-only (2026-12-21)

Brief 1221-1810. I ran no write command in the container. The inventory (939 rows) and the compare (221 findings)
were already stored today, so I read those tables and ran `_statement_rows` read-only.
`reconcile-compare` and `reconcile-exceptions` need a private `--csv-folder` Drive id (a Drive write) and, for
compare, the old sheet ids: the owner must supply them. `reconcile-exceptions` was not run for that reason.

## October 2026 compare
7 findings: 3 `only_db` (book lines of 31/10 S/ 5.50, 31/10 S/ 35.00 and 09/10 S/ 100.00 that the old sheet lacks)
and 4 `orphan_file` (Drive files with no row). No `orphan_row`. Other months, Aug 2024 to Sep 2026, carry 37 month
groups of mostly `orphan_file` and `orphan_row` (old history, no owner rule yet).

## Exceptions list, 2025-01 to 2026-11
- 70 `unparsed_statement`: files under EECC whose name gives no month.
- 37 `missing_statement` in the Drive inventory: BCP 19 months (2025-01 to 2026-07), IBK 18 months (2025-01 to
  2026-06). The database already holds filed statements for BCP-S 2026-08 to 11 and IBK-D and IBK-S 2026-07 to 11
  (bank mail, filed 2026-12-20), so the gap is the old Drive tree; the inventory is stale for the recent months.

## The BCP row of 20/11/2026 (S/ 1,723.00)
It is in the bank lines, not missing: `bank_lines` BCP-S 2026-11 nn 10 (out 1,723.00, description starts `SUNA`,
operation 815327), read from the statement. It has no `book_row_id` and was never asked (`asked_at` empty, no
answer). The book (`expenses_book_rows`) has no row for it: none dated 20/11 and none of that amount; only 5 book
rows exist since 2026-11-01. So nothing matches it because the payment was never entered in the book. It is an open
line waiting for the unknown-line question. 12 of the 15 BCP-S November lines are in the same state.

## The owner must supply
1. A private Drive folder id for the CSVs, and the old Gastos and Movimientos sheet ids with tab and first row, to
   run `reconcile-compare` and `reconcile-exceptions` for real.
2. The BCP statements for 2025-01 to 2026-07 and the IBK ones for 2025-01 to 2026-06, or a word that they are not
   needed.
3. A decision on the S/ 1,723.00 SUNAT payment: file it as a tax payment (Impuestos) or answer the open-line question.
