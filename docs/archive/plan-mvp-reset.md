# Plan: 9t23 `reset`

Roadmap: `docs/plan-mvp.md`, row 9t23 (added in step 1). Branch: `feat/reset`. Decision: D229 (step 1).

The owner wants to start live testing from zero and resend everything (2026-11-30): an admin cleanup on the host and
in Telegram that removes every invoice and what hangs off it, and keeps what makes a test run smooth (stores,
portals, taught and learned portals, padrón, users, config, logins). It is the first half of a live regression
harness; 9t24 `regress` (scenario runner on `scripts/e2e_telegram.py`, plus Chrome checks) gets its plan when it
starts. Paths are under `src/invoicebot/` unless they start with `tests/`, `docs/`, `specs/` or `scripts/`.

Decisions taken (owner answers 2026-11-30, the rest default; D229 records them):

- Entry points: `invoicebot reset [--yes]` on the host (without `--yes` it only reports) and the admin-only Telegram
  command `/reiniciar` (reports what would go) and `/reiniciar BORRAR` (runs it). Non-admins never see it (R-10.1).
- Wiped: every row of an invoice-scoped table (`invoices` and every table with an `invoice_id` foreign key except
  `portal_probes`), all of `messages`, `batches`, `payments` and `payment_proposals`; outbox and event rows that
  name an invoice. Each invoice's OneDrive folder (`flow_data_json->>'folder_path'`) and the host folders `tmp/`,
  `captchas/`, `mail/` and `docs/` under `data_dir` (their entries; a symlink is unlinked, never followed).
- Kept: `taught_links`, `learned_portals`, `padron`, `gaps` (keeps `issue_url`, so no duplicate GitHub issue),
  `portal_probes` (its `invoice_id` goes NULL), `api_tokens`, `event_subscribers`, `channel_windows`, `ops_state`,
  outbox and event rows with no invoice, `tokens/`, `padron/`, config files.
- Safety: one transaction locks `invoices` and `jobs` (`EXCLUSIVE`), refuses with "busy" when a job holds a lease
  (`lease_until > now()`), and deletes; OneDrive and host folders go after the commit, best effort, each failure
  reported by path. Not undone: sent mails, Google Sheet rows (flow A), GitHub issues, delivered chat messages.

## Step 1: D229, roadmap rows `[inline: decision text]`

Files: `specs/05-open-questions.md`, `docs/plan-mvp.md`.

- D229 row after D228: the decisions above, in the table's style.
- Roadmap rows 9t23 `reset` (this plan) and 9t24 `regress` (planned when it starts: a scenario runner on
  `scripts/e2e_telegram.py` with send/text/press steps and expected reply substrings, a reset before each run,
  Chrome for what a screenshot shows best) after 9t22.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: wipe the invoice data in one transaction `[worker]`

Files: `store/reset.py` (new), `tests/integration/test_store_reset.py` (new).

- Module docstring: "Delete every invoice and what hangs off it, keeping definitions and learned data (D229)."
- `class ResetBusy(Exception)`: a job holds a lease.
- `@dataclass(frozen=True) class ResetCounts`: `invoices: int`, `folders: tuple[str, ...]` (distinct non-empty
  `flow_data_json->>'folder_path'`, sorted).
- `async def count(conn) -> ResetCounts`: reads only.
- `async def wipe(conn) -> ResetCounts`: runs in the caller's transaction (never commits). `LOCK TABLE invoices, jobs
IN EXCLUSIVE MODE`; `ResetBusy` when `SELECT 1 FROM jobs WHERE lease_until > now()` finds a row (nothing deleted);
  reads the counts; then deletes, children first: every table of `store.forget.PURGED_TABLES` except `invoices`
  (whole tables; for `outbox` and `events` only `WHERE invoice_id IS NOT NULL`), `UPDATE portal_probes SET
