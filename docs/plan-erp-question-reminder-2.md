# Plan: module steps that ask are reminded and closed (R-K47, E-D873, phase 2, owner 2026-12-28)

Built on phase 1 (`docs/plan-erp-question-reminder.md`, merged). Kernel-only change plus the lists of two modules.

- `Module.ask_steps` (frozenset, default empty): steps where the module waits for a typed value or a file. A
  module with a list opts in; with none it keeps ending at the focus timeout, so no module is cut by a list it did
  not write. `text_steps` is not reused: its lists are screen tables (cards and menus included).
- `k_reminded` in the focus state is the mark; `KernelContext.set_focus` drops it, so any message or press (the front
  door re-stamps the focus after every handled message) starts a new clock.
- `store.idle_due` / `mark_idle_reminded`: the same clocks as the file question, for rows with no `k_file`.
- `question_sweep._settle_idle`: under the person lock, decides again; a step in `ask_steps` is reminded (K-038) at
  the remind time and closed (K-035 holding K-039) at the close time; any other step of an opted-in module closes
  with no message. Reminder and close go to `services.recipient_channel`.
- Tests: `tests/integration/test_question_sweep.py` (reminder once, close message, silent card close, answer moves
  the clock, module with no list untouched, restart closes with no reminder).
- Not in this PR: lists for expenses, bank, sales, catalog, purchases, exports, partner, admin, inbox, results.
