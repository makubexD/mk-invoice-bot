# Plan: bank movements, phase C part 1, reading statement lines (R-G42, R-G48)

Roadmap: [plan-erp-bank-movements.md](plan-erp-bank-movements.md). Part 2 (matching, fees, ITF confirmation, summary;
R-G43, R-G44) gets its own plan and PR after this one.

Decisions for this part:

- Lines are read only while `expenses` is on; off means "filed as today" (R-G42).
- Totals read from the summary line are the ones the lines were checked against, so they win over the labelled ones
  `statement.match` finds, on a new filing and on a later reading.
- Sending an already filed statement whose lines were never read reads them and writes its totals.
- A statement of any other layout than BCP's and Interbank's gets the "could not read the totals" notice.
- The database now keeps each movement's description (R-G45 needs it). It still never keeps the PDF's bytes or full
  text, and no log line holds a description or an amount.
- Which bank a statement is from is read from its own layout; there is no new setting.
- Tests are synthetic text and invented names and numbers only (R-G48).

## Step 1: migration 0069 `[worker]`

Files: `migrations/versions/0069_bank_lines.py` (new), `tests/integration/test_schema.py`,
`tests/integration/test_bank_lines_schema.py` (new).

Revision `"0069"`, down revision `"0068"`, expand only, plain SQL through `op.execute` (style of
`0068_bank_closed_months.py`):

- `CREATE TABLE bank_lines`: `id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY`, `account_code text NOT NULL`,
  `year smallint NOT NULL`, `month smallint NOT NULL CHECK (month BETWEEN 1 AND 12)`, `nn integer NOT NULL CHECK
(nn > 0)`, `day date NOT NULL`, `description text NOT NULL`, `direction text NOT NULL CHECK (direction IN
('in','out'))`, `amount numeric(14,2) NOT NULL CHECK (amount >= 0)`, `UNIQUE (account_code, year, month, nn)`.
- `ALTER TABLE bank_statements ADD COLUMN lines_read_at timestamptz` (NULL: lines never read).
- Downgrade drops the column and the table.

`EXPECTED_TABLES` in `test_schema.py` gains `bank_lines`. New test cases: a line inserts; a second line with the same
account, year, month and `nn` is a unique violation; `direction` `'x'`, `amount` `-1` and `nn` `0` are check
violations; a `bank_statements` row inserted without `lines_read_at` has it NULL.

Test: `uv run pytest -q tests/unit/test_migrations_single_head.py tests/integration/test_schema.py
tests/integration/test_bank_lines_schema.py`

## Step 2: the line parser `[worker]`

Files: `src/invoicebot/modules/bank/lines.py` (new), `tests/unit/test_bank_lines.py` (new).

Pure functions over the statement's text; standard library only.

```python
Direction = Literal["in", "out"]
Figure = Literal["in", "out", "closing", "movements"]

@dataclass(frozen=True)
class Line:      day: date; description: str; direction: Direction; amount: Decimal   # amount >= 0
@dataclass(frozen=True)
class Read:      lines: tuple[Line, ...]; total_in: Decimal; total_out: Decimal; closing: Decimal  # closing signed
@dataclass(frozen=True)
class Mismatch:  figure: Figure; lines_sum: Decimal; statement_sum: Decimal
@dataclass(frozen=True)
class Unreadable: pass

def read(text: str, year: int, month: int) -> Read | Mismatch | Unreadable
```

An amount is `(\d{1,3}(,\d{3})*)?\.\d{2}` or `\d+\.\d{2}`; `.99` is 0.99. `-?` below means an optional dash.
Lines over 500 characters are skipped before any pattern. `read` never raises: any parse error (a `ValueError` or
`InvalidOperation`) gives `Unreadable`. Movement lines are read only with the pattern of the layout whose summary line
was found. Two layouts:

- **Layout A.** Movement: `^\s*DD-MM\s+<description>\s+<amount>-?\s+<balance>-?\s*$`. A trailing `-` on the
  amount means `out`, else `in`. Summary: a line holding exactly 9 amounts (each may end in `-`) and nothing else.
  Index from 0 (f0, the opening balance, is ignored): `total_in` = f1+f2+f5, `total_out` = f3+f4+f6, `closing` = f7 (signed), f8 is ignored. Use
  absolute values for f1 to f6. Check: the `in` lines add up to `total_in` (else `Mismatch("in", ...)`), then the
  `out` lines to `total_out` (else `Mismatch("out", ...)`).
