# ERP: modules from /admin

Rows 1 to 5 of the "/admin cannot do yet" table of `docs/turn-on.md`. Spec: `specs/erp/admin/spec.md` (R-A29 up,
E-D480 up) and R-K17 of the kernel spec. Texts `AD-610` up (chat) and `AD-174` up (labels).

| Phase | Plan                          | Rows                                                       |
| ----- | ----------------------------- | ---------------------------------------------------------- |
| A     | `plan-erp-admin-modules-a.md` | 2 (one bad value, check script), 1 (Módulos), 5 (the Menú) |
| B     | `plan-erp-admin-modules-b.md` | 3 (the switch) and 4 (missing settings), then turn-on.md   |

Phase A is done (2026-12-08); one review, suite and PR cover both phases, after phase B.

Stays on the server: secrets, first loads, Google sign-in, deploys, backups.

Finish (from the brief): update `docs/turn-on.md`; merge origin/main before pushing (PR #192 of the sunat lane);
`py-code-reviewer` and `py-security-auditor` on Opus; full suite; PR; merge when `pr-ready` exits 0. Never call mk-exec.
Tests use this worktree's own `TEST_DATABASE_URL`.
