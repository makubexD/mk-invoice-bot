# A captured company receipt opens its expense, phase 5: a payment in the other currency

Roadmap: `docs/plan-erp-capture-gastos.md`. Needs phase 4 (`docs/plan-erp-capture-gastos-4.md`) merged. After this
phase a receipt in dollars that was paid from a soles account, or the reverse, reaches Gastos without `/gastos`:
the person picks the payment from the open lines of the other currency, or says the receipt is the invoice of an
expense that was already paid in the other currency. The expense keeps the invoice in its own currency and the
payment in the account's, and every text and the card show both amounts.

## Design notes

- **Another currency is a person's word.** A line of a soles account cannot be compared with a total in dollars:
  the bank's own rate is not SUNAT's, and the SUNAT port gives today's rate only (R-Q15), not the payment day's.
  So the bot never proposes such a line and never opens such an expense alone (E-D847: one question too many is
  cheap, a wrong link is not). R-G58 and R-G60 stay as they are: they look only at the accounts of the receipt's
  currency.
- **The door is one row, "Pagos en otra moneda" (GA-648).** It is on the first page of "Elegir el pago" (GA-640)
  and on GA-641, when the receipt's currency is known and an active account has another one. GA-640's first page
  has no "Volver", so the row fits WhatsApp's ten (eight lines, "Más" and it); later pages are full and do not
  carry it. GA-615's own text and buttons are not changed, and GA-623 and GA-627 lead to none of this, as in
  phase 4. Who may use it is who may use "Elegir el pago": a person who holds `admin` (E-D858).
- **The list (GA-649) is ordered by day.** It shows the open lines of money out of the accounts of another
  currency that R-G65 would list but for their currency: no receipt holds them, not refused, no open unknown-line
  question, up to `capture_pick.HAND_DAYS` (31) days from the receipt's date. The nearest day comes first, the
  earlier of two equally near days before the later, because amounts in two currencies say nothing about
  nearness. Eight to a page, "Más", and "Volver": to "Elegir el pago" from the first page, to the first page from
  the others. With none, GA-650 and "Volver".
- **Every pick is confirmed (GA-651).** The text names the receipt's total and date, the line's amount, date and
  account, and the rate the two amounts imply, as soles for one dollar with three decimals. A wrong line shows as
  an absurd rate. There is no rate limit in code: the person reads it. "Registrar" goes on as GA-642's does: the
  book is looked at first (`screens_captured.book_row_first`), then the category and a new vendor's name.
- **The rows and the buttons have their own screens.** A row of GA-649 is `capxline` and GA-651's "Registrar" is
  `capcross`, so `capline` and `caphand` keep taking only lines of the receipt's own accounts. The draft carries
  `"other": True` beside `"chosen"` and `"hand"`; `screens_captured.pickable` takes `how` ("fits", "hand" or
  "other") where it took `hand`.
- **No new column.** The ready row is a by-hand row (`by_hand`, phase 4). At the opening a by-hand line may be of
  an account of the receipt's currency or of another one. The previous image does not accept the second: a ready
  row picked across currencies is set waiting again with GA-625 and is picked again once the new image is back.
- **The expense keeps both currencies.** `capture_open._create` saved the receipt with the account's currency,
  which is right only when the receipt's own is unknown. Now the receipt keeps its own when it has one, so the
  invoice is filed with its total in its own currency while the payment and the book row are the line's, in the
  line's currency. The card already shows such an expense as "pagado S/ 375.00" beside "F001-25 · USD 100.00"
  (`screens_card._state`), and the month check never counts it as paid over.
- **GA-652 in place of GA-617.** When the payment's currency is not the invoice's, the closing text also names the
  invoice's total. Without the PDF GA-618 is said as it is: no invoice was filed, so there is no total to show.
- **No tip across currencies.** `changes.paid_over` compares only payments in the invoice's currency, so GA-643
  is not offered after such an opening. What was paid above the invoice cannot be known without a rate.
