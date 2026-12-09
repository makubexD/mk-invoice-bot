# E7 inbox plan

Spec: `specs/erp/inbox/spec.md`. The module ships off. The repo is public: invented names, `.example` addresses.
Steps 1 to 3 touch only new files and the mail watcher. Step 4 merges `origin/main` first, so the migration number
follows main.

## Step 1: shown text of a stranger's mail `[inline: owner ruled out the worker]`

Files: `src/invoicebot/modules/inbox/__init__.py`, `src/invoicebot/modules/inbox/shown.py`,
`tests/unit/test_inbox_shown.py`.

`line(text, limit)`: one line, printable only, links and chat formatting removed, cut with "…". Cases: URL and
`www.` removed; newline and direction override become a space; `*_~` removed; a long text is cut to `limit`;
empty stays empty (R-I5).

Test: `uv run pytest -q tests/unit/test_inbox_shown.py`

## Step 2: ids and texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/inbox/ids.py`, `src/invoicebot/modules/inbox/texts_es.py`,
`tests/unit/test_inbox_texts.py`.

Name `inbox`, area `admin`, command `correo`, a free button prefix, the catalog BZ of the spec. Test: the catalog
builds and every text fits a message.

Test: `uv run pytest -q tests/unit/test_inbox_texts.py`

## Step 3: the watcher's last-in-line hook `[inline: kernel seam]`

Files: `src/invoicebot/kernel/leftover_mail.py`, `src/invoicebot/kernel/mail_watch.py`, the mail watcher's test.

A runtime-checkable `LeftoverKeeper` protocol: `keep(task, conn, mail) -> bool`. `_offer` asks the claimers first
and only then the keepers, whatever the handler order. Cases: a keeper listed first does not get a claimed mail;
it gets an unclaimed one and is named in `routed_to`; it never gets own, sent or report mail (R-I2, E-D640).

Test: `uv run pytest -q tests/integration/test_kernel_mail_watch.py`

## Step 4: tables and records `[inline: migration after the merge]`

Files: `migrations/versions/00NN_inbox.py`, `src/invoicebot/modules/inbox/records.py`,
`tests/integration/test_inbox_records.py`.

`git merge origin/main` first. Tables `inbox_mail` and `inbox_ignored`, expand only. Store functions: keep (not
when ignored, once per message), pending page and count (30 days), new since a day, get, mark seen, mark linked,
ignore, ignored list, remove, last link of a thread or sender (R-I3, R-I6, R-I8, R-I9, R-I11).

Test: `uv run pytest -q tests/integration/test_inbox_records.py`

## Step 5: the module and its intake `[inline: kernel wiring]`

Files: `src/invoicebot/modules/inbox/intake.py`, `module.py`, `screens.py`, `src/invoicebot/modules/__init__.py`,
`.importlinter`, whatever lists module names for `/admin`, `tests/integration/test_inbox_intake.py`.

The mail handler keeps a leftover mail through `shown`; its four send methods do nothing. `build` refuses without
the company mailbox (R-I1, R-I4). `/correo` shows BZ-010 or BZ-011.

Test: `uv run pytest -q tests/integration/test_inbox_intake.py` and `uv run lint-imports`

## Step 6: list, card, seen, ignore `[inline: user-facing screens]`

Files: `src/invoicebot/modules/inbox/screens.py`, `texts_es.py`, `tests/integration/test_inbox_screens.py`.

Pages of five, the card with the warning of an unverified sender, "Ya está visto", "Ignorar remitente" with its
confirmation, the ignored list and removal. A press on a mail no longer pending answers BZ-042. A person without
the admin area is refused (R-I1, R-I6 to R-I9).

Test: `uv run pytest -q tests/integration/test_inbox_screens.py`

## Step 7: the expenses door for a mail's files `[inline: crosses modules]`

Files: `src/invoicebot/modules/expenses/mail_filing.py`, `src/invoicebot/modules/expenses/api.py`,
`tests/integration/test_expenses_mail_filing.py`.

One function files a list of files into an expense: the first as invoice when asked and the number, total and
currency are readable, the rest as other documents; a type expenses does not file or an oversize file is skipped.
It returns the names saved, whether the invoice was filed and what was skipped (R-I10, R-I12).

Test: `uv run pytest -q tests/integration/test_expenses_mail_filing.py`

## Step 8: Vincular `[inline: network after commit]`

Files: `src/invoicebot/modules/inbox/screens_link.py`, `texts_es.py`, `module.py`, `.importlinter`,
`tests/integration/test_inbox_link.py`.

Only with `expenses` on: pick an expense without invoice, answer BZ-032, then a job after commit downloads the
files and calls the door. The suggested expense comes first on the card. Unreachable Gmail or Drive answers
BZ-035 and leaves the mail pending; a second press never files twice (R-I10 to R-I12).

Test: `uv run pytest -q tests/integration/test_inbox_link.py`

## Step 9: the morning line `[inline: kernel summary]`

Files: `src/invoicebot/kernel/summary.py`, `src/invoicebot/modules/inbox/summary.py`, `module.py`,
`tests/integration/test_inbox_summary.py`.

The summary also reads sources of the `admin` area. One line with the count of the last day's pending mails; none
when there are none; the colleague without the admin area never gets it (R-I13).

Test: `uv run pytest -q tests/integration/test_inbox_summary.py tests/integration/test_kernel_summary.py`

## Step 10: docs `[inline: docs]`

Files: the ERP config example, `docs/plan-erp.md`, `docs/architecture.md`, the turn-on guide.

How to turn it on (needs the `mail` section; linking needs `expenses`). Check `config/` docs and any test that
lists every module.

Test: `uv run pytest -q tests/unit`
