# Plan: differences between the statement and the book (E4d phase D part 1, R-G44)

Phase D of [plan-erp-bank-movements.md](plan-erp-bank-movements.md) is two plans and PRs: this one (R-G44), then
unknown lines (R-G45). Mock-ups: section 3 of [mockups-bank-movements.md](mockups-bank-movements.md). Point 6:
"Está bien" keeps the book, "Corregir" writes the bank's amount, nothing changes without the answer.

Decisions (written to the spec in step 7):

- **E-D732.** (ITF rows and fee rows: see step 1 for what is never paired.) A difference is (a) an unmatched ITF line and an unmatched calculated ITF row of its day or the day
  before, or (b) exactly one unmatched line and one unmatched row of the same day and direction. Fee lines are never
  part of a difference (they are added as fee rows), ITF lines only differ with ITF rows, other lines only with
  other rows.
- **E-D733.** Either answer on an ITF row makes it read `ITF`: the statement has been seen. "Corregir" writes only
  the amount cell of any other row, the owner's typed rows included; the expense or payment keeps its amount.
- **E-D734.** The answer is stored only after the book was written. If Drive fails or refuses, or the row is
  ambiguous, the question stays open and the same button works again. A row that is no longer in the book closes it.
- **E-D735.** Questions go to people who hold both `admin` and `gastos` (the press needs both). A later change of the
  receipt in Ventas writes the receipt's amount again.

Rules for every step: synthetic data only; failing test first; ruff, mypy and lint-imports clean; the files named only.

## Step 1: the difference rule, pure `[worker]`

Files: `src/invoicebot/modules/expenses/matching.py`, `tests/unit/test_expenses_matching.py`.

Add `plain: bool = True` to `Row` and `differences(lines: Sequence[Line], rows: Sequence[Row], matched:
Mapping[int, int]) -> dict[int, int]` (`{line nn: row id}`). Lines in `matched` and rows in its values are left out,
and no row is paired twice (keep a set of taken rows: one row can appear as an "in" and an "out" candidate).

- ITF pairs first: candidates are an unmatched line with `kind_of == "itf"` and an unmatched `itf` row of the same
  direction dated 0 or 1 day before it. Each row takes the line at the smallest distance; when two or more lines
  share that smallest distance, the row is not paired. A line takes one row at most (nearest, then lowest row id).
- Then, per (day, direction): when exactly one unmatched line with `kind_of == "other"` and exactly one unmatched row
  with `itf` false and `plain` true exist for it, pair them.

Tests: ITF line 0.80 and ITF row 0.75 same day → paired; row the day before → paired; row two days before → none;
line d and line d+1 both reaching the row of day d → line d; two ITF lines of day d and one row → none; ITF line and
only a non-ITF row of the same day → none; one other line and one row, same day and direction, different amounts →
paired; two such lines → none; two such rows → none; different direction → none; a fee line → none; an other line
and a row with `plain` false → none; one row with in and out candidates, one in line and one out line → one pair; an
already matched line or row → not paired again.

Test: `uv run pytest -q tests/unit/test_expenses_matching.py`

## Step 2: store the open question and the answer `[worker]`

Files: `migrations/versions/0071_bank_line_answers.py` (revises 0070), `src/invoicebot/modules/bank/store.py`,
`src/invoicebot/modules/bank/api.py`, `tests/integration/test_bank_lines_store.py`.

- Migration: `bank_lines` gains `asked_row_id bigint` and `answer text` (no CHECK: phase D part 2 adds answers). The
  docstring says, as 0070's does, what a rollback loses: the previous image ignores `asked_row_id`, so its ITF pass
  can rewrite an asked ITF row of a month not yet matched; sent buttons stop working; the downgrade drops the answers.
