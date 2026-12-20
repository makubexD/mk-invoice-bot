# E4d phase D part 2: unknown bank lines (R-G45)

Roadmap: [plan-erp-bank-movements.md](plan-erp-bank-movements.md), phase D. Screens:
[mockups-bank-movements.md](mockups-bank-movements.md), section 4. Behind the bank and expenses switches; synthetic data
only. Nothing is written to the book without a tap.

## Decisions

- **E-D736. Which lines are asked.** Lines of a matched statement with no book row, no difference question and
  `matching.kind_of(line) == "other"`. Every other line without a row and without a difference question (ITF, fee) is
  marked `answer = 'skip'`. Questions go to people who hold both `admin` and `gastos`; with nobody to receive it,
  nothing is marked and a later pass tries again.
- **E-D737. One at a time.** Per statement, at most one line has `asked_at` set and `answer` null. The next line
  (lowest `nn` with both null) is sent after an answer, "Después" included, and by the periodic pass. Statements matched
  before this part are asked by the same pass.
- **E-D738. Answers** (`bank_lines.answer`): `exchange`, `exchange_own`, `loan`, `other` write a row and link it;
  `expense`, `sale`, `later` write nothing and the line stays open. An open line can be answered again. The name of the
  partner or of "Otro" is kept in `bank_lines.counterpart`, one line, at most 60 characters.
- **E-D739. Rows.** Concepts `Cambio de moneda`, `Préstamo de socio -- {nombre}`, or the typed name. Kind `movement`
  (pays ITF); `transfer` for an exchange between own accounts (pays none). The statement's month is matched, so its ITF
  does not change. No partner list exists: the partner's name is typed.
- **E-D740. Matched later.** Each pass matches open unknown lines of matched statements against unlinked plain,
  non-ITF book rows by R-G43's rule, so an expense or a payment registered afterwards takes its line.
- **E-D741. Remembered counterpart.** The key of a description is its letters only, casefolded, single spaces. The
  latest line (year, month, `nn`) with the same non-empty key and an answer of `exchange`, `exchange_own`, `loan` or
  `other` is offered first with "Otra cosa"; tapping it applies the same answer and name.
- **E-D742. Pending list.** "Estados de cuenta" shows "Pendientes ({n})" to someone holding `admin` and `gastos` when
  `n > 0`: lines of matched statements with no row and `answer` null, `later`, `expense` or `sale`. It lists them
  (10, then "y {n} más"), sends the unanswered difference questions again, and sends one unknown question (the first
  never answered, else the first pending).

## Before running: fold these in (advisor, 2026-12-20), then the Opus high plan review

Do not run a step until these are in the steps and this section is deleted.

1. Check migration `0072`, E-D736 to E-D742, GA-579 to GA-599 and BA-026 against `origin/main` and every sibling
   branch and worktree (brief 1220-0257 and `erp/itf-leftovers-1220` touch the same files).
2. Step 5: answer in an after-commit job under `env.lock` (as `screens_difference.answer`), or a False from
   `answer_line` raises and rolls back, so a late match can't leave a stray row.
3. Step 4: the parser's choices also include `xo` and `xn`. The remembered button's title is the piece only, never the
   partner's name.
4. Step 3: grep every list of book-row kinds (copy, generated book, monthly check, owner sync) and pin each change.
5. One open question over all statements (year, month, code, nn), not one per statement (R-G45).
6. Decide what happens to a line whose difference was answered `gone` (today: never asked, never listed).
7. The summary's "Por preguntar" must count only lines that will be asked (not the skipped ITF lines).
8. E-D738: no log line holds the counterpart. Step 1's tests add `tests/unit/test_bank_texts.py`. Consider keying the
   remembered counterpart on direction too.

## Step 1: texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/texts_es.py`, `src/invoicebot/modules/bank/texts_es.py`,
`specs/erp/mvp4a/spec.md` (text tables).