- **Layout B.** Movement: `^\s*DD/MM\s+DD/MM\s+<description>\s+-?<amount>\s+-?<balance>\s*$`; the first date is the
  line's day; a leading `-` on the amount means `out`. Summary: a line holding exactly 10 amounts (each may start
  with `-`) and nothing else: f0 opening (signed), f1 to f8 movement columns, f9 closing (signed). `total_in` and
  `total_out` are the sums of the lines. Checks, in order: f0 + in - out = f9 (else `Mismatch("closing",
f0+in-out, f9)`), then sum of `abs(f1..f8)` = in + out (else `Mismatch("movements", in+out, that sum)`).

Rules: a line's month must be `month` or the month before it (else `Unreadable`); its year is `year`, except
December lines of a January statement, which are `year - 1`. The
description has its runs of spaces squeezed and is cut to 200 characters. `Unreadable` when: no summary line of
either layout; summary lines of both layouts, or two different summary lines; an impossible date; more than 5000
movement lines. A text with a summary and no movement lines is a `Read` only if the sums check. Lines that match no
movement pattern are ignored (headers, continuation lines).

Test cases (build the text from invented descriptions and figures):

1. layout A with two credits and two debits, one of them `.99-`, and a matching summary -> `Read` with 4 lines,
   directions, days, totals and closing as written;
2. layout A with a summary whose credit columns are off by 0.01 -> `Mismatch("in", ...)`; debit columns off ->
   `Mismatch("out", ...)`;
3. layout A with a negative closing (`1,000.00-`) -> `closing` is -1000.00;
4. layout B with a credit and a debit and a matching summary -> `Read`, amounts positive, first date used;
5. layout B where opening + net differs from closing -> `Mismatch("closing", ...)`; where only the column sum
   differs -> `Mismatch("movements", ...)`;
6. movement lines but no summary line -> `Unreadable`; the empty string and random binary-like text ->
   `Unreadable`; a line dated two months before the statement's -> `Unreadable`;
7. two different 9-amount lines -> `Unreadable`; the same one repeated (a second page) -> `Read`;
8. `31-02` -> `Unreadable`; a `31-12` line with `month=1, year=2027` is dated 2026-12-31;
9. a zero summary and no movements -> `Read` with no lines;
10. a long description is cut to 200 characters and its spaces squeezed.

Test: `uv run pytest -q tests/unit/test_bank_lines.py`

## Step 3: store the lines `[worker]`

Files: `src/invoicebot/modules/bank/store.py`, `tests/integration/test_bank_lines_store.py` (new),
`tests/integration/expenses_db.py`, `tests/integration/test_expenses_schema.py`.

- `_EXPENSES_TABLES` in `expenses_db.py` gains `bank_lines` (before `bank_statements`), and so does the clearing test
  in `test_expenses_schema.py` that lists these tables.
- `async def lines_read(conn, account_code, year, month) -> bool`: true when that statement row has
  `lines_read_at`. No row is false.
- `async def save_lines(conn, account_code, year, month, read: lines.Read) -> bool`: in the caller's transaction,
  `UPDATE bank_statements SET lines_read_at = now(), total_in = %s, total_out = %s, closing_balance = %s` for that
  month `WHERE lines_read_at IS NULL`; when no row was updated return False and insert nothing; else insert the lines
  with `cursor.executemany`, `nn` 1, 2, ... in order, and return True. Never commits.

Test cases (real Postgres; see `tests/integration/test_bank_month_lines.py` for the pattern): saving on a filed row
inserts the lines in order, stamps `lines_read_at` and writes the three totals over any set before; saving twice
returns False the second time and adds no row; saving for a month with no row returns False and adds nothing;
`lines_read` is False before, True after, False for a month with no row; a `Read` with no lines still stamps.

Test: `uv run pytest -q tests/integration/test_bank_lines_store.py tests/integration/test_expenses_schema.py`

## Step 4: texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/bank/texts_es.py`, `tests/unit/test_bank_texts.py`, `specs/erp/mvp4a/spec.md`.

- `BA-023`: `Ya tenía {name}. Ahora leí sus movimientos: {count}.`
- `BA-024`: `{account} · {period}. Guardé el PDF, pero no escribí nada en el libro: las líneas no suman los
totales del estado.\n{figure}: líneas {lines}, estado {total}.`
- `BA-025`: `{account} · {period}. Guardé el PDF, pero no escribí nada en el libro: no pude leer los totales del
estado.`
- Figure names `Entradas`, `Salidas`, `Saldo final`, `Movimientos` as `VALUE_WORD` texts with their own ids, and
  `texts_es.FIGURE_NAMES`, a mapping from `lines.Figure` to the id. Sample values for every new placeholder.

