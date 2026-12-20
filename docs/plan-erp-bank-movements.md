# Plan: bank movements from the bank side (E4d, E-D041)

Roadmap. Phases A to D are released (owner, 2026-12-19 and 20); **phase E is not**. Mock-ups:
[mockups-bank-movements.md](mockups-bank-movements.md). Each phase gets its own `docs/plan-erp-bank-movements-<phase>.md`
when it starts, written from the answers to the mock-ups' points. Phase A is done (2026-12-20,
[plan-erp-bank-movements-itf.md](plan-erp-bank-movements-itf.md)). Requirements: R-G41 to R-G48 and R-G39 of
[mvp4a](../specs/erp/mvp4a/spec.md). All of it stays behind the `expenses` and `bank` switches.

| Phase                 | Steps, in order                                                                                                                                                                                                                         | Needs                              |
| --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------- |
| A. `itf`              | ITF rule as a pure function; start date in config; `expenses.api` to read a day's movements and write or rewrite the ITF row; the periodic pass; exempt transfers                                                                       | Points 1, 2, 3, 5                  |
| B. `reminder` (built) | `reminder_at_2` and its /admin setting; twice-daily task; every account named (question 58); "Confirmar" with its table of closed months; rows to "sin verificar"                                                                       | Phase A, point 8                   |
| C. `lines` (built)    | Spike per bank on the owner's real statements `[inline: private data]`; parser per format with synthetic tests; add-up check; `bank_lines` table; matching and fees; summary message; reading an already filed statement                | Phase A, point 4; after PR #590    |
| D. `answers`          | Part 1 (built): "Está bien" / "Corregir" (R-G44). Part 2 (built): unknown-line questions; counterpart memory; pending list in "Estados de cuenta". Part 2 leaves out ITF lines and asked lines, and lists unanswered differences again. | Phase C, points 6, 7               |
| E. `switch`           | R-G39 as written: menu entry, GA-026, GA-031, GA-032, old book renamed, accountants' copy from the database. Refused unless the last monthly check matched; a month closed without a statement does not match                           | Phases A to D on for one month-end |

Rules for every phase: at most 20 steps and 4 files per `[worker]` step; migrations expand only; book writes go through
`expenses.api`; no real statement, amount or name in the repo (R-G48).
