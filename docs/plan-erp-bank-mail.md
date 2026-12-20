# E4e `erp-bank-mail`: statements taken from the mailbox

Spec: [mvp4a](../specs/erp/mvp4a/spec.md), "Statements from the mailbox" (R-G49 to R-G53). Screens:
[mockups-bank-mail.md](mockups-bank-mail.md). **Do not build** until the owner has seen the mock-ups and answered
questions 79 to 81. Behind the bank switch; off until a sender is set; synthetic data only.

## Step 1: texts `[inline: user-facing copy]`

- Files: `src/invoicebot/modules/bank/texts_es.py`, `specs/erp/mvp4a/spec.md` (the `BA-` table).
- Add the texts of the mock-ups: BA-027 (filed), BA-028 (already filed), BA-029 (locked), BA-030 (not a statement),
  BA-031 (not a whole month), BA-032 (gave up), BA-033 (setting name), BA-034 (account field), BA-517 ("pídelo en la
  app del banco"), BA-518 ("descárgalo y envíamelo"), BA-519 (the closing sentence).
- Test: `uv run pytest -q tests/unit/test_texts_es.py` (adjust the name to the catalog tests that exist).

## Step 2: the two settings `[worker]`

- Files: `modules/bank/settings.py`, `modules/bank/api.py`, `tests/unit/test_bank_settings.py`.
- `BankSettings.mail_sender: str = ""` (empty = off; a bare address, stored lower-cased; anything else is refused).
  `BankAccount.by_mail: bool = False`. Admin items: `bank.mail_sender` under Archivos, `by_mail` in the account
  editor (`AccountKind`).
- Cases: empty is valid; `A@B.PE` is stored `a@b.pe`; `Name <a@b.pe>`, `a b`, `a@` are refused; `by_mail` defaults to
  false and survives a stored account change.

## Step 3: the reminder says what to do per account `[worker]`

- Files: `modules/bank/reminder.py`, `tests/unit/test_bank_reminder.py`.
- With `mail_sender` set, each missing line ends with BA-517 or BA-518 by `by_mail`, and BA-519 follows the list when
  a missing account is `by_mail`. With it empty the message is unchanged.
- Cases: off; on with only mail accounts; on with a mix; on with only hand accounts (no BA-519); older months (BA-003).

## Step 4: the waiting list `[worker]`

- Files: `migrations/versions/0073_bank_mail_files.py`, `modules/bank/store.py`, `tests/integration/test_bank_store.py`.
- Table `bank_mail_files`: `message_id text PRIMARY KEY`, `received_at timestamptz NOT NULL`,
  `attempts int NOT NULL DEFAULT 0`, `done_at timestamptz`. Functions: add (a second add changes nothing), pending
  (oldest first), count a failure, finish.
- Take the next free revision number at the time.

## Step 5: file without a sent message `[inline: design of the answer seam in intake]`

- Files: `modules/bank/intake.py`, `tests/integration/test_bank_intake.py`.
- `_file`, `_record` and `_already_filed` take where the file came from (received time, `filed_by`, how to answer
  and audit) instead of the `InboundMessage`. The upload path behaves as before; its tests are not changed.

## Step 6: claim the mail `[worker]`

- Files: `modules/bank/mail.py` (new), `tests/integration/test_bank_mail.py` (new).
- A `MailHandler` whose `sent`, `failed`, `message` and `bounced` do nothing, plus `claim`: takes a mail only when
  `mail_sender` is set and equals `mail.sender`, `mail.verified`, not `mail.sent`, and an attachment name ends in
  `.pdf` (any case). It adds the row in the caller's transaction and does no other work.
- Cases: taken; off; other sender; not verified; no PDF; sent by us; the same message twice (one row).

## Step 7: process the list `[worker:medium]`

- Files: `modules/bank/mail.py`, `modules/bank/intake.py`, `tests/integration/test_bank_mail.py`.
- A task reads each pending row: `CompanyMail.attachments`, the PDFs no larger than the media PDF cap, then the same
  unlock, match, file and lines path as an upload, one at a time under the intake lock. Answers go to the owner by
  `notify`. `StorageUnavailable`, `TimeoutError` and `RuntimeError` count one failure; at 5 the owner gets BA-032 and
  the row is finished. Every other outcome finishes the row.
- Cases: filed (row `filed_by = 'mail'`); month already in the book or in Drive (no upload, BA-028); locked (BA-029);
  not a statement (BA-030); open month (BA-031); two PDFs; no file left (BA-030); Drive down once then up; five
  failures.

## Step 8: wire it `[worker]`

- Files: `modules/bank/api.py`, `kernel/wiring.py` only if the handler needs a seam, `tests/integration/test_bank_mail.py`.
- `build` gets `mail=` and a `PeriodicTask` every `erp.mail.poll_minutes` when the company mailbox is wired; without
  it the module runs as today and logs nothing per tick.
- Case: a claimed mail is filed end to end through the watcher with the fake mailbox and Drive.

## Step 9: documents `[worker]`

- Files: `docs/manual/erp-modules.md`, `docs/plan-erp.md`, `docs/plan-erp-bank-turnon.md`.
- How to turn it on (sender in /admin, `by_mail` per account, the `mail` section of `erp.yaml`, the password secret).
