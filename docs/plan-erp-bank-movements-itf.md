# Plan: the calculated ITF (E4d phase A, R-G41)

Phase A of [plan-erp-bank-movements.md](plan-erp-bank-movements.md). Owner answers of 2026-12-19 and 20: ITF counts
every row of the book for the account and day, typed ones too; 0.05 per full 1,000 of each movement, in the account's
currency; nothing marks a transfer between own accounts yet, so none is exempt (the statement corrects it later);
bank fees and ITF rows give 0.00 by the formula, so no row is matched by its text; the start date is an /admin
setting, empty = off.

## Step 1: record the owner's answers `[worker:low]`

Files: `docs/mockups-bank-movements.md`, `docs/owner-questions.md`, `docs/plan-erp-bank-movements.md`.

- Mock-ups: the intro's "Nothing here is built" stays. In "Points to confirm" rename the column "Proposed" to
  "Answer (owner, 2026-12-19/20)" and set: 1 "Every row of the book for the account and day, the owner's too";
  2 "Marked when the statement asks '¿Entre tus cuentas?'; no new question when the movement is recorded";
  3 "No"; 4 "Row dated the movement's day; a bank line of that day or the next matches it"; 5 "A date set in /admin,
  empty = off; the owner fills it (the 1st of a month)"; 6 "'Está bien' keeps the book, 'Corregir' writes the bank's
  amount; nothing changes without the answer"; 7 "One formula for every bank and currency: 0.05 per full 1,000 of
  each movement, in the account's currency"; 8 "It closes all the missing months of the account picked".
- `docs/owner-questions.md`: question 74 (and its row in the summary table) says answered on 2026-12-19/20, phases
  A to D released, E not released. Keep the file's format.
- Roadmap: replace the "**Do not build** until ..." sentence with "Phases A to D are released (owner, 2026-12-19 and
  20); **phase E is not**."

Test: `npx prettier --check` on the three files is not required; `git diff --stat` shows only these three.

## Step 2: a bot row with no expense may be an ITF row `[worker]`

Files: `migrations/versions/0067_book_row_itf.py`, `src/invoicebot/modules/expenses/book.py`,
`tests/integration/test_expenses_itf_rows.py`.

- Migration 0067 (down_revision "0066"), following `0033_quotations_seams.py`: the `kind` CHECK allows
  `('expense', 'income', 'itf')`; `expenses_book_rows_check` becomes
  `origin <> 'bot' OR payment_id IS NOT NULL OR kind IN ('income', 'itf')`. Downgrade deletes `itf` rows and restores.
  The constraint name of the `kind` CHECK is PostgreSQL's default `expenses_book_rows_kind_check`.
- `book.py`: every place that treats `income` as "a bot row with no expense" treats `itf` the same:
  `target_concept` (keeps its own concept), `_audit`, `_pending`. Keep `_income_row` income only.
- Tests (each inserts a bot row `kind='itf'`, `payment_id` and `expense_id` NULL, concept `ITF -- calculado`,
  `out_pen` 0.05, using the fake sheet of `test_expenses_income.py`): (a) pending row: `append_pending` writes it to
  the sheet and it becomes `present`; (b) after that `book_owner.sync_owner_rows` runs without error, the row stays
  `present` and no owner row is created for it; (c) its sheet row deleted: `sync_owner_rows` marks it `gone` without
  error, and `after.report_gone` runs without error.

Test: `uv run pytest -q tests/integration/test_expenses_itf_rows.py tests/integration/test_expenses_income.py`

## Step 3: the rule `[worker:low]`

Files: `src/invoicebot/modules/expenses/itf.py`, `tests/unit/test_expenses_itf.py`.

- `itf.py` (docstring: "The calculated ITF of the book (R-G41)."): `ITF_CONCEPT = "ITF -- calculado"`,
  `def charge(amount: Decimal) -> Decimal` = `(abs(amount) // Decimal("1000")) * Decimal("0.05")`, two decimals;
  `def day_total(amounts: Iterable[Decimal]) -> Decimal` = sum of `charge` of each, never of the sum.
- Cases: 0 -> 0.00; 999.99 -> 0.00; 1000 -> 0.05; 1999.99 -> 0.05; 2000 -> 0.10; -1500 -> 0.05;
  day_total([1999.99, 1999.99]) -> 0.10; day_total([]) -> 0.00.

Test: `uv run pytest -q tests/unit/test_expenses_itf.py`

## Step 4: the start date setting `[worker]`

Files: `src/invoicebot/modules/expenses/settings.py`, `live.py`, `texts_es.py`,
`tests/unit/test_expenses_settings.py`.

- `ExpenseSettings.itf_start: date | None = None`, through an annotated type: before-validator takes `""`/None ->
  None and `DD/MM/YYYY` (ISO also accepted); a date whose day is not 1 raises `ValueError`; JSON serializer gives
  `DD/MM/YYYY`, or `""` when None.
