# A captured company receipt opens its expense, phase 4: several lines, another payment, the tip afterwards

Roadmap: `docs/plan-erp-capture-gastos.md`. Needs phase 3 (`docs/plan-erp-capture-gastos-3.md`) merged. After this
phase a receipt that several bank lines could pay is settled with one tap on a list; a receipt paid with another
amount or on another day is settled by picking its payment from the bank's open lines; and an expense paid above
its invoice can get the difference written as a tip.

## Design notes

- **Several lines that fit get a list, not GA-615.** Today `capture_pick.pick_payment` gives up when more than one
  line pays the receipt (several exact ones, or none exact and several with a tip) and the receipt is told GA-615.
  Now the receipt is told GA-636 (exact) or GA-637 (with a tip), with one row for each line and "Ninguno de esos".
  A tap on a row is the "Registrar" of GA-612 for that line: only the missing category and a new vendor's name
  follow. Two lines that read the same (account, day, amount and description) are the same for the book, so the
  rows need nothing more to tell them apart.
- **The list is a waiting text.** The row stays `waiting`, with no line and no person, as with the cash button
  (E-D853): it takes no question slot of R-G60 and holds no line. The picked line lives in the person's draft
  while the category and the name are asked; only a `ready` row carries it. Every tap is read against the lines
  as they are now.
- **What was offered is kept** (`offered`, the `reconcile.line_key` of each row shown). The list is said again when
  the lines that fit are no longer the ones offered (a statement that arrives later can add one), "Ninguno de
  esos" refuses exactly the lines shown, and a row's tap stands only for a line that was shown. `offered` is read
  only while `told` is GA-636 or GA-637. "Ninguno de esos" carries a mark of the lines its message showed
  (`capture_pick.offer_mark`): on a message whose list was said again since, it is an old button, so it never
  refuses a line the person did not see.
- **A listed line is left to the list.** The statement's own unknown-line question (R-G45, `unknown.ask_next`)
  skips the lines an asked or ready receipt holds. By itself it also skips the lines a standing list offers:
  otherwise the sync could ask about one, the list would lose it, and a tap would answer "ya no está libre" for
  a line nobody took. Other receipts may still use those lines, and a person who asks from the bank screens
  still gets the question: a list holds nothing and may stand for a long time.
- **A row's title is short.** `{day} {amount}` with the day as `dd/mm` ("29/10 S/ 115.80"): the full date the
  company's format gives ("29/10/2026") would leave 9 characters for the amount, and a cut amount reads as another
  amount. The description carries the full date, the account and the bank's text. Two rows that read the same are
  numbered by the kernel ("29/10 S/ 115.80 2"); a repeated title is whole up to 18 characters (S/ 99,999.99, USD
  9,999.99), past that the second row's amount ends in "…".
- **A cash button is an old one while any line fits.** `capture_open.line_could_pay` is true when any line that
  the receipt did not refuse fits it, one or several. Phase 3's "with several lines that fit and none in a
  question, GA-615 stands and so does its button" goes: those lines are now asked about.
- **Another amount or day is a person's word.** GA-615 gets a second button, "Elegir el pago". It lists the open
  lines of money out that no receipt holds, of the receipt's currency (any account when it is unknown), dated up
  to `capture_pick.HAND_DAYS` (31) days before or after the receipt, the nearest amount first, eight to a page. A
  line that does not fit is confirmed once more (GA-642), because one tap on a long list is easy to get wrong and
  a wrongly linked line is the worst outcome. The row carries `by_hand`, so the opening takes the line without
  `fits`. The payment written is the line's amount on the line's day; no tip is assumed.
- **Only GA-615 carries "Elegir el pago".** GA-623 waits for a statement, so there is nothing to list yet. GA-627
  names a book row that may already be the payment: picking a line there would write it twice.
- **A refused line is in neither list.** R-G60's "never proposed again for that receipt" stays whole.
- **By hand, the book is looked at first, as cash does.** GA-615 is not said again once told, so a book row that
  could be the payment may have been typed since. "Elegir el pago" and "Registrar" on GA-642 answer GA-627 first
  when the book has one, as the cash button does (`screens_captured.book_row_first`). The opening of a by-hand row
  does not look again: its line must still be unwritten, which already leaves out a line whose own amount was
  typed.
- **A line the bank question is asking about is not listed.** `_usable` leaves out a line whose unknown-line
  question is open, in both lists: two open questions about one line could both write it. Once that question is
  answered "gasto" or "después" the line is listed. At most one line is hidden at a time (one open question).
- **With the currency unknown, by hand lists every account.** The expense takes the picked line's currency, as an
  asked line's does today. A line that does not fit is confirmed by GA-642, which names the amount with its
  currency and the account: that tap is the person's word for the currency, as the two cash buttons are.
- **The tip afterwards is one button on a text.** After a by-hand opening, and after "Sí, adjuntarla", when the
  expense has no tip and is paid above its invoice's total in the invoice's currency, the person who tapped gets
  GA-643 with "Es propina". The tap writes the tip (`expenses_tips`), the rows are rewritten with
  ` [+{tip} DE PROPINA]` (R-G59) and the expense no longer shows as paid over. The button holds nothing: the tap
  is read against the expense as it is now. There is no percent limit: `expenses.tip_limit_percent` limits what
  the bot proposes, and this is a person's answer about an amount the text names.
- **Previous image.** `0092` adds two columns with defaults, so the previous image reads and writes the table. It
  does not know `by_hand`: a `ready` row picked by hand is set waiting again with GA-625, and the person picks
  again after the new image is back. It leaves the column as it was, so `by_hand` is read as false on any row
  that is not `ready`, `opened` or `done`.
