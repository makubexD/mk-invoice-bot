# Reconcile live run 2, read-only (2026-12-21)

Owner OK for `reconcile-compare` and `reconcile-exceptions` against the old sheets. Both ran in the live container.
The sheets were only read. The only writes are the two CSVs in the private Drive folder (`reconcile_compare_2026-11.csv`,
`reconcile_exceptions.csv`). Route: inline, private data.

## Inputs
- Gastos, tab `Movimientos`, first data row 7 (as the owner said).
- Movimientos RK: one tab, `Entradas-Salidas`. Header row 6 (Banco, Fecha, Concepto, Ingresos Soles, Salidas Soles,
  Ingresos Dolares, Salidas Dolares), data from row 7, oldest row 20/08/2024. Its tab is not `Movimientos`, so pass
  `1hCWri...:Entradas-Salidas:7`.

## Compare, November 2026 (new)
5 `only_db`, 1 `orphan_file`, 0 `only_sheet`, 0 `amount`, 0 `orphan_row`. The 5 `only_db` lines are expected: the old
sheets stop at 21/10/2026, so November exists only in the database. Nothing in the old sheets disagrees with the database.

October was not rerun: `reconcile_compare_2026-10.csv` already exists in the folder and the command refuses to
overwrite (I did not delete it). The October result stays as in `recon-live-run-1221.md` (3 `only_db`, 4 `orphan_file`).

## Exceptions, 2025-01 to 2026-11
orphan_row 68, orphan_file 141, only_db 9, only_sheet 0, amount 0, missing_statement 37, unparsed_statement 70.

### The statements are not missing: the check does not read the old file names
I listed the inventory of the original `Empresa/EECC` tree (taken today 07:01 UTC) by account and month. Every month from
2025-01 to 2026-11 has a file in all three accounts (BCP soles, IBK soles, IBK dolares): **no month lacks a statement**. I did
not need the copy folder.

The two numbers are one gap in the parser, not in the files:
- Old names (`2025_EECC_BCP_01_SOL.pdf`, `2025_EC_IBK_5670_01_012025_SOL.pdf`) are what the 70 `unparsed_statement` are:
  BCP 19 + IBK dolares 18 + IBK soles 18 = 55 for 2025-01 to 2026-07/06, plus 15 from 2024-08 to 2024-12.
- The 37 `missing_statement` are exactly BCP 2025-01..2026-07 (19) and IBK 2025-01..2026-06 (18): the same old-name files,
  not recognised, so the month looks empty.

Fix to propose (not built): teach the statement name parser the two old patterns (year, bank, month in the name). Both
numbers should then fall to 0 and `missing_statement` becomes a real signal. Until then, ignore both counts.

## Open bank lines since 22/10 (book_row_id empty and no answer)
Nothing has been asked yet (`asked_at` empty on all lines since 22/10).

| Month | Account | Lines | Open | Open out (S/ or US$) | Open in |
|---|---|---|---|---|---|
| 2026-10 | BCP-S | 6 | 3 | 29,848.82 | 0 |
| 2026-10 | IBK-S | 1 | 0 | 0 | 0 |
| 2026-11 | BCP-S | 15 | 8 | 46,661.07 | 79,026.00 |
| 2026-11 | IBK-D | 4 | 2 | 100.00 | 34,586.90 |

November BCP-S is **8 of 15 open, not 12**: four lines were matched since the earlier report. The 8 open lines (by
first word of the statement text, amounts only):
- 03/11 in 500.00 and 05/11 out 26,117.50 and 17/11 out 18,532.14: third-party transfers (`TRAN.CTAS.TERC`).
- 09/11 in 78,526.00: bank-to-bank deposit (`BCO.NACI`), the largest line.
- 20/11 out 38.80 (restaurant), 22/11 out 198.00 (card purchase), 26/11 out 51.63 (telephone).
- **20/11 out 1,723.00: `SUNA...`, the SUNAT payment.**

December has no bank lines yet (no statement filed).

## How the bot should ask the owner
Principle: ask once per month and account, as one batch, not eight messages, and offer a guess where the text gives one.
1. **One message per account-month**, opened by a header: `BCP soles, noviembre: 8 movimientos sin registrar (sale S/ 46,661.07, entra S/ 79,026.00)`.
   Lines are numbered by date, each with an inline reply; the owner answers by number, so a whole month takes one reply
   (`1 cliente, 2 proveedor X, 8 Impuestos`) rather than eight turns. This matches the existing per-line answer store
   (`answer`, `asked_row_id`), so the batch is only a different way to send and parse the question.
2. **Offer a default per line from its text**, with a one-tap confirm:
   - `SUNA...` -> **"Pago a SUNAT S/ 1,723.00: registrar como Impuestos?"** with buttons Si / Otro. The 1,723.00 line
     is offered as a tax payment (Impuestos) first, never as an unknown expense.
   - Card purchases and small debits (restaurant, telephone) -> offer the category the supplier last got; else ask.
   - Transfers between own accounts (the 09/11 `BCO.NACI` 78,526.00 in, matching IBK-D in) -> offer "transferencia
     entre cuentas propias" when an opposite line of the same amount is found within 3 days.
   - Third-party transfers (large) -> always ask free-form: who and what for; these are the highest-value answers.
3. **Order**: largest amount first inside a month, oldest month first. Ask the first account-month now, hold the next
   until the previous is answered, so the owner is not given 20 questions at once.
4. **Reminders**: one reminder after 3 days, then stop; an unanswered line stays open and is listed in the month check.
5. **Stop rule**: nothing is written to a sheet or the book until the owner answers; the answer files the line.

## Owner decisions still needed
1. Approve the statement-name fix above (two old file-name patterns), or say to ignore both counts.
2. Approve the batch question design (message per account-month, numbered replies, default offers).
3. Confirm the 1,723.00 SUNAT line is Impuestos (the bot would then ask it in the first November batch).
4. October compare CSV exists already: delete it by hand if you want a fresh run.
