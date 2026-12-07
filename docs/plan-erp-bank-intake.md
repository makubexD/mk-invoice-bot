# Plan: ERP bank, statement intake outside the webhook transaction (R-G33)

Runbook §19 lists this as a condition for turning `bank` on. Today `modules/bank/intake.py` downloads, unlocks and
uploads inside the message's transaction, under the person's lock, and waits for the shared heavy slot with no
deadline. The pool has five connections, so a few PDFs sent at once can use them all and stall capture.

## Design

The handler only queues the work with `ctx.after_commit` (already used by `expenses`), so the webhook transaction
ends at once. The job:

- runs **one statement at a time** (an `asyncio.Lock` the handler owns). A waiting job holds no connection and no
  file bytes, so the whole intake never holds more than one pool connection;
- downloads, unlocks and reads the PDF with **no** transaction open;
- files it in one transaction under the month lock (Drive calls included, as today);
- takes the **person's lock last**, only for the audit, the answer and the focus. A slow Drive upload therefore
  never blocks the same person's next message.

Lock order: month lock, then person lock. Nothing takes them the other way round once the intake leaves the
message's transaction, so they cannot deadlock.

Decisions:

- D1, no new queue or table. The cost: a restart while a PDF is being read loses that job, and Telegram does not
  redeliver a committed message. The person gets no answer and sends it again, which is safe (the month is filed
  once). Mark it with a `shortcut:` comment and say it in the runbook.
- D2, no new chat text and no "recibido" message. The answers stay BA-002 to BA-011 and K-001.
- D3, a failed job still answers K-001 and records nothing (R-K14, D10 of the statements plan).
- D4, if the person's focus has left `bank` by the time the answer is ready, the job never takes it back: BA-006
  goes without "Es una factura".
- D5, a non-PDF attachment needs no I/O and is still answered inside the message.
- D6, after the last missing month, a PDF sent before the answer arrives still goes to `bank`, not capture.

- D7, the wait for the shared heavy slot keeps no deadline. It now holds no connection and no database lock, so it
  delays only statements; the helper run itself keeps its timeout. The runbook says so (step 3).

## Not in this plan

- `app.py` and `cli.py` wiring: the coordinator's. **Note for the coordinator:** the app's shutdown awaits
  `FrontDoor.settle()` (since `expenses` part 3) with no deadline, so a deploy waits for every queued statement.
- The status screen (`BankHandler._status`) also lists Drive inside the message's transaction. It is one short
  listing per button press, not a download or an unlock; revisit if it shows up in the logs.
- No change to `pipeline/`, `rules/`, `queue/`, the pool size or any migration.

## Step 1: a message context for after-commit jobs `[inline: kernel seam design; the worker is ruled out]`

Files: `src/invoicebot/kernel/registry.py`, `kernel/context.py`, `kernel/daily.py`, `kernel/front_door.py`,
`tests/integration/test_kernel_daily.py`.

- `registry.py`: add to `TaskContext`
  `async def message_context(self, conn, msg: InboundMessage) -> ModuleContext`. Docstring: takes the person's
  intake lock in `conn` and holds it to the commit, so call it after any slow work; `focus` is None unless it is
  still this module's. Move `front_door._MODULE_FAILED` here as `K_MODULE_FAILED`.
- `context.py`: one function that builds a `KernelContext` for `(conn, msg, module, focus, texts, services)`, with
  the grants and areas read as `FrontDoor._context` does now.
- `front_door.py`: `_context` uses that function; import `K_MODULE_FAILED`. No behavior change.
- `daily.py`: `KernelTaskContext.message_context` takes `store.LOCK_SQL` with `LOCK_PREFIX + msg.profile_id`, reads
  the focus, drops it when `focus.module` is another module, and calls the function above. `now` is `msg.received_at`, or the kept focus's `last_activity_at` when that is
  later, so a job's focus write never moves the stamp back (R-K8). Date logic reads `msg.received_at`.

Tests (integration):