- **Still left out.** An expense written with `/gastos` for the same payment during an opening's Drive call is
  not seen (phase 2's note). The tip button is not offered when the daily search (GA-020) or a person by hand
  files the invoice: only the capture flow offers it. The minute task's cost is not changed here: the list reads
  what the proposal already read, and `_decide_each` already logs a decide phase over 5 seconds. A sender who
  loses `gastos` after a list was sent leaves it unanswered: the owner is not told again while the lines stay the
  same (GA-615 behaves so today). GA-643 after "Sí, adjuntarla" goes in its own transaction, so a crash between
  the two loses the offer, not the filing.

## Texts (proposals, built as written; the owner may overrule any)

| Id     | Text                                                                                                                                                                                                                       | Buttons                    |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------- |
| GA-615 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. No encuentro en el banco un pago que coincida. Si aparece, la registro. Si se pagó con otro monto o en otro día, elige el pago. Si fue en efectivo, toca el botón. | GA-639, cash               |
| GA-636 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. En el banco hay {count} pagos que coinciden. Toca el que la pagó.                                                                                                  | one row a line, GA-638     |
| GA-637 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. En el banco hay {count} pagos de ese día por un poco más. Toca el que la pagó: la diferencia queda como propina.                                                   | one row a line, GA-638     |
| GA-638 | Ninguno de esos                                                                                                                                                                                                            | (button title)             |
| GA-639 | Elegir el pago                                                                                                                                                                                                             | (button title)             |
| GA-640 | Pagos del banco sin registrar entre el {first} y el {last}. Toca el que pagó la {kind} {doc} ({total}).                                                                                                                    | one row a line, more, back |
| GA-641 | En los estados de cuenta que tengo no hay pagos sin registrar entre el {first} y el {last}.                                                                                                                                |                            |
| GA-642 | La {kind} {doc} es de {total}, del {date}. El pago que elegiste es de {amount}, del {paid}, en {account}. No coinciden. ¿La registro con ese pago?                                                                         | "Registrar" (GA-124), back |
| GA-643 | El gasto {number} tiene pagado {paid} y su {kind} {doc} es de {total}. Si los {over} de más son propina, toca el botón.                                                                                                    | GA-644                     |
| GA-644 | Es propina                                                                                                                                                                                                                 | (button title)             |
| GA-645 | Listo: el gasto {number} queda con {tip} de propina.                                                                                                                                                                       |                            |
| GA-646 | Entendido: ninguno de esos pagos es de la {kind} {doc}. Si aparece otro que coincida, te pregunto.                                                                                                                         |                            |

GA-615 is reworded; the rest are new. A line's row is titled `{dd/mm} {amount}` ("29/10 S/ 115.80", at most 20
characters up to USD 999,999.99) and described `{date} · {account}: {bank description}` (the date as
`shown_date` gives it, cut to 72). GA-612, GA-613, GA-617, GA-618, GA-624, GA-625 and GA-627 are used as they
are.

## Questions for the owner (the plan builds the defaults)

The owner asked on 2026-12-25 for the recommended answer to be taken for a plan's questions. Each default below is
built; the last step records them in the roadmap, and the final message lists them so one can be overruled.

1. **The list takes no question slot.** It can arrive while another receipt's question is open. Default: yes, as
   the cash button and GA-631.
2. **"Ninguno de esos" refuses every line shown, for that receipt, for good.** Default: yes, as "No es ese pago".
3. **How far "Elegir el pago" looks.** Open lines up to 31 days before or after the receipt's date, any amount.
   Default: 31 days.
4. **A by-hand pick is confirmed with one more tap** (GA-642). Default: yes.
5. **A by-hand payment below the total** opens the expense as paid in part; nothing more is asked. Default: yes.
6. **The tip button has no percent limit.** The text names the amount and the person decides. Default: no limit.
7. **"Elegir el pago" is on GA-615 only**, not on GA-623 or GA-627 (design note). Default: yes.
8. **To tell:** with several lines that fit, a cash button of an older message no longer answers; the list's
   "Ninguno de esos" leads to GA-615 and its cash button once the statements are in, as "No es ese pago" does.
9. **A payment the bank question is asking about is not in "Elegir el pago"** until that question is answered
   (design note). Default: yes; the other way two questions could write one line.
10. **To tell:** GA-627 has no "Elegir el pago". When the row it names is another purchase and the receipt was
    not paid in cash, the expense is written with `/gastos`.

## Step 1: the rules and the texts `[inline: spec wording and user-facing copy]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`,
`tests/unit/test_expenses_texts.py`, `tests/integration/test_expenses_capture_task.py`.

In the spec:

- The section's opening lines: phase 4 adds R-G64 to R-G66.
- R-G58, last two sentences: with more than one such line the person picks (R-G64).
- R-G61: GA-615 is said when no line fits; it carries "Elegir el pago" (R-G65) before the cash button. After
  GA-646, as after GA-624, GA-615 or GA-627 follows once the statements are in and no other line fits.
- R-G62: drop "With several lines that fit and none in a question, GA-615 stands and so does its button". A cash
  button answers as an old one while any line the receipt did not refuse fits it.
- New R-G64 (several lines): GA-636, or GA-637 when the lines carry a tip, once, naming how many fit, with a row
  for each of up to 8 lines (titled with day and amount, described with the date, the account and the bank's
  text) and "Ninguno de esos" (GA-638); said again when the lines that fit are no longer the ones shown; no
  question slot; while the list stands the unknown-line question (R-G45) does not ask about its lines; who may
  tap (the sender while they hold `gastos`, or an admin); a row's tap goes on as "Registrar" does; a line no
  longer free answers GA-625; "Ninguno de esos" refuses the lines shown and answers GA-646; on a message whose
  list was said again since, it is an old button.