- **The expense that already waits (R-G57, R-G63).** Today an expense of the vendor that waits for its invoice
  holds a receipt back when it has no payment, or payments in the receipt's currency of about its total. An
  expense paid only in another currency (the transfer was registered with `/gastos` before the invoice came) is
  not seen, and the receipt is told GA-615 although its payment is in Gastos. Now such an expense holds the
  receipt too, when one of its payments is at most `capture_pick.HAND_DAYS` (31) days from the receipt's date (the
  reach a pick by hand has) and no other receipt's row holds the expense (an expense that another receipt opened
  without its PDF, GA-618, waits for that receipt's invoice, not for this one). It is never filed alone
  (`invoices.certain` needs the exact total in the invoice's currency): GA-631 asks, naming the receipt's total
  and what the expense has paid, and "Sí, adjuntarla" files it. An expense that matches by today's rules is taken
  before one that matches only this way.
- **What that hold costs.** The match looks at no amount, so it asks more than today's does. A vendor with several
  such expenses gets one GA-631 for each, the oldest first, until one is taken or all are refused. A receipt
  whose exact payment is in its own currency's statement, and that would have opened with no question, is asked
  GA-631 first. A receipt without Gastos's copy of the PDF is told GA-616, which has no "No, es otro gasto": it
  waits until that expense gets its invoice, as a receipt held by today's rules does. The 31 days keep an old
  forgotten expense from doing any of this to every later receipt of its vendor.
- **`awaiting_invoice` takes the receipt.** The window needs the receipt's date and the exclusion its invoice id,
  and the function is at the lint's six arguments. Its three callers all pass the same four values of the
  receipt's row, so it takes the row (step 4, no change in behavior) before the new way to match is added.
- **Still left out.** A row typed by hand in the other currency that cites the receipt's number is not taken as
  "already in Gastos": the amount cannot be compared, and a number alone may be another vendor's. Its bank line
  is not listed either (the row accounts for it), so the receipt stays at GA-615 until phase 6's button drops it.
  A receipt whose own currency's statement is not in yet cannot reach the other currency's lines before GA-615 is
  said. While the bank's unknown-line question is open about the very line that paid, that line is not in GA-649
  (R-G65's limit, more likely to show here because the bot never holds such a line itself); it is listed once the
  question is answered "gasto" or "después". The container cost of such an expense is not looked at. Everything phase 4 left (roadmap, "For phase
  5's plan") stays as it is and is carried to phase 6.

## Texts (proposals, built as written; the owner may overrule any)

| Id     | Text                                                                                                                                                                                     | Buttons                    |
| ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------- |
| GA-648 | Pagos en otra moneda                                                                                                                                                                     | (button title)             |
| GA-649 | Pagos del banco sin registrar en otra moneda, entre el {first} y el {last}. Toca el que pagó la {kind} {doc} ({total}).                                                                  | one row a line, more, back |
| GA-650 | En los estados de cuenta que tengo no hay pagos sin registrar en otra moneda entre el {first} y el {last}.                                                                               | back                       |
| GA-651 | La {kind} {doc} es de {total}, del {date}. El pago que elegiste es de {amount}, del {paid}, en {account}: otra moneda, a un cambio de {rate} soles por dólar. ¿La registro con ese pago? | "Registrar" (GA-124), back |
| GA-652 | Registré la {kind} {doc} de {vendor}, de {total}, en {path}. Pago: {account} el {paid}: {amount}. Fila {row} del libro: {concept}. Carpeta: {folder_url} Libro: {book_url}               |                            |

GA-648 is 20 characters, the most a button title holds. GA-640, GA-641, GA-631 and GA-618 are used as they are;
GA-640's first page and GA-641 gain the GA-648 row.

## Questions for the owner (the plan builds the defaults)

The owner asked on 2026-12-25 for the recommended answer to be taken for a plan's questions. Each default below is
built; the last step records them in the roadmap, and the final message lists them so one can be overruled.

1. **The bot never proposes a payment in another currency.** It has no rate for the payment's day, and the bank's
   rate is not SUNAT's. The person picks it. Default: yes.
2. **Where the door is.** A row "Pagos en otra moneda" on the first page of "Elegir el pago" and on GA-641; GA-615
   is not reworded. Default: yes.
3. **The order of that list.** The nearest day first, up to 31 days before or after the receipt. Default: yes.
4. **Every pick is confirmed** with a text that names both amounts and the rate they imply (GA-651). No limit on
   the rate: the person reads it. Default: yes.
5. **The book row is the payment**, in its own currency's column, with the usual concept. The invoice's amount in
   the other currency is not written in the book; the card and the closing text show it. Default: yes, as an
   expense written with `/gastos` does today.
6. **No tip across currencies.** "Es propina" is not offered: what was paid above the invoice is not known.
   Default: yes.
7. **An expense that waits for its invoice and was paid only in the other currency holds the receipt** and is asked
   with GA-631, never filed alone, when it was paid within 31 days of the receipt's date and no other receipt
   holds it. What it costs: such an expense holds every receipt of that vendor in the other currency and of those
   days until the question is answered ("No, es otro gasto" frees it), one question for each such expense; a
   receipt that would have opened alone from its own currency's statement is asked first; and a receipt without
   its PDF copy is told GA-616 and waits, with no button. Default: yes.
8. **Admins only**, as "Elegir el pago" is (roadmap, phase 4, question 11). Default: yes.
9. **To tell:** the closing text of such an expense is GA-652, GA-617 with the invoice's total added.
10. **To tell:** a row typed by hand in the other currency that cites the receipt's number does not close the
    receipt (design note, "Still left out"). It stays at GA-615 until phase 6.

## Step 1: the rules and the texts `[inline: spec wording and user-facing copy]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`,
`tests/unit/test_expenses_texts.py`.

In the spec:

- The section's opening lines: phase 5 adds R-G67.
- R-G57, last sentence: "paid nothing or about that total" gains "or paid only in another currency than the
  receipt's, a payment at most 31 days from the receipt's date, and held by no other receipt (R-G67)".
- R-G63: an expense paid only in another currency is never filed alone; GA-631 asks.
- R-G65: GA-640's first page and GA-641 carry "Pagos en otra moneda" (GA-648) when the receipt's currency is known
  and an active account has another one (R-G67).
- R-G66: say in words what "in the invoice's currency" already means: after a payment in another currency no tip
  is offered.
- New R-G67 (another currency): who gets GA-648 and where; GA-649 lists the lines R-G65 would list but for their
  currency, the nearest day first, eight to a page, GA-650 with none; a pick is always confirmed with GA-651,
  which names both amounts, both dates, the account and the implied rate in soles for one dollar; the book is
  looked at first as in R-G65; the pick stands only while GA-615 is the last text told; the expense opens in the
  month of the line's day with one payment, the line's amount in the line's currency, linked to the line, and its
  invoice in the receipt's currency; no tip is assumed or offered; GA-652 closes it (GA-618 with no PDF); the bot
  never proposes or takes such a line by itself; which waiting expense paid in another currency holds a receipt
  (R-G57's words), and what that costs (the design note "What that hold costs", in a sentence).
- New decision E-D859, dated 2026-12-25: the design notes "Another currency is a person's word", "No new column",
  "The expense keeps both currencies" and "The expense that already waits", each in a sentence.
- Section 4: GA-648 to GA-652.

In the catalog: the same five texts; `PIECES` gets `capture_currency` (GA-648), and GA-648 joins the ids given
`LABEL` beside GA-638, GA-639 and GA-644. Samples: `rate` is `("el cambio que resulta", "3.750")`, and
`GA-651.paid` and `GA-652.paid` join the ids whose `paid` is the day of the payment ("29/10"), or the sample would
show money where a date goes. In `test_expenses_texts.py`, `CAPTURE_IDS` runs to 652 and `CAPTURE_TITLES` gets
`capture_currency`. `test_text_style.py` is run, not changed.

Cases (R-G67): each id from GA-612 to GA-652 is in the catalog and equals its spec row; `capture_currency` fits 20
characters.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/unit/test_text_style.py`

## Step 2: the accounts of another currency, the order by day, the rate `[worker]`

Files: `src/invoicebot/modules/expenses/capture_pick.py`, `tests/unit/test_expenses_capture_pick.py`.

Pure functions, no database:

- `def other_codes_for(accounts, currency) -> frozenset[str]`: the codes of the active accounts whose currency is
  not `currency`; empty when `currency` is None (an unknown currency already looks at every account).
- `def day_order(lines, wanted) -> list[OpenLine]`: the lines for which `by_hand(line, wanted)` holds, the nearest
  day to `wanted.issued_on` first, then the earlier day, then `key_of`. The amount is not looked at (R-G67).
- The comment of `HAND_DAYS` also says it is how far a payment in another currency may be for a waiting expense to hold a receipt (R-G67).
- `def soles_per_dollar(total: Decimal, currency: str | None, amount: Decimal) -> Decimal`: the rate a receipt of
  `total` in `currency` and a payment of `amount` in the other currency imply: `amount / total` for a receipt in
  USD, `total / amount` for one in PEN, rounded half up to three decimals. `ValueError` for any other `currency`,
  None among them (a `Captured` row's currency is `str | None`, and mypy is strict).

Cases (R-G67):

- `other_codes_for`: accounts BCP (PEN, active), BCPD (USD, active), IBK (PEN, inactive): for "USD" `{"BCP"}`; for
  "PEN" `{"BCPD"}`; for None the empty set.
- `day_order`, receipt of the 29th: lines on the 31st, the 27th, the 29th and the 30th come out 29, 30, 27, 31; a
  line 32 days away, money in, an ITF line and a line of a code not in `wanted.codes` are left out.
- `soles_per_dollar(Decimal("100.00"), "USD", Decimal("375.00"))` is `Decimal("3.750")`;
  `soles_per_dollar(Decimal("375.00"), "PEN", Decimal("100.00"))` is `Decimal("3.750")`;
  `soles_per_dollar(Decimal("112.80"), "USD", Decimal("421.99"))` is `Decimal("3.741")`; `"EUR"` and None
  raise `ValueError`.

Test: `uv run pytest -q tests/unit/test_expenses_capture_pick.py`

## Step 3: the opening takes a line of another currency `[worker]`

Files: `src/invoicebot/modules/expenses/capture_open.py`, `tests/integration/test_expenses_capture_open.py`.

- `def other_wanted_of(env, row) -> capture_pick.Wanted`: as `wanted_of`, with
  `capture_pick.other_codes_for(env.settings.accounts, row.currency)` as its codes.
- `def other_lines_of(env, row, unwritten, held) -> list[bank_api.OpenLine]`: `capture_pick.day_order` over the
  lines `_usable` keeps, with `other_wanted_of(env, row)`.
- `_tip_of`: for a `by_hand` row, 0 when `capture_pick.by_hand` holds with `wanted_of` or with `other_wanted_of`;
  else None. Its docstring says a line named by hand may be of another currency's account (R-G67).
- `_create`: the opened row keeps `row.currency` when it is not None, else it takes the account's.
- `_told`: when the invoice is filed, `row.currency` is not None and the payment's currency is another one, the
  text is GA-652 (constant `_OPENED_OTHER`) with `total=names.money(row.total, row.currency)` added; else as
  today. The docstring names it.

Fixtures: the file's settings have only `BANK_PEN` (code `BA-PEN`), and `_ready` writes its statement, lines and
matches for `"BA-PEN"`. `_ready` gains `code: str = "BA-PEN"` for the statement's account, and these cases set
`world.env`'s settings to `BANK_PEN` and a `BANK_USD` (`BA-USD`, currency USD, `sheet_code` `BU`, as in
`test_expenses_capture_task.py`). Below, BCP stands for the soles account and BCPD for the dollar one.

Cases (R-G67, R-G65), each with accounts BCP (PEN) and BCPD (USD):

- a `ready` row of USD 100.00 dated 2026-10-29, `by_hand`, holding a BCP line of 375.00 out on 2026-10-30: the
  expense opens in 2026/10 with one payment of S/ 375.00 on the 30th from BCP, linked to that line; the book row
  has 375.00 in the soles out column and nothing in dollars; the invoice is filed as USD 100.00; the row is
  `done` with currency USD; GA-652 names "USD 100.00" and "S/ 375.00"; no GA-643.
- the reverse: a `ready` row of S/ 375.00 holding a BCPD line of USD 100.00: the payment is USD 100.00, the
  invoice S/ 375.00, GA-652.
- the same without Gastos's copy of the PDF: GA-618, the expense's invoice is missing.
- a `ready` row of USD 100.00 holding the BCP line but not `by_hand`: nothing opens, the row waits, GA-625 for a
  tapped row.
- a `ready` `by_hand` row of unknown currency holding the BCP line: as today, the expense and the invoice are in
  soles and the text is GA-617.
- a `ready` `by_hand` row of USD 100.00 holding a BCPD line of USD 80.00 (phase 4's case): GA-617, not GA-652.

Test: `uv run pytest -q tests/integration/test_expenses_capture_open.py`

## Step 4: `awaiting_invoice` takes the receipt `[inline: a signature change across its three callers]`

Files: `src/invoicebot/modules/expenses/capture_store.py`, `src/invoicebot/modules/expenses/capture_task.py`,
`src/invoicebot/modules/expenses/capture_open.py`, `src/invoicebot/modules/expenses/screens_captured.py`,
`tests/integration/test_expenses_capture_store.py`, `tests/integration/test_expenses_capture_flow.py`.

No change in behavior. `awaiting_invoice(conn, ruc, currency, total, ceiling, skip)` becomes
`async def awaiting_invoice(conn: Conn, row: Captured, ceiling: Decimal) -> Awaited | None`: it reads `row.ruc`,
`row.currency`, `row.total` and `row.refused_expenses` (the `skip` of today). The "six arguments" comment goes.
Its three callers (`capture_task._decide_waiting`, `capture_open._already_there`,
`screens_captured._asked_expense`) pass their row. The seven calls in the two test files pass a `Captured`: in the store file `RECEIPT` with `replace` (the currency, `refused_expenses`), in the flow file the `row` the test already has; no assertion changes.

Cases: the existing ones, unchanged.

Test: `uv run pytest -q tests/integration/test_expenses_capture_store.py
tests/integration/test_expenses_capture_flow.py tests/integration/test_expenses_capture_task.py
tests/integration/test_expenses_capture_open.py`

## Step 5: the expense that waits, paid in the other currency `[worker]`

Files: `src/invoicebot/modules/expenses/capture_store.py`, `tests/integration/test_expenses_capture_store.py`,
`tests/integration/test_expenses_capture_task.py`, `tests/integration/test_expenses_capture_flow.py`.

`_AWAITING` gains a third way to match, and an order. An expense also matches when all of these hold:
`%(currency)s` is not null; it has at least one payment out and none of them is in `%(currency)s`; one of them has
`paid_on` at most `%(days)s` days from `%(issued_on)s`; and no other receipt holds it,
`NOT EXISTS (SELECT 1 FROM expenses_captured c WHERE c.expense_id = e.id AND c.capture_id <> %(invoice_id)s)`.
`awaiting_invoice` passes `row.issued_on`, `row.invoice_id` and `capture_pick.HAND_DAYS` (`capture_pick` imports
nothing of the store). `ORDER BY` puts the expenses that match only this way last, then `e.id`. The comment above
the query and `awaiting_invoice`'s docstring say so (R-G57, R-G67). With `currency` None nothing changes.
`Captured`'s docstring: `by_hand` is a person's word that the line paid it although it does not fit, or is of
another currency's account (R-G65, R-G67).

`test_awaiting_invoice_counts_any_currency_when_unknown` changes on purpose: its last assertion (a PEN receipt,
the expense paid only USD 112.80) now returns the expense when the payment is within 31 days of the receipt's
date (R-G67), and its docstring is reworded. No other existing assertion changes.

Cases (R-G57, R-G63, R-G67), vendor V, the receipt dated 2026-10-29, in `test_expenses_capture_store.py`:

- an expense of V with the invoice missing and one payment of S/ 375.00 on 2026-10-30: `awaiting_invoice` for a
  USD receipt of 100.00 returns it; for a PEN receipt of 100.00 it returns None (as today); for a receipt of
  unknown currency and total 100.00, None (as today).
- that expense in the receipt's `refused_expenses`: None.
- that payment on 2026-09-28 (31 days before): returned; on 2026-09-27 (32 days) or on 2026-12-01: None.
- that expense on another receipt's row (`expenses_captured.expense_id`): None. On the receipt's own row: returned.
- two expenses of V: the older paid S/ 375.00, the newer paid USD 100.00; a USD receipt of 100.00 gets the newer.
- an expense of V paid S/ 375.00 and USD 20.00: a USD receipt of 100.00 gets None (it has a payment in dollars
  that is not about the total, as today).

In `test_expenses_capture_task.py`, beside its GA-631 cases:

- the minute task, a USD receipt of 100.00 of V with the PDF copy, and the expense paid S/ 375.00: GA-631 naming
  "USD 100.00" and "pagado: S/ 375.00"; nothing is filed alone, although the dollar statement has an exact line.
- the same receipt without the PDF copy: GA-616 once, and the receipt waits.

In `test_expenses_capture_flow.py`, beside its GA-631 taps (the file's receipt is of 112.80 and `_asked_about` sets PEN: these cases call `company.awaiting(Decimal("375.00"))`, take the receipt, then `company.change(invoice_id, currency="USD", total=Decimal("100.00"), told=None)` and run the task again):

- "Sí, adjuntarla": the invoice is filed as USD 100.00, GA-019, no GA-643, the receipt is `done`.
- "No, es otro gasto": GA-634 and the receipt then looks for its payment.

Test: `uv run pytest -q tests/integration/test_expenses_capture_store.py
tests/integration/test_expenses_capture_task.py tests/integration/test_expenses_capture_flow.py`

## Step 6: "Pagos en otra moneda" and its list `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/capture_task.py`, `src/invoicebot/modules/expenses/screens_captured.py`,
`src/invoicebot/modules/expenses/screens_captured_pick.py`,
`src/invoicebot/modules/expenses/screens_captured_other.py` (new), `src/invoicebot/modules/expenses/handler.py`,
`tests/integration/test_expenses_capture_other_flow.py` (new),
`tests/integration/test_expenses_capture_pick_flow.py`.

- `capture_task.line_button` gets a keyword `name: str = "capline"`, the screen its row opens.
- `screens_captured.pickable`: `hand: bool` becomes `how: Literal["fits", "hand", "other"]`; "other" reads
  `capture_open.other_lines_of`. Its three callers pass "fits", "hand" and, in `_still_picked`, the draft's:
  "other" with `draft.get("other")`, else "hand" with `draft.get("hand")`, else "fits". Its docstring and the
  module's (the draft's keys) name "other" (R-G67).
- `screens_captured_pick.py` shares what the new module needs, as `screens_captured` does with `ARG`, `waits_for`
  and `may_choose` (no module here imports another's underscore name): `_MORE_ARG`, `_lines_now` and `_pick_draft` lose their underscore, `_waiting` becomes `waiting_receipt` and `_named` becomes `named_line` (its two callers keep a local called `named`, which a function of that name would shadow), each function with a docstring and `MORE_ARG` with its comment, and the two dates of
  `_choose_payment` become `def reach_of(settings, row) -> tuple[str, str]`, the shown first and last day a pick
  by hand reaches. `screens_captured_other.py` imports them; none is copied.
- `screens_captured_pick._choose_payment`: when `capture_open.other_wanted_of(env, row).codes` is not empty, GA-641
  carries the button `capother`, titled `PIECES["capture_currency"]`, arg `<invoice id>_0`, and so does GA-640 when
  `start` is 0, after the page turns. Its docstring says so, and the comment in
  `test_expenses_capture_pick_flow.py` that GA-641 has "no button" says "no button for a receipt of unknown
  currency".
- New module `screens_captured_other.py`, imported by `handler.py` as `screens_captured_pick` is. Its docstring:
  a captured receipt's payment picked from an account of another currency (R-G67). Screen `capother`, arg
  `<invoice id>_<start>` (bounded as `capmore`'s). It stands when the receipt waits for this person
  (`waits_for`), `may_choose` holds and the receipt has other codes; else the stale screen. First
  `book_row_first`. Then `capture_open.other_lines_of`, eight from `start` (a `start` past the end shows the
  first page): GA-649 with `line_button(..., name="capxline")` rows, `first` and `last` as GA-640's, "Más"
  (`capother`, the next start) while lines are left, and "Volver": `capmore` `<id>_0` on the first page,
  `capother` `<id>_0` on the others. No line: GA-650 with "Volver" to `capmore` `<id>_0`. Nothing is saved.

Cases (R-G67), accounts BCP (PEN) and BCPD (USD), which stand for the test file's own soles and dollar accounts
(`BA-PEN` and `BA-USD` with `sheet_code` `BU`, as in `test_expenses_capture_task.py`), a USD receipt of 100.00
dated 2026-10-29 told GA-615:

- BCPD has one open line: "Elegir el pago" shows it, "Pagos en otra moneda" is the last row. BCPD has none: GA-641
  with that button.
- a receipt of unknown currency, and a company with no soles account: no such button, and `capother` is the
  stale screen.
- BCP lines of money out on the 31st, the 27th and the 29th: GA-649 lists 29, 27, 31 between the two dates, each
  titled with "S/" and described with the soles account; "Volver" shows "Elegir el pago".
- ten BCP lines: eight rows, "Más" and "Volver"; the second page has two rows and "Volver", which shows the first
  page; a `capother` with start 50 shows the first page.
- no BCP line: GA-650 with "Volver".
- a BCP line the receipt refused, one another receipt holds, one whose unknown-line question is open, one 40 days
  away, money in, an ITF line: not listed. The line whose question was answered "después": listed.
- a person who holds `gastos` and not `admin`; the receipt told GA-623 or GA-627; the row not `waiting`: the
  stale screen.
- a book row of USD 100.00 typed since GA-615: `capother` answers GA-627 with the cash button and `told` is GA-627.
- the second page of GA-640 does not carry the button.

Test: `uv run pytest -q tests/integration/test_expenses_capture_other_flow.py
tests/integration/test_expenses_capture_pick_flow.py`

## Step 7: the pick, its confirmation and "Registrar" `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured_other.py`,
`tests/integration/test_expenses_capture_other_flow.py`.

- Screen `capxline`, arg `<invoice id>_<line key>` (read as `capline`'s). It stands under `capother`'s
  conditions and when the line is `pickable` with `how="other"`; else the stale screen. The answer is GA-651:
  `amount` in the account's currency, `paid`, `account` (`account_title`), `rate` as
  `f"{capture_pick.soles_per_dollar(row.total, row.currency, line.line.amount):.3f}"` and the receipt's values;
  buttons `capcross` (`PIECES["register"]`, the same arg) and `capother` `<id>_0` (`PIECES["back"]`). Nothing is
  saved.
- Screen `capcross`, same arg and conditions. `book_row_first`; else `screens_captured.go_on` with the draft
  `{..., "pick": key, "chosen": True, "hand": True, "other": True}`.

Cases (R-G67), the receipt and the accounts of step 6, a BCP line of 375.00 out on 2026-10-30:

- a tap on its row: GA-651 naming "USD 100.00", "S/ 375.00", the soles account and "3.750 soles por dólar".
  "Volver" shows GA-649 again.
- "Registrar", the vendor known with its usual category: the expense opens in 2026/10 with a payment of S/ 375.00
  linked to the line, the invoice USD 100.00, GA-652; no GA-643.
- "Registrar" with a new vendor: the category, then the name, then the same expense.
- the reverse: a PEN receipt of 375.00 and a BCPD line of USD 100.00: GA-651 with "3.750", then the expense with
  a payment of USD 100.00 and the invoice S/ 375.00.
- a `capxline` or `capcross` naming a BCPD line (the receipt's own currency), a line 40 days away, a refused line
  or a line another receipt holds: the stale screen. A `caphand` naming the BCP line: the stale screen.
- the line is linked by another row before "Registrar": the stale screen; after it, during the category: GA-625
  and the receipt waits.
- a list (GA-636) is told while the category is asked: the answer ends with nothing registered, as in R-G65.
- a book row of USD 100.00 typed between GA-651 and "Registrar": GA-627.

Test: `uv run pytest -q tests/integration/test_expenses_capture_other_flow.py`

## Step 8: the worked examples, end to end `[inline: the end-to-end cases]`

Files: `tests/integration/test_expenses_capture_other_flow.py`,
`tests/integration/test_expenses_capture_channels.py`.

Cases (the roadmap's "Done when" for phase 5):

- **A USD factura paid in soles.** A factura of USD 100.00 of a known vendor arrives; the dollar statement is in
  with no line that fits, the soles statement has the payment of S/ 375.00 two days later. The task says GA-615.
  "Elegir el pago", "Pagos en otra moneda", the row, "Registrar" end with: the expense in the payment's month,
  the soles line linked, the book row with 375.00 in the soles out column and the usual concept, the PDF in the
  folder, GA-652 with both amounts, and the card (GA-009) reading "S/ 375.00" paid and "USD 100.00" for the
  invoice. The month check does not list the expense as paid over.
- **A soles boleta paid in dollars.** The same the other way round.
- **Paid first, invoiced later.** An expense of the vendor written with a payment of S/ 375.00 and no invoice; the
  USD factura arrives: GA-631, "Sí, adjuntarla", and the card shows both amounts. No GA-615 is said.
- **Channels.** GA-640's first page with eight rows, "Más" and "Pagos en otra moneda" (ten rows, WhatsApp's
  most), GA-649's first and middle pages with eight rows, "Más" and "Volver", GA-650 and GA-651 are sent on
  Telegram and on WhatsApp with every title, id and description within the channel's limits.

Test: `uv run pytest -q tests/integration/test_expenses_capture_other_flow.py
tests/integration/test_expenses_capture_channels.py`

## Step 9: the platform map and the roadmaps `[inline: doc wording]`

Files: `docs/platform-map.md`, `docs/plan-erp-capture-gastos.md`, `docs/plan-erp.md`.

The map's captured-receipts flow gains the payment in another currency (R-G67) and names
`screens_captured_other.py`. The roadmap marks phase 5 built, records the ten questions under "Questions the owner
answered" as "the owner asked for the recommended answer", and carries to phase 6 what is left: phase 4's six
notes as they stand, and this phase's "Still left out" (a hand-typed row in the other currency that cites the
number; the other currency's lines before GA-615 is said; a line the bank still asks about is not in GA-649; a
receipt without its PDF copy held by GA-616 has no button).

Test: `npx prettier --check docs/platform-map.md docs/plan-erp-capture-gastos.md docs/plan-erp.md`

## After merge (host steps)

The session operator does these, with the owner's GO. The host steps of phases 2 to 4 come first if they are
still open.

1. Deploy with `deploy/deploy-live.sh`. There is no migration. If the deploy rolls back, a receipt picked across
   currencies and not yet opened is set waiting again (GA-625) and is picked again after the new image is back.
2. Check the journal for one run of the `capture` task with no warning, then open `/gastos`.
3. When the owner next has a receipt in dollars paid from the soles account (or the reverse), expect GA-615,
   "Elegir el pago", "Pagos en otra moneda", GA-651 with a believable rate, and GA-652. If the payment is not in
   the list, the bank's question about that line may still be open: answer it "gasto" or "después" first. Until
   then the test suite's worked example stands in.

## Changed by the finish review

Full tier, `py-code-reviewer` and `py-security-auditor` on the whole diff: no Critical, no High, 1 Medium (the
reviewer's; the auditor found nothing). One fix round, no new decision.

- Fixed (Medium): two guards on the money path had no test in the new flow. Added: a second tap on GA-651's
  "Registrar" opens nothing more; an expense paid only in soles, written between GA-651 and "Registrar", holds
  the receipt at the opening (GA-616, the line stays free, the next run asks GA-631).
- Added (the auditor's optional test): a person who loses `admin` after "Registrar" and before the category
  answer gets the home, and nothing opens.
- Fixed (Optional): a line of 0.00 was listed in GA-649 though its tap answered with the home. It is no longer
  listed (last point below).
- Fixed (Optional): the `<invoice id>_<line key>` button argument has one home, `capture_task.line_arg`.
- Fixed (Nit): the map names GA-616 for a receipt without its PDF copy; `capture_open`'s docstring names R-G67.
- From the re-review (Opus, medium; approved, 1 Medium that predates this phase): under phase 4's "Elegir el
  pago" a line of 0.00 of the receipt's own currency could be picked and confirmed. A payment of 0 is refused by
  the database, so the opening failed on every run and the receipt stayed ready. A line of 0.00 now pays nothing
  in either list (`capture_pick._may_pay`): it is not listed, and its buttons are old ones. R-G65 says so.
