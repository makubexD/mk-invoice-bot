# Plan: idle session phase 2, part B (the modules)

Roadmap `docs/plan-idle-session-2.md`. Done in one step: every module (admin, bank, catalog, exports, expenses, inbox,
partner, purchases, receipts, results, sales, tax) has a `way.py` with a place text per step (a catalog text, owner
rewordable) and a default, built with `kernel/way_back.by_step`, and registers it as `Module.way_back`.
Left as follow-ups: the record in the place and the buttons that reopen it; the survey of waits outside `k_focus`
(part C); the `/admin` setting for the gap.
