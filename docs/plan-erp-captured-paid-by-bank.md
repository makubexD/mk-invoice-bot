# A captured receipt paid by card or transfer: register it now (R-G76)

Brief 1230-0453 (owner, on live receipt #119). Spec first: R-G76 and E-D884 in `specs/erp/mvp4a/spec.md`. The word
"the bank paid" is taken like cash (R-G62): the button, the row's `cash` mark, the cash draft, the same checks. The one
new fact is the account, kept as `expenses_captured.bank_account` (a state of the captured row, no new table).

## Design notes

- **Reuse the cash path.** `Captured.cash` stays the person's word; `bank_account` (NULL = cash) says from where. The
  wait rules (`_in_cash`, `_cash_waits`, `line_could_pay`, `book_row_first`, `_cash_stands`) hold unchanged for both.
- **Stateless buttons.** `capbank` carries `<invoice>_<currency>`; with more than one active bank account of that
  currency it answers GA-722 with one `capbank` button per account (`<invoice>_<currency>_<code>`); with one it goes
  on. The draft then holds `cash` (currency) and `account` (code).
- **Statement later (read).** `reconcile._reconcile` takes the book rows of the account's sheet code that no line links
  (`rows_of`), `matching.match` pairs a line with an unlinked row of the same amount within days, and `differences` asks
  the bank's own difference question for another amount: no change in the bank module's matching.
- **Not wanted:** a new table, a per-channel branch, any change in capture's `pipeline/` or `rules/`, R-G44 touched.

## Step 1: Spec and map `[inline: the rule is judgment work]`

Files: `specs/erp/mvp4a/spec.md` (R-G76, E-D884, done), `docs/platform-map.md` (one line in the capture flow).
Test: none (docs).

## Step 2: The account on the captured row `[inline: migration, money]`

Files: `migrations/versions/0103_captured_bank_account.py` (expand only: `bank_account TEXT NULL`, and a reset of `told` to NULL on waiting rows told GA-623, GA-615, GA-647 or GA-627, so the minute task says the text again once, now with the bank button: this is how receipt #119 reaches it; there is no pending list of waiting receipts, and GA-636/637 list bank lines),
`modules/expenses/capture_store.py` (`Captured.bank_account`, load, save kept only in the paid states),
`tests/integration/test_expenses_capture_store.py`. Test command: `uv run pytest -q tests/integration/test_expenses_capture_store.py`.
Cases: a ready row with an account round-trips; a waiting row loses it; a row with none reads None.

## Step 3: The button, the account question and the opening `[inline: user-facing copy, money]`

Files: `texts_es.py` (GA-721 "Pagada por el banco" (19 characters, the label cap is 20; LABEL kind), GA-722 the account question; the PIECES entry),
`capture_task.py` (`bank_button`, placed before the cash buttons by `cash_buttons`' callers),
`screens_captured.py` (`capbank`, draft `account`, `_finish`), `capture_open.py` (`_paid_by_bank`),
`tests/integration/test_expenses_capture_flow.py`, `test_expenses_capture_task.py`, `test_expenses_capture_open.py`.
Cases: GA-623 carries three buttons in the order bank, cash, drop; a person without `gastos` gets the stale answer; one
active account of the currency: no account question; two: GA-722 with a button each; new vendor: short name asked;
known vendor with a last category: the expense opens at once with one payment of the total on the receipt's date from
that account, no bank line, proof expected; a tap twice and a tap after the receipt became an expense another way:
the stale answer, nothing twice; a book row before the tap: GA-627 first.

## Step 4: Statements in, no line fits `[inline: user-facing copy]`

Files: `texts_es.py` (GA-723), `capture_task.py` (the once-only notice for an opened receipt paid by the bank),
`tests/integration/test_expenses_capture_task.py`. Files: also `capture_store.py` (the query of opened rows paid by the bank and not told). The loop is the minute task's; the once-only mark is `told = GA-723` on the opened row. GA-723 is text only: the expense's card already changes a payment. Cases: statements of the payment's months in and no line fits:
one GA-723 to the person who tapped, said once; a line that fits: none; statements missing: none.

## Step 5: The files and the later statement `[inline: proof by tests]`

Files: `tests/integration/test_expenses_capture_open_move.py`, `test_expenses_reconcile.py` (or the file that holds
its link tests). Cases: the files leave the tray and sit in the expense folder with E-D882's names, same Drive ids;
a statement loaded later: the exact line links to the row, the book has one row; total + tip on the day: the
bank's difference question (`matching.differences`, GA-613 is only for a waiting receipt), one row after it.

## Step 6: The month checks `[inline: judgment]`

Read `ops/reconcile_month_done.py` and `modules/expenses/reconcile_compare.py`: such a row must not be a finding while
its account's statement is not in; after it, an unlinked one is. Files and tests as that reading shows; if neither
counts a row without a line, say so in the PR and change nothing.

## Step 7: The folder link on the opened message `[inline: judgment]`

GA-617 already carries "Abrir carpeta" of the expense's folder (R-G60). Check that the message for this opening uses
it; build only if it stays small.
