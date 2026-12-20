# Plan: differences between the statement and the book (E4d phase D part 1, R-G44)

Phase D of [plan-erp-bank-movements.md](plan-erp-bank-movements.md) is two plans and PRs: this one (R-G44), then
unknown lines (R-G45). Mock-ups: section 3 of [mockups-bank-movements.md](mockups-bank-movements.md). Point 6:
"Está bien" keeps the book, "Corregir" writes the bank's amount, nothing changes without the answer.

Decisions (written to the spec in step 7):

- **E-D732.** A difference is (a) an unmatched ITF line and an unmatched calculated ITF row of its day or the day
  before, or (b) exactly one unmatched line and one unmatched row of the same day and direction. Fee lines are never
  part of a difference (they are added as fee rows), ITF lines only differ with ITF rows, other lines only with
  other rows.
- **E-D733.** Either answer on an ITF row makes it read `ITF`: the statement has been seen. "Corregir" writes only
  the amount cell of any other row, the owner's typed rows included; the expense or payment keeps its amount.
- **E-D734.** The answer is stored only after the book was written. If Drive fails, the question stays open and the
  same button works again.

Rules for every step: synthetic data only; failing test first; ruff, mypy and lint-imports clean; the files named only.

## Step 1: the difference rule, pure `[worker]`

Files: `src/invoicebot/modules/expenses/matching.py`, `tests/unit/test_expenses_matching.py`.

Add `differences(lines: Sequence[Line], rows: Sequence[Row], matched: Mapping[int, int]) -> dict[int, int]`
(`{line nn: row id}`). Lines in `matched` and rows in its values are left out. First the ITF pairs: each unmatched
line with `kind_of == "itf"` takes the nearest unmatched `itf` row of the same direction dated 0 or 1 day before it
(ties: lowest line nn, then lowest row id). Then, per (day, direction): when exactly one unmatched line with
`kind_of == "other"` and exactly one unmatched non-`itf` row exist for it, pair them.

Tests: ITF line 0.80 and ITF row 0.75 same day → paired; row the day before → paired; row two days before → none;
ITF line and only a non-ITF row of the same day → none; one other line and one row, same day and direction,
different amounts → paired; two such lines → none; two such rows → none; different direction → none; a fee line →
none; an already matched line or row → not paired again.

Test: `uv run pytest -q tests/unit/test_expenses_matching.py`

## Step 2: store the open question and the answer `[worker]`

Files: `migrations/versions/0071_bank_line_answers.py` (revises 0070), `src/invoicebot/modules/bank/store.py`,
`src/invoicebot/modules/bank/api.py`, `tests/integration/test_bank_lines_store.py`.

- Migration: `bank_lines` gains `asked_row_id bigint` and `answer text` (no CHECK: phase D part 2 adds answers).
- `save_matches(conn, code, year, month, links, asks: Mapping[int, int] | None = None)` also sets `asked_row_id`.
- `linked_rows` returns every `book_row_id` and every `asked_row_id`.
- New `open_difference(conn, code, year, month, nn) -> StatementDifference | None`: the line (`StatementLine` and its
  `asked_row_id`) while `answer IS NULL` and `asked_row_id IS NOT NULL`, else None. Frozen dataclass
  `StatementDifference(line: StatementLine, row_id: int)`.
- New `answer_difference(conn, code, year, month, nn, answer: Literal["keep", "fix"]) -> bool`: one conditional
  `UPDATE … SET answer = …, book_row_id = asked_row_id WHERE … AND answer IS NULL AND asked_row_id IS NOT NULL`.
  Never commits. Export both and the dataclass through `bank/api.py`.

Tests: asks are stored and returned by `linked_rows`; `open_difference` gives the pair, then None after an answer;
`answer_difference` returns True once and links the row, False the second time and for a line never asked.

Test: `uv run pytest -q tests/integration/test_bank_lines_store.py`

## Step 3: texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/texts_es.py`.

GA-566 question header; GA-567 ITF difference; GA-568 other difference; GA-128 "Está bien"; GA-129 "Corregir";
GA-569 corrected; GA-570 kept; GA-571 already answered; GA-572 the row could not be written; GA-573 heading of the
rows the statement lacks; GA-574 one such row; GA-575 "y N más".

Test: `uv run pytest -q tests/unit/test_expenses_matching.py`

