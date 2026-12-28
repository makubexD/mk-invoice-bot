# Plan: join two expenses of one order, and ask before opening a second one

Seen live 2026-12-27 (read-only, by the reconciliation lane): one purchase order of one vendor was paid in two
transfers and each was entered with "Nuevo gasto". The book has two open expenses of the vendor, each with one
payment, one bot row, one folder and no invoice; the vendor issues one invoice. Today "Adjuntar" files it on the
first, refuses it on the second (GA-055, R-G40), "Anular" is not offered once a payment exists (R-G12), and no
screen moves a payment. The model is already one expense, one invoice, a row per payment (R-G14, R-G15); the
mistake is made at "Nuevo gasto". Two fixes: **join** two expenses, and **ask first** at "Nuevo gasto".

The owner asked (2026-12-27) for steps done through the bot, with nobody typing. Owner asked for the recommended
answer, per the standing rule of 2026-12-25; the owner may overrule any of them later. Answers taken, from the
brief (1 to 6) and added by this plan (7 to 10, each the least that keeps the model's invariants):

1. Join, never "one invoice on two expenses": a card entry "Unir con otro gasto" lists the other open expenses
   of the same vendor; pick one, confirm.
2. The payments move with their book rows and proof documents. The row keeps its place in the sheet, amounts and
   bank line; only its concept changes, by the existing rewrite (R-G16: uniquely matched or not written, audit row;
   `book.rewrite_expense` keeps the row id, so a bank line stays on it, E-D865).
3. Refused, each with a text that says why: different vendors, different currencies (the two invoice currencies
   differ, or the two expenses' payment currencies differ), both with a filed invoice,
   either cancelled. One with an invoice and one without is the normal case.
4. Rights are those of "Anular" (R-G23, action `cancel`), checked on both expenses.
5. Prevention at "Nuevo gasto" (R-G75).
6. After a join the payment state is the usual one (R-G14) and may read "pagado de más". No refund is built here;
   see E-D871.
7. **Which expense survives.** The invoice never moves. When exactly one of the two has a filed invoice, that
   one survives, whichever card the person pressed. When neither has one, the expense by invoice state: `filed`, then `missing`, then
   `not_applicable`; on a tie the expense whose card started the join survives. The confirmation names both. (The brief's "the picked expense's payments move to this one" holds
   in the second case and when the card's expense has the invoice.)
8. **Documents move, Drive files stay.** R-G10: the bot never moves, copies or deletes Drive files. A moved
   document row keeps its Drive id and name, so it still opens; its file stays in the closed expense's folder
   and the closed card says where the expense went. A document still staged (no Drive id) is saved by the next
   sync into the survivor's folder, since it follows `expense_id`. This replaces the brief's "proof files
   move": copying needs name checks, a pending marker and a race guard for no gain a person can see; a later
   brief may add it (open point in E-D870).
9. Also refused, each with its own text: an expense that adopted a hand row (`adopted`, R-G70 to R-G73: its rows
   are the owner's), a closed expense that has a tip (R-G59), and a closed expense linked to a container
   (`expenses_containers`), to a purchases request (`purchases_requests.expense_id`) or to a captured receipt
   not yet finished (`expenses_captured`, `receipts_claims`, still `opened`): reason `linked`. Rare; a later
   brief may lift them. Other tables naming the expense stay on the closed one as history; a mail thread that
   suggested it keeps suggesting it (known gap, E-D870).
10. The closed expense keeps its number and folder name, its reminders end (a cancelled expense lacks nothing,
    `changes.lacking`), and it is recorded in `expenses_joins` so its card says "Unido con {number}".

Ids taken after checking `main` and every sibling worktree on 2026-12-27: R-G74, R-G75, E-D870, E-D871, GA-689
onwards, migration `0095`. Step 1 re-checks them.

## Step 1: spec rows `[inline: spec wording, user-facing]`

Files: `specs/erp/mvp4a/spec.md`.

First re-check the highest R-G, E-D and GA ids on `origin/main` and renumber the rest of the plan's text if
another lane took them. Add:

- R-G74 "Unir con otro gasto": the card entry, the list (same vendor, open, not this one, in scope), the
  confirmation naming the survivor and the closed one, answers 2, 3, 4, 7, 8, 9, 10 and the second press that
  changes nothing.
- R-G75 the question at "Nuevo gasto" (answer 5): asked once the payee is taken, only when a proof is already read, when the payee has an open expense in scope with no filed invoice or paid short of its invoice total in
  the invoice's currency. "Sí, es otro pago" continues as "Registrar pago" on it (several: one button each, at
  most 3, newest first); "No, es otro gasto" continues as today. Never a block.
- E-D870 the answers above and why (invoice never moves; R-G10, documents move and Drive files stay, copying left open; adopted, tip and linked refused; a mail thread keeps suggesting the closed expense).
- E-D871 refunds, open point: `api.add_refund` records an incoming payment (R-Q16) but no chat screen offers it
  on an ordinary expense, so a vendor's refund after "pagado de más" has no chat path today. Left open, asked of
  the owner.

Test: `git diff --stat`

## Step 2: the join is remembered `[worker]`

Files: `migrations/versions/0095_expenses_joins.py`, `src/invoicebot/modules/expenses/expenses.py`,
`tests/integration/test_expenses_joins_table.py`.

Expand only, and no column on a table the previous image reads with `SELECT *`: `CREATE TABLE expenses_joins
(closed_id bigint PRIMARY KEY REFERENCES expenses_expenses (id), kept_id bigint NOT NULL REFERENCES
expenses_expenses (id), joined_at timestamptz NOT NULL DEFAULT now(), CHECK (closed_id <> kept_id))`, in the style
of `0094`; `down_revision` is `0094`. `expenses.joined_into(conn, expense_id) -> int | None` and
`expenses.record_join(conn, closed_id, kept_id)`. Cases: none reads None; a recorded join reads back; a second
record for the same closed id fails; closed equal to kept fails.

Test: `uv run pytest -q tests/integration/test_expenses_joins_table.py`

## Step 3: the join's refusals and survivor `[worker]`

Files: `src/invoicebot/modules/expenses/changes.py`, `tests/integration/test_expenses_join_rules.py`.

`class JoinRefused(ValueError)` with a `reason` in `different_vendor, different_currency, both_invoiced,
cancelled, adopted, tip, linked`. `async def join_plan(conn, first_id, second_id) -> tuple[Expense, Expense]`
(survivor, closed): lock both in id order with `expenses.lock_for_naming`, read them, refuse in the order
`cancelled, different_vendor, adopted, tip, linked, both_invoiced, different_currency` (answers 3 and 9). A
closed one that has a join recorded raises `ExpenseMoved` (second press: card, nothing written); a plainly
cancelled one raises `JoinRefused("cancelled")`. Survivor by answer 7. Cases, all synthetic: each refusal; the
first has an invoice and the second is pressed (first survives); the reverse; `not_applicable` against `missing`
(the `missing` one survives); neither invoiced (the pressed one survives); a dollar invoice paid from a soles
account on both is allowed; a container link, a purchases request and an `opened` captured receipt are `linked`;
a joined closed expense raises `ExpenseMoved`.

Test: `uv run pytest -q tests/integration/test_expenses_join_rules.py`

## Step 4: the database side of a join `[worker]`

Files: `src/invoicebot/modules/expenses/changes.py`, `tests/integration/test_expenses_join.py`.

`async def join(conn, first_id, second_id, *, actor) -> Expense` (returns the survivor), inside
`conn.transaction()` as `adopt_hand_rows` does: `join_plan`, then `UPDATE expenses_payments SET expense_id =
survivor`; `UPDATE expenses_documents SET expense_id = survivor` for the closed one's documents with `kind <>
'invoice'` (its invoice placeholder stays; it holds no filed invoice, since that one would have survived); the
book rows by the existing `_rewrite_pending_concepts` and `_REWRITABLE_ROWS` (reuse them, no second copy of that
SQL): `expense_id = survivor` and the survivor's concept for rows pending without a sheet row, `expense_id =
survivor` only for the rest (present rows get their concept from the sheet rewrite of Step 6); close the other
as `cancel` does, `expenses.record_join`, and one `audit_change` row `expenses_joined` on each, numbers only.
Cases: two open expenses of one vendor, one payment each, no invoice: payments 2, book rows follow, closed one
cancelled and joined; a failure raised after the payments move rolls everything back (patch the audit call to
raise); a second call raises `ExpenseMoved`; a two-month join keeps each row's date; a bank line linked to a
moved row stays linked (`bank_lines.book_row_id`).

Test: `uv run pytest -q tests/integration/test_expenses_join.py`

## Step 5: the api door `[worker]`

Files: `src/invoicebot/modules/expenses/api.py`, `tests/integration/test_expenses_api_join.py`.

`async def join_expenses(conn, areas, *, person, expense_id, other_id) -> JoinResult` with
`JoinResult(kept: Expense, closed: Expense)`. It resolves `queries.scope` and requires
`rights.allowed(areas, "cancel", person=, created_by=, covered=)` on both expenses (the check "Anular" makes
through `screens_actions.allowed_expense`; there is no `api.cancel`), raising `ExpensesDenied("cancel")`, then
calls `changes.join` (actor the person). Add the name to `__all__`. Cases: a
person who may cancel both joins; one who may cancel only one gets `ExpensesDenied`, nothing moved; a refused join
leaves nothing changed.

Test: `uv run pytest -q tests/integration/test_expenses_api_join.py`

## Step 6: finishing the sheet and Drive after the commit `[worker]`

Files: `tests/integration/test_expenses_join_after.py`.

`after.after_message(env, kept_id, person=..., rewrite=True)` already files staged documents into the survivor's
folder and rewrites its present rows through `book.rewrite_expense` (R-G16). Nothing in `after.py` or `drive.py`
changes; the step adds the test that proves the half-finished case: after `changes.join` commits and the job
never runs, one regular `sync` pass (`sync._stale` finds the present bot row whose concept is no longer the
survivor's) rewrites the sheet row to the survivor's folder name, keeps its row id and its bank line, and a second
pass changes nothing. Cases: a present row rewritten and audited; a row found twice on the sheet is asked, not
guessed; storage unavailable leaves the row for the next pass; a staged proof of the closed expense is saved into
the survivor's folder; a proof already saved keeps its Drive id and name; `ops/reconcile_month_done`'s "expense
lacks a document" count drops after joining into an invoiced survivor (the test inserts its own `bank_lines`).

Test: `uv run pytest -q tests/integration/test_expenses_join_after.py`

## Step 7: Spanish texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/texts_es.py`, `specs/erp/mvp4a/spec.md`,
`tests/unit/test_expenses_texts_join.py`.

Also a `linked` refusal text. `tests/unit/test_expenses_texts.py` asserts each GA text equals its row in
`specs/erp/mvp4a/spec.md`: the final wording goes into the spec rows in this step, and the new card piece gets its
`LABEL`/`VALUE_WORD` entry in the kinds table of `texts_es.py`. Wording rules from the review: say "anulado" for a
closed expense, as GA-016 and GA-528 do; the confirmation ends with a question ("¿Los uno?"), says the book rows
are renamed to the survivor's folder, and has a second wording when neither expense has an invoice. The R-G75
question sits in the message text ("¿Es otro pago de un gasto que ya existe?"); each button title is the bare
number (20 characters at most, `channels/base.py`) with amount and date in the row description, plus "No, es otro
gasto"; with three candidates and "No" it is a list on WhatsApp.

New ids from GA-689 (re-check, Step 1): the card button piece (`PIECES["join"]`: "Unir con otro gasto"); the list
(`Elige el gasto de {vendor} que se une con {number}:`) and its empty case (`No hay otro gasto abierto de este
proveedor.`); the confirmation naming both numbers and what happens (`Se unirán {closed} y {kept}: los pagos de
{closed} pasan a {kept} y {closed} queda anulado. ¿Los uno? La factura de {invoice_of} se queda donde está.`, with buttons
"Unir" and "Volver"); the done line (`Listo. {closed} se unió con {kept}.`); one text per refusal, each saying why
and what to do (`different_vendor`, `different_currency`, `both_invoiced`, `cancelled`, `adopted`, `tip`, `linked`); the
card line of a closed expense (`Unido con {kept}.`); the question of R-G75 (rules below). The reviewer reads every text as the person would. Unit cases: every id exists, every
placeholder is filled by the screen that sends it (the existing texts test pattern), no text is over the WhatsApp
button limits.

Test: `uv run pytest -q tests/unit/test_expenses_texts_join.py`

## Step 8: the card entry and the list `[worker]`

Files: `src/invoicebot/modules/expenses/screens_card.py`, `src/invoicebot/modules/expenses/screens_join.py`,
`src/invoicebot/modules/expenses/queries.py`, `src/invoicebot/modules/expenses/handler.py`,
`tests/integration/test_expenses_card_channels.py`, `tests/integration/test_expenses_join_channels.py`.

In `_actions` add `("join", "join", may(ctx, "cancel", expense, scope))` before "Anular" (`_actions` already
filters open expenses); the title key is the new piece (Step 7 adds `PIECES["join"]`);
`tests/integration/test_expenses_card_channels.py:386` is updated to the new title order. `queries.joinable(conn,
scope_, expense) -> list[Expense]`: the party's open expenses other than this one, in scope, not adopted, not both
invoiced (so a refusal is rarely met after the pick), ordered newest first with the page slice in SQL; the
screen keeps only those passing `may(..., "cancel")`. In `screens_join.py`, `@screen("join")` lists them (page of
8 with "Más" and "Volver", as `_list` does) or shows the empty text; each row picks `joinpick_<expense id>` with a
token via `choice`. `handler.py` imports `screens_join` so the screens register. Cases: the entry shows for a
person who may cancel, not for one who may not, not on a cancelled card; the list holds only same-vendor open
expenses; an empty list answers the empty text with "Volver"; a stale press answers `stale`.

Test: `uv run pytest -q tests/integration/test_expenses_join_channels.py tests/integration/test_expenses_card_channels.py`

## Step 9: the confirmation and the join `[worker]`

Files: `src/invoicebot/modules/expenses/screens_join.py`, `tests/integration/test_expenses_join_channels.py`.

`@screen("joinpick")` shows the confirmation (survivor rule shown by name, answer 7) with `joinok` and "Volver";
`@screen("joinok")` calls `api.join_expenses`, queues `after.after_message(env, kept.id, person=ctx.person,
rewrite=True)` with `ctx.after_commit`, sends the done text and shows the survivor's card. A `JoinRefused`
answers its own text and shows the card; `ExpenseMoved` (second press) shows the card and writes nothing;
`ExpensesDenied` answers K-002. Cases: the whole path by buttons on the fake channel ends on the survivor's card
with both payments, the closed expense cancelled; each refusal's text; a second press of "Unir" changes nothing;
both channels (the button ids stay short, R-K14).

Test: `uv run pytest -q tests/integration/test_expenses_join_channels.py`

## Step 10: the closed card says where it went `[worker]`

Files: `src/invoicebot/modules/expenses/screens_card.py`, `tests/integration/test_expenses_card_channels.py`.

`show_card` for a cancelled expense with `expenses.joined_into` set adds the "Unido con {kept}" line (number looked up with
`expenses.get`), next to the existing cancelled piece; one without it is unchanged. The "Factura: falta" piece is left off a joined closed card. Cases: a joined, closed card
shows the line; an ordinarily cancelled card does not.

Test: `uv run pytest -q tests/integration/test_expenses_card_channels.py -k "cancel or joined"`

## Step 11: the vendor's open expenses that could take a payment `[worker]`

Files: `src/invoicebot/modules/expenses/queries.py`, `tests/integration/test_expenses_queries_open_payee.py`.

`async def awaiting_payment(conn, scope_, party_id, *, limit=3) -> list[Expense]`: the party's non-cancelled
expenses in scope with `invoice_state = 'missing'`, or `invoice_state = 'filed'` and the sum of its payments in
the invoice's currency (`changes.paid`, refunds negative) below `invoice_total`; newest first. Cases: no invoice
qualifies; filed and paid short qualifies; filed and paid in full does not; filed and paid over does not; marked
without invoice (`not_applicable`) does not; cancelled does not; another vendor's does not; an expense out of the
person's scope does not; the limit holds.

Test: `uv run pytest -q tests/integration/test_expenses_queries_open_payee.py`

## Step 12: the question at "Nuevo gasto" `[inline: draft flow, user-facing]`

Files: `src/invoicebot/modules/expenses/screens_new.py`, `tests/integration/test_expenses_new_channels.py`.

In `_take_party`, for the draft's flow `new` with a proof already read (`draft["proof"]` not None: a proof is already read, whether the payee came from it or was typed), call
`queries.awaiting_payment`; with candidates, store the draft under a new step and send the Step 6 question, one
"Sí" button per candidate (`ownpay_<expense id>`) and `ownno`. `ownpay` rewrites the draft as the `pay` flow
(`flow = "pay"`, `expense_id`, `number`, the payee the expense's) and continues at `choose_account`, so the rest
is `screens_actions._record_payment`, which adds the payment to that expense; before building, read
`screens_proof.Draft` and `PARTY_TAKEN` to match the draft's exact keys, and keep a reask for the new step in
`REASK`. `ownno` continues exactly as today (`_ask_category`/`choose_account`). A payee typed with no proof is not
asked (nothing is paid yet). Cases: a payee with no candidate goes on as before; one candidate and "Sí" adds the
payment to it, opens no expense and shows its card; "No" opens a new expense as today; two candidates give two
buttons; a stale press answers `stale`; the question appears once per draft.

Test: `uv run pytest -q tests/integration/test_expenses_new_channels.py -k "own"`

## Step 13: platform map and manual `[inline: user-facing documentation]`

Files: `docs/platform-map.md`, `docs/manual/erp-modules.md`.

Platform map: the join flow (card, list, confirmation, database transaction, after-commit sheet rewrite, Drive
files stay) and the question at "Nuevo gasto". Manual: how a person joins two expenses of one order and what the
bot says when it refuses, and the new question when entering a payment of a vendor that has an expense waiting for
its invoice; the closed expense's "Unido con" line. No real names or amounts.

Test: `git diff --stat`

## Finish

The finish review is the full tier named by **Review tiers** (user-facing flow, sheet writes): `py-code-reviewer`
on the whole diff, and `py-security-auditor` is not needed (no webhook, secret, file parsing or outbound request is
added). After the merge, one line starting `RECON NOTE` goes in the coordinator log with the pull request numbers
and the chat steps: card, "Unir con otro gasto", pick, "Unir"; and the question at "Nuevo gasto".