- `save_matches(conn, code, year, month, links, asks: Mapping[int, int] | None = None)` also sets `asked_row_id`.
- `linked_rows` returns every `book_row_id` and every `asked_row_id`.
- New `open_difference(conn, code, year, month, nn) -> StatementDifference | None`: the line (`StatementLine` and its
  `asked_row_id`) while `answer IS NULL` and `asked_row_id IS NOT NULL`, else None. Frozen dataclass
  `StatementDifference(line: StatementLine, row_id: int)`.
- New `answer_difference(conn, code, year, month, nn, answer: Literal["keep", "fix", "gone"]) -> bool`: one conditional
  `UPDATE … SET answer = …, book_row_id = asked_row_id WHERE … AND answer IS NULL AND asked_row_id IS NOT NULL`
  (`gone` leaves `book_row_id` empty).
  Never commits. Export both and the dataclass through `bank/api.py`.

Tests: asks are stored and returned by `linked_rows`; `open_difference` gives the pair, then None after an answer;
`answer_difference` returns True once and links the row, False the second time and for a line never asked.

Test: `uv run pytest -q tests/integration/test_bank_lines_store.py`

## Step 3: texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/texts_es.py`.

GA-566 question header; GA-567 ITF difference; GA-568 other difference; GA-128 "Está bien"; GA-129 "Corregir";
GA-569 corrected; GA-570 kept; GA-571 already answered; GA-572 the row could not be written; GA-573 heading of the
rows the statement lacks; GA-574 one such row; GA-575 "y N más"; GA-576 the row is no longer in the book.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py`

## Step 4: ask after matching, list the rows the bank lacks `[worker]`

Files: `src/invoicebot/modules/expenses/reconcile.py`, `tests/integration/test_expenses_reconcile.py`.

- `_reconcile` calls `matching.differences` after `match` and passes the pairs to `save_matches` as `asks`. In the
  same transaction as the save, each person holding both `admin` and `gastos` gets one message per pair: GA-037 holder with record = GA-566 and lines =
  GA-567 (row kind `itf`) or GA-568, buttons GA-128 and GA-129 with ids
  `gas_dfk_<code>:<year>-<mm>:<nn>` and `gas_dfx_<code>:<year>-<mm>:<nn>` (ids built by one function in this module,
  parsed by another: `difference_ids(code, year, month, nn)` and `parse_difference(arg)`).
- `plain` is false for a row of kind `fee` and for a row whose concept is in `ITF_CONCEPTS` (compared without
  case) or reads as a fee by `matching`'s fee words.
- The summary also ends with GA-573 and one GA-574 per book row dated inside the statement's month that has an amount
  in the account's currency and was neither matched, asked nor linked: at most 10, then GA-575. `_LEFT` counts as
  today (differences included).

Tests: an ITF amount that differs sends one question with both buttons and stores `asked_row_id`; one line and one
row of a day with different amounts does the same; an unmatched row of the month is listed; a row of the previous
month inside the 3-day window is not listed; 12 unmatched rows list 10 and "y 2 más"; a second run sends nothing; a fee row is not asked about;
a person holding only `admin` gets no question.

Test: `uv run pytest -q tests/integration/test_expenses_reconcile.py`

## Step 5: write one amount on any present row `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `src/invoicebot/modules/expenses/book_owner.py`,
`tests/integration/test_expenses_correct_amount.py` (new).

Add `correct_amount(tx, sheets, book, row_id, direction: matching.Direction, currency: str, amount: Decimal, *,
actor: str, now) -> Correction`, under `BOOK_LOCK`, for a row of any origin and kind. The column is the one of
`in_pen/out_pen/in_usd/out_usd` (sheet D, E, F, G) that `direction` and `currency` name; the row's other amounts stay.
An empty cell there raises `ValueError`. A `pending` row: change the database only (settle an earlier attempt first,
as `_correct` does). A `present` row: find it as `_rewrite_change` does (its own row, else the only candidate;
`not_found` / `ambiguous` otherwise, never marking it gone), write only that cell, read it back (`not_written`), then
update the database and audit `amount_corrected` with old and new. Gone or missing row: `not_found`. A sheet row
already holding the new values: no write, database updated, `corrected`.

