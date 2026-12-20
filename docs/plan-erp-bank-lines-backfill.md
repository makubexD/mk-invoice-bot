# Plan: read the movements of already filed statements (R-G42)

With `bank` on and `expenses` off, statements are filed without lines. Once `expenses` is on, a periodic bank task reads
each filed, unread statement from its Drive copy. No deploy.

Decisions:

- `bank_statements.lines_failed_at` marks a copy that cannot be used, so admins are told once. Sending the PDF again
  still reads it (`save_lines` only looks at `lines_read_at`).
- Permanent (marked, told): `StorageRefused`, over 20 MiB, locked, not a PDF, unlock timeout or helper failure, not this
  account and month, lines that do not add up, unreadable totals. `StorageUnavailable`: not marked, the run stops.
- An account no longer in the settings is skipped, not marked.
- Module switches apply at the next start, so the task is registered only when `expenses` is enabled.

## Step 1: column and store functions `[worker]`

Files: `migrations/versions/0073_bank_lines_failed.py`, `src/invoicebot/modules/bank/store.py`,
`tests/integration/test_bank_lines_store.py`.

- Migration 0073 (down_revision 0072): `ALTER TABLE bank_statements ADD COLUMN lines_failed_at timestamptz`; downgrade
  drops it.
- `UnreadStatement` frozen dataclass: `account_code, year, month, file_id, file_name`.
- `unread_statements(conn) -> list[UnreadStatement]`: rows with `lines_read_at IS NULL AND lines_failed_at IS NULL`,
  ordered by account, year, month.
- `mark_lines_failed(conn, code, year, month) -> bool`: sets `lines_failed_at = now()` only while `lines_read_at` and
  `lines_failed_at` are null; True when it marked.

Tests: unread lists a filed statement without lines; not one with saved lines; not one marked; mark returns False the
second time and after `save_lines`.

Test: `uv run pytest -q tests/integration/test_bank_lines_store.py tests/integration/test_schema.py`

## Step 2: admin notices `[inline: user-facing copy]`

File: `src/invoicebot/modules/bank/texts_es.py`. `BA-029` (copy unreadable), `BA-030` (lines do not add up), `BA-031`
(totals unreadable), with previews like `BA-024`. 027 and 028 belong to PR #605.

Test: `uv run pytest -q tests/unit/test_bank_texts.py tests/unit/test_text_style.py`

## Step 3: the backfill `[worker]`

Files: `src/invoicebot/modules/bank/backfill.py` (new), `src/invoicebot/modules/bank/intake.py`,
`tests/integration/test_bank_backfill.py` (new).

- Move the `values` dict that `intake._tell_admins` builds into a public `intake.notice_values(texts, account, year,
month, result) -> dict[str, object]`, used by both. No behaviour change.
- `backfill.backfill_task(live, seams: intake.Seams, reading: asyncio.Lock) -> PeriodicTask` (key `lines_backfill`,
  every 10 minutes).
- One short transaction lists `unread_statements`. Per statement, holding `reading` and no connection:
  `folders.read_file` (cap 20 MiB), `unlocker.unlock(data, [])`, then in a thread `statement.match(text, [account])`
  and `lines.read(text, year, month)`. Then one transaction: `lock_month`, then `save_lines`, or `mark_lines_failed`
  and, when it returned True, `ctx.notify` to every admin with `record=ids.RECORD`.
- `StorageRefused` is caught before `StorageUnavailable`. A log line holds only account, period and error type.

Tests (fake folders and unlocker, synthetic text): backfills once and a second run reads nothing from Drive; the line
rows and totals are saved; lines that do not add up: BA-030 once; unreadable totals: BA-031 once; locked, not a PDF,
refused by Drive, over the cap, another month's statement, unlock timeout: BA-029 once, silent second run;
`StorageUnavailable`: nothing marked, the next run succeeds; unknown account: skipped, not marked.

Test: `uv run pytest -q tests/integration/test_bank_backfill.py tests/integration/test_bank_intake_lines.py`

## Step 4: wiring `[worker]`

Files: `src/invoicebot/modules/bank/api.py`, `src/invoicebot/modules/bank/handler.py`,
`tests/integration/test_bank_backfill.py`.

- `BankHandler.reading` property returns its lock, so intake and backfill read one PDF at a time.
- `api.build`: `periodic=(backfill_task(...),)` when `"expenses" in erp.enabled`, else `()`.

Tests: with expenses on the module has the one periodic task; with it off, none.

Test: `uv run pytest -q tests/integration/test_bank_backfill.py`

## Step 5: spec and manual `[inline: tiny wording]`

Files: `specs/erp/mvp4a/spec.md` (R-G42), `docs/manual/erp-modules.md`: statements filed earlier are read by themselves
once Gastos is on; sending the PDF again is only needed after BA-029.

Test: `npx prettier --check specs/erp/mvp4a/spec.md docs/manual/erp-modules.md`
