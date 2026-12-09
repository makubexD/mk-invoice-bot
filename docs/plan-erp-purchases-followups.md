# Plan: Compras follow-ups before turning it on

The four items of `docs/turn-on.md` §9 left by #199. Compras stays off; no deploy. New decision: E-D390.

Constraints: no change to `app.py`, `cli.py` or `erp_seams.py` (other branches are in flight). The migration is added
last, after `git merge origin/main`. The warehouse's difference mail keeps naming the purchase order only.

## Step 1: A follow-up mail survives a stop `[inline: no DeepSeek worker]`

Files: `src/invoicebot/kernel/mail_send.py`, `src/invoicebot/modules/purchases/thread_mail.py`,
`tests/integration/test_purchases_thread_mail.py`.

`MailSender.send` is split in two, with the same behaviour for its callers: `queue(conn, ...)` writes the `sending` row
in the caller's transaction (None when one is on its way), `attempt(task, row)` delivers it. `thread_mail.post` queues
in the screen's transaction and delivers after the commit, so the sweep sends what a stopped bot left.

Cases: the screen commits and the after-commit job never runs → the row is there and the sweep sends it once. A second
press while it is queued → CP-191, one row.

Test: `uv run pytest -q tests/integration/test_purchases_thread_mail.py tests/integration/test_kernel_mail_send.py`

## Step 2: Send a failed order mail again `[inline: no DeepSeek worker]`

Files: `purchases/mail_events.py`, `purchases/order.py`, `purchases/texts_es.py`, `specs/erp/mvp2b/spec.md`,
`tests/integration/test_purchases_order.py`.

A failed order mail says the order stays confirmed (CP-536) with "Enviar" and the card. "Enviar" (screen `reorder`)
posts CP-204 for the final version again, without confirming again.

Cases: failed order mail → CP-536 with the button. Tap → one mail in the thread, CP-064. Second tap, or after it left →
the card, nothing sent. Cancelled request → the card, nothing sent.

Test: `uv run pytest -q tests/integration/test_purchases_order.py tests/unit/test_purchases_texts.py`

## Step 3: A credit note is recorded once per supplier `[inline: no DeepSeek worker]`

Files: `purchases/records.py`, `purchases/screens_credit.py`, `purchases/texts_es.py`, `specs/erp/mvp2b/spec.md`,
`tests/integration/test_purchases_credit_notes.py`.

The check looks at every request of the supplier, under a transaction advisory lock on the supplier so two at once
cannot both pass. On another request it says which (CP-537); on this one, CP-215 as before.

Cases: same number on a second request of the supplier → CP-537, nothing filed. Same number from another supplier →
recorded.

Test: `uv run pytest -q tests/integration/test_purchases_credit_notes.py tests/unit/test_purchases_texts.py`

## Step 4: "Ver hilo" marks a sender it cannot vouch for `[inline: no DeepSeek worker]`

Files: `purchases/thread_mail.py`, `purchases/thread_view.py`, `purchases/mail_events.py`, `purchases/texts_es.py`,
`specs/erp/mvp2b/spec.md`, `tests/integration/test_purchases_thread.py`.

The "is this the supplier" check moves to `thread_mail.py`, used by both. An entry is marked (CP-538) unless it left
from our mailbox, or the mailbox vouches for the sender and the sender is the supplier or one of our people.

Cases: our sent mail, a verified supplier, a verified colleague → no mark. Unverified supplier address, verified
stranger → mark.

Test: `uv run pytest -q tests/integration/test_purchases_thread.py tests/integration/test_purchases_replies.py`

## Step 5: Later mails keep the thread's address `[inline: no DeepSeek worker]`

First `git merge origin/main`. Files: a new migration (`purchases_requests.sent_to text`),
`purchases/mail_records.py`, `purchases/send.py`, `purchases/records.py`, `purchases/thread_mail.py`,
`purchases/mail_events.py`, `tests/integration/test_purchases_thread_mail.py`.

The send claim keeps the address the request mail goes to. Follow-ups go to it, and a reply is compared with it. A row
without one (sent before this) uses the catalog's address.

Cases: the catalog address changes after sending → the order mail goes to the first one, and a reply from the first one
is the supplier's. Bounce, new address, send again → the new one.

Test: `uv run pytest -q tests/integration/test_purchases_thread_mail.py tests/integration/test_purchases_replies.py tests/integration/test_purchases_bounce.py tests/unit/test_migrations_single_head.py`

## Step 6: Docs `[inline: no DeepSeek worker]`

Files: `docs/turn-on.md`, `specs/erp/mvp2b/spec.md`.

§9 loses the four "Know before" items and the "Decide before turning on" question (decided: the difference mail names
the purchase order only). E-D390 records the four fixes.

Test: `npx prettier --check docs/turn-on.md specs/erp/mvp2b/spec.md`
