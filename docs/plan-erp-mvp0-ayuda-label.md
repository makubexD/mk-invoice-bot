# Plan: ERP phase E1b · Menú label for people with no commands

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp0/spec.md` (R-K15, R-K21). Earlier plan:
`docs/plan-erp-mvp0-menu-fixes.md` (finished, PR #102). Written by the coordinator; the owner approved the wording on
2026-12-01.

Lane setup: the `mvp0` lane (worktree `~/WorkspaceMaku/Development/invoice-bot-wt/mvp0`,
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_mvp0_test`), on branch
`erp/mvp0-ayuda-label` (created by the coordinator, no upstream until the first push). Never call Telegram: no live
bot, no real chat, no bot token. No test reaches the network.

Finish: the usual finish (review, full suite, `Plan-Done` commit, push, pull request "ERP E1b: Menú label for people
with no commands", merge on `pr-ready` 0). No roadmap edit.

## Step 1: `/ayuda` reads "Ver qué puedes hacer" for them `[inline: user-facing copy]`

The one-entry Menú of a database person with no commands uses capture's description, "esta lista" (this list), but
`/ayuda` answers them with K-006 or K-009, not a list.

Files: `specs/erp/mvp0/spec.md`, `src/invoicebot/kernel/menu.py`, `tests/integration/test_kernel_menu.py`,
`tests/integration/test_cli_telegram_commands.py`.

1. `db_person_menu` returns, when `entries` is empty, exactly `[("ayuda", "Ver qué puedes hacer")]`. This text is
   approved by the owner: use it as written. It no longer reads capture's entries, so drop what that leaves unused (the
   `menu_entries` import, the `next()` comment) and update the docstring.
2. Capture's own `/ayuda` description stays `esta lista` for everyone else.
3. Spec: R-K15 and R-K21, wherever they say this entry takes capture's description, give the new text.
4. Cases:
   - refresher, database person with no module commands → publishes `[("ayuda", "Ver qué puedes hacer")]`;
   - CLI publisher, same person → `[{"command": "ayuda", "description": "Ver qué puedes hacer"}]`;
   - database person with module commands → only those (the existing test);
   - a config person's menus still hold `ayuda` as `esta lista` (the existing CLI assertions).

Test: `uv run pytest -q tests/integration/test_kernel_menu.py tests/integration/test_cli_telegram_commands.py && uv run lint-imports && uv run mypy src`
