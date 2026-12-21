# Plan: filing tool and bot share an advisory lock (R-9.16 follow-up of #663)

Brief: `backlog/claimed/1221-1137-bank-1221-1110-filing-advisory-lock.md`. Design: `docs/filing-advisory-lock.md`.
Two phases, one PR each. The brief moves to `done/` only when phase 2 is merged. Tests: own files only, real
Postgres, plus ruff, mypy, lint-imports. No deploy.

## Phase 1: the tool side, branch `erp/filing-advisory-lock-1221`

### Step 1: advisory lock helper `[worker]`

Files: `src/invoicebot/kernel/advisory.py`, `tests/integration/test_advisory_lock.py`.
Add `BOOK_FILING_LOCK = "expenses_book_filing"` and `hold(pool, name, *, shared=False)`, an `@asynccontextmanager`
that takes one pool connection and runs `pg_try_advisory_lock(hashtext(%s))` (or `pg_try_advisory_lock_shared`),
yields the bool, and in `finally` unlocks when it got the lock. Docstring says why it is a session lock. Tests (real
Postgres, docstring starts `R-9.16`): first exclusive holder gets True; a second exclusive holder gets False; a
shared holder gets False while exclusive is held and True beside another shared holder; an exclusive holder gets
False while a shared one is held; free again after the block exits; released when the block raises; a second
`pool.connection()` still works while the lock is held. Run: `uv run pytest -q tests/integration/test_advisory_lock.py`.

### Step 2: the tool takes the lock for `--apply` `[worker]`

Files: `src/invoicebot/cli_mailbox_filing.py`, `tests/unit/test_cli_mailbox_filing.py`.
In `_run_file` and `_run_unfile`, when `apply` is true, wrap the work in `hold(pool, BOOK_FILING_LOCK)`; when it
yields False show `mailbox-file: another run holds the book lock` / `mailbox-unfile: another run holds the book lock`
and return 1 before any Drive, Mail or Sheets call. A dry run does not take the lock. Follow how the existing tests
fake the pool and clients. Cases: `--apply` with the lock held elsewhere prints the line, exits 1 and never calls
`file_batch`; same for unfile and `undo_batch`; a dry run with the lock held still runs. Run:
`uv run pytest -q tests/unit/test_cli_mailbox_filing.py`.

### Step 3: no orphan file `intent` `[worker:high: reasoning: crash-window semantics need a judgment on found vs missing file]`

Files: `src/invoicebot/modules/expenses/mailbox_filing.py`, `tests/integration/test_mailbox_filing.py`.
In `_file_drive`, catch the storage errors Drive raises (`StorageRefused`, `StorageUnavailable` from
`kernel.storage`; never `Exception`) around `ensure_folder` and `put_file`. On error look up
`filer.child(folder_id, plan.name)`: found, mark done with its id (`_MARK_FILE_DONE_SQL`); absent, mark undone
(`_mark_undone`); the lookup itself raises, leave the row `intent`. Always re-raise the original error with `raise`.
Cases: put raises, file absent: row `undone`, outcome `failed`; put raises, file exists: row `done` with the file id;
put raises and the lookup raises too: row stays `intent`, the original error is the one raised; a rerun after the
absent case files the message. Run: `uv run pytest -q tests/integration/test_mailbox_filing.py`.

### Step 4: runbook for phase 1 `[worker]`

Files: `docs/mailbox-filing.md`.
Keep "stop the bot" (phase 2 removes it) but add that `--apply` takes a Postgres advisory lock and refuses to start
(exit 1, `another run holds the book lock`) while another run holds it; add that exit-1 case to the exit-codes
paragraph. In Recovery say a failed upload ends `undone` or `done` unless the Drive lookup also failed or the process
was killed; those still stay `intent`. Note that Drive may briefly miss a file it just created. Run:
`npx prettier --check docs/mailbox-filing.md docs/filing-advisory-lock.md`.

## Phase 2: the bot side (own plan file `docs/plan-filing-advisory-lock-2.md`, written when it starts)

Roadmap only: pass the pool to the book writers in `book.py`, `book_owner.py`, `books_check.py` and `copy.py`; each
takes `hold(pool, BOOK_FILING_LOCK, shared=True)` around its `BOOK_LOCK` section and, when refused, skips and retries
the way a refused write already does; tests per writer with the exclusive lock held; remove "stop the bot" from the
runbook. Split further if it exceeds 4 files per step.