- New R-G65 (another payment): "Elegir el pago" (GA-639) on GA-615; GA-640 lists the lines (the design notes on
  another amount or day, the bank question's line and the unknown currency), GA-641 with none; when the book now
  has a row that could be the payment, GA-627 answers first, as for cash; a line that fits goes on, another is
  confirmed with GA-642; the expense opens with the line's amount on the line's day, in the line's currency, no
  tip; a payment below the total leaves the expense paid in part.
- New R-G66 (the tip afterwards): when GA-643 is sent, to whom, what "Es propina" (GA-644) writes, GA-645; the
  tap stands only while the expense has no tip, the same amount is still paid over (checked with the expense
  locked) and the person may change the expense (R-G23).
- R-G63: "an expense paid above the total shows the difference as paid over, and no tip is written" gains "until
  the person says it is a tip (R-G66)".
- Decisions E-D855 (the list is a waiting text; what was offered is kept; its lines are left to it by the
  unknown-line question; short row titles), E-D856 (by hand: 31 days, any amount, confirmed, refused lines and
  the bank question's line left out, the book looked at first, the line's currency when the receipt's is
  unknown, only on GA-615), E-D857 (the tip afterwards: a person's word, no percent limit, capture flow only).
- Section 4: GA-615 reworded and GA-636 to GA-646. The tables' row of `expenses_captured`: `offered`, `by_hand`;
  the migrations line names `0092`.

In the catalog: the same texts; `PIECES` gets `capture_none` (GA-638), `capture_pick` (GA-639) and `capture_is_tip`
(GA-644), kind `LABEL`. Samples for `count`, `first`, `last`, `over` and `tip` where the catalog needs them. In
`test_expenses_texts.py`, `CAPTURE_IDS` runs to 646 and `CAPTURE_TITLES` gets the three names.
`test_text_style.py` is run, not changed: a title read with a constant key (`texts[PIECES["capture_pick"]]`)
needs no entry there, and an entry the code does not use fails.

`test_expenses_capture_task.py` spells out GA-615's body: only that string changes here.

Cases (R-G64 to R-G66): each id from GA-612 to GA-646 is in the catalog and equals its spec row; each of the
three titles fits 20 characters; every case of `test_expenses_capture_task.py` passes with the new wording.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/unit/test_text_style.py
tests/integration/test_expenses_capture_task.py`

## Step 2: two columns on a captured receipt `[worker]`

Files: `migrations/versions/0092_captured_pick.py`, `src/invoicebot/modules/expenses/capture_store.py`,
`tests/integration/test_expenses_capture_store.py`, `tests/integration/test_expenses_schema.py`.

Migration `0092`, after `0091`, plain SQL: `ALTER TABLE expenses_captured ADD COLUMN offered text[] NOT NULL
DEFAULT '{}', ADD COLUMN by_hand boolean NOT NULL DEFAULT false`. No check constraint. The downgrade drops the
two. Its docstring says, as `0091`'s does, why this is expand-only.

`Captured` gets `offered: tuple[str, ...] = ()` and `by_hand: bool = False`, in `_COLUMNS`, `_SAVE` and
`_captured`. `save` writes `offered` as given and `by_hand` as `row.by_hand and row.state in _CASH_STATES`;
rename `_CASH_STATES` to `_PAID_STATES` ("the states in which a receipt has its payment") since both words
follow it. `_captured` reads `by_hand` the same way, false outside `_PAID_STATES`: the previous image does not
write the column, so a row it set waiting again still has it true in the table. The class docstring says `offered` holds the `reconcile.line_key` of the lines GA-636 or GA-637
showed and is read only while `told` is one of them, and `by_hand` is a person's word that the line paid it
although it does not fit (R-G65). New constant `LISTS: Final = frozenset({"GA-636", "GA-637"})`, next to
`IN_BOOK`.

Cases (R-G64, R-G65):

- `offered=("BCP:2026-10:14", "BCP:2026-10:15")` reads back the same; a row saved without it reads back `()`.
- a `ready` row saved with `by_hand=True` and a line reads back with `by_hand` true.
- a `waiting` row and an `asked` row saved with `by_hand=True` read back with it false.
- a `ready` row saved with `by_hand=True`, then set `waiting` by an `UPDATE` of `state` and the line columns alone
  (the previous image's write): it reads back false, and saved `ready` again without `by_hand` it stays false.
- the schema test finds both columns not null with their defaults.

Test: `uv run pytest -q tests/integration/test_expenses_capture_store.py tests/integration/test_expenses_schema.py`

## Step 3: the lines that fit, and the lines a person may pick `[worker]`

Files: `src/invoicebot/modules/expenses/capture_pick.py`, `src/invoicebot/modules/expenses/capture_open.py`,
`tests/unit/test_expenses_capture_pick.py`.

Pure functions, no database:

- `def candidates(wanted, lines, limit_percent) -> list[Pick]`: every line that pays `wanted` exactly, or, when
  none does, every line that pays it with a tip; ordered by day, then `key_of`. It replaces `pick_payment`, which
  goes: `capture_open.pick_of` (its one caller) returns the only one of `candidates`, else None. The cases of
  `pick_payment` become cases of `candidates` (a list of one where a pick was expected, more than one or `[]`
  where None was).
- `HAND_DAYS: Final = 31` and `LIST_MAX: Final = 8`, each with a `#:` comment (R-G65, R-G64).
- `def offer_mark(keys) -> str`: 8 hex digits, `zlib.crc32` of the sorted keys joined by a comma. It tells one
  list's message from the next one's; it is no secret.
- `def by_hand(line, wanted) -> bool`: `_may_pay(line, wanted)` and the line's day is at most `HAND_DAYS` from
  `wanted.issued_on`, either way. The amount is not looked at.
- `def hand_order(lines, wanted) -> list[OpenLine]`: the lines for which `by_hand` holds, the nearest amount to
  `wanted.total` first, then the nearest day, then `key_of`.

Cases (R-G58, R-G64, R-G65):

- two exact lines and one with a tip: `candidates` returns the two exact ones, the earlier day first.
- no exact line, two with a tip on the receipt's date: both, each with its tip.
- one exact line: a list of one; none: `[]`.
- `offer_mark`: the same for the same keys in another order; another for two of three keys; 8 hex digits.
- `by_hand`: a line of half the total 31 days after is true; 32 days after is false; 31 days before is true; money
  in, an ITF line, a line answered `sale`, a line of another currency's account: false.
- `hand_order`: totals 112.80; lines of 115.80 (same day), 112.80 (20 days later) and 80.00 (same day) come out
  112.80, 115.80, 80.00.

Test: `uv run pytest -q tests/unit/test_expenses_capture_pick.py tests/integration/test_expenses_capture_open.py`

## Step 4: the opening reads several lines and a by-hand line `[worker]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `src/invoicebot/modules/expenses/capture_task.py`,
`tests/integration/test_expenses_capture_open.py`, `tests/integration/test_expenses_capture_flow.py`.

- `def candidates_of(env, row, unwritten, held) -> list[capture_pick.Pick]`: `capture_pick.candidates` over the
  lines `_usable` lets through. It replaces `pick_of`, which goes: its one caller left, `capture_task._propose`,
  takes the only one of `candidates_of`, else None (one line changes there; step 5 does the rest).
- `def hand_lines_of(env, row, unwritten, held) -> list[bank_api.OpenLine]`: `capture_pick.hand_order` over the
  `_usable` lines.
- `line_could_pay`: true when any line of `unwritten` fits `row` and its `reconcile.line_key` is not in
  `row.refused`, whoever holds it. Its docstring drops the "several fitting lines" sentence.
- `_paid_by_line`: for a row with `by_hand`, the line must still be unwritten, with no open question, and
  `capture_pick.by_hand` must hold; the money is the line's amount on the line's day with no tip. A row without
  `by_hand` is read as today.

The cases that assert a cash expense opens, or a cash button stands, with several fitting lines now expect the
receipt set waiting again, untold (`_waiting_untold`): find them with `grep -n "several\|two lines"
tests/integration/test_expenses_capture_open.py` and change only their expectation (one today:
`test_a_cash_receipt_with_two_fitting_lines_and_none_asked_opens_in_cash`).

In `test_expenses_capture_flow.py`, `test_two_lines_that_fit_leave_the_cash_button_standing` becomes
`test_two_lines_that_fit_make_the_cash_button_an_old_one`: the receipt is told GA-623 with a statement missing;
the statements arrive with two fitting lines and the task is not run again; GA-623's cash button answers the
stale screen and nothing opens. It must hold after step 5 too, so it does not read what the task says next.
For the same reason the two cases that spell out GA-615's titles compare only the last ones
(`titles[-1:] == ["Fue en efectivo"]`, `titles[-2:] == [SOLES, DOLLARS]`): step 5 puts "Elegir el pago" first
and does not run this file.

Cases (R-G62, R-G65):

- a `ready` cash row and two free exact lines: no expense; the row is `waiting`, `told` None.
- a `ready` cash row and one exact line the receipt refused: the cash expense opens.
- a `ready` row with `by_hand` and a line of 130.00 dated 10 days after a receipt of 112.80: the expense opens
  in the line's month with one payment of 130.00 on the line's day, no tip, the line linked.
- the same with a line of 80.00: the expense opens with a payment of 80.00.
- a `by_hand` row whose line was linked meanwhile, or is 40 days away: no expense; the row is `waiting`, GA-625
  to the person who tapped.
- a row without `by_hand` holding that 130.00 line: no expense, GA-625 (unchanged).

Test: `uv run pytest -q tests/integration/test_expenses_capture_open.py
tests/integration/test_expenses_capture_flow.py tests/integration/test_expenses_capture_task.py`

## Step 5: the minute task lists the lines that fit `[worker]`

Files: `src/invoicebot/modules/expenses/capture_task.py`, `tests/integration/test_expenses_capture_task.py`,
`tests/integration/test_expenses_capture_channels.py`, `tests/unit/test_text_style.py`.

- `_decide_waiting` reads `capture_open.candidates_of` once. One candidate: as today (`_propose` builds its
  `_Proposal` from that pick). More than one: `_offer_lines`, then None. None: as today.
- `_offer_lines(env, task, conn, row, person, found)`: the first `capture_pick.LIST_MAX` picks; `keys` their
  `reconcile.line_key`. When `row.told in capture_store.LISTS` and `set(row.offered) == set(keys)`, nothing.
  Else `_say` GA-637 when the picks carry a tip, else GA-636, with `count=len(found)` (every line that fits, also
  past the eight shown), saving `offered=keys`. Buttons: `line_button` for each pick, then
  `screens.button("capnone", texts[PIECES["capture_none"]],
f"{row.invoice_id}_{capture_pick.offer_mark(keys)}")`. `_WaitingValues` gets `count: int`.
- `def line_button(settings, account, row, line) -> Button` (public: the by-hand list uses it):
  `screens.button("capline", cut(f"{day:%d/%m} {names.money(amount, account.currency)}"),
f"{row.invoice_id}_{reconcile.line_key(*capture_pick.key_of(line))}", description=...)`. The description is
  `shown_date(settings, day)`, " · ", `account_title(account)`, a colon and the bank's description with each run
  of white space as one space, cut to `BUTTON_DESCRIPTION_MAX`: the description comes from a file the bank wrote.
- `NO_PAYMENT` replaces the private `_NO_PAYMENT` (the screens read it). GA-615 is sent with
  `screens.button("capmore", texts[PIECES["capture_pick"]], f"{row.invoice_id}_0")` before the cash buttons.
  GA-623 and GA-627 keep the cash buttons only. `_BEFORE_NO_STATEMENT` is not changed: after GA-646, as after
  GA-624, nothing is said while a statement is missing.

In `test_text_style.py`, `_DATA_TITLES` gets the row title as the scan prints it (`ast.unparse`, single
quotes: `"modules.expenses.capture_task: cut(f'{day:%d/%m} {names.money(amount, account.currency)}')"`, with
the variable names as built), with its reason ("a bank line's day and amount; at most 20 up to USD
999,999.99"). In `test_expenses_capture_channels.py`, the cases that
press GA-615's first button or spell out its titles press the cash button by its title and expect "Elegir el
pago" first.

Cases (R-G64, R-G61):

- two free exact lines of one day: GA-636 with `count` 2, two `capline` rows titled "29/10 S/ 112.80" (as built;
  the channel numbers the second), described with the full date, the account and the bank's description, and
  `capnone` with the mark of the two keys; the row is `waiting`, `told` GA-636, `offered` the two keys. A second
  run says nothing.
- titles: 1,115.80 and 11,115.80 in soles and 11,115.80 in dollars are whole in the title, each at most 20
  characters.
- no exact line and two with a tip on the receipt's date: GA-637.
- a third exact line arrives: the list is said again with three rows. One of the two is linked by another row:
  the receipt is asked GA-612 about the one left.
- both lines gone, statements in: GA-615 with `capmore` first, then the cash button.
- ten exact lines: eight rows; `offered` holds eight keys; `count` is 10.
- a bank description with a line break and 100 characters: one line, 72 characters at most.
- told GA-646 (after "Ninguno de esos"), statements in, the refused lines still open: GA-615, not the list. With
  a statement missing: nothing is said; once it is in, GA-615.
- every existing case passes; GA-615 now carries `capmore`.

Test: `uv run pytest -q tests/integration/test_expenses_capture_task.py
tests/integration/test_expenses_capture_channels.py tests/unit/test_text_style.py`

## Step 6: the statement's own question leaves a listed line alone `[worker]`

Files: `src/invoicebot/modules/expenses/capture_store.py`, `src/invoicebot/modules/expenses/unknown.py`,
`tests/integration/test_expenses_capture_store.py`, `tests/integration/test_expenses_unknown.py`.

- `capture_store.listed_lines(conn) -> frozenset[str]`: the `offered` keys (`CODE:YYYY-MM:NN`) of every `waiting`
  row whose `told` is in `LISTS`.
- `unknown.ask_next` picks the line to ask about among those that are neither asked nor in `listed_lines`
  (`reconcile.line_key`); its docstring says so (R-G64). The "one question is open" test before it stays on the
  unfiltered lines. `unknown.unheld` is not changed: a list can stand for a long time, so the bank screens
  (`screens_unknown`: "preguntar", `/pend`, "saltar") still reach a listed line when a person asks, and the list
  then loses it as the design note on the bank question's line says. `capture_store.held_lines` is not changed
  either: another receipt may still be asked about a listed line.

Cases (R-G64, R-G45):

- `listed_lines`: a `waiting` row told GA-636 with two offered keys gives both; the same row told GA-615 (an old
  `offered` left on it), and an `asked` row, give nothing.
- three unknown lines, two of them on a standing list: `ask_next` asks about the third; with only the two, it
  asks nothing.
- `unheld` still returns a listed line; a listed line asked from the bank screens (marked asked) is the one open
  question, so `ask_next` asks nothing more.
- the receipt is told GA-646 (or is `done`): the next `ask_next` asks about the first of the two.

Test: `uv run pytest -q tests/integration/test_expenses_capture_store.py
tests/integration/test_expenses_unknown.py`

## Step 7: the tip of an expense that already exists `[worker]`

Files: `src/invoicebot/modules/expenses/changes.py`, `src/invoicebot/modules/expenses/expenses.py`,
`src/invoicebot/modules/expenses/capture_tip.py` (new), `tests/integration/test_expenses_capture_tip.py` (new).

- `expenses.insert_tip(conn, expense_id, tip)`: the `INSERT INTO expenses_tips` that `expenses.insert` runs
  today, moved to one function both use.
- `changes.paid_over(conn, expense) -> Decimal | None`, next to `paid`: None when the expense is cancelled, has a
  tip, or has no invoice total or currency; else what `paid` gives for the invoice's currency less the total,
  None unless above zero.
- `changes.set_tip(conn, expense_id, tip, *, actor, now) -> Expense`: `_open` (locked; a cancelled one raises
  `ExpenseMoved`); raises `ExpenseMoved` unless `paid_over` of the locked expense equals `tip` (so also when it
  has a tip, or a payment was saved meanwhile); `insert_tip`; the pending rows get the new concept as
  `changes.file_invoice` does it (`_rewrite_pending_concepts` with the concept of the expense with its tip: the
  same string `file_invoice` builds with `names.concept`); `audit_change(..., "tip_set", expense.number,
{"fields": {"tip": str(tip)}})`. Rows already on the sheet are rewritten by the after-commit job (step 12).
- `capture_tip.py`, docstring "The tip offered on an expense paid above its invoice (R-G66)":
  `async def offer(task, conn, expense_id, person) -> None`: when `changes.paid_over` gives an amount,
  `task.notify` GA-643 to `person` with `number`, `kind`, `doc`, `paid`, `total`, `over` as money and the button
  `screens.button("captip", texts[PIECES["capture_is_tip"]], f"{expense_id}_{cents}")`, `cents` the amount times
  100 as an integer. Else nothing.

Cases (R-G66, R-G59):

- an expense with invoice 112.80 PEN and one payment of 115.80: `paid_over` is 3.00. Paid 112.80, paid 100.00,
  no invoice total, a tip already, cancelled, paid 115.80 in USD only: None.
- `offer` on the first: one GA-643 with `over` "S/ 3.00" and a button `captip_<id>_300`. On the others: nothing.
- `set_tip(…, 3.00)`: `expenses.get` reads the tip; `book.concept_of` ends ` [+3 DE PROPINA]`; a pending row's
  concept is rewritten; one audit row. A second `set_tip` raises `ExpenseMoved`; so does `set_tip(…, 2.00)` on a
  fresh one, and `set_tip(…, 3.00)` after a second payment of 10.00.
- after `set_tip`, `month_check`'s overpaid list no longer names the expense.

Test: `uv run pytest -q tests/integration/test_expenses_capture_tip.py`

## Step 8: the tip is offered after a by-hand opening and after "Sí, adjuntarla" `[worker]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `src/invoicebot/modules/expenses/screens_captured.py`,
`tests/integration/test_expenses_capture_open.py`, `tests/integration/test_expenses_capture_flow.py`.

- `capture_open._told`: after GA-617 or GA-618 is sent, `await capture_tip.offer(task, conn, expense.id,
_person(task, row))`, in the same transaction. An expense opened with its tip, or paid the total, gets nothing
  (`paid_over` is None).
- `screens_captured._attach_job`: after `capture_attach.attach` returned True, one transaction runs
  `capture_tip.offer(task, conn, awaited.expense_id, person)`.

Cases (R-G66):

- a `by_hand` opening with a line of 130.00 for 112.80: GA-617, then GA-643 naming 17.20, to the person who
  tapped.
- a `by_hand` opening with 80.00, an opening with a confirmed tip (GA-613's path) and an exact one: no GA-643.
- "Sí, adjuntarla" on an expense paid 115.80 for a receipt of 112.80: GA-019, then GA-643 with 3.00 to the
  person who tapped. On an expense paid nothing: no GA-643.
- an attach by the minute task alone (certain): no GA-643 (the amounts are equal).

Test: `uv run pytest -q tests/integration/test_expenses_capture_open.py
tests/integration/test_expenses_capture_flow.py`

## Step 9: a picked line in the questions that follow `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured.py`, `tests/integration/test_expenses_capture_flow.py`.

The category and name questions learn a third draft, next to the asked line's and the cash one: `{"invoice_id",
"pick": <line key text>}`, with `"hand": True` for a line picked by hand.

- Public names for what the new screens module uses: `go_on` (today `_go_on`), `wait` (`_wait`),
  `book_row_first` (`_book_row_first`), `ARG` (`_ARG`) and `waits_for(ctx, row) -> bool`: the row is `waiting` with no line and `rights.allowed(ctx.areas, "change",
person=ctx.person, created_by=row.sender)`. `_cash_stands` is `waits_for` and the currency check.
- `def pickable(env, row, unwritten, held, key, *, hand) -> bool`: the line of `key` is among
  `capture_open.candidates_of` (not `hand`) or `capture_open.hand_lines_of` (`hand`).
- `_still_asked`: a pick draft stands while `waits_for` holds and the line is still `pickable`. When the row no
  longer waits: close the focus and show the home. When it waits and the line is lost: close the focus and
  `wait(ctx, row, GA-625)`.
- `_finish(ctx, seams, row, category_id, draft)`: a pick draft saves `ready`, `line` the draft's key
  (`reconcile.parse_difference`), `by_hand=bool(draft.get("hand"))`, `person=ctx.person`, `tapped=True`. Cash and
  the asked line as today; the two callers pass the draft.

Cases (R-G64, R-G65), each starting from a draft the test opens itself with `go_on`:

- a pick draft, known vendor with a usual category: the row is `ready` with the line; the expense opens; GA-617.
- a pick draft with `hand`: the `ready` row has `by_hand`.
- new vendor: the category, then the name, then the expense.
- "Después" at the category: GA-601; the row is `waiting` with no line.
- the line is linked by another row while the category is asked: picking the category answers GA-625; no
  expense; the row is `waiting`, `told` GA-625.
- the task gives the row a line (`asked`) while the name is asked: the home screen; nothing opens.
- every existing case of the file passes.

Test: `uv run pytest -q tests/integration/test_expenses_capture_flow.py`

## Step 10: a tap on the list, and "Ninguno de esos" `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured_pick.py` (new),
`src/invoicebot/modules/expenses/handler.py`, `tests/integration/test_expenses_capture_pick_flow.py` (new).

New module, docstring "A captured receipt's payment picked from a list: the lines that fit, or any open line
(R-G64, R-G65)". `handler.py` imports it next to `screens_captured`, with the same comment.

- Screen `capline`, arg `<invoice id>_<CODE:YYYY-MM:NN>` (the bounded pattern `screens_captured.ARG`). With the
  row locked it stands when `waits_for` holds and either `row.told in capture_store.LISTS` with
  the key in `row.offered`, or `row.told == capture_task.NO_PAYMENT`. Else the stale screen.
  - The line is `pickable` as a candidate: `go_on` with the draft `{**new_draft(flow), "invoice_id", "pick"}`.
  - Told a list and the line no longer a candidate: `wait(ctx, row, GA-625)`.
  - Told GA-615 and the line is `pickable` by hand only: step 11's confirmation. Neither: the stale screen.
- Screen `capnone`, arg `<invoice id>_<mark>` (bounded: 18 digits and 8 hex digits): stands when `waits_for`
  holds, `row.told in capture_store.LISTS` and the mark is `capture_pick.offer_mark(row.offered)`. It adds every
  key of `row.offered` to `row.refused` and answers `wait(ctx, <row>, "GA-646")`.

The test file has its own small harness built from `tests/integration/test_expenses_capture_flow.py`'s
`_Company` (import it; do not copy it).

Cases (R-G64):

- two exact lines of one day, told GA-636, known vendor: a tap on the second row opens the expense with that
  line linked and the other still open; GA-617 names it. One tap, no other question.
- GA-637, a tap: the expense carries the tip; its row ends ` [+3 DE PROPINA]`.
- new vendor: category, name, expense.
- the tapped line was linked meanwhile: GA-625; the next task run asks GA-612 about the one left.
- a key that was not offered, a row told GA-615 with a key that is no open line, a row that is `asked`, `ready`
  or `done`, a `gastos` holder who is neither the sender nor an admin: the stale screen.
- "Ninguno de esos": both keys are in `refused`; the answer is GA-646; with the statements in, the next run says
  GA-615; neither line is proposed again.
- the list is said again with a third line; "Ninguno de esos" of the first message: the stale screen, nothing
  refused. The second message's refuses the three.
- an old cash button (GA-623's) while the list stands: the stale screen.

Test: `uv run pytest -q tests/integration/test_expenses_capture_pick_flow.py`

## Step 11: "Elegir el pago" `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured_pick.py`,
`tests/integration/test_expenses_capture_pick_flow.py`.

- Screen `capmore`, arg `<invoice id>_<start>` (bounded: 18 and 4 digits). Stands when `waits_for` holds and
  `row.told == capture_task.NO_PAYMENT`. First `screens_captured.book_row_first`: when the book now has a row
  that could be the payment, GA-627 is the answer, as for the cash button. Else `capture_open.hand_lines_of`,
  eight from `start` (a `start` past the end shows the first page): GA-640 with `capture_task.line_button` rows,
  `first` and `last` the receipt's date less and plus `HAND_DAYS` (`shown_date`), and the turns `page_turns`
  builds from plain `capmore` buttons titled `PIECES["more"]` (the next `start`) and `PIECES["back"]` (`start`
  0, as the purchases list does). No line at all: GA-641. Nothing is saved: `told` stays GA-615.
- `capline` on a line that is `pickable` by hand only: GA-642 with the line's `amount` (in the account's
  currency), `paid` and `account` (`account_title`), and the buttons `screens.button("caphand",
texts[PIECES["register"]], <same arg>)` and `screens.button("capmore", texts[PIECES["back"]],
f"{invoice_id}_0")`.
- Screen `caphand`, same arg: stands when `waits_for` holds, `row.told == capture_task.NO_PAYMENT` and the line
  is `pickable` by hand. `book_row_first` as on `capmore`; else `go_on` with the draft `{..., "pick": key,
"hand": True}`. Not standing: the stale screen.

Cases (R-G65):

- told GA-615; open lines of 130.00 (the receipt's day), 112.80 (20 days later) and 80.00: "Elegir el pago"
  lists 112.80, 130.00, 80.00 between the two dates.
- a tap on 112.80, 20 days later: GA-642; "Registrar" opens the expense in that line's month with a payment of
  112.80; GA-617; no GA-643.
- a tap on 130.00, "Registrar": the expense is paid 130.00; GA-617, then GA-643 naming 17.20.
- a tap on 80.00, "Registrar": the expense is paid 80.00 and shows what is left to pay; no GA-643.
- "Volver" on GA-642 shows the list again.
- ten open lines: eight rows and "Más"; the second page has two and "Volver", which shows the first page; a
  `capmore` with start 50 shows the first page.
- no open line: GA-641.
- a line the receipt refused, a line another receipt holds, a line whose unknown-line question is open, a line
  40 days away: not listed, and a `capline` or `caphand` with its key is the stale screen.
- a book row of the receipt's total typed since GA-615: "Elegir el pago" answers GA-627 with the cash button,
  `told` is GA-627; the same on "Registrar" of a GA-642 shown before the row was typed.
- a receipt of unknown currency and a dollar line of another amount: GA-642 names "USD" and the dollar account;
  "Registrar" opens the expense in dollars.
- told GA-623 or GA-627, or the row not `waiting`: `capmore` is the stale screen.
- the picked line is linked by another row before "Registrar": the stale screen; after it, during the category:
  GA-625.

Test: `uv run pytest -q tests/integration/test_expenses_capture_pick_flow.py`

## Step 12: "Es propina" `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured_tip.py` (new),
`src/invoicebot/modules/expenses/handler.py`, `tests/integration/test_expenses_capture_tip.py`.

Screen `captip`, arg `<expense id>_<cents>` (bounded: 18 and 12 digits). It stands when `door.changeable(ctx.conn,
ctx.areas, ctx.person, expense_id)` gives the expense. Then `changes.set_tip(...)` with the button's amount,
`actor=ctx.person, now=ctx.now`: it compares the amount with what is paid over once the expense is locked. Then
`ctx.after_commit(after.after_message(env, expense.id, person=ctx.person, rewrite=True))` and the answer GA-645
with `number` and `tip` as money. `ExpenseMoved`, a missing expense and an amount of 0: the stale screen. `handler.py` imports the module as it does `screens_captured`.

Cases (R-G66, R-G59):

- the expense paid 115.80 for 112.80, a tap on `captip_<id>_300`: GA-645 "S/ 3.00"; the sheet row's concept
  ends ` [+3 DE PROPINA]` after the job; the month check no longer lists it as paid over.
- a second tap: the stale screen; one tip, one audit row.
- a payment was added since, so 13.00 is over: the stale screen for the button that says 300.
- a `gastos` holder who did not create the expense and is no admin: the stale screen. The owner's tap writes it.
- a cancelled expense, an id that does not exist, `captip_1_0`: the stale screen.

Test: `uv run pytest -q tests/integration/test_expenses_capture_tip.py`

## Step 13: the worked examples, end to end `[inline: the end-to-end cases]`

Files: `tests/integration/test_expenses_capture_pick_flow.py`,
`tests/integration/test_expenses_capture_channels.py`.

Cases (the roadmap's "Done when" for phase 4):

- **Two equal payments on one day.** A factura of a known vendor arrives; the statement has two lines of its
  total on its date. The task says GA-636 with two rows; a sync run meanwhile asks about neither line. One tap
  ends with: the expense in the payment's month, that line linked, the other still open and asked by the
  unknown-line question on the next sync, the PDF in the folder, GA-617.
- **Two receipts, two equal payments.** Two facturas of the same total and day; both get GA-636. A tap on the
  first row for the first receipt; the next run opens or asks the second receipt with the line left; a tap on the
  first row of the second receipt's old list is the stale screen or GA-625, and nothing is linked twice.
- **Another day.** GA-615, "Elegir el pago", a line of the total 20 days later, "Registrar": the expense, GA-617.
- **A bigger tip.** GA-615, "Elegir el pago", a line 20% above the total on the receipt's date, "Registrar",
  then "Es propina": the book row ends with the tip and the expense is not paid over.
- **Channels.** GA-636 with eight rows and "Ninguno de esos", GA-640's middle page with eight rows, "Más" and
  "Volver" (ten rows, WhatsApp's most), GA-615 with "Elegir el pago" and two cash buttons (three, WhatsApp's most
  for plain buttons), and GA-643 are sent on Telegram and on WhatsApp with every title, id and description
  within the channel's limits; two equal rows arrive numbered.

Test: `uv run pytest -q tests/integration/test_expenses_capture_pick_flow.py
tests/integration/test_expenses_capture_channels.py`

## Step 14: the platform map and the roadmaps `[inline: doc wording]`

Files: `docs/platform-map.md`, `docs/plan-erp-capture-gastos.md`, `docs/plan-erp.md`.

The map's captured-receipts flow gains the list (R-G64), "Elegir el pago" (R-G65) and the tip afterwards
(R-G66), and names `screens_captured_pick.py`, `screens_captured_tip.py` and `capture_tip.py`. The roadmap marks
phase 4 built, records the ten questions under "Questions the owner answered" as "the owner asked for the
recommended answer", and carries to phase 5 what is left: the `/gastos` race of phase 2; the tip button for an
invoice filed by the daily search or by hand; a payment the bank question is asking about, which "Elegir el
pago" does not list; "Elegir el pago" on GA-627; and a list whose sender lost `gastos`.

Test: `npx prettier --check docs/platform-map.md docs/plan-erp-capture-gastos.md docs/plan-erp.md`

## After merge (host steps)

The session operator does these, with the owner's GO. Phase 2's and phase 3's host steps come first if they are
still open.

1. Deploy with `deploy/deploy-live.sh`. `0092` only adds two columns with defaults, so the previous image reads
   and writes the table if the deploy rolls back; a receipt picked by hand and not yet opened is then set waiting
   again (GA-625) and is picked again after the new image is back.
2. Check the journal for one run of the `capture` task with no warning, then open `/gastos`.
3. When a receipt next has two bank lines that fit, expect GA-636 and, after one tap, GA-617. There is no way to
   stage this on the live book without two real payments: the test suite's worked example stands in until then.
4. The owner sends a receipt paid on another day or with a bigger tip. Expect GA-615 with "Elegir el pago", the
   list, GA-642, GA-617 and, for the tip, GA-643 and GA-645.

## Changed by the finish review

Full tier, `py-code-reviewer` and `py-security-auditor` on the whole diff: no Critical, 1 High, 2 Medium. One fix
round, decision E-D858; each fix is on the side of one question more.

- Fixed (High): under GA-615 a row whose line would fit with a tip opened the expense with that tip, though
  GA-640 never says the difference becomes one. Only a line of the exact total goes straight on; any other is
  confirmed with GA-642 and opens by hand with no tip, and GA-643 offers it (`_picked_open_line`).
- Fixed (Medium): a line named by hand stood after the receipt was told something else. A by-hand draft now ends
  with the home once GA-615 is no longer the last text told: a list said since (GA-636), or a book row named since
  (GA-627) (`screens_captured.may_choose`).
- Decided (the auditor's Medium, question 11 in the roadmap): "Elegir el pago" lists every open line of the bank,
  which until now only an admin saw (R-G44). It is an admin's alone. A sender who holds only `gastos` is told
  GA-647, GA-615 without the button and its sentence, and keeps the list of the lines that fit the receipt and the
  cash button. The three taps check the area too. The owner may overrule it.
- Fixed (Low): GA-643 follows only an opening by hand, as R-G66 says, not every opening.
- Fixed (Low): a row of the exact total under GA-615 looks at the book first, as "Elegir el pago" and "Registrar"
  do.
- Fixed (Nit): GA-625 has one home, `capture_store.TAKEN`.
- Tests added for each fix; each fails on the code before it.
- From the re-review (Opus, medium; no Critical or High): a row of the exact total picked under GA-615 ends as
  a by-hand pick does once the receipt is told something else; a test for an admin who is not the owner; R-G62
  names GA-647; question 11 says what admins-only costs.
- From the confirmation of that fix (Opus, medium; 1 Low): a pick under GA-615 is marked in its draft
  (`"chosen"`), so a list said since (GA-636) ends it too; until then only a book row named since did. A list's
  own pick stands while its line still fits.
- Left as it is, both accepted by E-D856 or too narrow to build for: the opening of a by-hand pick does not look
  at the book again; and after a rollback to the previous image and back, a row made `ready` again by the old
  image can still read `by_hand` as true, so a confirmed tip is offered with GA-643, not written (no wrong link).
