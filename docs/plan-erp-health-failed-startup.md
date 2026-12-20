# Plan: a bot running nothing does not look healthy (owner question 84, was 73)

Owner approved option A (2026-12-20): `/health` answers 503 for a fail-closed startup (first install stays 200), and
`/salud` lists failing periodic tasks. Decision ID: D241 (D240 was taken on `main`). A missing `DATABASE_URL` with config and secrets already
answers 503 (`_no_db_ping`), so only D174 (`channel_problem`) and D124 (missing SUNAT secrets) need a change.

## Step 1: `/health` is 503 after a fail-closed startup `[worker]`

Files: `src/invoicebot/app.py`, `tests/unit/test_health.py`, `tests/integration/test_app_channels.py`.

- `create_app`: `app.state.fail_closed = False`. `health()` answers 503 `{"status": "degraded", "db": ...}` when it
  is true, as for a looping task; the body gives no reason. Extend the `/health` comment and docstring.
- `_runtime`: set `app.state.fail_closed = True` in the `channel_problem` branch and in the missing SUNAT secrets
  branch, before `yield`. The no-config and no-`DATABASE_URL` branches are not changed.
- Tests: existing tests that assert 200 on those two branches now assert 503 and `status` `degraded`, docstring
  starting `R-9.14:`. Missing SUNAT secrets: add a test if none has it (503). No config or secrets file: still 200.

Test: `uv run pytest -q tests/unit/test_health.py tests/integration/test_app_channels.py`

## Step 2: record failing periodic tasks `[worker]`

Files: `src/invoicebot/ops/supervision.py`, `src/invoicebot/kernel/daily.py`, and their unit tests
(`tests/unit/test_supervision.py`, the existing tests of `repeat`).

- `repeat()`: on the first good run after `PERIODIC_STUCK_AFTER` or more failures in a row, call
  `on_stuck(name, 0)` through the same guarded `_tell_stuck`. `StuckHook`'s docstring says 0 means "works again".
- `ops/supervision.py`: `class FailingTasks` with `watch(alert: StuckHook) -> StuckHook` and `names() -> list[str]`
  (sorted). The watched hook: failures > 0 adds the name first, then awaits `alert(name, failures)`; 0 removes the
  name and does not call `alert`.
- Tests (R-9.14): a task listed from its third failure in a row, not after two; gone after one good run; the alert
  is not called with 0; the name stays listed when the alert raises; a task that never failed three times gets no
  0 call.

Test: `uv run pytest -q tests/unit/test_supervision.py tests/unit/test_kernel_periodic.py`

## Step 3: wire the record and show it in `/salud` `[worker]`

Files: `src/invoicebot/app.py`, `src/invoicebot/kernel/wiring.py`, `src/invoicebot/kernel/registry.py`,
`src/invoicebot/pipeline/commands.py`, `src/invoicebot/pipeline/intake.py`, `src/invoicebot/rules/messages_es.py`,
`tests/integration/test_commands.py`.

- One `FailingTasks` per app, made in `create_app` as `app.state.failing`, so it exists before `_erp_for` builds
  the loops. Every production `repeat` / `module_periodic_loops` / `Summary` hook goes through `.watch(...)`: the
  three in `kernel/wiring.py` (pass the object in `ModuleDeps.failing: FailingTasks | None = None`) and both
  `stuck_alert` sites in `app.py` (park and laptop sweeps).
- `CommandContext` and the intake roles get `failing: Callable[[], list[str]] | None = None` next to `looping`.
- Texts, exactly:
  - `HELP_SALUD = "/salud: tareas de fondo que se reinician o fallan seguido"`
  - `SALUD_OK = "Ninguna tarea de fondo se reinicia ni falla seguido."`
  - `SALUD_LOOPING` unchanged.
  - `SALUD_FAILING = "Fallan varias veces seguidas: {tasks}. Revisa el diario del servidor."`
- `/salud` sends only the lines that apply (both joined by a newline), else `SALUD_OK`. Task names joined by ", ".
- Tests (R-9.14): only looping, only failing, both, neither.
- Periodic failures never change `/health`.

Test: `uv run pytest -q tests/integration/test_commands.py -k salud` and
`uv run pytest -q tests/unit/test_health.py tests/unit/test_supervision.py`

## Step 4: specs `[inline: spec wording]`

`specs/02-requirements.md` R-9.14 and the `/salud` row, `specs/03-design.md` Health bullet, `specs/05` D241.

## Step 5: owner questions `[worker]`

`docs/owner-questions.md`: the "Operation" question becomes number 84, marked decided and built; the summary table
matches the sections.

## Notes for finishing

- Brief: `invoice-bot-wt/backlog/claimed/1220-1122-catalog-1220-1009-health-failed-startup.md`; when the PR is merged,
  move it to `backlog/done/` (same name). Open PR, review, merge on `pr-ready` 0. No deploy.
- Tests (owner): only the touched files plus ruff, mypy, lint-imports; CI runs the full suite. After step 3 the
  affected 50 test files passed (1552 tests).
- Step 5: the next free number is 84 (checked across sibling worktrees). Change only the "Operation" 73, not the Gastos 73. Sections 39, 40, 43, 46-49 and 58 are decided in their sections; 50-72 and 78 have open sections with no summary
  row. Sections 50 and 51 are each numbered twice: outside the brief, mention it in the PR.
