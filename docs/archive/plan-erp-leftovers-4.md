# ERP leftovers 4: nothing about an area goes out after it is lost

From PR #167. A module notice moved to Telegram, then taken back, is released by the sweep with no area check. The same
gap is on every send that happens later than the queueing: the sweep, a row waiting on Telegram, a backoff or
`SendLater` retry, a spaced release, a cover that ran out by its date, a deactivated person, a switched-off module.
So the check goes at the one point every row passes, `OutboxSender`, read on the database clock. `modules/sales` is not
touched.

**Left as is, on purpose**

- `AD-` texts: cover notices (AD-027, AD-029) go to people without `admin`, so the prefix says nothing about the area.
- Other `K-` texts and capture's rows: not about an area.
- A revoke while the channel call is in flight.
- A module added later is checked while enabled; checking it while switched off needs its line in the prefix table.

## Step 1: The sender asks whether the person may still read the row `[inline: access rule, user said no mk-exec]`

Files: `src/invoicebot/kernel/readers.py` (new), `src/invoicebot/queue/outbox.py`, `src/invoicebot/app.py`,
`specs/erp/mvp2b/spec.md` (E-D277), `tests/integration/test_kernel_readers.py` (new).

`kernel/readers.py` is the one home of the rule. A row under `CA-` needs `catalogo`, `GA-` `gastos`, `RC-` `recibos`,
`BA-` `admin`, plus the prefix of any enabled module of a business area. K-012 follows `may_still_read`. Anything else
passes. The owner and config admins hold every area; a deactivated person holds none. `OutboxSender` takes the check as
an argument and marks a refused row `dead` with `AREA_LOST`, before any transport, template or `take_back`.

Cases:

- Module notice moved to Telegram, taken back, area revoked, swept: dead, nothing sent.
- Moved and still pending on Telegram, area revoked: dead.
- Retry after a backoff, area revoked: dead.
- Cover ended by its date: dead. Deactivated person with a grant left: dead.
- Switched-off module's row, area revoked: dead.
- Area kept: sent. Owner with no grant: sent.
- Capture row (`BR-`), `AD-` row, row with no rule id: sent.
- Held summary whose area was lost: dead; still held: sent.

Test: `uv run pytest -q tests/integration/test_kernel_readers.py tests/integration/test_outbox_held.py tests/integration/test_outbox.py`

## Step 2: The release on a message uses the same rule `[inline: access rule, user said no mk-exec]`

Files: `src/invoicebot/kernel/held.py`, `src/invoicebot/queue/held.py`, `src/invoicebot/kernel/front_door.py`,
`src/invoicebot/kernel/wiring.py`, `tests/integration/test_kernel_held.py`.

`kernel/held.release` drops what `readers` refuses, in the release's own transaction and on the database clock, not at
the message's own time. `give_up` by prefix goes away.

Cases:

- The cases already in `test_kernel_held.py` keep their results.
- A cover that ended after the message was written and before it arrived: its held messages are dropped.

Test: `uv run pytest -q tests/integration/test_kernel_held.py tests/integration/test_kernel_readers.py`
