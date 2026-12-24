# Roadmap: a captured company receipt opens its expense (E4f)

The owner sees the ERP modules as an extension of the company's own capture flow (2026-12-24). When capture delivers
a factura or boleta whose buyer is the company (`invoices.ruc_adq` = `cfg.owner.ruc`), Gastos opens the expense,
writes the book row, puts the invoice PDF in the order folder and links the bank line that paid it, without
`/gastos`. Capture keeps filing to its own Drive folder and sheet. Nothing in `pipeline/` or `rules/` is edited, and
no foreign key points to a capture table.

Spec: `specs/erp/mvp4a/spec.md`, rules R-G57 to R-G60 and decisions E-D838 to E-D845.

## Phases

| Phase | Plan                           | What it adds                                                                                                                                                                                                 | Done when                                                                                                                                                                              |
| ----- | ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1     | `plan-erp-capture-gastos-1.md` | One bank line in the receipt's currency: exact total, or above it by a tip. New vendor and category asked. No question for a known vendor with an exact line. "Already in Gastos" skip                       | The live case (factura FF02-2830, S/ 112.80, line 115.80) is sent again and ends as expense `09_<name>` of 2026/10, with the PDF, the row ending `[+3 DE PROPINA]` and the line linked |
| 2     | `plan-erp-capture-gastos-2.md` | No bank line yet: ask which account or cash paid, or wait for the statement. Keep the PDF while a receipt waits (capture's copy lasts 30 days). Put the captured PDF on an expense that already waits for it | A receipt paid in cash, and one whose statement arrives after 30 days, both end with an expense and its PDF                                                                            |
| 3     | `plan-erp-capture-gastos-3.md` | Several candidate lines: list them and let the person pick                                                                                                                                                   | Two equal payments on one day are told apart with one tap                                                                                                                              |
| 4     | `plan-erp-capture-gastos-4.md` | A receipt in dollars paid from a soles account, or the reverse                                                                                                                                               | A USD factura paid in soles is linked, and the invoice and payment amounts both show                                                                                                   |
| 5     | `plan-erp-capture-gastos-5.md` | "No es un gasto de la empresa": a button that drops one receipt, remembered per vendor when the owner asks for it                                                                                            | A dropped receipt is never asked again                                                                                                                                                 |

Each later phase gets its plan file when it starts.

## Decisions taken (phase 1 writes them into the spec)

1. An expenses periodic task asks a read-only kernel lookup for the company's delivered receipts. They are chosen by
   the buyer's RUC, never by a flow name.
2. Each receipt is handled once, in `expenses_captured`, keyed by capture's invoice id. Receipts that arrived before
   the task first ran are never taken.
3. The expense takes the month of its payment date. R-G8 is unchanged for `/gastos`.
4. A confirmed tip is kept on the expense, ends the row's concept and is not "pagado de más".
5. The receipt's sender is asked and told when they hold `gastos`, else the owner.

## Open questions for the owner

Each has a default that phase 1 builds.

1. A receipt with no single bank line: the bot says so once and waits. A cash receipt then needs `/gastos`.
2. The vendor already has an expense waiting for its invoice: the bot opens no second one, says which one, and waits.
3. A receipt someone claimed for reimbursement is left to the claim.
4. A tip is accepted up to 15% above the total (setting `tip_limit_percent`).
5. A question that is ignored is not repeated; the monthly check still lists the unlinked bank line.
6. The row writes the number with 8 digits (`FF02-00002830`).

## After phase 1 merges (host steps)

The session operator runs these with the owner's GO. They are in the phase 1 plan.
