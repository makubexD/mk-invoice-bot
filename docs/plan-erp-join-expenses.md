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
3. Refused, each with a text that says why: different vendors, different currencies, both with a filed invoice,
   either cancelled. One with an invoice and one without is the normal case.
4. Rights are those of "Anular" (R-G23, action `cancel`), checked on both expenses.
5. Prevention at "Nuevo gasto" (R-G75).
6. After a join the payment state is the usual one (R-G14) and may read "pagado de más". No refund is built here;
   see E-D871.
7. **Which expense survives.** The invoice never moves. When exactly one of the two has a filed invoice, that
   one survives, whichever card the person pressed. When neither has one, the expense whose card started the
   join survives. The confirmation names both. (The brief's "the picked expense's payments move to this one" holds
   in the second case and when the card's expense has the invoice.)
8. **Proof files are copied, never moved.** R-G10: the bot never moves or deletes Drive files. A moved proof
   already saved is renumbered to the survivor's next R-Q16 name, loses its `file_id` and records
   `copied_from` (the old Drive id); `drive.sync_files` then copies it with the add-only `Folders.copy_file`
   into the survivor's proofs subfolder (`SUBFOLDERS`) and clears `copied_from`. The old file stays in the
   closed expense's folder. A proof still staged (no Drive id) is saved by the same sync into the survivor's
   folder, since it follows `expense_id`.
9. Also refused, each with its own text: an expense that adopted a hand row (`adopted`, R-G70 to R-G73: its rows
   are the owner's), a closed expense that has a tip (R-G59), and a closed expense linked to a container
   (`expenses_containers`) or to a purchases request (`purchases_requests.expense_id`): reason `linked`. Rare;
   a later brief may lift them. Other tables naming the expense (`receipt_claims`, `expenses_captured`,
   `inbox_mail`) stay on the closed expense as history.
10. The closed expense keeps its number and folder name, its reminders end (a cancelled expense lacks nothing,
    `changes.lacking`), and it records `joined_into` so its card says "Unido con {number}".

Ids taken after checking `main` and every sibling worktree on 2026-12-27: R-G74, R-G75, E-D870, E-D871, GA-689
onwards, migration `0095`. Step 1 re-checks them.

## Step 1: spec rows `[inline: spec wording, user-facing]`

Files: `specs/erp/mvp4a/spec.md`.

First re-check the highest R-G, E-D and GA ids on `origin/main` and renumber the rest of the plan's text if
another lane took them. Add:

- R-G74 "Unir con otro gasto": the card entry, the list (same vendor, open, not this one, in scope), the
  confirmation naming the survivor and the closed one, answers 2, 3, 4, 7, 8, 9, 10 and the second press that
  changes nothing.
- R-G75 the question at "Nuevo gasto" (answer 5): asked once the payee is taken, only for a payee read from a
  proof, when the payee has an open expense in scope with no filed invoice or paid short of its invoice total in
  the invoice's currency. "Sí, es otro pago" continues as "Registrar pago" on it (several: one button each, at
  most 3, newest first); "No, es otro gasto" continues as today. Never a block.
- E-D870 the answers above and why (invoice never moves; R-G10; adopted and tip refused).
- E-D871 refunds, open point: `api.add_refund` records an incoming payment (R-Q16) but no chat screen offers it
  on an ordinary expense, so a vendor's refund after "pagado de más" has no chat path today. Left open, asked of
  the owner.

Test: `git diff --stat`

## Step 2: the closed expense remembers where it went `[worker]`

Files: `migrations/versions/0095_expenses_joined_into.py`, `src/invoicebot/modules/expenses/records.py`,
`src/invoicebot/modules/expenses/expenses.py`,
`tests/integration/test_expenses_joined_into.py`.

Expand only: `ALTER TABLE expenses_expenses ADD COLUMN joined_into bigint REFERENCES expenses_expenses (id)` (nullable, no
default needed) with `CHECK (joined_into IS NULL OR state = 'cancelled')`, and `ALTER TABLE expenses_documents ADD
COLUMN copied_from text`; both expand-only, in the style of `0094` (docstring says why a rollback is safe).
`down_revision` is `0094`. `Expense` gains
`joined_into: int | None = None` after `adopted` and the document record gains `copied_from: str | None = None`
(both read by the existing row mappers in `expenses.py`). Cases: a new expense reads `joined_into` None; setting it on an
open expense violates the check; setting it on a cancelled one reads back.

Test: `uv run pytest -q tests/integration/test_expenses_joined_into.py`

## Step 3: the database side of a join `[worker]`

Files: `src/invoicebot/modules/expenses/changes.py`, `tests/integration/test_expenses_join.py`.

`class JoinRefused(ValueError)` with a `reason` in `different_vendor, different_currency, both_invoiced,
cancelled, adopted, tip, linked`. `async def join(conn, first_id, second_id, *, actor, now) -> Expense` (returns the
survivor): lock both expenses in id order with `expenses.lock_for_naming`, read them, refuse in the order
`cancelled, different_vendor, adopted, tip, linked, both_invoiced, different_currency` (currencies: the union of both
payments' currencies and both invoice currencies has more than one member). Survivor by answer 7. In one
transaction: `UPDATE expenses_payments SET expense_id = survivor`, `UPDATE expenses_documents SET expense_id = survivor` for the closed one's documents with `kind <> 'invoice'` (its invoice placeholder stays, and it holds no filed invoice, since that one would have survived),
`UPDATE expenses_book_rows SET expense_id = survivor, concept = <names.concept of the survivor>`
where `state = 'pending' AND sheet_row IS NULL` and only `expense_id = survivor` for the rest (present rows get
their concept from the sheet rewrite of Step 5); close the other as `cancel` does (`state = 'cancelled'`,
`cancelled_at`, `joined_into`); one `audit_change` row `expenses_joined` on each, with the numbers only. A closed expense
that already has `joined_into` raises `ExpenseMoved` (the second press shows the card and writes nothing); a
plainly cancelled one raises `JoinRefused("cancelled")`. Moved proofs follow answer 8: renumbered, `file_id`
NULL, `copied_from` set. Month check: the live case spans two months, so the closed expense's folder name stays
in its own month and the moved row's concept names the survivor's folder; `month_check._items` (it counts
cancelled expenses) must not report the closed expense as lacking a document. Cases, all synthetic: two open expenses of one
vendor, one payment each, no invoice, survivor is the first, payments 2, book rows follow, closed one cancelled
with `joined_into`; the first has an invoice, the second is pressed: the first survives; the second has the
invoice, the first is pressed: the second survives; both invoiced: refused `both_invoiced`; different vendors;
PEN and USD payments; a cancelled one; an adopted one; one with a tip; a second call raises `ExpenseMoved`; a plainly cancelled one is refused `cancelled`; a container link and a
purchases request are refused `linked`; a two-month join (payments of month A and B) keeps each row's date and
leaves `ops/reconcile_month_done`'s "expense lacks a document" count lower after joining into an invoiced
survivor; a failure raised after the payments move rolls everything back (patch the audit call to raise).

Test: `uv run pytest -q tests/integration/test_expenses_join.py`

## Step 4: the api door `[worker]`

Files: `src/invoicebot/modules/expenses/api.py`, `tests/integration/test_expenses_api_join.py`.

`async def join_expenses(conn, areas, env, *, person, expense_id, other_id, now) -> JoinResult` with
`JoinResult(kept: Expense, closed: Expense)`. It resolves `queries.scope` and requires
`rights.allowed(areas, "cancel", person=, created_by=, covered=)` on both expenses (the check "Anular" makes
through `screens_actions.allowed_expense`; there is no `api.cancel`), raising `ExpensesDenied("cancel")`, then
calls `changes.join`. Add the name to `__all__`. Cases: a
person who may cancel both joins; one who may cancel only one gets `ExpensesDenied`, nothing moved; a refused join
leaves nothing changed.

Test: `uv run pytest -q tests/integration/test_expenses_api_join.py`

## Step 5: finishing the sheet and Drive after the commit `[worker]`

Files: `tests/integration/test_expenses_join_after.py`.

`after.after_message(env, kept_id, person=..., rewrite=True)` already files staged documents into the survivor's
folder and rewrites its present rows through `book.rewrite_expense` (R-G16). The step adds nothing new to
`after.py`; it adds the test that proves the half-finished case: after `changes.join` commits and the job never
runs, one regular `sync` pass (`sync._stale` finds the present bot row whose concept is no longer the survivor's)
rewrites the sheet row to the survivor's folder name, keeps its row id and its bank line, and a second pass
changes nothing. Cases: a present row rewritten and audited; a row found twice on the sheet is asked, not
guessed; storage unavailable leaves the row for the next pass; a staged proof is saved into the survivor's
folder; a copied proof (`copied_from` set) is copied into the survivor's proofs subfolder by `drive.sync_files`
(called from `after.py` and `sync.py`), its `copied_from` cleared, the old file untouched, and a second pass
copies nothing. If `drive.sync_files` needs the copy step, the step adds it there and `drive.py` joins the
files list.

Test: `uv run pytest -q tests/integration/test_expenses_join_after.py`

## Step 6: Spanish texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/texts_es.py`, `tests/unit/test_expenses_texts_join.py`.

Also a `linked` refusal text. Check first whether a test compares the spec's GA ids with `texts_es` (GA-688 is in
`specs/erp/mvp4a/spec.md`) and add the new ids to the spec accordingly (Step 1).

New ids from GA-689 (re-check, Step 1): the card button piece (`PIECES["join"]`: "Unir con otro gasto"); the list
(`Elige el gasto de {vendor} que se une con {number}:`) and its empty case (`No hay otro gasto abierto de este
proveedor.`); the confirmation naming both numbers and what happens (`Se unirán {closed} y {kept}: los pagos de
{closed} pasan a {kept} y {closed} queda cerrado. La factura de {invoice_of} se queda donde está.`, with buttons
"Unir" and "Volver"); the done line (`Listo. {closed} se unió con {kept}.`); one text per refusal, each saying why
and what to do (`different_vendor`, `different_currency`, `both_invoiced`, `cancelled`, `adopted`, `tip`); the
card line of a closed expense (`Unido con {kept}.`); the question of R-G75 with `Sí, es otro pago de {number}` and
`No, es otro gasto`. The reviewer reads every text as the person would. Unit cases: every id exists, every
placeholder is filled by the screen that sends it (the existing texts test pattern), no text is over the WhatsApp
button limits.

Test: `uv run pytest -q tests/unit/test_expenses_texts_join.py`

## Step 7: the card entry and the list `[worker]`

Files: `src/invoicebot/modules/expenses/screens_card.py`, `src/invoicebot/modules/expenses/screens_join.py`,
`tests/integration/test_expenses_join_channels.py`.

In `_actions` add `("join", "join", may(ctx, "cancel", expense, scope))` (`_actions` already filters open expenses): the title key is the new piece
(Step 6 adds `PIECES["join"]`). In `screens_join.py`, `@screen("join")` lists, through `queries.of_parties`
filtered to open expenses other than this one and passing the `cancel` right (`may`), the vendor's other
open expenses in scope (page of 8 with "Más" and
"Volver", as `_list` does), or shows the empty text. Each row picks `joinpick_<expense id>` with a token via
`choice`. Cases: the entry shows for a person who may cancel, not for one who may not, not on a cancelled card;
the list holds only same-vendor open expenses; an empty list answers the empty text with "Volver"; a stale press
answers `stale`.

Test: `uv run pytest -q tests/integration/test_expenses_join_channels.py`

## Step 8: the confirmation and the join `[worker]`

Files: `src/invoicebot/modules/expenses/screens_join.py`, `tests/integration/test_expenses_join_channels.py`.

`@screen("joinpick")` shows the confirmation (survivor rule shown by name, answer 7) with `joinok` and "Volver";
`@screen("joinok")` calls `api.join_expenses`, queues `after.after_message(env, kept.id, person=ctx.person,
rewrite=True)` with `ctx.after_commit`, sends the done text and shows the survivor's card. A `JoinRefused`
answers its own text and shows the card; `ExpenseMoved` (second press) shows the card and writes nothing;
`ExpensesDenied` answers K-002. Cases: the whole path by buttons on the fake channel ends on the survivor's card
with both payments, the closed expense cancelled; each refusal's text; a second press of "Unir" changes nothing;
both channels (the button ids stay short, R-K14).

Test: `uv run pytest -q tests/integration/test_expenses_join_channels.py`

## Step 9: the closed card says where it went `[worker]`

Files: `src/invoicebot/modules/expenses/screens_card.py`, `tests/integration/test_expenses_card_channels.py`.

`show_card` for a cancelled expense with `joined_into` adds the "Unido con {kept}" line (number looked up with
`expenses.get`), next to the existing cancelled piece; one without it is unchanged. Cases: a joined, closed card
shows the line; an ordinarily cancelled card does not.

Test: `uv run pytest -q tests/integration/test_expenses_card_channels.py -k "cancel or joined"`

## Step 10: the vendor's open expenses that could take a payment `[worker]`

Files: `src/invoicebot/modules/expenses/queries.py`, `tests/integration/test_expenses_queries_open_payee.py`.

`async def awaiting_payment(conn, scope_, party_id, *, limit=3) -> list[Expense]`: the party's non-cancelled
expenses in scope with `invoice_state = 'missing'`, or `invoice_state = 'filed'` and the sum of its payments in
the invoice's currency (`changes.paid`, refunds negative) below `invoice_total`; newest first. Cases: no invoice
qualifies; filed and paid short qualifies; filed and paid in full does not; filed and paid over does not; marked
without invoice (`not_applicable`) does not; cancelled does not; another vendor's does not; an expense out of the
person's scope does not; the limit holds.

Test: `uv run pytest -q tests/integration/test_expenses_queries_open_payee.py`

## Step 11: the question at "Nuevo gasto" `[inline: draft flow, user-facing]`

Files: `src/invoicebot/modules/expenses/screens_new.py`, `tests/integration/test_expenses_new_channels.py`.

In `_take_party`, for the draft's flow `new` with a proof already read (`draft["proof"]` not None), call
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

## Step 12: platform map and manual `[inline: user-facing documentation]`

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
