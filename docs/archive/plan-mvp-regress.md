# Plan: 9t24 `regress`

Roadmap: `docs/plan-mvp.md`, row 9t24. Branch: `feat/regress`. Decision: D230 (step 1).

The second half of the live regression harness that 9t23 `reset` (D229) started: a scenario runner on
`scripts/e2e_telegram.py` that resets the live bot, sends the owner's test photos and texts, presses buttons and
checks the replies against expected substrings, so a regression run is one command instead of a hand-driven chat.
What a screenshot shows best (OneDrive folder, Sheet row, portal page) stays a Chrome check by the Claude session
after the run; the runbook lists those checks. Paths are relative to the repo root.

Decisions taken (defaults, D230 records them):

- New dev-only script `scripts/regress_telegram.py`, never imported by `src/`. It reuses `e2e_telegram.py`'s
  credentials, client and reply collection (imported as a sibling module; Python puts the script's directory on
  `sys.path`), so there is one Telegram driver.
- A scenario is a YAML file: `name` and a list of `steps`; each step has exactly one action key (`send: <photo path>`,
  `text: <text>`, `press: <button label>`), optional `as_file` (send only), `expect` and `reject` (lists of
  substrings, matched case-insensitively against all the step's replies joined), `wait` and `idle` (seconds, the
  `e2e_telegram.py` defaults). A `send` path is resolved against the scenario file's folder.
- Real scenarios hold real replies and photo paths, so they live outside the repo
  (`~/.config/invoicebot-e2e/scenarios/`); the repo has one synthetic example. Reports (every reply of every step)
  go to `~/.local/state/invoicebot-e2e/regress/<UTC timestamp>.md`, mode 0600, outside the repo.
- `--reset` sends `/reiniciar BORRAR` first and waits for the reset-done reply (the prefix of
  `rules.messages_es.RESET_DONE` before `{`, imported, not copied); anything else fails the run before a scenario
  starts.
- A failing step ends its scenario (later steps depend on it); the next scenario still runs. Exit 0 when all
  pass, 1 when any step fails or the reset fails, 2 on a setup error (credentials, session, bad scenario file).

## Step 1: D230, roadmap row `[inline: decision text]`

Files: `specs/05-open-questions.md`, `docs/plan-mvp.md`.

- D230 row after D229: the decisions above, in the table's style.
- Roadmap row 9t24: replace `(planned when it starts)` with this plan's path.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: the reply driver as one reusable call `[worker]`

Files: `scripts/e2e_telegram.py`, `tests/unit/test_e2e_telegram.py`.

