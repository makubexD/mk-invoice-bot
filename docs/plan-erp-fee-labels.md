# Plan: bank fees named from the statement wording (R-G43, E-D834)

Owner request, 2026-12-22. Today every fee the bot adds reads `Comisión bancaria`, and an owner row dated more than
3 days from the statement line is missed, so the fee is recorded twice.

## What changes for the owner

- A fee the bot adds is named from the statement wording:

  | Statement wording               | Book concept                          |
  | ------------------------------- | ------------------------------------- |
  | starts `ENVIO.EST.CTA`          | `Envio de estado de cuenta`           |
  | starts `COM.MANTENIM`           | `Comision de mantenimiento`           |
  | starts `MANT TD ADIC NEG`       | `MANT TD ADIC NEG`                    |
  | starts `COMISION TRNSF DEL EXT` | `Comision transferencia del exterior` |
  | any other fee wording           | `Comisión bancaria (revisar)`         |

- The statement summary says how many fees were left without a name, with the bank's text of each.
- Renaming such a row in the sheet is taken as a rename, not as a removed row.
- A fee row the owner typed anywhere in the statement's month is linked, so it is not added again. This replaces
  the first proposal (7 days, ask beyond that): one rule and no new question.

Out of scope: a wording that is not recognised as a fee at all is still asked about (R-G45). No table or setting for
the dictionary; a new wording is one more line in `matching.py`. Rows already in the book are not renamed.

## Step 1: Spec and manual `[inline: rule wording]`

Files: `specs/erp/mvp4a/spec.md`, `docs/manual/erp-modules.md`.

- R-G43: keep the 3-day rule; add that a fee line also matches a fee-reading row (same account, direction, amount)
  dated in the same calendar month; replace "concept `Comisión bancaria`" with the names above (E-D834).
- R-G43: the owner may rename a `Comisión bancaria (revisar)` row in the sheet; the bot takes the new concept.
- Add decision row E-D834 (2026-12-22, owner): the dictionary, the placeholder, the month rule, the notice.
- Manual, the bank statements section: the names and what to do with `(revisar)`.

Test: none (docs).

## Step 2: The dictionary `[worker]`

Files: `src/invoicebot/modules/expenses/matching.py`, `tests/unit/test_expenses_matching.py`.

- Add `FEE_UNNAMED: Final = "Comisión bancaria (revisar)"` and `fee_concept(description: str) -> str`: strip and
  upper-case, then return the name from the table above (checked in table order), else `FEE_UNNAMED`.
- Add `"ENVIO DE ESTADO DE CUENTA"` to `_FEE_WORDS`, so a typed row with that name reads as a fee.
- `kind_of` and `fee_concept` compare without accents, so a typed `Comisión ...` reads as a fee. Move `fold_name`
  from `book_owner.py` to `matching.py` and import it there; add `book_owner.py` to this step's files.

Cases for `fee_concept`:

| description                        | result                                |
| ---------------------------------- | ------------------------------------- |
| `ENVIO.EST.CTA ¥ INT 191-000`      | `Envio de estado de cuenta`           |
| `COM.MANTENIM ¥ INT - 0101`        | `Comision de mantenimiento`           |
| `MANT TD ADIC NEG ¥ INT 373-000`   | `MANT TD ADIC NEG`                    |
| `  comision trnsf del ext R000001` | `Comision transferencia del exterior` |
| `COMISION DE PRUEBA`               | `Comisión bancaria (revisar)`         |
| `MANT TD PRINCIPAL`                | `Comisión bancaria (revisar)`         |

Two more cases: `kind_of` of an `out` line `Envio de estado de cuenta`, and of `Comisión transferencia del
exterior`, is `"fee"`.

Test: `uv run pytest -q tests/unit/test_expenses_matching.py`

## Step 3: A typed fee row in the same month is linked `[worker]`

Files: `src/invoicebot/modules/expenses/matching.py`, `tests/unit/test_expenses_matching.py`.

