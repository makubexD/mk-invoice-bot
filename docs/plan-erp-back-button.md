# "Volver" on every screen (R-K46): roadmap

Screens and decisions: `docs/mockups-back-button.md` (approved by the owner 2026-12-20). One PR per phase, in this
order. Each phase writes its own `docs/plan-erp-back-button-<phase>.md` when it starts.

| Phase | What                                                                                                   | Plan                                                      |
| ----- | ------------------------------------------------------------------------------------------------------ | --------------------------------------------------------- |
| 1     | The shared mechanism and Gastos                                                                        | `plan-erp-back-button-gastos.md`, done 2026-12-20         |
| 2     | Sales                                                                                                  | `plan-erp-back-button-sales.md`, done 2026-12-20          |
| 3     | Purchases                                                                                              | `plan-erp-back-button-purchases.md`, done 2026-12-20      |
| 4     | Catalog                                                                                                | `plan-erp-back-button-catalog.md`, done 2026-12-20        |
| 5     | Admin                                                                                                  | `plan-erp-back-button-admin.md`, done 2026-12-20          |
| 6     | Exports                                                                                                | `plan-erp-back-button-exports.md`, done 2026-12-20        |
| 7     | Receipts, Bank and Results: 7a Receipts done (`plan-erp-back-button-receipts.md`); 7b Bank, 7c Results | not written (Bank, Results)                               |
| 8     | Capture (invoices) and the kernel's own questions; not ERP module                                      | `plan-erp-back-button-capture.md`: 8a, 8b done 2026-12-20 |

**Mechanism.** A question's focus state keeps `trail`: the earlier questions of the same flow as `[step, state]`
pairs, oldest first. A flow is the states that share one `ask` token. "Volver" reopens the last pair with the step's
re-ask function, so answers given after it are dropped. With no earlier question it opens the module's menu; the
first question of a card flow carries its own button to the card. Nothing saved is undone.
