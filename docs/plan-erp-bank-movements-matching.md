# Plan: bank movements, phase C part 2, matching lines to the book (R-G43)

Builds on part 1 ([lines](plan-erp-bank-movements-lines.md), PR #598). Behind the `expenses` and `bank` switches.
No answers and no difference screens here (R-G44, R-G45 are phase D): what does not match is only counted.

Design (E-D731): matching runs in **expenses** (it owns the book; `expenses` already imports `bank.api`, never the
reverse), in the periodic sync, right after the ITF pass, once per read statement. Its summary is its own message to
the admins, queued in the transaction that marks the statement matched, so it goes exactly once. A matched month of an
account is frozen: the ITF pass writes and corrects nothing in it (R-G41). A confirmed ITF row reads `ITF`. A fee
line with no row is added as a row of kind `fee`, concept `Comisión bancaria`; fee rows pay no ITF. Kind of a line is
read from its description (bank wording, not private): ITF `IMPUESTO ITF` or `ITF OPERACION`; fee `COMISION`,
`COM.`, `MANTENIM`, `MANT TD`, `ENVIO.EST.CTA`; both only on money out. Test data is invented (R-G48).

## Step 1: the matching rule, pure `[worker]`

Files: `src/invoicebot/modules/expenses/matching.py` (new), `tests/unit/test_expenses_matching.py` (new).

Frozen dataclasses, no database: `Line(nn, day, description, direction, amount)`, `Row(id, day, direction, amount,
itf)`. `kind_of(line) -> Literal["itf","fee","other"]` as above (case-insensitive, `startswith` after strip for the
ITF and fee words, except that `MANTENIM` may appear anywhere). `match(lines, rows) -> dict[int, int]` (line nn to
row id): same direction and amount; ITF lines take `itf` rows dated the line's day or the day before, and only if
none, then non-itf rows by the general rule; other lines never take `itf` rows and take rows at most 3 days away
either side. Candidate pairs are assigned greedily by (days apart, line day, nn, row id); ITF-row pairs before all
others; one row per line, one line per row.

Test cases: same day matches; 3 days before and after match, 4 do not; other amount or direction never; two rows,
the nearer wins; two equal lines and one row, the lower nn takes it; an ITF line takes the calculated row of the day
before, not of the day after; an ITF line with no calculated row takes a typed row; a plain line never takes an itf
row; `kind_of` for each word above, a transfer whose text holds "ITF" in the middle is `other`, an ITF text on money
in is `other`.

Test: `uv run pytest -q tests/unit/test_expenses_matching.py`

## Step 2: links in the bank tables `[worker]`

Files: `migrations/versions/0070_bank_line_matches.py` (new, down_revision 0069), `src/invoicebot/modules/bank/store.py`,
`src/invoicebot/modules/bank/api.py`, `tests/integration/test_bank_store.py` (or the file that already tests
`save_lines`).

Migration, expand only: `bank_lines.book_row_id bigint`, `bank_statements.matched_at timestamptz`, and the
`expenses_book_rows` kind check also takes `'fee'` (drop and re-add it as `0067` did).

Store (caller owns the transaction) and the same names exposed in `bank.api`: `unmatched_statements(conn)` ->
`(account_code, year, month)` with `lines_read_at` set and `matched_at` null, ordered by year, month, code;
`statement_lines(conn, code, year, month)` -> rows `(nn, day, description, direction, amount)` ordered by nn (a
frozen dataclass exported by `bank.api`); `linked_rows(conn)` -> set of book row ids any line holds;
`matched_months(conn)` -> set of `(code, year, month)`; `save_matches(conn, code, year, month, links)` sets
`book_row_id` per nn and `matched_at = now()`, returns False and changes nothing when already matched or missing.
`bank.api.AREA = ids.AREA`.

Test cases: an unread statement is not unmatched; a read one is; after `save_matches` it is not, is in
`matched_months`, its rows are in `linked_rows`; a second `save_matches` returns False and keeps the first links.

Test: `uv run pytest -q tests/integration/test_bank_store.py`

## Step 3: book rows for confirmed ITF and fees `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `src/invoicebot/modules/expenses/itf.py`,
`tests/integration/test_expenses_itf_matched.py`.

`book.py`: `ITF_CONFIRMED = "ITF"`, also in `ITF_CONCEPTS`; `record_fee(conn, account, line_key, day, amount, now)
-> int` records a pending bot row of kind `fee`, concept `Comisión bancaria`, money out in the account's currency,
idempotent on `idem_key = "fee:" + line_key`, returns the row id, audited like `record_itf`; `fee` is in
`_NO_EXPENSE` and in every query that lists `'income', 'itf'`.

`itf.py`: days of a month in `bank_api.matched_months` for the account (same code to sheet/currency mapping as closed
months) are skipped entirely; fee rows do not count as movements.

Test cases: after the month is matched, a new movement changes no ITF row and a day with no row gets none; a row
reading `ITF` stays; a `fee` row adds no ITF; `record_fee` twice gives one row and the same id; a pending fee row is
appended to the sheet by `append_pending`.

Test: `uv run pytest -q tests/integration/test_expenses_itf_matched.py`

## Step 4: the matching pass and its summary `[worker]`

Files: `src/invoicebot/modules/expenses/reconcile.py` (new), `src/invoicebot/modules/expenses/sync.py`,
`src/invoicebot/modules/expenses/texts_es.py`, `tests/integration/test_expenses_reconcile.py` (new).

`reconcile.run(env, task) -> bool` (whether a row was added). For each `unmatched_statements` entry whose account code
is an expenses account: rows are the book rows of its sheet code (without case) and currency, not `gone`, dated within
3 days of the month, not in `linked_rows` (amount from `in_*`/`out_*` of the currency). Run `matching.match`. Add
`record_fee` for each unmatched fee line (`line_key = code:year-month:nn`) and link it. For each matched `itf` row not
yet `ITF`, `book.correct_itf(..., its own amount, concept=ITF_CONFIRMED)`; an outcome other than corrected is logged.
Then, in one transaction, `save_matches` and, only when it returns True, `task.notify` every holder of `bank.api.AREA`.
An account code unknown to expenses is left unmatched. `sync.run` calls it in the `itf_on` block after the ITF pass,
under `_skipping_refused`, and appends pending rows when a row was added.

Texts (new ids, next free `GA-`; Spanish, exactly):

- header: `Gastos · {account} · {currency} · {month} {year}. Movimientos: {lines}. Coinciden: {matched}.`
- ITF, only when a calculated row was matched: `ITF confirmado: 1 día.` / `ITF confirmado: {days} días.`
- fees, only when added: `Comisiones agregadas: {count} ({total}).`
- only when something is left: `Por preguntar: {left}.`

One message, one line per part. `matched` counts lines linked to a row that already existed; `left` is lines neither
matched nor added. `total` uses the module's money format; month names as the module already writes them.

Test cases: a statement with one matching expense row, one calculated ITF line, one fee line and one unknown line
gives that message with 2 matched, 1 day, 1 fee, 1 left; the ITF row reads `ITF` on the sheet; the fee row is on the
sheet; a second run sends nothing and adds nothing; a statement of an account expenses does not have is left; with
`itf_on` false nothing is matched.

Test: `uv run pytest -q tests/integration/test_expenses_reconcile.py`

## Step 5: documents `[worker:low]`

Files: `specs/erp/mvp4a/spec.md` (R-G43 built; decision E-D731 as above; R-G44 and R-G45 still not built),
`docs/plan-erp-bank-movements.md` (phase C built), `docs/mockups-bank-movements.md` (the summary message as built,
no buttons yet), `docs/user-manual.md` or the file that documents "Estados de cuenta" (the summary and `Comisión
bancaria`).

Test: `npx prettier --check docs specs`