Test: `uv run pytest -q tests/unit/test_bank_texts.py tests/unit/test_text_samples.py`

## Step 5: read the lines when a statement is filed `[worker]`

Files: `src/invoicebot/modules/bank/intake.py`, `src/invoicebot/modules/bank/api.py`,
`tests/integration/test_bank_intake_lines.py` (new).

- `intake.Seams` gains `lines_on: bool` and `admins: tuple[str, ...]` (update its docstring); `api.build` sets them
  from `"expenses" in erp.enabled` and `invoicebot.kernel.notices.admins(roles.owner_profile, roles.admin_profiles)`
  (drop the `ARG001` noqa for `roles`; see `modules/receipts/api.py`).
- In `_file`, after its early return for a month that has not ended, and only when `lines_on`, run
  `await asyncio.to_thread(lines.read, unlocked.text, year, month)`.
- Lint allows 6 arguments and complexity 10, and `_file`, `_record_or_keep_row` and `_record` are at 6 arguments:
  carry the result as a field on `_Drive` (`read`, default None) and put the new work in helpers (one for an already
  filed month, one that notifies the admins). No new `noqa`.
- In `_record`, inside the month's lock:
  - new filing: when the result is a `lines.Read`, its totals are the row's `total_in`, `total_out` and
    `closing_balance` (also in `drive.save_row`); after the row is saved call `store.save_lines`. The row-only rescue
    stores no lines.
  - row already there: when the result is a `lines.Read` and `store.save_lines` returns True, reply `BA-023`
    (`name=row.file_name`, `count`) instead of `BA-008` and audit `statement_lines_read` with `{"count": n}` only;
    else `BA-008` as today.
  - a `Mismatch` or `Unreadable` result, when the statement is newly filed or `store.lines_read` is False: notify
    every admin (also one who sent the file), in the same transaction, `BA-024` (`figure` from
    `texts_es.FIGURE_NAMES`, `lines` and `total` formatted with `names.money(amount, currency)`) or `BA-025`;
    `account` is `account_label`, `period` is `"{month_name} {year}"`. The reply to the sender does not change.
- With `lines_on` false nothing above happens.
- The module docstring says: the database holds the movement lines once read, never the bytes or the whole text,
  and a log line holds neither.

Test cases, new file. Setup: build both modules with `expenses` enabled, as `tests/integration/purchases_chat.py`
does around line 91 (`AVAILABLE["expenses"]` and its settings in `erp_modules`). Statement PDFs come from
`tests/bank_pdfs.py`; pass `total_in=None, total_out=None, closing=None` so no labelled total is written. Invented
descriptions avoid the words `statement.match` reads (cuenta, soles, dolares, abonos, cargos, depositos, retiros,
saldo, mes, periodo).

1. a statement with good lines -> filed, lines stored, row totals filled, usual confirmation, no notice;
2. the same file again -> `BA-008`, line count unchanged;
3. a filed statement with `lines_read_at` NULL sent again -> `BA-023`, lines stored;
4. lines that do not add up -> filed, no lines, admins get `BA-024` with the figure and both amounts;
5. no summary line -> filed, no lines, admins get `BA-025`;
6. a sender with bank access who is not the owner or an admin -> the owner still gets `BA-025`;
7. `expenses` off -> filed as today, no lines, no notice.

Test: `uv run pytest -q tests/integration/test_bank_intake_lines.py tests/integration/test_bank_intake.py`

## Step 6: check the parser on the real statements `[inline: private data]`

No file in the repo changes unless the parser needs a fix. Download the BCP and IBK statements of the spike again,
run `lines.read` on each, print only the result kind and the line count, delete the copies. A fix gets a synthetic
test.

Test: `uv run pytest -q tests/unit/test_bank_lines.py`

## Step 7: documents `[worker:low]`

Files: `specs/erp/mvp4a/spec.md` (also its Data section: `bank_lines`, `lines_read_at`, and decision E-D730:
descriptions are stored, never logged), `docs/runbook-erp.md` (or the manual section that describes "Estados de cuenta";
search for it).

The spec's "Bank movements" heading says lines are read and checked (R-G42 built), matching not built. The manual
gains two sentences: the bot reads each BCP and Interbank statement's movements when Gastos is on, and tells the
admin when they do not add up; a statement filed earlier is read by sending it again.

Test: `npx --no-install prettier --check specs/erp/mvp4a/spec.md`
