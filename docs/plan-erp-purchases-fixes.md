# Plan: purchases fixes before the module is turned on

The turn-on blocker of PR #171 and the deferred findings of PRs #170 and #171 that are worth fixing. `purchases`
stays off.

PR #172 is open on `modules/sales`. Do not edit `modules/sales`, `modules/expenses/api.py`, `kernel/registry.py`,
`kernel/summary.py` or `tests/integration/purchases_chat.py`. It also edits `specs/erp/mvp2b/spec.md`: if it merges
first, merge `origin/main` and keep both sides. Its decisions end at E-D318; ours is E-D330.

Integration tests use this lane's own database: `TEST_DATABASE_URL=.../invoicebot_test_sunat`, at most `-n 3`.

Not fixed, and why:

- A real Drive failure still drops a fetched SUNAT pair (the `shortcut:` stays): keeping it needs a place to store it.
- The stale "Pedir a proveedor" press: its reply lives in `modules/sales`.
- No cap on chosen suppliers: each is one press from a list, and no requirement names a limit.
- One reply per unreadable line: already bounded by `LINE_ROWS`.
- Per-line IGV rounding in the assembly cost (a cent in an estimate), the `rights.may_pay` repeat (gone), and two
  test-style nits.
- E-D295 and E-D301 are questions for the owner.

## Step 1: A fetched SUNAT pair waits for its slot `[inline: no mk-exec, by the coordinator]`

Files: `src/invoicebot/kernel/files.py`, `src/invoicebot/modules/purchases/screens_invoice.py`,
`tests/unit/test_kernel_files.py`, `tests/integration/test_purchases_invoice.py`.

`SlowSlots` is backed by an `asyncio.Semaphore`. `hold()` keeps its contract (never waits; raises when none is free).
A new `queued()` waits for a slot, for a job that holds no connection yet. `_fetch` takes it before its transaction;
the message paths keep `hold()`.

Cases: with both slots taken `hold()` raises, `queued()` waits and then gets one, and `hold()` does not jump a waiter.
With both slots taken a SUNAT search files nothing yet and says nothing; once one is free the invoice is filed, CP-181
is not sent and SUNAT was asked once.

Test: `uv run pytest -q tests/unit/test_kernel_files.py tests/integration/test_purchases_invoice.py`

## Step 2: A busy slot is not "Drive failed" or "bad file" `[inline: no mk-exec, by the coordinator]`

Files: `screens.py`, `screens_invoice.py`, `screens_pay.py`, `texts_es.py` (all in `modules/purchases`),
`specs/erp/mvp2b/spec.md`, `tests/integration/test_purchases_invoice.py`, `tests/integration/test_purchases_payments.py`.

CP-174 and CP-180 stop naming Drive ("Ahora no pude guardar y no guardé nada. …"), so they are true for a busy slot
too. `sent_file` no longer turns `MediaUnavailable` into "no file": the invoice file and the proof answer CP-174, the
typed total answers CP-180, and the question stays open.

Cases, with both slots taken: a proof gets CP-174, not CP-059, and the same file works afterwards; an invoice file gets
CP-174, not CP-075; a typed total gets CP-180 and typing it again files it. With Drive failing, a SUNAT search says
CP-181.

Test: `uv run pytest -q tests/integration/test_purchases_invoice.py tests/integration/test_purchases_payments.py`

## Step 3: A supplier hidden meanwhile gets no request `[inline: no mk-exec, by the coordinator]`

Files: `modules/purchases/screens_place.py`, `modules/purchases/texts_es.py`, `specs/erp/mvp2b/spec.md`,
`tests/integration/test_purchases_place.py`.

`_create` asks `suggest.supplier`, and each supplier it refuses is said with CP-183
("{supplier} ya no está disponible: no le pedí precios."), so a save is never silent.

Cases: one of two suppliers hidden before the date: one request, CP-183 for the other. The only one hidden: no
request, CP-183.

Test: `uv run pytest -q tests/integration/test_purchases_place.py`

## Step 4: A sale's quantity fits its column `[inline: no mk-exec, by the coordinator]`

Files: `modules/purchases/records.py`, `modules/purchases/suggest.py`, `tests/integration/test_purchases_records.py`.

`records.QUANTITY_MAX` names the cap the merma SQL repeats, and `to_buy` caps `quantity * factor` at it; the person
sees the number in the list before anything is saved.

Case: a sale quantity whose product factor takes it past the column gives a line of `QUANTITY_MAX`.

Test: `uv run pytest -q tests/integration/test_purchases_records.py`

## Step 5: CP-062 says there were other suppliers `[inline: no mk-exec, by the coordinator]`

Files: `modules/purchases/screens_invoice.py`, `modules/purchases/texts_es.py`, `specs/erp/mvp2b/spec.md`,
`tests/integration/test_purchases_assembly.py`.

When the person sees only some of the purchases, the visible suppliers are followed by CP-184 ("otros"). The decision
row E-D330 records steps 1 to 5.

Case: a partial view reads "<supplier>, otros", with no money; a full view is unchanged.

Test: `uv run pytest -q tests/integration/test_purchases_assembly.py`

## Step 6: The two missing payment tests `[inline: no mk-exec, by the coordinator]`

Files: `tests/integration/test_purchases_pay_ask.py`.

Cases: with no active account, "Pagar" answers CP-182. With more accounts than a list holds, "Otra cuenta" pages and a
second-page account can be picked.

Test: `uv run pytest -q tests/integration/test_purchases_pay_ask.py`
