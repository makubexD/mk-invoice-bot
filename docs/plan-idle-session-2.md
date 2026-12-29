# Roadmap: idle session phase 2 (buttons, more time, the step named, the way back)

Brief: `backlog/claimed/1228-2349-expenses-1229-0010-idle-session-buttons-and-way-back.md`; phase 1 is R-K47 (#809).
The DeepSeek worker is off: every step is inline. Own tests, ruff, mypy, lint-imports; CI runs the suite. No deploy.

- **A kernel** (`docs/plan-idle-session-2-a.md`): spec, the two buttons, the hold setting, the `way_back` port with its
  fallback, used by the warnings and the close.
- **B modules** (`docs/plan-idle-session-2-b.md`, written when A merges): the port in admin, bank, catalog, exports,
  expenses, inbox, partner, purchases, receipts, results, sales and tax, three modules a step.
- **C** (`docs/plan-idle-session-2-c.md`): the survey of waits outside `k_focus` as a doc (capture fixes are their own
  PR); the `/admin` setting (the kernel has no owner-setting store for a kernel key, so: a follow-up brief).

The work is finished only when B is done for every module.
