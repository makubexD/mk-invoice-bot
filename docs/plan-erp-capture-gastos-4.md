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
  only while `told` is GA-636 or GA-637.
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
- **The tip afterwards is one button on a text.** After a by-hand opening, and after "Sí, adjuntarla", when the
  expense has no tip and is paid above its invoice's total in the invoice's currency, the person who tapped gets
  GA-643 with "Es propina". The tap writes the tip (`expenses_tips`), the rows are rewritten with
  ` [+{tip} DE PROPINA]` (R-G59) and the expense no longer shows as paid over. The button holds nothing: the tap
  is read against the expense as it is now. There is no percent limit: `expenses.tip_limit_percent` limits what
  the bot proposes, and this is a person's answer about an amount the text names.
- **Previous image.** `0092` adds two columns with defaults, so the previous image reads and writes the table. It
  does not know `by_hand`: a `ready` row picked by hand is set waiting again with GA-625, and the person picks
  again after the new image is back.
- **Still left out.** An expense written with `/gastos` for the same payment during an opening's Drive call is
  not seen (phase 2's note). The tip button is not offered when the daily search (GA-020) or a person by hand
  files the invoice: only the capture flow offers it. The minute task's cost is not changed here: the list reads
  what the proposal already read, and `_decide_each` already logs a decide phase over 5 seconds.

## Texts (proposals, built as written; the owner may overrule any)

| Id     | Text                                                                                                                                                                                                                       | Buttons                    |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------- |
| GA-615 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. No encuentro en el banco un pago que coincida. Si aparece, la registro. Si se pagó con otro monto o en otro día, elige el pago. Si fue en efectivo, toca el botón. | GA-639, cash               |
| GA-636 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. En el banco hay {count} pagos que coinciden. Toca el que la pagó.                                                                                                  | one row a line, GA-638     |
| GA-637 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. En el banco hay {count} pagos de ese día por un poco más. Toca el que la pagó: la diferencia queda como propina.                                                   | one row a line, GA-638     |
| GA-638 | Ninguno de esos                                                                                                                                                                                                            | (button title)             |
| GA-639 | Elegir el pago                                                                                                                                                                                                             | (button title)             |
| GA-640 | Pagos del banco sin registrar entre el {first} y el {last}. Toca el que pagó la {kind} {doc} ({total}).                                                                                                                    | one row a line, more, back |
| GA-641 | No hay pagos del banco sin registrar entre el {first} y el {last}.                                                                                                                                                         |                            |
| GA-642 | La {kind} {doc} es de {total}, del {date}. El pago que elegiste es de {amount}, del {paid}, en {account}. No coinciden. ¿La registro con ese pago?                                                                         | "Registrar" (GA-124), back |
| GA-643 | El gasto {number} tiene pagado {paid} y su {kind} {doc} es de {total}. Si los {over} de más son propina, toca el botón.                                                                                                    | GA-644                     |
| GA-644 | Es propina                                                                                                                                                                                                                 | (button title)             |
| GA-645 | Listo: el gasto {number} queda con {tip} de propina.                                                                                                                                                                       |                            |
| GA-646 | Entendido: ninguno de esos pagos es de la {kind} {doc}. Si aparece otro que coincida, te pregunto.                                                                                                                         |                            |

GA-615 is reworded; the rest are new. A line's row is titled `{day} {amount}` ("29/10 S/ 115.80", cut to 20
characters) and described `{account}: {bank description}` (cut to 72). GA-612, GA-613, GA-617, GA-618, GA-624 and
GA-625 are used as they are.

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
   "Ninguno de esos" leads to GA-615 and its cash button.

## Step 1: the rules and the texts `[inline: spec wording and user-facing copy]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`,
`tests/unit/test_expenses_texts.py`, `tests/unit/test_text_style.py`,
`tests/integration/test_expenses_capture_task.py`.

In the spec:

- The section's opening lines: phase 4 adds R-G64 to R-G66.
- R-G58, last two sentences: with more than one such line the person picks (R-G64).
- R-G61: GA-615 is said when no line fits; it carries "Elegir el pago" (R-G65) before the cash button. GA-615
  also follows GA-646.
