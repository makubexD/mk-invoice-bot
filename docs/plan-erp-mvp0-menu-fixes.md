# Plan: ERP phase E1b menu fixes · PR #101 review findings

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp0/spec.md`. Earlier plan: `docs/plan-erp-mvp0-people-fixes.md`
(finished). Written by the coordinator from the independent review of PR #101 at `4a25b02` (`py-code-reviewer`).
PR #101 is merged (`5590a85`).

Lane setup: the `mvp0` lane (worktree `~/WorkspaceMaku/Development/invoice-bot-wt/mvp0`,
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_mvp0_test`), on branch
`erp/mvp0-menu-fixes` from `main` at `5590a85` (created by the coordinator, no upstream until the first push).
Never call Telegram: no live bot, no real chat, no bot token. No test reaches the network.

Finish: the usual finish (review, full suite, `Plan-Done` commit, push, pull request "ERP E1b menu fixes: PR #101
review findings", merge on `pr-ready` 0). No roadmap edit.

## Step 1: A database person with no commands gets a one-entry Menú `[inline: user-facing copy]`

Finding (medium): both Menú paths send `setMyCommands` with an empty list for a database person with no commands. The
Bot API does not say whether an empty list counts as set; if it does not, the chat falls back to capture's default
Menú. One entry is right in both cases, so no real-chat test is needed.

Files: `specs/erp/mvp0/spec.md`, `src/invoicebot/kernel/menu.py`, `src/invoicebot/cli.py` or
`src/invoicebot/channels/telegram/setup.py` (wherever the shared rule fits the import contracts), and their tests.

1. A database person whose entry list would be empty gets exactly one entry, `ayuda`, with the description capture's
   Menú already uses for it. The front door already answers `/ayuda` from a database person with K-009 or K-006.
2. One shared rule serves both `TelegramMenuRefresher` and the CLI publisher. Config people are unchanged.
3. Spec: R-K15 and R-K21 say this.
4. Cases:
   - refresher, database person with no commands → publishes exactly the `ayuda` entry;
   - refresher, database person with module commands → only those, no `ayuda` added;
   - CLI publisher, database person with no commands → exactly the `ayuda` entry for that chat;
   - a config person's published entries are the same as before;
   - `/ayuda` from a database person with areas and no commands → K-009; with no areas → K-006; capture gets nothing.

Test: the touched test files with `uv run pytest -q`, then `uv run lint-imports && uv run mypy src`.

## Step 2: Only a taken number answers AD-015 `[worker]`

Finding (low): `_take_number` in `modules/admin/handler.py` turns every `UniqueViolation` into AD-015 "number taken",
so a clash on the person id (a hand-inserted `p-<n>` row the sequence reaches) is reported as a taken number.

Files: `src/invoicebot/modules/admin/handler.py`, `tests/integration/test_erp_invites_channels.py`.

1. Answer AD-015 only when `err.diag.constraint_name` is the unique constraint of `k_people.whatsapp` (declared in
   `migrations/versions/0024_people_invites.py`; confirm its real name in the test database). Re-raise any other.
2. Cases:
   - two admins add one number (the existing test) → still AD-015;
   - a `k_people` row inserted with the `p-<n>` id the sequence gives next, then a new number typed → the
     `UniqueViolation` propagates, no AD-015 is queued, and no person is added in memory.

Test: `uv run pytest -q tests/integration/test_erp_invites_channels.py`
