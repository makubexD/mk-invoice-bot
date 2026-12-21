# Design: filing tool and bot share a Postgres advisory lock (R-9.16 follow-up of #663)

`BOOK_LOCK` is an `asyncio.Lock`, so it only serialises coroutines of one process. The filing tool and the bot's
book writers therefore share a Postgres advisory lock while `mailbox-file --apply` or `mailbox-unfile --apply`
runs.

## The lock

- **Key:** one name, `expenses_book_filing`, passed to `pg_try_advisory_lock(hashtext(...))`. One home in
  `kernel/advisory.py` (`BOOK_FILING_LOCK`; `kernel` is importable by the tool in `cli*` and by `modules/expenses`, `store` is not), imported by the tool and, in phase 2, by the bot.
- **Kind:** a **session** lock on a dedicated connection taken from the pool and held for the whole `--apply` run
  (file or undo), because the run spans many short transactions. Released in a `finally`; a crashed process drops its
  connection, so Postgres releases it too.
- **Non-blocking:** `pg_try_advisory_lock`. When another holder has it, the tool prints
  `mailbox-file: another run holds the book lock` (or `mailbox-unfile: ...`) and exits 1 before any write. The
  dry run takes no lock: it writes nothing.
- **Taken by whom:** the tool takes it **exclusive** through `hold`; the bot's book writers take it **shared**
  through `held_shared` (wrapped by `book_guard`). Bot writers do not exclude each other (the in-process
  `BOOK_LOCK` still orders them), but a held exclusive lock refuses them with `BookLocked` (a retryable
  `StorageUnavailable`, nothing written), and the tool refuses to start while any bot writer holds a shared one.
  Both are **session** locks on a held connection: the bot's Sheets write runs outside any database transaction, so
  a transaction-scoped lock would not cover it.
- **Pool capacity:** the held connection is one of the pool's five; the run's own writes use others. A test proves a
  second `pool.connection()` still works while the lock is held.

## Phases

1. **Phase 1:** `kernel/advisory.py` (exclusive and shared); the tool takes the exclusive lock around `--apply` of
   both commands; orphan `intent` fix; runbook. Its own PR.
2. **Phase 2 (built):** the bot side. The book writers in `book.py` (4 sites), `book_owner.py` (2),
   `books_check.py` and `copy.py` take the shared lock through `book_guard(tx)` in `book.py`, which wraps
   `BOOK_LOCK` and `held_shared(tx, BOOK_FILING_LOCK)` on a connection from the writer's `tx`. A refused lock
   raises `BookLocked`, a retryable `StorageUnavailable`; nothing is written. The bot skips and retries, and never
   blocks on the tool. The runbook's "stop the bot" advice is gone.

## Orphan `intent` rows

`_file_drive` stores the `intent` row, then calls `ensure_folder` and `put_file`. If either raises, the row stayed in
`intent` with no `drive_file_id`. Fix: when the Drive call raises a storage error, look for the file at
`folder/name` (`filer.child`):

- the lookup succeeds and finds the file: mark the row `done` with its id;
- the lookup succeeds and finds nothing: mark the row `undone`;
- the lookup itself raises: leave the row in `intent` (a person checks it, as the runbook says).

In every case the original error is re-raised, so the outcome is `failed`. A hard process kill before this runs
leaves the row `intent`; the next run reports it `interrupted`. `shortcut:` Drive may briefly not list a file it just
created; then `undone` would leave an untracked file, which the next run skips as `exists` and undo cannot reach.
The step-3 test pins the lookup's own error path; the eventual-consistency risk is noted in the runbook.