- R-G62: drop "With several lines that fit and none in a question, GA-615 stands and so does its button". A cash
  button answers as an old one while any line the receipt did not refuse fits it.
- New R-G64 (several lines): GA-636, or GA-637 when the lines carry a tip, once, with a row for each of up to 8
  lines and "Ninguno de esos" (GA-638); said again when the lines that fit are no longer the ones shown; no
  question slot; who may tap (the sender while they hold `gastos`, or an admin); a row's tap goes on as
  "Registrar" does; a line no longer free answers GA-625; "Ninguno de esos" refuses the lines shown and answers
  GA-646.
- New R-G65 (another payment): "Elegir el pago" (GA-639) on GA-615; GA-640 lists the lines (design note 5), GA-641
  with none; a line that fits goes on, another is confirmed with GA-642; the expense opens with the line's amount
  on the line's day, no tip; a payment below the total leaves the expense paid in part.
- New R-G66 (the tip afterwards): when GA-643 is sent, to whom, what "Es propina" (GA-644) writes, GA-645; the
  tap stands only while the expense has no tip, the same amount is still paid over and the person may change the
  expense (R-G23).
- R-G63: "an expense paid above the total shows the difference as paid over, and no tip is written" gains "until
  the person says it is a tip (R-G66)".
- Decisions E-D855 (the list is a waiting text; what was offered is kept), E-D856 (by hand: 31 days, any amount,
  confirmed, refused lines left out, only on GA-615), E-D857 (the tip afterwards: a person's word, no percent
  limit, capture flow only).
- Section 4: GA-615 reworded and GA-636 to GA-646. The tables' row of `expenses_captured`: `offered`, `by_hand`.

In the catalog: the same texts; `PIECES` gets `capture_none` (GA-638), `capture_pick` (GA-639) and `capture_is_tip`
(GA-644), kind `LABEL`. Samples for `count`, `first`, `last`, `over` and `tip` where the catalog needs them. In
`test_expenses_texts.py`, `CAPTURE_IDS` runs to 646. In `test_text_style.py`, the three titles join
`_RUN_TIME_IDS` if that test asks for them (it did for the cash button).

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
follow it. The class docstring says `offered` holds the `reconcile.line_key` of the lines GA-636 or GA-637
showed and is read only while `told` is one of them, and `by_hand` is a person's word that the line paid it
although it does not fit (R-G65). New constant `LISTS: Final = frozenset({"GA-636", "GA-637"})`, next to
`IN_BOOK`.

Cases (R-G64, R-G65):

- `offered=("BCP:2026-10:14", "BCP:2026-10:15")` reads back the same; a row saved without it reads back `()`.
- a `ready` row saved with `by_hand=True` and a line reads back with `by_hand` true.
- a `waiting` row and an `asked` row saved with `by_hand=True` read back with it false.
- the schema test finds both columns not null with their defaults.

Test: `uv run pytest -q tests/integration/test_expenses_capture_store.py tests/integration/test_expenses_schema.py`

## Step 3: the lines that fit, and the lines a person may pick `[worker]`

Files: `src/invoicebot/modules/expenses/capture_pick.py`, `tests/unit/test_expenses_capture_pick.py`.

Pure functions, no database:

- `def candidates(wanted, lines, limit_percent) -> list[Pick]`: every line that pays `wanted` exactly, or, when
  none does, every line that pays it with a tip; ordered by day, then `key_of`. `pick_payment` becomes "the only
  one of `candidates`, else None" and keeps its signature and its tests.
- `HAND_DAYS: Final = 31` and `LIST_MAX: Final = 8`, each with a `#:` comment (R-G65, R-G64).
- `def by_hand(line, wanted) -> bool`: `_may_pay(line, wanted)` and the line's day is at most `HAND_DAYS` from
  `wanted.issued_on`, either way. The amount is not looked at.
- `def hand_order(lines, wanted) -> list[OpenLine]`: the lines for which `by_hand` holds, the nearest amount to
  `wanted.total` first, then the nearest day, then `key_of`.

Cases (R-G58, R-G64, R-G65):

