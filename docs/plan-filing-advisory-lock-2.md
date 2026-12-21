# Plan: filing advisory lock, phase 2 (the bot's book writers)

Brief: `backlog/claimed/1221-1137-bank-1221-1110-filing-advisory-lock.md`. Design: `docs/filing-advisory-lock.md`
(phase 2). Phase 1 is merged (#666): `kernel/advisory.py` has `hold(pool, name, *, shared)`. Branch
`erp/filing-lock-bot-1221`. Tests: own files only, real Postgres, plus ruff, mypy, lint-imports. No deploy.

Decision: every bot writer already has `tx: Tx` (a factory for a transaction connection,
`kernel/module_control.py`), not a pool. So the bot takes the shared lock on a connection from `tx()`, held for the
whole `BOOK_LOCK` section and released in a `finally` before the connection goes back. A refused lock raises
`BookLocked`, a subclass of `StorageUnavailable`: every writer already documents `StorageUnavailable` as "a retry may
fix it, nothing is recorded", so none needs new handling and nothing blocks. One entry point, `book_guard(tx)` in
`book.py`, replaces `async with BOOK_LOCK:` at the 8 sites (4 in `book.py`, 2 in `book_owner.py`, `books_check.py`,
`copy.py`).

## Step 1: shared lock on a `tx` connection `[worker]`

Files: `src/invoicebot/kernel/advisory.py`, `tests/integration/test_advisory_lock.py`.
Add `class BookLocked(StorageUnavailable)` (import from `kernel.storage`) and
`held_shared(tx: Tx, name: str)`, an `@asynccontextmanager`: `async with tx() as conn`, try
`pg_try_advisory_lock_shared(hashtext(name))`; refused raises `BookLocked` (message `the book is being filed`);
acquired yields, and in `finally` unlocks through the same `_release` rules `hold` uses (skip when the connection is
closed or broken, close it when the unlock fails; reuse that code, do not copy it). Tests (real Postgres, `R-9.16`,
a `tx` built from the `db_pool` fixture the way other tests do): acquired and released after the block; refused with
`BookLocked` while `hold(pool, BOOK_FILING_LOCK)` is exclusive; `BookLocked` is a `StorageUnavailable`; two shared
holders together; the lock is released when the body raises. Run: `uv run pytest -q tests/integration/test_advisory_lock.py`.

## Step 2: `book_guard` and the `book.py` sites `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `tests/integration/test_expenses_book_append.py`.
Add `book_guard(tx)` in `book.py`: an `@asynccontextmanager` doing `async with BOOK_LOCK, held_shared(tx,
BOOK_FILING_LOCK): yield`. Replace `async with BOOK_LOCK:` with `async with book_guard(tx):` in `append_pending`,
`rewrite_expense`, `rewrite_at`, `_correct`. Keep `BOOK_LOCK` as is (other modules and the filing tool import it).
Tests: with the exclusive filing lock held, `append_pending` raises `BookLocked`, writes nothing to the sheet and
leaves its pending rows pending; the same call succeeds once the lock is released. Run:
`uv run pytest -q tests/integration/test_expenses_book_append.py`.

## Step 3: the other writers `[worker]`

Files: `src/invoicebot/modules/expenses/book_owner.py`, `src/invoicebot/modules/expenses/books_check.py`,
`src/invoicebot/modules/expenses/copy.py`, `tests/integration/test_expenses_book_owner.py`.
Replace `async with BOOK_LOCK:` with `async with book_guard(tx):` at the 2 sites in `book_owner.py` (`sync_owner_rows`,
`correct_amount`), in `books_check.compare` and in `copy.refresh`; import `book_guard` from `book` instead of
`BOOK_LOCK` where it is no longer used (drop an unused import). Tests in `test_expenses_book_owner.py`: with the
exclusive lock held, `sync_owner_rows` and `correct_amount` raise `BookLocked` and write nothing; the call works after
release. Run: `uv run pytest -q tests/integration/test_expenses_book_owner.py` and, because `books_check` and `copy`
changed, their own existing tests: `uv run pytest -q tests/integration -k "books_check or expenses_copy"`.

## Step 4: runbook and design `[worker]`

Files: `docs/mailbox-filing.md`, `docs/filing-advisory-lock.md`.
Remove the "stop the bot while `--apply` runs" advice in both places (the bot's book writers now take the shared lock
and fail with a retryable `StorageUnavailable` while a run holds it; a tool run refuses to start while a bot writer
holds it, exit 1). Say that a bot book write can fail with a retryable error while a filing run is going, and that
the owner may see "try again". In the design note mark phase 2 as built and name `book_guard`. Run:
`npx prettier --check docs/mailbox-filing.md docs/filing-advisory-lock.md`.