| ID     | Piece name   | Text                                                       |
| ------ | ------------ | ---------------------------------------------------------- |
| GA-579 |              | `{account} · {currency} · {date} · {direction} {amount}`   |
| GA-580 |              | `"{description}"\n¿Qué es?`                                |
| GA-581 |              | `"{description}"\nLa vez pasada: {answer}.`                |
| GA-582 | `exchange`   | `Cambio de moneda`                                         |
| GA-583 | `loan`       | `Préstamo de socio`                                        |
| GA-584 | `is_expense` | `Es un gasto`                                              |
| GA-585 | `is_sale`    | `Cobro de cliente`                                         |
| GA-586 | `other`      | `Otro`                                                     |
| GA-587 | `later`      | `Después`                                                  |
| GA-588 | `something`  | `Otra cosa`                                                |
| GA-589 |              | `¿Entre tus cuentas?`                                      |
| GA-590 | `yes`        | `Sí`                                                       |
| GA-591 | `no`         | `No`                                                       |
| GA-592 |              | `¿De qué socio?`                                           |
| GA-593 |              | `Escribe un nombre corto.`                                 |
| GA-594 |              | `Anotado en el libro: {concept}.`                          |
| GA-595 |              | `Regístralo en /gastos; después lo reconozco.`             |
| GA-596 |              | `Regístralo como cobro en la venta; después lo reconozco.` |
| GA-597 |              | `Queda pendiente. Lo encuentras en «Estados de cuenta».`   |
| GA-598 |              | `Movimientos pendientes ({n}):`                            |
| GA-599 |              | `· {date} · {direction} {amount} · "{description}"`        |
| BA-026 |              | `Pendientes ({n})`                                         |

Reuse an existing piece when one already has the same word (`yes`, `no`): then skip that ID. A stale button answers
GA-571; "y {n} más" is GA-575.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/unit/test_text_style.py tests/unit/test_user_text.py`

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
  `later`, `expense` or `sale`, ordered by year, month, code, nn. `OpenLine`: `code, year, month, line:
StatementLine, answer: str | None, asked: bool` (`asked_at` set), `difference_row: int | None` (`asked_row_id`).
- `open_line(conn, key) -> OpenLine | None`: the same conditions for one line, and `asked_row_id` null.
- `skip_lines(conn, keys)`: `answer = 'skip'` where `answer` is null and `asked_row_id` is null.
- `mark_asked(conn, key)`: `asked_at = now()`.
- `answer_line(conn, key, answer, counterpart=None, row_id=None) -> bool`: only an open line without a difference;
  sets `answer`, `counterpart`, `book_row_id`.
- `link_line(conn, key, row_id) -> bool`: `book_row_id` only, same condition.
- `answered_lines(conn) -> list[tuple[str, str, str | None]]`: `(description, answer, counterpart)` of answers
  `exchange`, `exchange_own`, `loan`, `other`, latest first (year, month, nn descending).

Tests (R-G45): each function's effect; `open_lines` excludes unmatched statements, linked lines, `skip` and answered
`loan`; `answer_line` on a linked line or a difference line returns False and changes nothing; a second `answer_line`
on a `later` line succeeds; upgrade and downgrade keep the schema test green.

Test: `uv run pytest -q tests/unit/test_migrations_single_head.py tests/integration/test_schema.py tests/integration/test_bank_lines_store.py`

## Step 3: the row of an answered line `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `src/invoicebot/modules/expenses/itf.py`,
`tests/integration/test_expenses_line_rows.py` (new).