- two exact lines and one with a tip: `candidates` returns the two exact ones, the earlier day first.
- no exact line, two with a tip on the receipt's date: both, each with its tip.
- one exact line: a list of one, and `pick_payment` returns it; none: `[]` and None.
- `by_hand`: a line of half the total 31 days after is true; 32 days after is false; 31 days before is true; money
  in, an ITF line, a line answered `sale`, a line of another currency's account: false.
- `hand_order`: totals 112.80; lines of 115.80 (same day), 112.80 (20 days later) and 80.00 (same day) come out
  112.80, 115.80, 80.00.

Test: `uv run pytest -q tests/unit/test_expenses_capture_pick.py`

## Step 4: the opening reads several lines and a by-hand line `[worker]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `tests/integration/test_expenses_capture_open.py`.

- `def candidates_of(env, row, unwritten, held) -> list[capture_pick.Pick]`: `capture_pick.candidates` over the
  lines `_usable` lets through. `pick_of` is the only one of it, else None.
- `def hand_lines_of(env, row, unwritten, held) -> list[bank_api.OpenLine]`: `capture_pick.hand_order` over the
  `_usable` lines.
- `line_could_pay`: true when any line of `unwritten` fits `row` and its `reconcile.line_key` is not in
  `row.refused`, whoever holds it. Its docstring drops the "several fitting lines" sentence.
- `_paid_by_line`: for a row with `by_hand`, the line must still be unwritten, with no open question, and
  `capture_pick.by_hand` must hold; the money is the line's amount on the line's day with no tip. A row without
  `by_hand` is read as today.

The cases that assert a cash expense opens, or a cash button stands, with several fitting lines now expect the
receipt set waiting again, untold (`_waiting_untold`): find them with `grep -n "several\|two lines"
tests/integration/test_expenses_capture_open.py` and change only their expectation.

Cases (R-G62, R-G65):

- a `ready` cash row and two free exact lines: no expense; the row is `waiting`, `told` None.
- a `ready` cash row and one exact line the receipt refused: the cash expense opens.
- a `ready` row with `by_hand` and a line of 130.00 dated 10 days after a receipt of 112.80: the expense opens
  in the line's month with one payment of 130.00 on the line's day, no tip, the line linked.
- the same with a line of 80.00: the expense opens with a payment of 80.00.
- a `by_hand` row whose line was linked meanwhile, or is 40 days away: no expense; the row is `waiting`, GA-625
  to the person who tapped.
- a row without `by_hand` holding that 130.00 line: no expense, GA-625 (unchanged).

Test: `uv run pytest -q tests/integration/test_expenses_capture_open.py`

## Step 5: the minute task lists the lines that fit `[worker]`

Files: `src/invoicebot/modules/expenses/capture_task.py`, `tests/integration/test_expenses_capture_task.py`.

- `_decide_waiting` reads `capture_open.candidates_of` once. One candidate: as today (`_propose` builds its
  `_Proposal` from that pick). More than one: `_offer_lines`, then None. None: as today.
- `_offer_lines(env, task, conn, row, person, found)`: the first `capture_pick.LIST_MAX` picks; `keys` their
  `reconcile.line_key`. When `row.told in capture_store.LISTS` and `set(row.offered) == set(keys)`, nothing.
  Else `_say` GA-637 when the picks carry a tip, else GA-636, with `count=len(keys)`, saving `offered=keys`.
  Buttons: `line_button` for each pick, then `screens.button("capnone", texts[PIECES["capture_none"]],
row.invoice_id)`. `_WaitingValues` gets `count: int`.
- `def line_button(task_texts, settings, account, row, line) -> Button` (public: the by-hand list uses it):
  `screens.button("capline", cut(f"{shown_date(settings, day)} {names.money(amount, account.currency)}"),
f"{row.invoice_id}_{reconcile.line_key(*capture_pick.key_of(line))}", description=...)`. The description is
  `account_title(account)`, a colon and the bank's description with each run of white space as one space, cut to
  `BUTTON_DESCRIPTION_MAX`: the description comes from a file the bank wrote.
