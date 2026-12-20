# E4e `erp-bank-mail`: statements taken from the mailbox

Spec: [mvp4a](../specs/erp/mvp4a/spec.md), "Statements from the mailbox" (R-G49 to R-G53). Screens:
[mockups-bank-mail.md](mockups-bank-mail.md). Approved 2026-12-20 (79=A, 80=A, 81=A). Behind the bank switch; off
until a sender is set; synthetic data only. File names come from `modules/bank/names.py` through the upload path:
no new module or text holds a name pattern.

Open PRs #608 (migration 0073, BA-029 to BA-031) and #609 (file-name setting) also edit `intake.py`, `api.py` and
`texts_es.py`. Merge `origin/main` before step 6, and before the PR rechain `down_revision` to main's head.

## Step 1: texts `[inline: user-facing copy]`

- Files: `modules/bank/texts_es.py`, `specs/erp/mvp4a/spec.md`, `tests/unit/test_bank_texts.py`.
- BA-032 filed, BA-033 filed and none left, BA-034 already had it, BA-035 locked, BA-036 not a statement (wrong
  currency too), BA-037 not a whole month (open month too), BA-038 gave up, BA-039 setting name, BA-042 setting
  help, BA-043 the reminder while the mail is on, BA-517 ask in the app, BA-518 download and send, BA-519 closing
  sentence.
- Test: `uv run pytest -q tests/unit/test_bank_texts.py`.

## Step 2: the settings `[worker]`

- Files: `modules/bank/settings.py`, `modules/bank/api.py`, `tests/unit/test_bank_settings.py`.
- `BankSettings.mail_sender: str = ""` (empty = off; a bare address by `kernel` `is_mail_address`, stored
  lower-cased). `BankAccount.by_mail: bool = False`. Item `bank.mail_sender` under Archivos (BA-039, BA-042).
- Cases: empty valid; `A@B.PE` stored `a@b.pe`; `Name <a@b.pe>`, `a b`, `a@` refused; `by_mail` defaults false.

## Step 3: the account's "by mail" switch in /admin `[worker]`

- Files: `kernel/live_settings.py`, `modules/admin/settings_screens.py`, `modules/admin/settings_records.py`,
  `modules/admin/texts_es.py`.
- `by_mail` joins `ACCOUNT_FIELDS`; the account card shows it and a button turns it on or off, like `active`.
- Test: the admin settings tests for accounts; a stored account without `by_mail` reads as off.

## Step 4: the reminder says what to do per account `[worker]`

- Files: `modules/bank/reminder.py`, `tests/unit/test_bank_reminder.py`.
- With `mail_sender` set, a last-month line is `label: <BA-517 or BA-518>` and an older-months line gets
  ` · <BA-517 or BA-518>`; BA-519 follows the list when a missing account is `by_mail`. Off: unchanged.
- Cases: off; on with only mail accounts; on with a mix; on with only hand accounts (no BA-519); older months.

## Step 5: the waiting list and the claim `[worker]`

- Files: `migrations/versions/0074_bank_mail_files.py`, `modules/bank/store.py`, `modules/bank/mail.py` (new),
  `tests/integration/test_bank_mail.py` (new).
- Table `bank_mail_files`: `message_id text PRIMARY KEY`, `received_at timestamptz NOT NULL`,
  `attempts int NOT NULL DEFAULT 0`, `done_at timestamptz`. Store: add (second add changes nothing), pending
  (oldest first), count a failure and return the count, finish.
- `mail.py`: a `MailHandler` whose `sent`, `failed`, `message`, `bounced` do nothing, plus `claim`: true and one
  row only when `mail_sender` is set, equals `mail.sender.lower()`, `mail.verified`, not `mail.sent`, no
  `SPAM`/`TRASH` label, and an attachment name ends in `.pdf` (any case). No subject or body is read or stored.
- Cases: taken; off; other sender; sender that only contains the address; not verified; sent by us; SPAM; TRASH;
  no PDF name; oversized (no names); same message twice (one row).

## Step 6: one filing path for uploads and mail `[inline: design of the answer seam in intake]`

- Files: `modules/bank/intake.py`, `tests/integration/test_bank_intake.py` (only if a new case is needed).
- `intake.Source`: `received_at`, `filed_by`, `context(task, conn) -> Answers`, and the outcome replies `locked`,
  `not_statement`, `wrong_currency`, `not_whole_month`, `filed`, `already_filed`. `intake.Answers` is the part of
  `ModuleContext` filing uses (`texts`, `conn`, `focus`, `reply`, `notify`, `audit`, `set_focus`, `close_focus`).
  `intake.file_statement(task, source, data, settings, seams)` unlocks, matches and files; the upload is one
  `Source`. The upload's behaviour and tests do not change.

## Step 7: process the list `[worker:medium]`

- Files: `modules/bank/mail.py`, `tests/integration/test_bank_mail.py`.
- A mail `Source`: answers go to `task.owner` by `task.notify`, `filed_by="mail"`, audit by `kernel.store.audit`
  with actor `mail`, no focus. Each outcome of the mail's last PDF finishes the row in the same transaction.
- The run: for each pending row `CompanyMail.attachments`; PDFs by name, each no larger than the cap passed in;
  `file_statement` one at a time under the lock passed in. A PDF over the cap: BA-038 without opening it; no PDF
  left: BA-038. `SignInNeeded` counts nothing and
  raises `TaskDegraded`; any other exception counts one failure and logs its type only; at 5: BA-038, finished.
- Cases: filed (`filed_by = 'mail'`, audit row); month in the book (no upload, BA-034); file only in Drive (row
  written, no upload); locked; wrong currency; not a statement; open month; two PDFs; PDF over the cap; no file
  left; Drive down once then up; five failures; lines read and admins told of a mismatch; no subject, body or
  attachment name in any outbox text or log record.

## Step 8: wire it `[worker]`

- Files: `modules/bank/api.py`, `modules/bank/handler.py`, `kernel/wiring.py`, `erp_seams.py`.
- `ModuleDeps.mail_pdf_bytes`, set in `with_company_mail` from `limits.media.max_bytes.pdf`. `build` shares one
  `asyncio.Lock` with `BankHandler`, and when `erp.mail` and `deps.company_mail` are set gives the module `mail=`
  and `PeriodicTask("bank_mail", poll_minutes)`; otherwise the module is as today.
- Test (in `tests/integration/test_bank_mail.py`): a mail goes through the watcher and the task with the fake
  mailbox and Drive and is filed; mail that arrived before the sender was set is not taken.

## Step 9: documents `[worker]`

- Files: `docs/manual/erp-modules.md`, `docs/plan-erp.md`, `docs/plan-erp-bank-turnon.md`,
  `docs/owner-questions.md`.
- How to turn it on (sender in /admin, `by_mail` per account, the `mail` section of `erp.yaml`, the password
  secret). Questions 79 to 81 decided A.
