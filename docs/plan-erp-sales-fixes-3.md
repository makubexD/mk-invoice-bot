# Plan: sales fixes after PR #176, on the mail branch

Branch `erp/quotations-a-mail`, which already holds E5a Steps 1 and 11 to 14 (`docs/plan-erp-quotations-a.md`).
Coordinator's task of 2026-12-08: these fixes go in the same branch and the same PR. Sales stays off; no deploy.

Rules: never use `mk-exec`. Integration tests use this lane's `TEST_DATABASE_URL`. Public repo: invented data only.
A new decision takes the next free `E-D` id (E-D352 and E-D353 are taken by this branch; check every
`specs/erp/*/spec.md` on a fresh `origin/main` and the sibling worktrees). Done also means `uv run ruff check`,
`uv run ruff format --check`, `uv run mypy src` and `uv run lint-imports` pass.

## Finish

Review the whole branch diff against `origin/main` (local `main` is stale) with `py-code-reviewer` and, for the mail
parsing, outbound calls and OAuth account, `py-security-auditor`. Then PR, and merge on `pr-ready` 0.

Say in the PR body:

- A bounce is only taken from `mailer-daemon@googlemail.com`; a late report from the recipient's own server is
  ignored.
- The mail watch runs only when an enabled module has a mail handler, and none has one yet. E5b must also hand
  `MailSender` to its module (no seam for that yet).
- Migration 0039 adds `k_mail_sends.mail` (E-D353).
- The spike script is deleted.

## Step 1: "Nueva versión" with a higher total uses the money in favour `[inline: money rows, judgment]`

Files: `src/invoicebot/modules/sales/versions.py`, `payments.py`, `specs/erp/mvp2b/spec.md`,
`tests/integration/test_sales_versions.py`.

- The coordinator's answer to PR #176's open question: yes. When the new version becomes the one `owed` reads
  (check `records.current_version` first), apply the favour in the same transaction with the quotation locked, as
  `payments._apply_favor` does for a correction (E-D343); make it public. Record the decision in §6.
- Cases: higher total takes the favour (share grows, `favor_applied` audit row, favour reduced); equal or lower
  total moves nothing; a favour larger than the increase keeps the rest.

Test: `uv run pytest -q tests/integration/test_sales_versions.py tests/integration/test_sales_correct.py`

## Step 2: the missing correction test `[inline: money rows, judgment]`

Files: `tests/integration/test_sales_correct.py`.

- A correction that removes the quotation holding the money in favour from the payment's shares: that quotation's
  favour ends at 0 and it is settled again; the quotation that now takes the payment gets the extra. A second case
  where part of the favour had already moved into the removed quotation's share (E-D343). If a case fails, fix
  `payments.rewrite`.

Test: `uv run pytest -q tests/integration/test_sales_correct.py`

## Step 3: the Drive-down answer and E-D312 `[inline: user-facing copy]`

Files: `src/invoicebot/modules/sales/screens_pay.py`, `texts_es.py` if needed, `specs/erp/mvp2b/spec.md`,
`tests/integration/test_sales_payments.py`.

- With Drive down, an answer can read "faltan 0.00" (`screens_pay.py` near line 547, VE-095 or VE-096 chosen from
  `answer`). A payment that leaves nothing owed must never print a zero amount owed. Add the test first.
- E-D312 says VE-095 "keeps the same two buttons": count what the handler sends and make the decision's text name
  those buttons.

Test: `uv run pytest -q tests/integration/test_sales_payments.py`