- `NO_PAYMENT` replaces the private `_NO_PAYMENT` (the screens read it). GA-615 is sent with
  `screens.button("capmore", texts[PIECES["capture_pick"]], f"{row.invoice_id}_0")` before the cash buttons.
  GA-623 and GA-627 keep the cash buttons only.

Cases (R-G64, R-G61):

- two free exact lines: GA-636 with `count` 2, two `capline` rows titled with day and amount, described with the
  account and the bank's description, and `capnone`; the row is `waiting`, `told` GA-636, `offered` the two keys.
  A second run says nothing.
- no exact line and two with a tip on the receipt's date: GA-637.
- a third exact line arrives: the list is said again with three rows. One of the two is linked by another row:
  the receipt is asked GA-612 about the one left.
- both lines gone, statements in: GA-615 with `capmore` first, then the cash button.
- ten exact lines: eight rows; `offered` holds eight keys.
- a bank description with a line break and 100 characters: one line, 72 characters at most.
- told GA-646 (after "Ninguno de esos"), statements in, the refused lines still open: GA-615, not the list.
- every existing case passes; GA-615 now carries `capmore`.

Test: `uv run pytest -q tests/integration/test_expenses_capture_task.py`

## Step 6: the tip of an expense that already exists `[worker]`

Files: `src/invoicebot/modules/expenses/changes.py`, `src/invoicebot/modules/expenses/expenses.py`,
`src/invoicebot/modules/expenses/capture_tip.py` (new), `tests/integration/test_expenses_capture_tip.py` (new).

- `expenses.insert_tip(conn, expense_id, tip)`: the `INSERT INTO expenses_tips` that `expenses.insert` runs
  today, moved to one function both use.
- `changes.set_tip(conn, expense_id, tip, *, actor, now) -> Expense`: `_open` (locked; a cancelled one raises
  `ExpenseMoved`); raises `ExpenseMoved` when the expense has a tip; `insert_tip`; the pending rows get the
  new concept as `changes.file_invoice` does it (`_rewrite_pending_concepts` with `book.concept_of` of the
  expense with its tip); `audit_change(..., "tip_set", expense.number, {"fields": {"tip": str(tip)}})`.
- `capture_tip.py`, docstring "The tip offered on an expense paid above its invoice (R-G66)":
  - `async def over(conn, expense) -> Decimal | None`: None when the expense is cancelled, has a tip, or has no
    invoice total or currency; else what `changes.paid` gives for the invoice's currency less the total, None
    unless above zero.
  - `async def offer(task, conn, expense_id, person) -> None`: when `over` gives an amount, `task.notify` GA-643
    to `person` with `number`, `kind`, `doc`, `paid`, `total`, `over` as money and the button
    `screens.button("captip", texts[PIECES["capture_is_tip"]], f"{expense_id}_{cents}")`, `cents` the amount
    times 100 as an integer. Else nothing.

Cases (R-G66, R-G59):

- an expense with invoice 112.80 PEN and one payment of 115.80: `over` is 3.00. Paid 112.80, paid 100.00, no
  invoice total, a tip already, cancelled, paid 115.80 in USD only: None.
- `offer` on the first: one GA-643 with `over` "S/ 3.00" and a button `captip_<id>_300`. On the others: nothing.
- `set_tip(…, 3.00)`: `expenses.get` reads the tip; `book.concept_of` ends ` [+3 DE PROPINA]`; a pending row's
  concept is rewritten; one audit row. A second `set_tip` raises `ExpenseMoved`.
- after `set_tip`, `month_check`'s overpaid list no longer names the expense.

Test: `uv run pytest -q tests/integration/test_expenses_capture_tip.py`

## Step 7: the tip is offered after a by-hand opening and after "Sí, adjuntarla" `[worker]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `src/invoicebot/modules/expenses/screens_captured.py`,
`tests/integration/test_expenses_capture_open.py`, `tests/integration/test_expenses_capture_flow.py`.

- `capture_open._told`: after GA-617 or GA-618 is sent, `await capture_tip.offer(task, conn, expense.id,
_person(task, row))`, in the same transaction. An expense opened with its tip, or paid the total, gets nothing
  (`over` is None).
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

