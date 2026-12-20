# Plan: the statement reminder and closing a month (E4d phase B, R-G46, R-G47)

Roadmap: [plan-erp-bank-movements.md](plan-erp-bank-movements.md); screen 7 of
[mockups-bank-movements.md](mockups-bank-movements.md). Behind the `bank` and `expenses` switches. Synthetic data only.

Decisions:

- A closed month is one row of `bank_closed_months`. It counts as filed for what is missing or unrecorded. The month
  check (R-G34) does not read it, so a closed month still does not match. A statement filed later wins over the row.
- The two times are two daily tasks over one function. The first one stays quiet when the second one's time has passed,
  so a late start sends one message.
- Question 58: an account that misses only the last month gets its own line in BA-003.
- The ITF rows of a closed month read `ITF -- sin verificar`; the next book sync writes it (phase A's pass).

- With `SEND` the reminder has four buttons (screen 7 has three): WhatsApp then shows them as a list, which the
  channel already does for more than three; `SEND` stays because without it the person cannot send the file.
- Phase A's deferred Medium (a rewrite not read back reads as "gone") matters more here, as one "Confirmar" rewrites
  many rows. These rewrites change only the concept, so step 5 makes the owner-row sync accept either bot concept on
  an ITF row. The amount case stays deferred, as before.
- One "Confirmar" over several months rewrites many rows and may meet the Sheets read quota; a later pass finishes it.
- "Sí, cerrar" closes what is missing up to its stamp. If `first_month` was moved earlier between the question and the
  tap, those older months close too; accepted, as only an admin's change does that.
- Migration 0068 is free (checked 2026-12-20: main ends at 0067).

## Step 1: closed months are stored and count as filed `[worker]`

Files: `migrations/versions/0068_bank_closed_months.py` (new), `src/invoicebot/modules/bank/store.py`,
`src/invoicebot/modules/bank/coverage.py`, `tests/integration/test_bank_coverage.py`, `test_schema.py` (add
`bank_closed_months` to `EXPECTED_TABLES`), `expenses_db.py` (add it to `_EXPENSES_TABLES`, after `bank_statements`,
so it is cleared between tests).

Migration (down revision `0067`, plain SQL via `op.execute`, downgrade drops the table): `bank_closed_months(account_code
text, year integer, month integer CHECK 1..12, closed_by text NOT NULL, closed_at timestamptz NOT NULL DEFAULT now(),
PRIMARY KEY (account_code, year, month))`. Store: `close_months(conn, code, months, person)` (insert, `ON CONFLICT DO
NOTHING`) and `closed_months(conn) -> set[tuple[str, int, int]]` of closed months that have no `bank_statements` row.
No commit in either. `coverage.missing` and `coverage.unrecorded` treat those months as filed.

Test cases: a closed month is not in `missing`; a closed last month is not in `unrecorded`; other months and other
accounts stay; closing twice keeps one row; a closed month with a statement row is not in `closed_months`.

Test: `uv run pytest -q tests/integration/test_bank_coverage.py tests/integration/test_schema.py`

## Step 2: the reminder texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/bank/texts_es.py`, `ids.py`, `tests/integration/test_bank_reminder.py`,
`test_live_run_bank.py` (the new title of `BA-102`).

`BA-019` "Aviso estados: segunda hora" (label), `BA-020` "¿Cerrar sin estado de cuenta?", `BA-021` "{account} ·
{months} queda sin estado.\nSus ITF calculados quedan \"sin verificar\". Si envías el PDF después, los reviso."
(screen 7's wording),
`BA-022` "Listo: cerré sin estado de cuenta {account} · {months}.", `BA-104` "Confirmar", `BA-105` "Sí, cerrar",
`BA-106` "Volver"; `BA-102` becomes "Más tarde". Sample for `months`. Ids: `CONFIRM = "ban_confirm"`, `BACK =
"ban_back"`, `PICK = "ban_close_"`, `YES = "ban_yes_"`, `TASK_SECOND = "statements_second"`.

Test: `uv run pytest -q tests/unit/test_text_check.py`

## Step 3: twice a day, every account named, "Confirmar" `[worker]`

Files: `src/invoicebot/modules/bank/settings.py`, `reminder.py`, `api.py`, `tests/integration/test_bank_reminder.py`.
Also the callers of what changes: `test_bank_channels.py` (`reminder_task`) and `test_erp_schedules.py`
(`bank.reminder_at`, the tasks and settings listed there) and `test_live_run_bank.py` (the exact button titles at
two places: `["Confirmar", "Más tarde", "Ver carpeta"]`, with "Enviar estados" first when the focus did not open).
In `test_erp_schedules.py`, `[task] = module.daily` fails with two tasks: pick the task by key, add a
`bank.reminder_at_2` case at 18:00 to the time and near-midnight parametrize lists, and add it to the Horarios set.

- `reminder_at_2: TimeOfDay = time(18, 0)`; setting `bank.reminder_at_2` next to `bank.reminder_at` with `BA-019`.
- `reminder_task` becomes `reminder_tasks`, returning two `ModuleTask`s (`ids.TASK` at `reminder_at`, `ids.TASK_SECOND`
  at `reminder_at_2`). Either time may be the later one: a task returns early when the other task's time is later than
  its own and local time is at or past it. With equal times the second returns early.
- The reminder's buttons: `CONFIRM` ("Confirmar"), `LATER`, `FOLDER`, with `SEND` first when the focus did not open.
- `status_message`, BA-003 branch: an account that misses only `last` adds `"{label}: {month_name}"`; `n` is unchanged.

Test cases: each task sends at its time; late start at 18:30 sends once, also with the second time set before the
first (08:00 and 09:00, start at 10:00); equal times send once; BA-003 names an account
that misses only the last month; the buttons are in that order.

Test: `uv run pytest -q tests/integration/test_bank_reminder.py tests/integration/test_bank_channels.py
tests/integration/test_erp_schedules.py tests/integration/test_live_run_bank.py`

## Step 4: the closing screens `[worker]`

Files: `src/invoicebot/modules/bank/closing.py` (new), `handler.py`, `tests/integration/test_bank_closing.py` (new).

- `ban_confirm`: `BA-020` with one button per active account that is missing months (`PICK + code`, title
  `account_title`, at most 9) and `BACK`. Nothing missing: the status.
- The status is `BankHandler._status`, which `closing.py` must not reach into or copy: each closing function returns
  `False` when the status is wanted, and `handler.py` then calls `self._status`. `__call__` matches `PICK` and `YES`
  with `startswith`; the `YES` id splits with `rsplit("_", 1)` (codes are `^[A-Z0-9-]{1,12}$`).
- `PICK + code`: `BA-021` (`account` = `account_list_label`, `months` = `month_runs(missing, last[0])`), buttons
  `YES + f"{code}_{year}{month:02d}"` (the newest missing month) and `BACK`. Unknown code or nothing missing: status.
- `YES…`: recompute what is missing, close the months up to the stamp (`store.close_months`, the sender as
  `closed_by`, in `ctx.conn`), reply `BA-022`; when nothing is missing or unrecorded afterwards, close the module's own
  focus. Stale, bad or unknown: status, nothing written.
- `BACK`: status.

Test cases: confirm lists only missing accounts; pick shows the months; yes closes exactly them and the next status
omits the account; a month that became missing after the question (stamp older) stays open; a second yes writes
nothing and shows the status; a bad code writes nothing.

Test: `uv run pytest -q tests/integration/test_bank_closing.py`

## Step 5: the owner-row sync takes either bot concept on an ITF row `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `book_owner.py`, `itf.py`,
`tests/integration/test_expenses_itf_pass.py`, `tests/unit/test_expenses_itf.py` (it imports `ITF_CONCEPT` from
`itf`; import it from `book`).

`ITF_CONCEPT` moves from `itf.py` (which keeps no copy) to `book.py`, next to a new `ITF_UNVERIFIED = "ITF -- sin verificar"` and
`ITF_CONCEPTS` (both). In `book_owner._match_bot_rows`, a row of kind `itf` also matches with either of them, and so
it does where `book._rewrite_change` looks for a moved row (`_candidates`).

Test cases: an ITF row whose sheet concept is the other bot concept is not marked gone by the sync; a concept the
owner typed is still not the bot's row.

Test: `uv run pytest -q tests/integration/test_expenses_itf_pass.py tests/unit/test_expenses_itf.py`

## Step 6: the ITF rows of a closed month `[worker]`

Files: `src/invoicebot/modules/bank/api.py`, `src/invoicebot/modules/expenses/itf.py`,
`src/invoicebot/modules/expenses/book.py`, `tests/integration/test_expenses_itf_pass.py`.

- `bank_api.closed_months(conn)` returns `store.closed_months`; add it to `__all__`.
- `refresh` calls it once, before the account loop, and maps each closed code to `(sheet_code.casefold(), currency)`
  through all of `env.settings.accounts`, active or not (`_distinct_accounts` may keep the inactive one of a pair). A
  code with no account is skipped. A day of a closed month of the pair uses `book.ITF_UNVERIFIED`, else
  `book.ITF_CONCEPT`; a new row is recorded with it.
- `book.correct_itf` gains `concept: str` and writes it with the amount; `_itf_detail` logs the concept too. The pass
  corrects a row when the stored row's amount or concept differs from the wanted one. It never reads the sheet's
  concept: a row whose concept the owner retyped is already `gone` after step 5's sync and is skipped.

Test cases: rows of a closed month get the new concept on the next pass; other months and another account's pair keep
`ITF -- calculado`; a new row in a closed month is born `sin verificar`; an owner-typed concept is not replaced (run
`sync_owner_rows` first, so the row is `gone`); once a statement row exists the concept returns to `calculado`.

Test: `uv run pytest -q tests/integration/test_expenses_itf_pass.py`

## Step 7: specs and manual `[inline: user-facing copy]`

Files: `specs/erp/mvp4a/spec.md` (R-G30, R-G46, R-G47, the BA table, a decision row), `specs/erp/admin/spec.md`
(R-A25), `docs/plan-erp-bank-movements.md` (phase B done), `docs/owner-questions.md` (58 built), the user manual's
statement reminder part. The decision row also says: a closed account marks the ITF rows of the inactive account that
shares its sheet code and currency (two active ones cannot share them). Test docstrings that name "Recordarme mañana"
(`test_bank_screens_channels.py`, `test_bank_channels.py`, `test_bank_intake.py`, `test_bank_walk_1215.py`) take the
new title.

Test: `uv run pytest -q tests/unit/test_text_check.py`
