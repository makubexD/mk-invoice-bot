# Plan: ERP purchases mail, review fixes (E5c)

The two Medium findings left open on PR #181. Rules are those of `docs/plan-erp-quotations-c-mail.md`: `purchases`
stays off, no deploy, no real mail. `erp/quotations-b-mail` also edits `kernel/mail_send.py`: rebase on `origin/main`
before the PR.

Done 2026-12-08. The sender compared is the mail's `From`, not an authenticated one, against the catalog's address of
today (E-D374).

## Step 1: a reply from another address is not shown as the supplier `[inline: security judgment]`

Files: `src/invoicebot/modules/purchases/mail_events.py`, `texts_es.py`, `specs/erp/mvp2b/spec.md`,
`tests/integration/test_purchases_replies.py`.

- Compare the reply's authenticated sender with the supplier's quote address on that request. The same address, or the
  same domain when that domain is not a public mail provider, keeps today's notice.
- Any other sender in the thread: the notice names the address that wrote and never says the supplier answered; no
  button that reads or files its attachment. Record the rule as a new E-D entry.
- Cases: same address (today's notice); another address of the supplier's own domain (today's notice); another
  address of a public provider (unknown-sender notice); another domain (unknown-sender notice).

Test: `.venv/bin/pytest tests/integration/test_purchases_replies.py -q`

## Step 2: an unexpected send error stops after the attempt cap `[inline: never send twice, judgment]`

Files: `src/invoicebot/kernel/mail_send.py`, `tests/integration/test_kernel_mail_send.py`.

- An unexpected exception from a send counts toward `MAX_ATTEMPTS` like a known one: backoff, then the row ends as
  failed with the same hook and notice, so the request can be cancelled or ordered again. Log it with its traceback.
- A retry still looks the send up first, so nothing is sent twice. Cancellation is not caught.
- Cases: an unexpected error below the cap is retried later; at the cap the send fails and `is_sending` is false; an
  error raised after the mail left is found by the look-up and not sent again.

Test: `.venv/bin/pytest tests/integration/test_kernel_mail_send.py -q`