| Case                                                   | Expected                                                    |
| ------------------------------------------------------ | ----------------------------------------------------------- |
| focus is this module's; `reply` and commit             | one outbox row to the message's channel, with its `rule_id` |
| focus is this module's                                 | `ctx.focus` has its step and state                          |
| focus is another module's                              | `ctx.focus` is None and that focus is unchanged             |
| focus touched after `received_at`; `set_focus`, commit | `last_activity_at` is not older than before                 |
| before commit, a second connection tries that lock     | `pg_try_advisory_xact_lock` returns false                   |

Test: `uv run pytest -q tests/integration/test_kernel_daily.py tests/integration/test_kernel_front_door_run.py`

## Step 2: read and file the statement after the message commits `[inline: lock order and transaction design; the worker is ruled out]`

Files: `src/invoicebot/modules/bank/intake.py`, `modules/bank/handler.py`, `tests/integration/test_bank_intake.py`.

- `handler.py`: `BankHandler.__init__` creates `self._reading = asyncio.Lock()` and passes it to
  `intake.take_statement`. Update the `Raises` docstring: Drive failures are now answered by the job.
- `intake.take_statement(ctx, msg, settings, seams, reading)`: a non-PDF gets `_not_a_statement` now (D5);
  otherwise `ctx.after_commit(...)` with a job bound to `msg`.
- The job holds `reading` for all of it. It downloads, unlocks and matches with no transaction. Each answer opens
  `tasks.transaction()`, then `tasks.message_context(conn, msg)`.
- Any exception: answer `K_MODULE_FAILED` in a fresh transaction, then re-raise so `AfterCommit` logs the type.
- `_file`: the closed-month check uses `msg.received_at` and `tasks.timezone`. Then one transaction: `lock_month`,
  `get_statement`, the Drive calls, `record_statement` (`filed_by=msg.profile_id`), `coverage.missing` when a file
  was uploaded, and **only then** `message_context` for audit, answer and `close_own_focus`. No Drive call comes
  after `message_context`.
- `shortcut:` comment for D1. Update the module docstring.

Existing tests stay as they are (`CatalogChat` already awaits `front_door.settle()`). New cases, with an unlocker or
`FakeFolders.put_file` that waits on an `asyncio.Event`:

| Case                                                                     | Expected                                                                     |
| ------------------------------------------------------------------------ | ---------------------------------------------------------------------------- |
| `db_pool.max_size + 1` sends of one statement, unlocker held             | a new pool connection answers within 2 s; nothing uploaded; one unlock began |
| then released                                                            | one upload, one row, one BA-002, the rest BA-008                             |
| `put_file` held; another connection tries the person's lock              | `pg_try_advisory_xact_lock` returns true                                     |
| unlocker raises `TimeoutError`                                           | K-001 only; no row, no upload                                                |
| not a statement; focus closed in the database while the unlocker is held | BA-006 with no buttons; no focus                                             |

The held cases do not use `CatalogChat.send_file`, which awaits `settle()` and keeps one outbox baseline: they
call `persist(intake, [message, ...])` directly, check while held, release, call `settle()` once, then read the
outbox once.

The first and third cases must fail on the old code. Every docstring starts with `R-G33` or `R-K14`.

Test: `uv run pytest -q tests/integration/test_bank_intake.py tests/integration/test_bank_channels.py tests/integration/test_bank_screens_channels.py`

## Step 3: runbook `[inline: tiny docs edit]`

File: `docs/runbook.md` (§19, "Estados de cuenta").

- Delete the "Also before turning it on: move the intake out of the webhook request" bullet; "Turn it on" now
  needs only the three owner points.
- Add one line: a PDF with no answer after a few minutes (for example after a restart) is sent again; the month is
  never filed twice.
- Add one line: statements are read one at a time and wait for the same slot as OCR, so an answer can be slow.

Test: `uv run pytest -q tests/unit/test_docs.py && npx prettier --check docs/runbook.md`

## Finish

Full gates from `CLAUDE.md`, then `py-code-reviewer` and `py-security-auditor` (file parsing) on the diff.