An `owner` or `backfill` row is known to the owner sync by the digest of its cells A to G and K, held in `idem_key`
(`book_owner._digest`, `_match_owner_rows`). Find it by that digest, and in the same database update as the amount set
`idem_key = "owner:<digest of the new cells, read back A to K>#<n>"` and `occurrence = n`, where n is one more than
the highest occurrence of that digest over every book (else 1). Without this the next sync marks the row gone and
adds it again. Put that re-key helper in `book_owner.py` and import it without a cycle (`book_owner` imports `book`:
if a cycle would appear, keep `correct_amount` in `book_owner.py`). Comment the crash window as `shortcut:`.

Tests: present expense row: only column E changes, database and audit follow; present owner row: the same, other
cells untouched, and a following `book_owner.sync_owner_rows` keeps the same id `present`, inserts and retires
nothing; the same for a backfill row and for an owner row with an identical twin; a row with `out_pen` and `in_usd`:
only the named one changes; pending row: database only; moved row found once and corrected; two identical rows:
`ambiguous`, nothing written; missing: `not_found`; second call: no second write.

Test: `uv run pytest -q tests/integration/test_expenses_correct_amount.py`

## Step 6: the two buttons `[worker]`

Files: `src/invoicebot/modules/expenses/handler.py`, `src/invoicebot/modules/expenses/screens_difference.py` (new),
`src/invoicebot/modules/expenses/reconcile.py`, `tests/integration/test_expenses_difference.py` (new).

- Buttons `gas_dfk_…` and `gas_dfx_…`, registered like `_row`, need no focus. The screen checks
  `bank_api.AREA in ctx.areas` (not `rights.allowed`); others get the module's usual refusal. The id is parsed by a
  strict regex like `_ROW_ARG`: `([A-Z0-9-]{1,12}):([0-9]{4})-([0-9]{2}):([0-9]{1,4})`. A line with no open
  question, or an account no longer in the settings, replies GA-571. Otherwise the screen queues an after-commit job,
  as the existing screens do with `after.pick_row`.
- The job (in `screens_difference.py`), under `env.lock`: re-read with `open_difference` (else GA-571); read the row.
  ITF row (kind `itf`): `book.correct_itf` with the line's amount (fix) or the row's amount (keep), concept
  `book.ITF_CONFIRMED`. Other row: fix → `correct_amount` with the line's direction, the account's currency and the
  line's amount; keep → no write, but a row that is `gone` or missing counts as `not_found`.
  - `corrected` or nothing to write: `answer_difference` and, in the same transaction, an audit entry
    `difference_answered` with actor the person; then GA-569 or GA-570.
  - `not_found`: `answer_difference(…, "gone")`, the audit entry, GA-576.
  - `ambiguous`, `not_written`, `StorageUnavailable`, `StorageRefused`: GA-572, the question stays open.

Tests: fix on an ITF row writes the bank's amount and `ITF`; keep leaves the amount and writes `ITF`; fix on an
expense row changes its amount; keep on it writes nothing; a second press replies GA-571 and writes nothing; a sheet
that raises `StorageRefused` leaves the question open and a later press succeeds; a row deleted from the sheet closes
the question with GA-576; a removed account replies GA-571; the audit names the person; a sender without `admin`, and
one with `admin` but not `gastos`, changes nothing.

Test: `uv run pytest -q tests/integration/test_expenses_difference.py`

## Step 7: documents `[inline: user-facing copy]`

Files: `specs/erp/mvp4a/spec.md` (R-G44 built, E-D732 to E-D734), `docs/manual/erp-modules.md`,
`docs/mockups-bank-movements.md`, `docs/plan-erp-bank-movements.md`.

Say in the manual that a later change in Ventas writes the receipt's amount again. Note in the roadmap that phase D
part 2 leaves out ITF lines and asked lines, and lists unanswered differences again.

Test: `npx prettier --check docs specs`
