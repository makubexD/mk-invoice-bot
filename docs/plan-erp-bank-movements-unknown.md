# E4d phase D part 2: unknown bank lines (R-G45)

Roadmap: [plan-erp-bank-movements.md](plan-erp-bank-movements.md), phase D. Screens:
[mockups-bank-movements.md](mockups-bank-movements.md), section 4. Behind the bank and expenses switches; synthetic data
only. Nothing is written to the book without a tap.

## Decisions

- **E-D736. Which lines are asked.** Lines of a matched statement with no book row, no difference question and
  `matching.kind_of(line) == "other"`. Every other line without a row and without a difference question (ITF, fee) is
  marked `answer = 'skip'`. Questions go to people who hold both `admin` and `gastos`; with nobody to receive it,
  nothing is marked and a later pass tries again.
- **E-D737. One at a time.** Over all statements, at most one line is asked (`asked_at` set) and unanswered. A line is _unanswered_ when `book_row_id` is null and either `answer` and `asked_row_id` are null, or
  `answer` is `gone` (its difference row left the book, so it is asked as an unknown line and listed like one; a
  `gone` line that is not `other` is marked `skip`). Only lines of accounts in the expenses settings count. The next line (lowest year, month, code, `nn` never asked)
  is sent after an answer, "Después" included, and by the periodic pass. Statements matched
  before this part are asked by the same pass.
- **E-D738. Answers** (`bank_lines.answer`): `exchange`, `exchange_own`, `loan`, `other` write a row and link it;
  `expense`, `sale`, `later` write nothing and the line stays open. An open line can be answered again. The name of the
  partner or of "Otro" is kept in `bank_lines.counterpart`, one line, at most 60 characters.
  No log line or audit detail holds the counterpart.
- **E-D739. Rows.** Concepts `Cambio de moneda`, `Préstamo de socio -- {nombre}`, or the typed name. Kind `movement`
  (pays ITF); `transfer` for an exchange between own accounts (pays none). The statement's month is matched, so its ITF
  does not change. No partner list exists: the partner's name is typed.
- **E-D740. Matched later.** Each pass matches open unknown lines of matched statements against unlinked plain,
  non-ITF book rows by R-G43's rule, so an expense or a payment registered afterwards takes its line.
- **E-D741. Remembered counterpart.** The key is the line's direction and its description's letters only,
  casefolded, single spaces. The
  latest line (year, month, code, `nn`) with the same non-empty key and an answer of `exchange`, `exchange_own`, `loan` or
  `other` is offered first with "Otra cosa"; tapping it applies what is remembered at the time of the tap (a newer answer wins).
- **E-D742. Pending list.** "Estados de cuenta" shows "Pendientes ({n})" to someone holding `admin` and `gastos` when
  `n > 0`: lines of matched statements with no row and `answer` null, `gone`, `later`, `expense` or `sale`. The count is over
  the bank module's lines; a line of an account that left the expenses settings is counted but not listed. It lists them
  (10, then "y {n} más"), sends the unanswered difference questions again, and sends one unknown question (the first
  never answered, else the first pending).
- **The month's summary.** GA-565 "Por preguntar" counts the lines that will be asked: unmatched lines with a
  difference question, plus unmatched `other` lines. ITF and fee lines without a question are not counted.

## Step 1: texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/texts_es.py`, `src/invoicebot/modules/bank/texts_es.py`,
`specs/erp/mvp4a/spec.md` (text tables), `tests/unit/test_bank_texts.py` (BA-026).

| ID     | Piece name   | Text                                                            |
| ------ | ------------ | --------------------------------------------------------------- |
| GA-579 |              | `{account} · {currency} · {date} · {direction} {amount}`        |
| GA-580 |              | `"{description}"\n¿Qué es?`                                     |
| GA-581 |              | `"{description}"\nLa vez pasada: {answer}.`                     |
| GA-582 | `exchange`   | `Cambio de moneda`                                              |
| GA-583 | `loan`       | `Préstamo de socio`                                             |
| GA-584 | `is_expense` | `Es un gasto`                                                   |
| GA-585 | `is_sale`    | `Cobro de cliente`                                              |
| GA-586 | `other`      | `Otro`                                                          |
| GA-587 | `later`      | `Después`                                                       |
| GA-588 | `something`  | `Otra cosa`                                                     |
| GA-589 |              | `¿Entre tus cuentas?`                                           |
| GA-590 | `yes`        | `Sí`                                                            |
| GA-591 | `no`         | `No`                                                            |
| GA-592 |              | `¿De qué socio?`                                                |
| GA-593 |              | `Escribe un nombre corto.`                                      |
| GA-594 |              | `Anotado en el libro: {concept}.`                               |
| GA-595 |              | `Regístralo en /gastos; después lo reconozco.`                  |
| GA-596 |              | `Regístralo como cobro en la venta; después lo reconozco.`      |
| GA-597 |              | `Queda pendiente. Lo encuentras en «Estados de cuenta».`        |
| GA-598 |              | `Movimientos pendientes ({n}):`                                 |
| GA-599 |              | `· {account} · {date} · {direction} {amount} · "{description}"` |
| GA-600 |              | `cambio de moneda entre tus cuentas`                            |
| BA-026 |              | `Pendientes ({n})`                                              |

