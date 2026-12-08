# Exports hardening before the module is turned on

The open points of PR #192. Spec: `specs/erp/mvp3/spec.md` (R-E31 to R-E35); each step amends its rule, texts (§5)
and decision (§6, from E-D481). `exports` stays off. Steps run inline (no worker).

Left as is: only forwarder-list addresses are read in a booking thread; a verified earlier message is enough for an
address to count as known. `exports/screens.py` already uses `ScreenTable`.

## Step 1: A mail too big to read says so `[inline: no worker]`

Files: `kernel/mail.py`, `erp_google/company_mail.py`, `modules/exports/mail_in.py`, `mail_files.py`, `texts_es.py`.

`ReadMail.oversized`, set by `_headers_only`. A forwarder's or the customer's oversized mail in an operation waits like
one with files; `mail_files` tells EM-087 and marks it read in one transaction. Covers a mail held for "which
operation?". E-D481.

Test: `uv run pytest -q tests/unit/test_erp_google_company_mail.py tests/integration/test_exports_mail_files.py`

## Step 2: A file that keeps failing to save stops `[inline: no worker]`

Files: `migrations/versions/0047_exports_mail_limits.py` (`attempts`, `unverified`), `records.py`, `mail_files.py`,
`texts_es.py`.

A refused save gives up at once; an unavailable one after 10 runs (about 10 minutes). Giving up tells EM-088 and stops
the retries. E-D482.

Test: `uv run pytest -q tests/integration/test_exports_mail_files.py`

## Step 3: A reply's addresses are read from headers only `[inline: no worker]`

Files: `kernel/mail.py`, `erp_google/company_mail.py`, `mail_out.py`, `tests/integration/mail_rig.py`.

`CompanyMail.thread_headers`: one metadata request for the thread, with sender, recipients, labels, report and
verified. Headers keep their order, so only Gmail's topmost `Authentication-Results` counts and a second `From` is
unverified. `addressed` uses it in place of downloading each message. E-D483.

Test: `uv run pytest -q tests/unit/test_erp_google_company_mail.py tests/integration/test_exports_mail_send.py`

## Step 4: A bounced documents mail offers the send again `[inline: no worker]`

Files: `mail_out.py`.

A bounced `documents` send clears `sent_at` when it carried the current list of an open operation. A newer list is
left alone; versions stay closed. E-D484.

Test: `uv run pytest -q tests/integration/test_exports_mail_send.py`

## Step 5: Unverified senders raise at most 3 open questions `[inline: no worker]`

Files: `records.py`, `mail_in.py`, `texts_es.py`.

A question from an unverified sender is marked. With 3 unanswered, no more are asked and the mail is not recorded, so
its thread may still ask later; the third comes with EM-089. Verified senders are not counted. E-D485.

Test: `uv run pytest -q tests/integration/test_exports_mail_link.py`

## Step 6: Exports takes the kernel's `By` `[inline: one import]`

Files: `modules/exports/audit.py`.

Import `By` from `kernel.store`.

Test: `uv run mypy src && uv run lint-imports`