## Step 4: ask after matching, list the rows the bank lacks `[worker]`

Files: `src/invoicebot/modules/expenses/reconcile.py`, `tests/integration/test_expenses_reconcile.py`.

- `_reconcile` calls `matching.differences` after `match` and passes the pairs to `save_matches` as `asks`. In the
  same transaction as the save, each admin gets one message per pair: GA-037 holder with record = GA-566 and lines =
  GA-567 (row kind `itf`) or GA-568, buttons GA-128 and GA-129 with ids
  `gas_dfk_<code>:<year>-<mm>:<nn>` and `gas_dfx_<code>:<year>-<mm>:<nn>` (ids built by one function in this module,
  parsed by another: `difference_ids(code, year, month, nn)` and `parse_difference(arg)`).
- The summary also ends with GA-573 and one GA-574 per book row dated inside the statement's month that has an amount
  in the account's currency and was neither matched, asked nor linked: at most 10, then GA-575. `_LEFT` counts as
  today (differences included).

Tests: an ITF amount that differs sends one question with both buttons and stores `asked_row_id`; one line and one
row of a day with different amounts does the same; an unmatched row of the month is listed; a row of the previous
month inside the 3-day window is not listed; 12 unmatched rows list 10 and "y 2 más"; a second run sends nothing.

Test: `uv run pytest -q tests/integration/test_expenses_reconcile.py`

## Step 5: write one amount on any present row `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `tests/integration/test_expenses_correct_amount.py` (new).

Add `correct_amount(tx, sheets, book, row_id, amount: Decimal, *, actor: str, now) -> Correction`, under
`BOOK_LOCK`, for a row of any origin and kind. The amount column is the one of `in_pen/out_pen/in_usd/out_usd` the
row already holds (D, E, F, G). A `pending` row: change the database only (settle an earlier attempt first, as
`_correct` does). A `present` row: find it as `_rewrite_change` does (its own row, else the only candidate;
`not_found` / `ambiguous` otherwise, without marking owner rows gone), write only that cell, read it back
(`not_written`), then update the database and audit `amount_corrected` with old and new. Gone or missing row:
`not_found`. A sheet row already holding the new values: `corrected` without writing.

Tests: present expense row: only column E changes, database and audit follow; present owner row: the same, other
cells untouched; pending row: database only, no sheet write; moved row found once and corrected; two identical rows:
`ambiguous`, nothing written; missing: `not_found`; second call: no second write.

Test: `uv run pytest -q tests/integration/test_expenses_correct_amount.py`

## Step 6: the two buttons `[worker]`

Files: `src/invoicebot/modules/expenses/handler.py`, `src/invoicebot/modules/expenses/screens_difference.py` (new),
`src/invoicebot/modules/expenses/reconcile.py`, `tests/integration/test_expenses_difference.py` (new).

- Buttons `gas_dfk_…` and `gas_dfx_…` answer only to a holder of `admin` (others get the module's usual refusal),
  need no focus, and are registered like `_row`. A line with no open question replies GA-571. Otherwise the screen
  queues an after-commit job, as the existing screens do with `after.pick_row`.
- The job (in `screens_difference.py`), under `env.lock`: re-read with `open_difference` (else GA-571); read the row.
  ITF row: `book.correct_itf` with the line's amount (fix) or the row's amount (keep), concept `book.ITF_CONFIRMED`.
  Other row: fix → `book.correct_amount` with the line's amount; keep → no write. On `corrected` (or no write):
  `answer_difference`, then GA-569 or GA-570. Any other outcome: GA-572 and the question stays open.
  `StorageUnavailable`: GA-572, question open (E-D734).

Tests: fix on an ITF row writes the bank's amount and `ITF`; keep leaves the amount and writes `ITF`; fix on an
expense row changes its amount; keep on it writes nothing; a second press replies GA-571 and writes nothing; a
refused sheet leaves the question open and a later press succeeds; a sender without `admin` changes nothing.

Test: `uv run pytest -q tests/integration/test_expenses_difference.py`

## Step 7: documents `[inline: user-facing copy]`

Files: `specs/erp/mvp4a/spec.md` (R-G44 built, E-D732 to E-D734), `docs/manual/erp-modules.md`,
`docs/mockups-bank-movements.md`.

Test: `npx prettier --check docs specs`