All IDs are new. GA-600 is the `answer` of GA-581 for `exchange_own`. A stale button answers GA-571; "y {n} más" is GA-575.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/unit/test_bank_texts.py tests/unit/test_text_style.py tests/unit/test_user_text.py`

## Step 2: store the answers `[worker]`

Files: `migrations/versions/0072_unknown_lines.py` (new), `src/invoicebot/modules/bank/store.py`,
`src/invoicebot/modules/bank/api.py` (thin wrappers, like `open_difference`),
`tests/integration/test_bank_lines_store.py`.

Migration 0072 (down revision `0071`, expand only): `bank_lines.asked_at timestamptz`,
`bank_lines.counterpart text`; `expenses_book_rows_kind_check` also allows `movement` and `transfer`;
`expenses_book_rows_check` allows both without `payment_id` (copy the form of 0070). The downgrade deletes those rows,
restores both checks and drops the columns.

Store functions (caller's connection, never commit). `LineKey = (code, year, month, nn)`.

- `open_lines(conn) -> list[OpenLine]`: lines of matched statements with `book_row_id` null and `answer` null,
  `later`, `expense`, `sale` or `gone`, ordered by year, month, code, nn. `OpenLine`: `code, year, month, line:
StatementLine, answer: str | None, asked: bool` (`asked_at` set), `difference_row: int | None`: `asked_row_id` only when `answer` is null (the
  condition of `open_difference`), else null.
- `open_line(conn, key) -> OpenLine | None`: the same conditions for one line, and no unanswered difference
  (`difference_row` null).
- `skip_lines(conn, keys)`: `answer = 'skip'` for unanswered lines (E-D737) only.
- `mark_asked(conn, key)`: `asked_at = now()`.
- `answer_line(conn, key, answer, counterpart=None, row_id=None) -> bool`: the `open_line` condition; sets `answer`,
  `counterpart`, `book_row_id`.
- `link_line(conn, key, row_id) -> bool`: `book_row_id` only, same condition.
- `answered_lines(conn) -> list[tuple[str, str, str, str | None]]`: `(direction, description, answer, counterpart)` of answers
  `exchange`, `exchange_own`, `loan`, `other`, latest first (year, month, code, nn descending).

Migration downgrade, first: `UPDATE bank_lines SET book_row_id = NULL, answer = NULL, counterpart = NULL WHERE
book_row_id IN (SELECT id FROM expenses_book_rows WHERE kind IN ('movement','transfer'))`. The docstring gets a
rollback note like 0070's (the previous image never appends pending `movement` rows).

Tests (R-G45): a `gone` line answered `later` can then be answered `loan` and its `difference_row` is null; each function's effect; `open_lines` excludes unmatched statements, linked lines, `skip` and answered
`loan`; `answer_line` on a linked line or a difference line returns False and changes nothing; a `gone` line is open and
can be answered; a second `answer_line` on a `later` line succeeds; upgrade and downgrade keep the schema test green.

Test: `uv run pytest -q tests/unit/test_migrations_single_head.py tests/integration/test_schema.py tests/integration/test_bank_lines_store.py`

## Step 3: the row of an answered line `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `src/invoicebot/modules/expenses/itf.py`,
`src/invoicebot/modules/expenses/reconcile.py`, `tests/integration/test_expenses_line_rows.py` (new),
`tests/integration/test_expenses_reconcile.py`.