- `book.record_movement(conn, account, line_key, day, direction, amount, concept, *, own, actor, now) -> int`: like
  `record_fee` (share the insert, don't copy it): origin `bot`, state `pending`, kind `transfer` if `own` else
  `movement`, `idem_key` `line:<line_key>`, amount in the in or out column of the account's currency; audit
  `movement_added`; a second call returns the same id and adds nothing.
- `_pending` also appends kinds `movement` and `transfer`.
- `itf._movements` also excludes kind `transfer`.
- Search `modules/expenses` for other code that lists kinds (`'fee'`) and report it; change it only if the new kinds
  would break it.

Tests (R-G45, R-G41): in and out, PEN and USD columns; second call; `append_pending` writes a `movement` row to the
sheet; ITF counts a `movement` of S/ 2000.00 (0.10) and not a `transfer`.

Test: `uv run pytest -q tests/integration/test_expenses_line_rows.py tests/integration/test_expenses_itf_pass.py`

## Step 4: the pass that asks and matches later `[worker]`

Files: `src/invoicebot/modules/expenses/unknown.py` (new), `src/invoicebot/modules/expenses/sync.py`,
`src/invoicebot/modules/expenses/reconcile.py` (make `_rows` and `_question_holders` public: `rows_of`,
`question_holders`), `tests/integration/test_expenses_unknown.py` (new).

- `unknown.run(env, task)`, called by `sync._match_statements` right after `reconcile.run`, over `bank_api.open_lines`
  whose account code is in the settings: (1) skip-mark non-`other` lines without a difference (E-D736); (2) link open
  unknown lines to unlinked rows with `rows_of` + `matching.match`, only candidates with `plain` and not `itf`, a row
  never taken twice (E-D740); (3) `ask_next` per statement.
- `ask_next(env, task, code, year, month)`: E-D737. `send_question(env, task, conn, open_line, people)`: body `GA-037`,
  `record` GA-579, `lines` GA-580 with the six buttons, or GA-581 with [remembered answer] ["Otra cosa"] (E-D741).
  `answer` in GA-581 is the piece in lower case, plus ` -- {name}` for `loan` and `other` (`other` shows only the
  name). Then `mark_asked`.
- `memory_key(description) -> str` and `remembered(conn, description)` (E-D741).
- Button ids: `gas_lin_<choice>:<CODE>:<YYYY-MM>:<nn>` with choices `x`, `loan`, `exp`, `sale`, `oth`, `later`,
  `again` (remembered), `ask` (Otra cosa). A builder and a strict parser like `parse_difference`.

Tests (R-G45): first open line asked once, a second run sends nothing; ITF and fee lines become `skip` and are not
asked; difference lines are left alone; nobody holding both areas → nothing sent, `asked_at` null; a book row added
after matching links the line and no question follows; an ITF or fee row is never taken; a remembered description
(digits differ) offers GA-581 with two buttons; an account no longer in the settings is ignored; the parser rejects a
bad choice and a bad key.

Test: `uv run pytest -q tests/integration/test_expenses_unknown.py tests/integration/test_expenses_reconcile.py`

## Step 5: the answers `[worker]`

Files: `src/invoicebot/modules/expenses/screens_unknown.py` (new), `src/invoicebot/modules/expenses/handler.py`
(import it), `tests/integration/test_expenses_unknown_answers.py` (new).

Screen `lin` (follow `_answer_difference`'s checks: parse, `admin` area or K-002, expenses change rights, open line and
known account or GA-571). Steps `linloan`, `linother` (focus state holds the line key). Writes happen on `ctx.conn`
(`answer_line` with the row from `book.record_movement`, `actor` the person); after commit, one job under `env.lock`
runs `book.append_pending` and `unknown.ask_next`.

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
works; a person without `admin` gets K-002; a 100-character name is cut; `xo` adds no ITF.

Test: `uv run pytest -q tests/integration/test_expenses_unknown_answers.py tests/integration/test_expenses_difference.py`

## Step 6: the pending list `[worker]`

Files: `src/invoicebot/modules/bank/handler.py` (and `ids.py`: `PENDING = "gas_pend"`),
`src/invoicebot/modules/expenses/screens_unknown.py`, `tests/integration/test_expenses_pending_lines.py` (new).

- Bank status: when the person holds `gastos` too and `len(bank_api.open_lines) > 0`, add the button
  `ids.PENDING` titled BA-026 before the folder button. A line whose difference is unanswered counts.
- Screen `pend` (same right checks): GA-037 with `record` GA-598 and one GA-599 line each (10, then GA-575); then,
  after commit, send again each unanswered difference question (reuse `reconcile`'s text and buttons; make what is
  needed public) and one unknown question to this person only (E-D742). Nothing pending → GA-571.

Tests (R-G45): button shown with the count, hidden at 0 and without `gastos`; list text and the "más" line at 11;
a difference question is sent again; the unknown question goes to the presser only.

Test: `uv run pytest -q tests/integration/test_expenses_pending_lines.py tests/integration/test_bank_closing.py tests/integration/test_bank_reminder.py && uv run lint-imports`

## Step 7: docs `[inline: docs, decisions]`

Files: `specs/erp/mvp4a/spec.md` (R-G45 built, E-D736 to E-D742), `docs/plan-erp-bank-movements.md`,
`docs/mockups-bank-movements.md`, `docs/owner-questions.md` (the partner name is typed: a list wanted?),
`docs/manual/erp-modules.md`.

Test: `git diff --check`