- `live._items`: `Setting("expenses.itf_start", live_settings.EXPENSES, "GA-559", TextKind(falta_if_empty=True),
"GA-560", owner_only=True)`, appended only when `"bank" in erp.enabled` (as `results` is handled in `section`).
- Texts: `GA-559` "ITF desde (día 1)" (kind LABEL); `GA-560` "Escribe una fecha del día 1, como 01/01/2027."
  (same kind as `GA-544`). Register them wherever `GA-544`/`GA-543` are registered.
- Cases: unset -> None; "01/01/2027" -> 2027-01-01; "2027-01-01" -> same; "" -> None; "02/01/2027" refused;
  "31/02/2027" refused; "mañana" refused; `model_dump(mode="json")` gives "01/01/2027" and "".

Test: `uv run pytest -q tests/unit/test_expenses_settings.py tests/unit/test_expenses_texts.py tests/integration/test_expenses_settings_live.py`

## Step 5: the pass `[worker]`

Files: `src/invoicebot/modules/expenses/itf.py`, `book.py`, `sync.py` + `module.py`,
`tests/integration/test_expenses_itf_pass.py`.

- `book.py`: `record_itf(conn, account, day, amount, now) -> None` inserts a pending bot row: kind `itf`, idem_key
  `itf:{account.code}:{day.isoformat()}`, `sheet_code` of the account, date_text `names.date_text(day)`, concept
  `ITF_CONCEPT` (passed in by the caller to avoid a cycle), `out_pen` or `out_usd` by `account.currency`, audit
  `itf_added`; `ON CONFLICT DO NOTHING`. `correct_itf(tx, sheets, book, row_id, amount, *, now) -> Correction`
  shares the body of `correct_income` (BOOK_LOCK, settle an earlier attempt, rewrite A to G, gone/ambiguous): extract
  one helper both call; do not copy it. Its audit action is `itf_corrected` with old and new amount.
- `itf.refresh(env, task) -> bool` (True when a row was added): nothing when `env.settings.itf_start` is None. For
  each account of `env.settings.accounts` (inactive ones too; cash is not one), for the days from the start to today
  (`task.now()` in `env.tz`): movements are the rows with `lower(sheet_code) = lower(account.sheet_code)`,
  `row_date` in range, `state <> 'gone'`, `kind <> 'itf'`; each row's in and out of the account's currency are
  separate movements. No ITF row and a total of 0.00: nothing. No row and a total: `record_itf`. A row whose amount
  differs: `correct_itf` (also down to 0.00). A `gone` row is left and not added again. A row whose `sheet_code` is
  no longer the account's is left. Days with an ITF row and no movements count as 0.00.
- `sync.run(env, task, *, itf_on: bool = False)`: after `_sync_book`, when on, `itf.refresh` and then
  `book.append_pending` if it added a row, under `_skipping_refused("the ITF rows", refused)`, before the copy and the
  generated book. `module.py` passes `itf_on="bank" in erp.enabled`.
- Cases: start unset -> no row; `itf_on` False -> no row; an owner row out 2,500 dated today on a PEN account -> one
  row `ITF -- calculado`, out_pen 0.10, on the sheet; second run adds nothing; another 1,000 in the same day ->
  the same row becomes 0.15 on the sheet and in the table; movement removed (state gone) -> row becomes 0.00; a day
  before the start -> nothing; USD account with the same sheet code -> its own row in out_usd; an ITF row marked
  gone is not re-added; a row of another account or cash is not counted.

Test: `uv run pytest -q tests/integration/test_expenses_itf_pass.py tests/integration/test_expenses_sync.py tests/integration/test_expenses_income.py`

## Step 6: spec and manual `[worker:low]`

Files: `specs/erp/mvp4a/spec.md`, `specs/erp/admin/spec.md`, `docs/manual/erp-modules.md`, `config/erp.example.yaml`.

- mvp4a decisions table: `E-D728` (2026-12-20): phase A of E4d is in the expenses module (`expenses/itf.py`, run by
  the book sync when `bank` is on), because bank cannot import expenses. ITF is 0.05 per full 1,000 of each movement
  in the account's currency. No transfer is exempt until phase D marks one. Fee and ITF rows need no text match:
  their amounts give 0.00. A day whose total falls to 0.00 after its row was written keeps the row at 0.00 (the bot
  never deletes a book row). Rows are rewritten while their movements change; phase C stops that for a month whose
  statement is read. A row the owner removes is not written again.
- R-G41: replace "0.005 % of each movement in the book, rounded down to a multiple of 0.05" with "0.05 per full 1,000
  of each movement in the book, in the account's currency".
- admin R-A25: add that Gastos also holds `expenses.itf_start` ("ITF desde", empty = off, a 1st of a month, owner
  only, shown with `bank` on).
- Manual table of `modules.expenses`: row `itf_start` "empty (default) = off; the 1st of a month, `DD/MM/YYYY`: ITF
  is calculated from that day. Set it in /admin, and stop typing ITF rows from then". Example YAML: commented
  `#   itf_start: ""` with the same note.

Test: `uv run pytest -q tests/unit/test_expenses_settings.py`