- `book.record_movement(conn, movement, *, actor, now) -> int`, `movement` a frozen `NewMovement(account,
line_key, day, direction, amount, concept, own)` like `NewIncome` (lint allows 6 arguments): like `record_fee` (share the insert, don't copy it): origin `bot`, state `pending`, kind `transfer` if `own` else
  `movement`, `idem_key` `line:<line_key>`, amount in the in or out column of the account's currency; audit
  `movement_added`; a second call returns the same id and adds nothing.
- `_pending` also appends kinds `movement` and `transfer`, and both join `_NO_EXPENSE` (the concept is the row's own;
  the audit goes the `_audit_income` way).
- `itf._movements` also excludes kind `transfer`.
- `reconcile._reconcile`: `left` counts unmatched lines that are in `asks` or `kind_of == "other"`.
- Already checked: the other readers of book rows (month check, generated book, copy, owner sync) do not filter by
  kind. Report any that does.

Tests (R-G45, R-G41): in and out, PEN and USD columns; second call; `append_pending` writes a `movement` and a `transfer` row to the sheet; ITF counts a `movement` of S/ 2000.00 (0.10) and not a `transfer`; an
unmatched ITF line with no row is not in "Por preguntar".

Test: `uv run pytest -q tests/integration/test_expenses_line_rows.py tests/integration/test_expenses_itf_pass.py tests/integration/test_expenses_reconcile.py`

## Step 4: ask one unknown line `[worker]`

Files: `src/invoicebot/modules/expenses/unknown.py` (new), `src/invoicebot/modules/expenses/reconcile.py` (make
`_rows`, `_question_holders`, `_line_key` and `_DIFFERENCE_ARG` public: `rows_of`, `question_holders`, `line_key`,
`KEY_ARG`), `tests/integration/test_expenses_unknown.py` (new), `tests/integration/test_expenses_reconcile.py`
(its monkeypatch of `_question_holders` now names `question_holders`).

- `ask_next(env, task)`: E-D737, over all statements, working only from `bank_api.open_lines` filtered to accounts in
  `env.settings.accounts`. First `skip_lines` every unanswered line with `matching.kind_of` not `other` (E-D736).
  Nothing if an unanswered line with `difference_row` null is `asked`. Else the first never-asked unanswered line.
- `send_question(env, task, conn, open_line, people)`: body `GA-037`, `record` GA-579, `lines` GA-580 with the six
  buttons, or GA-581 with two buttons (E-D741). The remembered button's title is the answer's piece only (GA-582,
  GA-583 or GA-586; titles are cut at 20). The GA-581 `{answer}` is the piece in lower case (GA-600 for
  `exchange_own`), plus ` -- {name}` for `loan` (`other` shows only the name). Then `mark_asked`. Nobody holding both
  areas (`question_holders`) → nothing sent or marked.
- `memory_key(direction, description)` and `remembered(conn, direction, description)` (E-D741).
- Button ids: `gas_lin_<choice>:<CODE>:<YYYY-MM>:<nn>` with choices `x`, `xo`, `xn`, `loan`, `exp`, `sale`, `oth`,
  `later`, `again` (remembered), `ask` (Otra cosa). A builder and a strict parser; the key part reuses
  `reconcile.KEY_ARG`, `line_key` and `DifferenceKey`.

Tests (R-G45): first open line asked once, a second call sends nothing; ITF and fee lines become `skip`; difference
lines are left alone; nobody holding both areas → nothing sent, `asked_at` null; a second statement waits while one
question is open; an asked line that was linked frees the queue; an open question on a removed account does not stop
the next line; a `gone` line is asked; a remembered description (digits differ) offers GA-581 with two buttons, the
same words in the other direction do not; the parser rejects a bad choice and a bad key.

Test: `uv run pytest -q tests/integration/test_expenses_unknown.py tests/integration/test_expenses_reconcile.py`

## Step 5: match later and run in the sync `[worker]`

Files: `src/invoicebot/modules/expenses/unknown.py`, `src/invoicebot/modules/expenses/sync.py`,
`tests/integration/test_expenses_unknown.py`, `tests/integration/test_expenses_reconcile.py`.

- `unknown.run(env, task)`: link unanswered open lines (accounts in the settings) to unlinked rows with `rows_of` +
  `matching.match`, only candidates with `plain` and not `itf`, a row never taken twice (E-D740); lines answered
  `later`, `expense` or `sale` take part too. Then `ask_next`.
- `sync._match_statements` calls `unknown.run` after the matching block, inside the same `itf_on` branch but in its
  own `_skipping_refused("the unknown lines", refused)` block, so a refused statement does not stop it.
- `test_expenses_reconcile.py`: a test that asserts exactly one message now also gets the unknown question; filter
  the summary as the message with no buttons.

Tests (R-G45): a book row added after matching links the line and no question follows; a line answered `expense` is
linked by a later row; an ITF or fee row is never taken; a statement that stays refused does not stop the question.

Test: `uv run pytest -q tests/integration/test_expenses_unknown.py tests/integration/test_expenses_reconcile.py tests/integration/test_expenses_sync.py`

## Step 6: the answers `[worker]`

Files: `src/invoicebot/modules/expenses/screens_unknown.py` (new), `src/invoicebot/modules/expenses/handler.py`
(import it), `tests/integration/test_expenses_unknown_answers.py` (new).

Screen `lin` (follow `_answer_difference`'s checks: parse, `admin` area or K-002, open line and known account or
GA-571). Screens and steps only check and reply on `ctx.conn`; every write is in the after-commit job. Steps `linloan`, `linother` (focus state holds the line key). Writes happen on `ctx.conn`
Every answer is written in an after-commit job under `env.lock` (as `screens_difference.answer`), in one
transaction: `open_line` (none → GA-571), `book.record_movement` (`actor` the person), `answer_line`; a False raises,
so no stray row stays. The same job then runs `unknown.ask_next` first, then `book.append_pending` inside
`try/except (StorageUnavailable, StorageRefused)`, logged and left for the sync.

| Press          | Effect                                                                              |
| -------------- | ----------------------------------------------------------------------------------- |
| `x`            | GA-589 with `xo` (Sí) and `xn` (No); nothing stored                                 |
| `xo` / `xn`    | row `Cambio de moneda` (`own` for `xo`), answer `exchange_own` / `exchange`; GA-594 |
| `loan`         | focus `linloan`, GA-592; the text writes `Préstamo de socio -- {name}`              |
| `oth`          | focus `linother`, GA-593; the text is the concept                                   |
| `exp` / `sale` | answer `expense` / `sale`, GA-595 / GA-596                                          |
| `later`        | answer `later`, GA-597                                                              |
| `again`        | the remembered answer and name, as above; GA-571 if nothing is remembered           |
| `ask`          | the same line's question with the six buttons                                       |

A typed name is stripped, inner whitespace collapsed, cut to 60; empty asks again. After the text is stored the focus
returns home.

Tests (R-G45): one case per table row, with the stored `answer`, `counterpart`, row kind, amount column and reply; the
next line is asked after an answer; a second press on an answered line says GA-571 and adds no row; `later` then `loan`
works; a person without `admin` gets K-002; a 100-character name is cut; with the
sheet unavailable the answer is stored and the next line is asked.

Test: `uv run pytest -q tests/integration/test_expenses_unknown_answers.py tests/integration/test_expenses_difference.py`

## Step 7: the pending list `[worker]`

Files: `src/invoicebot/modules/expenses/screens_unknown.py`, `src/invoicebot/modules/expenses/reconcile.py` (make
public what rebuilds a difference question from a line and its book row), `tests/integration/test_expenses_pending_lines.py`
(new).

- Screen `pend`, id `gas_pend`, checks as `lin`: GA-037 with `record` GA-598 and one GA-599 line per open line of an
  account in the settings (10, then GA-575). Nothing pending → GA-571.
- After commit, a job under `env.lock`: send again each unanswered difference question (lines with `difference_row`)
  to the presser; then one unknown question to the presser only: the line already asked and unanswered; else the first
  never-asked unanswered one, then `mark_asked`; else the first `later`, `expense` or `sale` one (no mark).

Tests (R-G45): list text and the "más" line at 11; a difference question is sent again; with a question open the same
line is sent again; the periodic pass then sends nothing new; the unknown question goes to the presser only.

Test: `uv run pytest -q tests/integration/test_expenses_pending_lines.py tests/integration/test_expenses_difference.py`

## Step 8: the button in "Estados de cuenta" `[worker]`

Files: `src/invoicebot/modules/bank/handler.py`, `src/invoicebot/modules/bank/ids.py` (`PENDING = "gas_pend"`,
`GASTOS = "gastos"`), `tests/integration/test_bank_pending_button.py` (new).

- Bank status: when `ctx.module_on("expenses")`, the person holds `GASTOS` and `len(store.open_lines(...)) > 0`, add
  the button `ids.PENDING` titled BA-026 before the folder button. The handler calls `store`, not `bank.api` (which
  imports the handler). A line whose difference is unanswered counts.

Tests (R-G45): shown with the count; hidden at 0, without `gastos` and with expenses off.

Test: `uv run pytest -q tests/integration/test_bank_pending_button.py tests/integration/test_bank_closing.py tests/integration/test_bank_reminder.py tests/integration/test_bank_screens_channels.py tests/integration/test_bank_channels.py && uv run lint-imports`

## Step 9: docs `[inline: docs, decisions]`

Files: `specs/erp/mvp4a/spec.md` (R-G45 built, E-D736 to E-D742), `docs/plan-erp-bank-movements.md`,
`docs/mockups-bank-movements.md`, `docs/owner-questions.md` (the partner name is typed: a list wanted?),
`docs/manual/erp-modules.md`.

Test: `git diff --check`
