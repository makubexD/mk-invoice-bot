# Plan: an unanswered file question is reminded, then closed (R-K47, owner 2026-12-28)

Brief `1228-1104`. Spec: R-K47 (`specs/erp/mvp0/spec.md`), texts K-034 to K-037, R-G26 points at it. Not deployed by
this plan; the reconciliation lane deploys. Built apart from brief `1228-1125` (complete card sends a photo to capture):
the two PRs are not merged together.

## Design

- **What exists.** R-K8's focus ends after `focus_timeout_minutes` (120) in silence. The kept file of a file question
  sits in `messages`, named by `k_file` in the focus state; once the focus times out nothing reads `k_file` again, so
  the file is never filed or handed to capture: it is lost in practice. R-K47 fixes that for the case the owner hit.
- **Scope of phase 1.** Only a pending file question (K-010, K-011), which the kernel itself owns, so no module
  changes. Module steps that ask for a value or a file are a later phase: they need each module to declare which
  steps ask, and a silent close would otherwise cut a step the person is still typing at. Phase 2 (module steps and
  the idle close at 30 minutes, owner's wider ask) is E-D873 and backlog brief `1228-question-reminder-phase-2`; until
  then those steps end at the focus timeout. This is a gap in `docs/platform-map.md`, written in step 5.
- **The clock** is the focus row's `last_activity_at`, which `file_question.ask` stamps and any later message of the
  person moves, so no new column and no migration. The one new fact, "reminded", is a key `reminded` inside the
  `k_file` dict (checked: `K_FILE` is only written by `file_question.ask` and kept by `context.py`, and
  `take_pending` removes the whole dict), so it is created and dropped with the pending file and a later question
  starts a new clock. It is set without moving the stamp (a new store function), so it cannot move the close time.
  Checked in the code: after the focus times out nothing reads `k_file`, so today the kept file is lost.
- **Upper bound.** A row older than `focus_timeout` is skipped: R-K8 has already ended that focus, and it is the only
  protection against a first sweep after a deploy or a long outage messaging old rows (it also keeps every message
  inside the person's 24 h WhatsApp window, since the person wrote less than the focus timeout ago).
- **A kernel loop**, like `held_files.release_due`: every minute, one query finds focus rows with `k_file` whose
  clock is past the reminder time (and `k_reminded` absent) or the close time. Each row is handled in its own
  transaction under the person lock (`LOCK_PREFIX + profile_id`), re-reading the focus first, so an answer that
  arrived meanwhile wins. Time comes from the database clock (`now()`).
- **Close first.** A row past the close time is closed with no reminder, so a restart or outage never sends a late
  reminder. Closing in one transaction: queue K-035 (with K-036 or K-037), hand the copy to capture (the same
  `capture_copy` and `services.capture` the "Es una factura" press uses, D4, so a rerun adds nothing), delete the
  focus. A database person (`db_senders.is_db`) is never handed to capture (R-K21): K-037.
- **Windows.** Both messages go minutes after the person's own message, inside WhatsApp's free window; the outbox
  decides the channel as for every reply, and no template is used (E-D226).
- **Config** `question_remind_minutes` (10) and `question_close_minutes` (30) in `ErpConfig`, host settings beside
  `focus_timeout_minutes` (E-D231). Validation: remind < close <= focus_timeout (checked:
  no test or config sets a focus timeout below 30 except the invalid 0 and -5 ones).

## Step 1: config keys and texts `[worker]`

Files: `src/invoicebot/kernel/config.py`, `src/invoicebot/kernel/texts_es.py`, `tests/unit/test_kernel_config.py`,
`tests/unit/test_kernel_texts.py`.

- `ErpConfig`: `question_remind_minutes: int = Field(default=10, ge=1, le=1440)`, `question_close_minutes: int =
  Field(default=30, ge=2, le=1440)`, and a model validator: remind < close <= `focus_timeout_minutes`, else a clear
  error.
- `texts_es.py`: K-034 to K-037 exactly as in the spec table (named constants for the ids, in the file's style,
  `{file}` filled with the existing `FILE_PHOTO` / `FILE_OTHER` words), and a `samples` entry
  `"outcome": ("lo que pasó con el archivo", "Mandé la foto a revisión como una factura nueva.")` for the admin editor.
- Tests (docstring starts `R-K47`): defaults 10 and 30; remind equal to close is refused; close above the focus
  timeout is refused; remind 1 close 2 with timeout 120 is accepted; each K-034 to K-037 text exists and formats with
  its placeholders.
- Run: `uv run pytest -q tests/unit/test_kernel_config.py tests/unit/test_kernel_texts.py`.

## Step 2: store functions `[worker]`

Files: `src/invoicebot/kernel/store.py`, `tests/integration/test_kernel_store.py`.

- `QUESTIONS_DUE_SQL`: `SELECT profile_id FROM k_focus WHERE state ? 'k_file' AND last_activity_at > now() -
  make_interval(mins => %s) AND (last_activity_at <= now() - make_interval(mins => %s) OR (NOT state->'k_file' ?
  'reminded' AND last_activity_at <= now() - make_interval(mins => %s)))` with the focus timeout, close and remind
  minutes as parameters; `async def questions_due(conn, timeout, remind, close) -> list[str]`.
- `async def mark_reminded(conn, profile_id)`: `UPDATE k_focus SET state = jsonb_set(state, '{k_file,reminded}',
  'true')` that does not touch `last_activity_at`.
- Tests (R-K47, real Postgres, rows made with `set_focus` and `last_activity_at` set by SQL): a row with `k_file`
  1 minute old is not due; 11 minutes old and not reminded is due; 11 minutes old and reminded is not due; 31 minutes
  old is due whether reminded or not; a row older than the focus timeout is never due; a new `k_file` (as
  `ask` writes it after a first one was taken) is not marked reminded; a row with no `k_file` is never due however old; `mark_reminded` keeps
  `last_activity_at` and the other state keys.
- Run: `uv run pytest -q tests/integration/test_kernel_store.py -k question`.

## Step 3: the sweep `[worker:high: reasoning: person lock, the capture hand-over and the re-read of the focus decide whether a file can be lost or sent twice]`

Files: `src/invoicebot/kernel/question_sweep.py` (new), `tests/integration/test_question_sweep.py` (new).

- Module docstring: "Remind an unanswered file question once, then close it and hand the file on (R-K47)."
- `async def sweep(pool, services, texts, remind: timedelta, close: timedelta) -> None`: take the due ids, then for
  each one open its own transaction, take `LOCK_PREFIX + profile_id`, re-read the focus with `store.get_focus` and
  decide again with the same SQL condition (`questions_due` filtered to this id), because the person may have
  answered. Past the close time: `_close`; else past the remind time and not reminded: `_remind`.
- `_remind`: queue K-034 to `Addressee(services.recipient_channel(profile_id), profile_id)` under the module's area
  heading with the buttons of the question (`file_question._buttons`, made public as `answer_buttons`, same inputs:
  the pending record and `is_db`), then `mark_reminded`. Sent once.
- `_close`: read the pending message as `file_question.take_pending` does (extract the message lookup into a
  function that takes the connection, focus and nothing else, used by both: DRY), queue K-035 with K-036 (capture
  person, after `services.capture(conn, capture_copy(msg))`) or K-037 (database person, or no capture wired, or the
  message gone), then `store.close_focus`. A failure of one person is logged and does not stop the others.
- Tests (R-K47, both channels as the fake channel and a Telegram-shaped address; focus rows made by SQL): reminder
  sent once on two sweeps; not sent when the person already answered (`k_file` gone); close message after the close
  time, focus gone, no reminder with it; a file older than the close time at the first sweep (restart) closes with
  no K-034; capture person: capture called once with the copy whose `external_id` is the original's plus `#k`, K-036
  queued; database person: capture not called, K-037; the stored message missing: K-037, no error; a second sweep
  after the close changes nothing; a message arriving between the due query and the lock (activity moved) is left
  alone; the next file the person sends after a close goes to capture through the normal front door; remind, answer, a
  second file in the same focus: the second is reminded too (new clock); a focus older than the timeout gets nothing.
- Run: `uv run pytest -q tests/integration/test_question_sweep.py tests/integration/test_file_question.py`.

## Step 4: wiring `[worker]`

Files: `src/invoicebot/kernel/wiring.py`, `tests/unit/test_kernel_wiring.py`.

- Beside the `held_files` loop: `partial(repeat, "question_sweep", _QUESTION_SWEEP_EVERY, partial(question_sweep.sweep,
  pool, services, texts, remind, close), on_stuck)`, `_QUESTION_SWEEP_EVERY = timedelta(minutes=1)`, with the two
  windows from `erp`. It runs with every module set, like the held files loop.
- Test (R-K47): the loops built for a config include one named `question_sweep`, and the windows are the config's.
- Run: `uv run pytest -q tests/unit/test_kernel_wiring.py`.

## Step 5: docs `[worker]`

Files: `docs/platform-map.md`, `docs/architecture.md` only if it shows the focus lifecycle.

- `platform-map.md`: the chat focus section says a file question is reminded after 10 and closed after 30 minutes,
  the file goes to capture (or is dropped for a database person), and that module steps asking for values are not
  yet reminded (the gap).
- Add the backlog brief for phase 2 (`../backlog/` lane brief, written by hand, not committed to this repo).
- Run: `uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src && uv run lint-imports`.
