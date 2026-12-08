# Plan: ERP sales, the rest of the mail steps (E5b)

What is left after Step 6 of `docs/plan-erp-quotations-b.md`, on branch `erp/quotations-b-mail`. Each step's full text
and cases are in the plan it names: read that step first. Its commit carries that plan's `Plan-Step` trailer as well
as this one's. The rules of part 1's "Preconditions" apply. Sales stays off, no deploy, no real mail sent.

Built already: the forged-bounce check (E-D357, checked on a real report) and `modules/sales/mail_draft.py`
(`compose`, and `save`, which returns the sent mail when the draft left from Gmail). The kernel sends over
`MailDraft.replaces` and never replaces a draft that is gone. `Seams.mail_turns` allows one Gmail job per quotation.

Notes for the steps below:

- A send's `record` is `"<quote id>:<version>"`; a thread's record is `"<quote id>"` (`mail_draft.save` registers it
  first, so the kernel's registration at send changes nothing). A bounce of an older version is known by this.
- `MailSender` has no seam yet: add `ModuleDeps.mail_sender`, a slot `kernel/wiring.py` fills once the modules'
  handlers are known. `Module.mail` must be set in Step 1, or `send` raises.
- The pending-send refusal belongs in `drafts.draft()`, so every edit screen obeys it; `screens_cancel` too.
- Money in favour moves on the connection the `sent` hook is given, with the quotation locked.
- The watch already records an unthreaded message as seen: Step 3 proves it with a test, Step 4 adds the claim hook.
- Open from PR #179, low: a send that keeps raising an unexpected error stays `sending`.

Shared with the purchases mail lane (`lane-expenses`, 2026-12-08): it was told to add the `MailSender` seam
(`ModuleDeps.mail_sender`, a `MailSenderSlot` that `wiring.py` fills) and reply attachments (`ReadMail.attachments`,
`CompanyMail.read_attachment`). Before Step 1 and Step 5, fetch and look for them on `origin/main` or its branch, and
use them instead of adding a second one.

## Step 1: sending `[inline: never send twice, judgment]`

Files: those of part 1's Step 13, plus `src/invoicebot/kernel/wiring.py` and `modules/sales/mail_events.py`.

- Part 1, Step 13, with E-D355. The mail handler registered here takes `bounced` and `message` too: do Step 2 next.

Test: `uv run pytest -q tests/integration/test_sales_send.py`

## Step 2: sent from Gmail, and bounces `[inline: never send twice, judgment]`

Files: those of part 1's Step 14.

- Part 1, Step 14.

Test: `uv run pytest -q tests/integration/test_sales_mail_events.py`

## Step 3: a customer's mail reaches sales `[inline: untrusted input, judgment]`

Files: those of part 2's Step 1.

- `docs/plan-erp-quotations-b-2.md`, Step 1.

Test: `uv run pytest -q tests/integration/test_kernel_mail_watch.py tests/integration/test_catalog_api_emails.py`

## Step 4: the draft from a customer's mail `[inline: untrusted input, screens]`

Files: those of part 2's Step 2.

- `docs/plan-erp-quotations-b-2.md`, Step 2.

Test: `uv run pytest -q tests/integration/test_sales_requests.py`

## Step 5: the customer's reply `[inline: untrusted input, judgment]`

Files: those of part 2's Step 3.

- `docs/plan-erp-quotations-b-2.md`, Step 3, with the parts its amendment left out of steps 4, 5 and 9.
- Finish: `py-code-reviewer` and `py-security-auditor` (Opus) on the whole branch, the full suite, PR, merge on
  `pr-ready` 0.

Test: `uv run pytest -q tests/integration/test_sales_replies.py`