In `_pair`, for a row that is not ITF: beyond `_MAX_DAYS`, still pair when `kind_of(line) == "fee"`, `not row.plain`,
and line and row share year and month. `within_auto_window` and the ITF rule do not change.

Cases (equal account amounts, direction `out`):

| line                             | rows                                           | result                                            |
| -------------------------------- | ---------------------------------------------- | ------------------------------------------------- |
| fee, 17th                        | fee row (`plain=False`), 3rd of the same month | paired                                            |
| fee, 17th                        | plain row (`plain=True`), 13th                 | not paired                                        |
| fee, 17th                        | fee row, 14th and fee row, 2nd                 | the 14th is paired (nearest first)                |
| fee, 2nd of month M              | fee row, 25th of month M-1                     | not paired                                        |
| other (not fee), 17th            | fee row, 10th                                  | not paired                                        |
| two fees of 100.00, 5th and 20th | one fee row, 19th                              | the 20th is paired, the 5th is left (to be added) |

Test: `uv run pytest -q tests/unit/test_expenses_matching.py`

## Step 4: The bot writes the name `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `src/invoicebot/modules/expenses/reconcile.py`,
`tests/integration/test_expenses_reconcile.py`, `tests/integration/test_expenses_itf_matched.py`.

- `record_fee(conn, account, line_key, line: matching.Line, now)` takes day and amount from the line and the concept
  from `matching.fee_concept(line.description)`. Delete `_FEE_CONCEPT`.
- `_links` in `reconcile.py` passes the line.
- Update the assertions that expect `Comisión bancaria` to the name their line's wording gives. Add one test: a
  matched statement with a `COM.MANTENIM` line and a `COMISION DE PRUEBA` line adds rows
  `Comision de mantenimiento` and `Comisión bancaria (revisar)`.

Test: `uv run pytest -q tests/integration/test_expenses_reconcile.py tests/integration/test_expenses_itf_matched.py`

## Step 5: The notice for unnamed fees `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/reconcile.py`, `src/invoicebot/modules/expenses/texts_es.py`,
`tests/integration/test_expenses_reconcile.py`.

- In `_body`, after the fees line, when any added fee is `FEE_UNNAMED`, add a new text (next free GA id):
  `Sin nombre propio: {count}. Quedaron como «Comisión bancaria (revisar)»: {descriptions}. Cambia el concepto en el
libro y avísanos para agregar ese texto del banco.` Descriptions are deduplicated, quoted and capped at 5.
  Add `count` and `descriptions` to the placeholder table in `texts_es.py`; check sibling worktrees for the GA id.
- Tests: the notice is present with one unnamed fee, and absent when every fee has a name.

Test: `uv run pytest -q tests/integration/test_expenses_reconcile.py`

## Step 6: Renaming an unnamed fee row keeps the row `[worker]`

Files: `src/invoicebot/modules/expenses/book_owner.py`, `tests/integration/test_expenses_book_owner.py`.

In `_match_present`, only when no free sheet row equals the bot row, `row.concept == matching.FEE_UNNAMED` and the
sheet row at `row.sheet_row` is free and equals the row in every compared cell except the concept (A, B, D to G): store
the sheet's concept on the row (audit `book_row_renamed` with old and new), claim the line, return `"matched"`. An
empty new concept is not a rename.

Cases:

| sheet after the edit                                         | result                                                               |
| ------------------------------------------------------------ | -------------------------------------------------------------------- |
| same row, concept `Comision nueva`                           | row stays `present` with that concept, none gone, no owner row added |
| same row, concept and amount changed                         | row `gone`, as today                                                 |
| same row, concept empty                                      | row `gone`, as today                                                 |
| a fee row with another concept (not the placeholder) renamed | row `gone`, as today                                                 |

Test: `uv run pytest -q tests/integration/test_expenses_book_owner.py`

## Finish

`uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src && uv run lint-imports`, then
`py-code-reviewer` on the whole diff, PR. Not deployed by this plan.