invoice_id = NULL`, `messages`, `invoices`, `payment_proposals`, `payments`, `batches` (read the migrations for the
  order the foreign keys need, `invoices.payment_id` and `invoices.batch_id` included). Table names are module
  constants; no SQL built from input. Returns the counts read before deleting.
- Tests (docstrings `D229:`; seed with the helpers `tests/integration/test_store_forget.py` uses):
  - Two invoices with a row in every child table, one in a batch and one in a payment: after `wipe` every wiped
    table is empty and `count` gives 0 invoices.
  - A `taught_links`, `learned_portals`, `padron`, `gaps` row and an outbox and event row with no invoice survive; a
    `portal_probes` row survives with `invoice_id` NULL.
  - `wipe` returns the invoice count and the two folder paths, sorted, without duplicates.
  - A job with `lease_until` in the future: `ResetBusy`, and every row is still there.
  - Drift guard: every table with a column `invoice_id` (`information_schema.columns`, schema `public`) is wiped by
    `wipe` or is `portal_probes`.

Test: `uv run pytest -q tests/integration/test_store_reset.py`

## Step 3: the reset operation, dry run and apply `[worker]`

Files: `ops/reset.py` (new), `tests/integration/test_ops_reset.py` (new).

- `async def reset(pool, data_dir: Path, drive: <the drive port ops/forget.py uses> | None, *, apply: bool) ->
list[str]`: report lines in the style of `ops/forget.py`.
  - Without `apply`: `store.reset.count` in a read transaction; lines `invoices: <n>`, `drive: <folder>` per folder
    (or `drive: none configured` when `drive` is None and folders exist), `host: <dir>` per existing host folder
    among `tmp`, `captchas`, `mail`, `docs` (the existing constants of `pipeline/handlers.py`, `pipeline/captcha.py`,
    `pipeline/review.py`, `pipeline/chat_docs.py`), then `dry run: nothing changed`.
  - With `apply`: `store.reset.wipe` in one transaction (`ResetBusy` propagates); after the commit
    `drive.delete(folder)` for each folder (a failure gives `drive: failed <folder>` and the loop goes on), then each
    entry of the four host folders is removed (a symlink or file unlinked, a directory `shutil.rmtree`; the folders
    themselves stay); lines say what was done.
- Tests (docstrings `D229:`, a fake drive recording deletes and failing for one folder):
  - Dry run lists the invoice count, both folders and the host folders, and changes nothing (rows and files stay).
  - Apply empties the tables, calls `delete` for both folders, reports the failed one, and leaves the four host
    folders empty.
  - A symlink inside `mail/` pointing outside `data_dir` is unlinked and its target survives.
  - `drive=None` with folders: dry run says `drive: none configured`; apply still wipes the rows and host files.
  - A leased job: apply raises `ResetBusy` and removes no file.

Test: `uv run pytest -q tests/integration/test_ops_reset.py`

## Step 4: `invoicebot reset` on the host `[worker]`

Files: `cli.py`, `tests/unit/test_cli.py` (or the file that tests `invoice forget`'s wiring; name it in the commit).

- Subcommand `reset` with `--yes` ("apply the change; without it nothing changes"), built and run like
  `invoice forget` (same pool, `data_dir` and personal drive wiring). Prints the report lines; `ResetBusy` prints
  `busy: a job is running, try again in a minute` and exits 1.
- Tests (docstrings `D229:`): the parser accepts `reset` and `reset --yes`; the runner calls `ops.reset.reset` with
  `apply` matching `--yes` (fake in place of the real one, as the forget tests do); busy exits 1 with that line.

Test: `uv run pytest -q tests/unit/test_cli.py`

## Step 5: `/reiniciar` for admins `[worker]`

Files: `pipeline/commands.py`, `rules/messages_es.py`, `tests/integration/test_pipeline_commands.py` (the file that
covers `/gap`), `tests/unit/test_command_menu.py`.

- A port in `pipeline/commands.py`: `class Resetter(Protocol)` with `async def preview(self) -> int` (invoice count)
  and `def start(self, addressee: Addressee) -> None` (runs the reset in the background and answers the addressee).
  `CommandContext` gains `reset: Resetter | None = None`.
- `COMMANDS["reiniciar"] = Command(_reset, HELP_RESET, admin_only=True)`. `_reset`: no reset port → `RESET_UNAVAILABLE`;
  argument empty → `RESET_PREVIEW` with the count and the hint to send `/reiniciar BORRAR`; argument exactly `BORRAR`
  → `start(...)` and `RESET_STARTED`; anything else → `HELP_RESET`.
- Texts in `messages_es.py` (Spanish, the house tone): `HELP_RESET`, `RESET_UNAVAILABLE`, `RESET_PREVIEW`
  (`{count}` comprobantes, OneDrive folders and files go; stores, portals and users stay; "envía /reiniciar BORRAR"),
  `RESET_STARTED`, `RESET_DONE` (`{count}`), `RESET_BUSY`, `RESET_PARTIAL` (`{failed}` folders left to delete by hand).
- Tests (docstrings `D229, R-10.1:`): a non-admin gets the help text and `start` is never called; an admin's
  `/reiniciar` gets the preview with the fake's count; `/reiniciar BORRAR` calls `start` once and answers
  `RESET_STARTED`; `/reiniciar borrar` (wrong case) gets `HELP_RESET`; the menu lists `reiniciar` for admins only.

Test: `uv run pytest -q tests/integration/test_pipeline_commands.py tests/unit/test_command_menu.py`

## Step 6: the app runs the reset in the background `[inline: the worker's wiring edit was denied; intake.py joins it]`

Files: `ops/reset.py`, `app.py`, `pipeline/intake.py` (it builds `CommandContext` from `IntakeRoles`; `IntakeRoles`
gains `reset`), `tests/integration/test_ops_reset.py`, `tests/unit/test_app.py`.

- `class BackgroundReset` in `ops/reset.py` implementing `Resetter`: built with the pool, `data_dir`, the drive and
  the outbox queue function the commands use for replies; `preview` reads `store.reset.count`; `start` creates one
  task kept in a set (cleared by `add_done_callback`); a second `start` while one runs answers `RESET_BUSY`. The task
  runs `reset(..., apply=True)` and queues `RESET_DONE`, `RESET_BUSY` (on `ResetBusy`) or `RESET_PARTIAL` (when a
  folder failed) to the addressee through the outbox in its own transaction. An unexpected error is logged with
  `logger.exception` (no invoice data) and answered `RESET_UNAVAILABLE`.
- `app.py` builds one `BackgroundReset` and passes it in `CommandContext(reset=...)`.
- Tests (docstrings `D229:`): `start` then waiting for the task wipes the rows and queues `RESET_DONE` for the
  addressee; a leased job queues `RESET_BUSY`; a failing folder queues `RESET_PARTIAL`; a second `start` while the
  first runs queues `RESET_BUSY` and runs one reset; `test_app`: the command context carries a reset.

Test: `uv run pytest -q tests/integration/test_ops_reset.py tests/unit/test_app.py`

## Step 7: runbook `[inline: operator docs]`

Files: `docs/runbook.md`.

- A section "Start from zero (D229)": what goes and what stays, `podman exec … invoicebot reset` then `--yes`,
  `/reiniciar` and `/reiniciar BORRAR`, the busy answer, and that sent mails, Sheet rows and GitHub issues stay.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Not in this phase

- The scenario runner and the scenarios (9t24 `regress`).
- Removing flow A Google Sheet rows (the owner removes them by hand, as `forget` says).
- A reset of `gaps`, `learned_portals` or `taught_links` (they make the next run smoother; D229 keeps them).