- Extract from `_act` a public `async def perform(client, bot: str, action: Action) -> list[str] | None`, with a
  frozen `Action(kind: str, value: str, as_file: bool = False, wait: float = DEFAULT_WAIT, idle: float =
  DEFAULT_IDLE)` (seven loose parameters broke the 6-argument cap); `kind` is `send`, `text` or `press`; returns the
  formatted replies (`_collect`'s list), or `None` when `press` finds no button. `_act` keeps its output and exit codes and
  only maps the parsed args onto `perform`. No behavior change for the CLI.
- Also make public, unchanged: `connect(credentials) -> client` as an async context manager that connects, raises
  `ValueError("no session, run login first")` / `ValueError("session is no longer valid, run login again")`, and
  disconnects on exit; `_run_action` uses it and still prints those errors with exit 2. `load_credentials` and the
  document reader (`read_document`, renamed from `_read_document`) are what the runner calls.
- Tests (docstrings `D230:`, a fake client object with `send_message`, `send_file`, `get_messages` and the event
  hooks, as the existing tests fake it, or `perform` driven with `_collect` monkeypatched to return fixed replies):
  - `perform("text", ...)` calls `send_message(bot, text)` and returns the collected replies.
  - `perform("send", ..., as_file=True)` calls `send_file(bot, path, force_document=True)`.
  - `perform("press", "Nope", ...)` with no such button returns `None` and sends nothing.
  - The existing tests still pass unchanged.

Test: `uv run pytest -q tests/unit/test_e2e_telegram.py`

## Step 3: scenario files and reply checks `[worker]`

Files: `scripts/regress_telegram.py` (new), `tests/unit/test_regress_telegram.py` (new).

- Frozen dataclasses `Step(action: e2e_telegram.Action, expect: tuple[str, ...], reject: tuple[str, ...])` and
  `Scenario(name: str, steps: tuple[Step, ...])`.
- `load_scenario(data: Mapping[str, object], base: Path) -> Scenario`: validates per the decisions; a `ValueError`
  names the step number (1-based) and the key, never a value. Errors: missing or empty `name` or `steps`; a step
  with no or several action keys; an unknown key; `as_file` on a non-send step; `expect`/`reject` not a list of
  non-empty strings; `wait`/`idle` not a positive number; a `send` path that is not an existing file after
  resolving against `base`. Defaults for `wait`/`idle` are `e2e_telegram.DEFAULT_WAIT`/`DEFAULT_IDLE` (imported).
- `read_scenario(path: Path) -> Scenario`: `yaml.safe_load` the file (cap 64 KiB, `ValueError` over it), then
  `load_scenario(data, path.parent)`.
- `check(step: Step, replies: Sequence[str] | None) -> list[str]`: the failures, empty when it passes. `None`
  gives `["no button \"<label>\""]`; for each `expect` not in the casefolded joined replies `missing: "<s>"`; for
  each `reject` found `unexpected: "<s>"`; no replies with a non-empty `expect` gives `["no reply"]` alone.
- Tests (docstrings `D230:`):
  - A valid scenario with one step of each action loads; defaults filled; a relative `send` path resolves against
    `base` (a `tmp_path` file).
  - Each validation error above raises `ValueError` whose message has the step number and key (parametrized).
  - `read_scenario` over the cap raises `ValueError`.
  - `check`: all expects present (different case) passes; one missing gives `missing: "<s>"`; a reject present
    gives `unexpected: "<s>"`; `None` gives the no-button failure; `[]` with an expect gives `["no reply"]`; `[]`
    with no expect passes.

Test: `uv run pytest -q tests/unit/test_regress_telegram.py`

## Step 4: the run, the reset and the report `[worker]`

Files: `scripts/regress_telegram.py`, `tests/unit/test_regress_telegram.py`.

- `Perform = Callable[[Action], Awaitable[list[str] | None]]`, so the run is tested without Telegram.
- `async def run_reset(perform: Perform) -> list[str]`: sends `/reiniciar BORRAR` as text with `wait` 300 and
  `idle` 60 (named constants); failures `["reset not confirmed"]` unless a reply starts with the `RESET_DONE`
  prefix (decisions).
- `async def run_scenarios(perform: Perform, scenarios: Sequence[Scenario]) -> list[StepResult]`: frozen
  `StepResult(scenario: str, number: int, step: Step, replies: tuple[str, ...], failures: tuple[str, ...])`; runs
  every step in order, stops a scenario at its first failure, goes on with the next scenario.
- `format_report(results, reset_failures: Sequence[str] | None) -> str`: Markdown, one section per scenario, each
  step with `PASS`/`FAIL`, its failures and its replies in a fenced block; a reset section first when `--reset` ran.
- `main(argv)`: `regress_telegram.py [--reset] [--report-dir DIR] SCENARIO...`; reads every scenario first (a bad
  file is exit 2 before connecting), loads credentials through `e2e_telegram`, connects once, builds `perform` on
  the client, runs the reset (if asked; on failure no scenario runs) and the scenarios, prints one line per step
  (`PASS <scenario>#<n>` or `FAIL <scenario>#<n>: <failures>`), writes the report (folder created 0700, file 0600,
  default per the decisions) and prints its path. Exit codes per the decisions.
- Tests (docstrings `D230:`, a fake `perform` returning scripted replies and recording its calls):
  - Two scenarios, the first failing at step 1 of 2: its step 2 never runs, the second scenario runs; results say
    so.
  - `run_reset` passes on `"Reinicio terminado: borré 3 comprobantes."` and fails on the busy reply.
  - `format_report` has a `FAIL` line with the failure and the replies of a failing step.
  - `main` with a bad scenario file returns 2 and never builds a client (monkeypatch the connect to fail the test).
  - `main` end to end with `connect` and `perform` monkeypatched: all pass gives 0 and a 0600 report in
    `--report-dir tmp_path`; one failure gives 1.

Test: `uv run pytest -q tests/unit/test_regress_telegram.py`

## Step 5: example scenario and runbook `[inline: operator docs]`

Files: `scripts/regress/example.yaml` (new), `docs/runbook.md`, `tests/unit/test_regress_telegram.py`.

- `example.yaml`: synthetic only, no photo: `/ayuda` expecting two command lines of the help text, and a text the
  bot does not understand with a `reject` of an error word.
- Runbook section 18 "Live regression (D230)": login once (section on `e2e_telegram.py`), where real scenarios and
  reports live, the scenario format (link to the example), `--reset` and what it wipes (section 17), exit codes,
  and the Chrome checks after a run (OneDrive folder per filed invoice, Sheet row for flow A, mail for flow B,
  portal page for a portal fetch), done by the Claude session, not by the script.
- Test: `example.yaml` loads with `read_scenario` (docstring `D230:`).

Test: `uv run pytest -q tests/unit/test_regress_telegram.py`

## Step 6: first live run `[inline: live run on the host, owner's private samples]`

Files: none in the repo (scenarios in `~/.config/invoicebot-e2e/scenarios/`).

- Deploy `main` with 9t23 if not yet (runbook), then write scenarios for the six WhatsApp photos of the private
  samples folder (expected replies from their last live results), skipping blocked flows (PEBSA portal).
- Run `uv run python scripts/regress_telegram.py --reset ~/.config/invoicebot-e2e/scenarios/*.yaml`, then the
  Chrome and `rclone` checks of the runbook. A failure is a finding: a bot bug goes to the backlog, a scenario
  mistake is fixed in the scenario.

Test: `uv run python scripts/regress_telegram.py --reset ~/.config/invoicebot-e2e/scenarios/*.yaml` exits 0
