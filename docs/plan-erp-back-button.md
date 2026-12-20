# "Volver" on every screen (R-K46): roadmap

Screens and decisions: `docs/mockups-back-button.md` (approved by the owner 2026-12-20). One PR per phase, in this
order. Each phase writes its own `docs/plan-erp-back-button-<phase>.md` when it starts.

| Phase | What                                                              | Plan                                                 |
| ----- | ----------------------------------------------------------------- | ---------------------------------------------------- |
| 1     | The shared mechanism and Gastos                                   | `plan-erp-back-button-gastos.md`, done 2026-12-20    |
| 2     | Sales                                                             | not written                                          |
| 3     | Purchases                                                         | `plan-erp-back-button-purchases.md`, done 2026-12-20 |
| 4     | Catalog                                                           | not written                                          |
| 5     | Admin                                                             | not written                                          |
| 6     | Exports                                                           | not written                                          |
| 7     | Receipts, Bank and Results                                        | not written                                          |
| 8     | Capture (invoices) and the kernel's own questions; not ERP module | not written, its own plan                            |

**Mechanism.** A question's focus state keeps `trail`: the earlier questions of the same flow as `[step, state]`
pairs, oldest first. A flow is the states that share one `ask` token. "Volver" reopens the last pair with the step's
re-ask function, so answers given after it are dropped. With no earlier question it opens the module's menu; the
first question of a card flow carries its own button to the card. Nothing saved is undone.