## Step 8: a picked line in the questions that follow `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured.py`, `tests/integration/test_expenses_capture_flow.py`.

The category and name questions learn a third draft, next to the asked line's and the cash one: `{"invoice_id",
"pick": <line key text>}`, with `"hand": True` for a line picked by hand.

- Public names for what the new screens module uses: `go_on` (today `_go_on`), `wait` (`_wait`) and
  `waits_for(ctx, row) -> bool`: the row is `waiting` with no line and `rights.allowed(ctx.areas, "change",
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

## Step 9: a tap on the list, and "Ninguno de esos" `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured_pick.py` (new),
`src/invoicebot/modules/expenses/handler.py`, `tests/integration/test_expenses_capture_pick_flow.py` (new).

New module, docstring "A captured receipt's payment picked from a list: the lines that fit, or any open line
(R-G64, R-G65)". `handler.py` imports it next to `screens_captured`, with the same comment.

- Screen `capline`, arg `<invoice id>_<CODE:YYYY-MM:NN>` (the bounded pattern `_ARG` of `screens_captured`, made
  public). With the row locked it stands when `waits_for` holds and either `row.told in capture_store.LISTS` with
  the key in `row.offered`, or `row.told == capture_task.NO_PAYMENT`. Else the stale screen.
  - The line is `pickable` as a candidate: `go_on` with the draft `{**new_draft(flow), "invoice_id", "pick"}`.
  - Told a list and the line no longer a candidate: `wait(ctx, row, GA-625)`.
  - Told GA-615 and the line is `pickable` by hand only: step 10's confirmation. Neither: the stale screen.
- Screen `capnone`, arg `<invoice id>` (bounded): stands when `waits_for` holds and `row.told in
capture_store.LISTS`. It adds every key of `row.offered` to `row.refused` and answers `wait(ctx, <row>,
"GA-646")`.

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
- an old cash button (GA-623's) while the list stands: the stale screen.

Test: `uv run pytest -q tests/integration/test_expenses_capture_pick_flow.py`

## Step 10: "Elegir el pago" `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured_pick.py`,
`tests/integration/test_expenses_capture_pick_flow.py`.

- Screen `capmore`, arg `<invoice id>_<start>` (bounded: 18 and 4 digits). Stands when `waits_for` holds and
  `row.told == capture_task.NO_PAYMENT`. `capture_open.hand_lines_of`, eight from `start`: GA-640 with
  `capture_task.line_button` rows, `first` and `last` the receipt's date less and plus `HAND_DAYS`
  (`shown_date`), and the turns `page_turns` builds from plain `capmore` buttons titled `PIECES["more"]` and
  `PIECES["back"]`. No line at all: GA-641. Nothing is saved: `told` stays GA-615.
- `capline` on a line that is `pickable` by hand only: GA-642 with the line's `amount`, `paid` and `account`
  (`account_title`), and the buttons `screens.button("caphand", texts[PIECES["register"]], <same arg>)` and
  `screens.button("capmore", texts[PIECES["back"]], f"{invoice_id}_0")`.
- Screen `caphand`, same arg: stands when `waits_for` holds, `row.told == capture_task.NO_PAYMENT` and the line
  is `pickable` by hand. `go_on` with the draft `{..., "pick": key, "hand": True}`. Else the stale screen.

Cases (R-G65):

- told GA-615; open lines of 130.00 (the receipt's day), 112.80 (20 days later) and 80.00: "Elegir el pago"
  lists 112.80, 130.00, 80.00 between the two dates.
- a tap on 112.80, 20 days later: GA-642; "Registrar" opens the expense in that line's month with a payment of
  112.80; GA-617; no GA-643.
- a tap on 130.00, "Registrar": the expense is paid 130.00; GA-617, then GA-643 naming 17.20.
- a tap on 80.00, "Registrar": the expense is paid 80.00 and shows what is left to pay; no GA-643.
- "Volver" on GA-642 shows the list again.
- ten open lines: eight rows and "Más"; the second page has two and "Volver".
- no open line: GA-641.
- a line the receipt refused, a line another receipt holds, a line 40 days away: not listed, and a `capline` or
  `caphand` with its key is the stale screen.
- told GA-623 or GA-627, or the row not `waiting`: `capmore` is the stale screen.
- the picked line is linked by another row before "Registrar": the stale screen; after it, during the category:
  GA-625.

Test: `uv run pytest -q tests/integration/test_expenses_capture_pick_flow.py`

## Step 11: "Es propina" `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured_tip.py` (new),
`src/invoicebot/modules/expenses/handler.py`, `tests/integration/test_expenses_capture_tip.py`.

Screen `captip`, arg `<expense id>_<cents>` (bounded: 18 and 12 digits). It stands when `door.changeable(ctx.conn,
ctx.areas, ctx.person, expense_id)` gives the expense and `capture_tip.over` equals the button's amount. Then
`changes.set_tip(..., actor=ctx.person, now=ctx.now)`, `ctx.after_commit(after.after_message(env, expense.id,
person=ctx.person, rewrite=True))` and the answer GA-645 with `number` and `tip` as money. `ExpenseMoved` and
anything else: the stale screen. `handler.py` imports the module as it does `screens_captured`.

Cases (R-G66, R-G59):

- the expense paid 115.80 for 112.80, a tap on `captip_<id>_300`: GA-645 "S/ 3.00"; the sheet row's concept
  ends ` [+3 DE PROPINA]` after the job; the month check no longer lists it as paid over.
- a second tap: the stale screen; one tip, one audit row.
- a payment was added since, so 13.00 is over: the stale screen for the button that says 300.
- a `gastos` holder who did not create the expense and is no admin: the stale screen. The owner's tap writes it.
- a cancelled expense, an id that does not exist, `captip_1_0`: the stale screen.

Test: `uv run pytest -q tests/integration/test_expenses_capture_tip.py`

## Step 12: the worked examples, end to end `[inline: the end-to-end cases]`

Files: `tests/integration/test_expenses_capture_pick_flow.py`,
`tests/integration/test_expenses_capture_channels.py`.

Cases (the roadmap's "Done when" for phase 4):

- **Two equal payments on one day.** A factura of a known vendor arrives; the statement has two lines of its
  total on its date. The task says GA-636 with two rows. One tap ends with: the expense in the payment's month,
  that line linked, the other still open and still asked by the unknown-line question, the PDF in the folder,
  GA-617.
- **Two receipts, two equal payments.** Two facturas of the same total and day; both get GA-636. A tap on the
  first row for the first receipt; the next run opens or asks the second receipt with the line left; a tap on the
  first row of the second receipt's old list is the stale screen or GA-625, and nothing is linked twice.
- **Another day.** GA-615, "Elegir el pago", a line of the total 20 days later, "Registrar": the expense, GA-617.
- **A bigger tip.** GA-615, "Elegir el pago", a line 20% above the total on the receipt's date, "Registrar",
  then "Es propina": the book row ends with the tip and the expense is not paid over.
- **Channels.** GA-636 with eight rows and "Ninguno de esos", GA-640 with eight rows and "Más", GA-615 with
  "Elegir el pago" and two cash buttons, and GA-643 are sent on Telegram and on WhatsApp with every title, id
  and description within the channel's limits.

Test: `uv run pytest -q tests/integration/test_expenses_capture_pick_flow.py
tests/integration/test_expenses_capture_channels.py`

## Step 13: the platform map and the roadmaps `[inline: doc wording]`

Files: `docs/platform-map.md`, `docs/plan-erp-capture-gastos.md`, `docs/plan-erp.md`.

The map's captured-receipts flow gains the list (R-G64), "Elegir el pago" (R-G65) and the tip afterwards
(R-G66), and names `screens_captured_pick.py`, `screens_captured_tip.py` and `capture_tip.py`. The roadmap marks
phase 4 built, records the eight questions under "Questions the owner answered" as "the owner asked for the
recommended answer", and carries to phase 5 what is left: the `/gastos` race of phase 2, and the tip button for
an invoice filed by the daily search or by hand.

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
