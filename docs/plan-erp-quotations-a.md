# Plan: ERP quotations, shared seams (E5a `erp-notices`)

Spec: `specs/erp/mvp2b/spec.md`, phase E5a only: R-Q1 to R-Q20, the number series of R-Q22, §3, §4 (the `k_` tables
and `expenses_` changes), §5 "Kernel and Admin", E-D144 and E-D180. E5b and E5c get their own plans. Lane
`quotations`.

## Preconditions

Check all of these before Step 1. If one does not hold, stop and say which.

| Needed          | What this plan uses from it                                                                                                 |
| --------------- | --------------------------------------------------------------------------------------------------------------------------- |
| Admin A1 merged | `k_texts`, the live text mapping, `Catalog.kinds` and `Catalog.samples`, `AD-104` "Volver" (spec `specs/erp/admin/spec.md`) |
| Admin A2 merged | catalog ids for labels and value words, and the text kinds E5 adds (row description, list title, summary line, value word)  |
| Admin A3 merged | `k_settings`; a module declares its settings and reads them through the live view, updated after each commit (E-D172)       |
| Admin A4 merged | the time and choice kinds (so `notices.summary_at` is editable in Ajustes → Horarios), `k_people.email` in Personas (R-Q14) |
| E3, E4a         | merged (done)                                                                                                               |
| E-D092, E-D093  | settled by the owner (R-Q16 writes in the same bank book)                                                                   |
| Owner, Step 1   | asked inside Step 1, once its scope code is in: the sign-in of P4 and a yes for the spike's three real mails                |

Not needed to build E5a, needed before E5b goes live: a `mk-sunat-api` release with the exchange rate (Step 6), and
P1 to P8 of the spec.

Rules for every step: never use `mk-exec`. ERP code never edits `pipeline/` or `rules/`. Read the admin phases' real
names before writing a step that uses them; this plan names behaviour, not their functions. Done also means
`uv run ruff check src tests scripts migrations`, `uv run ruff format --check src tests scripts migrations`,
`uv run mypy src` and `uv run lint-imports` pass. Integration tests need Postgres, with this lane's own
`TEST_DATABASE_URL`. Every test docstring starts with its requirement id. Public repo: only invented data,
`example.com` or `.invalid` addresses, no real ids. A new text goes in its module's catalog with its default from §5
(R-Q1), with its sample, and labels marked as labels. A new setting is declared with §3's default (R-Q2). Every
change writes an audit row (R-Q20). No new import between modules. A new decision takes the next free `E-D` id when
its step runs (check every `specs/erp/*/spec.md` on a fresh `origin/main`); this plan calls the three it adds "the
spike decision", "the schema additions" and "hold-at-send".

## Step 1: spike, does Gmail keep the bot's Message-ID `[inline: needs the owner's yes and a real mailbox]`

Files: `scripts/spike_gmail_message_id.py`, `src/invoicebot/kernel/config.py`, `src/invoicebot/auth/providers.py`,
`src/invoicebot/cli.py`, `tests/unit/test_google_scopes.py`, `tests/unit/test_kernel_config.py`,
`specs/erp/mvp2b/spec.md`.

- The sign-in must be able to ask for the scope first: `ErpConfig` forbids unknown keys, so add `mail` (optional:
  `account`, `poll_minutes` default 5, at least 1); add `GMAIL_COMPOSE_SCOPE`; the `mail.account` gets it and
  `gmail.readonly` through the ERP scopes `cli.py` builds, and must be pinned in `google.accounts` (E-D091). Cases:
  scopes asked only when `mail` is set; an account shared with `expenses` gets both sets once.
- Check too whether the saved, unsent draft already matches `rfc822msgid:` and `in:sent`, and which labels it has.
- Write the script first and run it against `httpx.MockTransport` to prove the request shapes. A fake cannot answer
  the question, so **stop and ask before any real send**: one question for the account's sign-in (P4) and all three
  mails.
- With a yes, from the company mailbox to an address the owner names: (1) draft with a bot-made `Message-ID` and an
  `X-Invoicebot-Send` header carrying the same value, send, read the sent message's headers; (2) a reply in that
  thread: `In-Reply-To`, `References`, `threadId` and both headers; (3) a mail to an address at a domain that does
  not exist: the delivery report's sender, content type, thread and where it names the original. For mail (1) also
  note whether the message id changes at `drafts.send` and which history records the send produces.
- Record the result in §6 as the spike decision, with header names and shapes only: no address, id or body.
- **Kept:** the Sent lookup of R-Q9 searches `in:sent rfc822msgid:`.
- **Replaced by Gmail:** the bot's value lives in `X-Invoicebot-Send`; the lookup lists `in:sent` since the row's
  `created_at` and compares that header. Amend R-Q9, R-Q11 and §4 in the same commit. Only the Gmail adapter
  (Step 11) differs between the two.
- No yes, or no scopes yet: stop here. Steps 11 to 14 depend on the answer; the others may be run first by asking.
- Delete the script after recording the result.

Test: `uv run pytest -q tests/unit/test_google_scopes.py tests/unit/test_kernel_config.py` and the script's run
against the mock.

## Step 2: the E5a migration `[inline: owner rule, no worker]`

Files: `migrations/versions/<next>_quotations_seams.py`, `tests/integration/test_schema.py`,
`specs/erp/mvp2b/spec.md`.

- The revision follows the head when this step runs (`uv run alembic heads`). One migration for the phase, plain SQL.
- Tables of §4: `k_notice_sent`, `k_held_messages`, `k_held_template`, `k_mail_threads`, `k_mail_seen`,
  `k_mail_cursor`, `k_mail_sends`, `k_numbers`. Additions, written into §4 and recorded in §6 as the schema additions:
  `k_held_messages.outbox_id` bigint UNIQUE (a retried outbox row is held once); on `k_mail_sends`, `attempts`,
  `next_try_at` (the retries of R-Q9 survive a restart), `thread_id`, a nullable `draft_id` and a unique index on
  (`module`, `record`) where `state = 'sending'` (one live send per record); `k_mail_failures` (`message_id`
  primary key, `attempts`) for a mail the watch cannot route; `expenses_expenses.folder_suffixed` boolean default
  false (Step 17).
- `expenses_payments.direction` (`out`, `in`, default `out`); `expenses_book_rows.kind` (`expense`, `income`,
  default `expense`) and `ref`. Replace `expenses_book_rows_check` by
  `CHECK (origin <> 'bot' OR payment_id IS NOT NULL OR kind = 'income')`.
- The previous image must run against this schema: every new column has a default or is nullable.
- Cases: the new tables and columns exist; a bot book row with no payment is refused as `expense` and accepted as
  `income`; a second held row with the same `outbox_id` and a second `sending` row for one record are refused.

Test: `uv run pytest -q tests/integration/test_schema.py tests/unit/test_migrations_single_head.py`

## Step 3: the other host config and the runbook `[inline: config and security]`

Files: `src/invoicebot/kernel/config.py`, `config/erp.example.yaml`, `docs/runbook.md`,
`tests/unit/test_kernel_config.py`.

- Add `operations_folder_id` (optional) and `notices` (optional: `whatsapp_template` with `name` and `language`).
  The `sales.*` keys of §3 are E5b's. `mail` came in Step 1: no mail section means no scope, watcher or mail port.
- Runbook: sign the account in again for the new scope; the new keys; a rollback to an older image needs them
  removed first (it would turn every ERP module off).
- Cases: each key read; unknown key refused; the example file loads.

Test: `uv run pytest -q tests/unit/test_kernel_config.py`

## Step 4: the number series `[inline: owner rule, no worker]`

Files: `src/invoicebot/kernel/numbers.py`, `tests/integration/test_kernel_numbers.py`.

- `next_number(conn, prefix, year, folder_names) -> str` (R-Q22): under the year's row lock, one more than the
  higher of `k_numbers.last_n` and the numbers at the start of the folder names; three digits, four past 999. Never
  commits. The caller reads the operations folder before it opens the transaction.
- Cases: empty → `COT-2027-001`; folders up to `COT-2027-012 ...` → 013; a folder of another year or with no number
  ignored; `last_n` above the folders wins; 999 → `COT-2027-1000`; two concurrent transactions give two numbers;
  a rolled-back one leaves no gap.

Test: `uv run pytest -q tests/integration/test_kernel_numbers.py`

## Step 5: storage additions `[inline: owner rule, no worker]`

Files: `src/invoicebot/kernel/storage.py`, `src/invoicebot/erp_google/drive.py`,
`src/invoicebot/erp_google/sheets.py`, the Google calls they need in `src/invoicebot/sinks/`, their tests and fakes.

- `Folders`: `copy_file(file_id, folder_id, name) -> str`, `rename_folder(folder_id, name)`. `SheetValues`:
  `export_tab_pdf(spreadsheet_id, tab) -> bytes` (size capped), `read_named(spreadsheet_id, name)`,
  `write_named(spreadsheet_id, name, rows)` (R-Q13). Same error mapping as the methods there.
- `rename_folder` documents that the caller passes only a folder the bot created (R-G10).
- The Sheets API exports no single tab: look the tab's `gid` up and use the spreadsheet's `export?format=pdf&gid=`
  address, on the allowed Google hosts only.
- Add the methods to every test double of the two protocols (`grep -rn 'def ensure_folder' tests`).
- Cases with `httpx.MockTransport`: each request's method, path and body; a 404 → `StorageRefused`; a 503 →
  `StorageUnavailable`; a PDF over the cap refused before it is read whole.

Test: `uv run pytest -q tests/unit/test_erp_google_drive.py tests/unit/test_erp_google_sheets.py`

## Step 6: `SunatPort.exchange_rate` `[inline: owner rule, no worker]`

Files: `src/invoicebot/sunat/port.py`, `fake.py`, `credits.py`, `mk_adapter.py`, their tests.

- `exchange_rate(day: date) -> Decimal`: SUNAT's USD selling rate for `day`, else the last before it;
  `SunatUnavailable` when none can be read (R-Q15). `RecordingPort` passes it through; the fake returns a fixed rate.
- `mk-sunat-api` has no exchange rate today, so the real adapter raises `SunatUnavailable` with a `shortcut:`
  comment. The library release and the pin bump are their own change, before E5b goes live. Say so in the PR body.
- Add it to every other double of the port.
- Cases: fake's rate; recorder passes day and result; the adapter raises `SunatUnavailable`.

Test: `uv run pytest -q tests/unit/test_sunat_fake.py tests/unit/test_sunat_recording_port.py tests/integration/test_sunat_credits.py tests/unit/test_sunat_mk_adapter.py`

## Step 7: notice types and routes `[inline: owner rule, no worker]`

Files: `src/invoicebot/kernel/notices.py`, `src/invoicebot/kernel/texts_es.py`,
`tests/integration/test_kernel_notices.py`.

- The seven types of R-Q3 with their offered routes and defaults, one table in this module; each is the setting
  `notices.<type>`. Texts K-102 to K-111 and K-508 to K-510.
- `route_of(conn, type)`, and `send_notice(task_or_message_context, conn, type, recipients, ...)`: `now` queues once
  per recipient (duplicates removed, the actor left out when the caller names one); `summary` and `off` queue
  nothing. A failure notice has no type and is not sent through here. Who the recipients are (R-Q4) is the calling
  module's job; `admins` (owner and `admin: true`) has one helper here.
- Cases: each default; a stored route wins; a route the type does not offer is ignored for the default; the same
  person twice gets one message; the actor gets none; `off` queues nothing.

Test: `uv run pytest -q tests/integration/test_kernel_notices.py`

## Step 8: WhatsApp messages held outside the window `[inline: channel behaviour, judgment]`

Files: `src/invoicebot/kernel/held.py`, `src/invoicebot/channels/whatsapp/transport.py`,
`src/invoicebot/kernel/front_door.py`, `src/invoicebot/wiring/whatsapp.py`,
`src/invoicebot/channels/whatsapp/parse.py`, `payloads.py`, tests, `specs/erp/mvp2b/spec.md`.

- Hold when the message is sent, not when it is queued, so a window that closes in between is covered (record it
  in §6 as hold-at-send). The transport gets an optional holder port (a `Protocol` beside it; `channels/` imports nothing from
  `kernel`). A module message is one whose `rule_id` is an id of the ERP text catalogs; the outbox payload does not
  change, since `OutboundMessage` forbids unknown fields and an older image must read it.
- Window closed (or Meta answers `WindowExpired`) for a module message: store body and buttons in
  `k_held_messages` once per `outbox_id`; send the configured notice template, with no parameters, unless
  `k_held_template` has the person; record it only after Meta accepted it; the outbox row counts as sent (R-Q8).
  No template configured: fail as today. Documents and capture's `BR-` messages are unchanged (BR-S04).
- The transport looks the `outbox_id` up in `k_held_messages` first: a held row's body is never sent by it, even if
  the window has opened; released → counts as sent; unreleased → only the template, if none is recorded.
- Store the held row under the person's advisory lock (`LOCK_PREFIX + profile_id`) and read the window again inside
  it; open → send normally.
- Release at the top of `FrontDoor.__call__`, before `decide` (a config profile's plain message passes to capture
  and never reaches the front door's own window refresh): under the same lock, `touch_window`, queue the held rows
  in order, stamp `released_at`, delete the `k_held_template` row, in one transaction.
- "Ver avisos": the template goes with a quick-reply payload holding a kernel button id; `parse.py` reads a
  template's `button.payload` into `button_id` (today it is empty text); after the release that press is swallowed.
- Cases: closed window → held and one template; a second message → held, no second template; template send fails →
  retry sends it, still one held row; next message releases both in order, then answers; the "Ver avisos" button
  releases too; window closed between queue and send → held; a `BR-` message takes the old path; Telegram unchanged;
  no template configured → failure; a held row retried after its release sends nothing; the person writes while it
  is being held → sent, not stuck; the owner's plain message releases too.

Test: `uv run pytest -q tests/integration/test_kernel_held.py tests/integration/test_whatsapp_transport.py`

## Step 9: the daily summary and "Ver pendientes" `[inline: screens, judgment]`

Files: `src/invoicebot/kernel/summary.py`, `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/wiring.py`,
`src/invoicebot/kernel/texts_es.py`, `src/invoicebot/kernel/front_door.py`,
`src/invoicebot/kernel/capture_lookup.py`, `tests/integration/test_kernel_summary.py`.

- K-101's button id is the kernel's: no module owns it, so today the press would pass to capture. The front door
  claims it. The summary's heading is "Resumen" (`heading()` knows only area titles).
- `Module` gains an optional summary source: `lines(conn, person, everyone: bool)` and
  `pending(conn, person, everyone)` (rows with a title and the module's prefixed button id). `everyone` is true for
  an admin (R-Q5).
- A kernel periodic tick, not a `DailyTask` (whose hour is fixed at start): it reads `notices.summary_at` each time;
  after that hour in the owner's zone, for each holder of `ventas`, `compras` or `gastos`, it inserts
  `k_notice_sent` and, only when they have a line, queues K-012 with K-101, in one transaction (R-Q7): the day is
  decided once, so a new item never brings a "morning" summary in the afternoon. Areas in the order Ventas, Compras, Gastos,
  then K-014 for the admin, from `kernel/capture_lookup.py` (add a read-only count of yesterday's deliveries).
- "Ver pendientes" lists K-015 with at most 10 rows (R-Q19) rebuilt from the sources then; none left: K-016.
- Texts K-012 to K-016, K-101, K-501 to K-507. The filled message stays within 1024 characters (P1).
- Cases: before the hour nothing; after it one message; a second tick nothing; a restart the same day nothing, the
  next day one; yesterday's is never sent; no lines no message; non-admin gets own lines only; a changed hour applies
  without restart; the longest summary fits; a settled item is left out; 12 items show 10 rows at most; an item
  added after the hour sends nothing that day; pressing K-101 gives the list.

Test: `uv run pytest -q tests/integration/test_kernel_summary.py`

## Step 10: Admin → Avisos `[inline: screens, user-facing]`

Files: `src/invoicebot/modules/admin/notices.py`, `handler.py`, `texts_es.py`,
`tests/integration/test_admin_notices.py`.

- "Avisos" (AD-101) after "Estados de cuenta" in Admin's list (R-Q6), admin only; check the list stays within 10
  rows with what A1 to A4 added. AD-030 with one row per type and its route as description, then AD-104; AD-031 with
  the offered routes; AD-032, saved and audited. `reply` and `to_pay` show their one route.
- Cases, on Telegram and WhatsApp payloads: the screen's 8 rows; each type offers exactly R-Q3's routes; saving
  changes `route_of`; a non-admin sees no row and a forged button is refused; "Volver".

Test: `uv run pytest -q tests/integration/test_admin_notices.py`

## Step 11: the mail port and its Gmail adapter `[inline: outbound and untrusted input]`

Files: `src/invoicebot/kernel/mail.py`, `src/invoicebot/erp_google/company_mail.py`,
`tests/unit/test_erp_google_company_mail.py`.

- Protocol `CompanyMail` (R-Q9, R-Q10): `save_draft(draft, draft_id=None) -> str` (new thread with subject, or reply
  in a thread; to, cc, body, attachments, the bot's Message-ID), `send_draft(draft_id)`, `find_sent(bot_id, since)`,
  `read(message_id)`, `new_since(cursor)` and `search_since(day)`. Frozen dataclasses `MailDraft` and `ReadMail`
  (`kernel/mail.py` already has `MailMessage` and `MailSearch`); `ReadMail` carries its labels.
- `find_sent` returns only a message labelled `SENT` and not `DRAFT`: the saved draft carries the same Message-ID.
  `send_draft` of a draft that no longer exists raises its own `DraftGone`, not `StorageRefused`.
- `new_since` reports added messages and messages that gain the `SENT` label (a sent draft may only change its
  label); `search_since` adds `-in:draft`.
- Gmail adapter in its own module; capture's `fetchers/gmail.py` is not edited. It follows the spike decision for `find_sent`.
- Everything read is untrusted: cap message and attachment bytes before reading them, take headers as data, refuse a
  line break in any header value the bot writes. An expired history id is its own error, so the watcher searches.
- Cases: MIME of a new draft and of a reply; header injection refused; send; Sent lookup found and not found;
  history gone; message over the cap; delivery report parsed to the original's bot id as the spike showed; a saved
  draft not sent → `find_sent` finds nothing; missing draft → `DraftGone`; 403 → `StorageRefused`, a 403 naming a
  rate limit and 503 → `StorageUnavailable`.

Test: `uv run pytest -q tests/unit/test_erp_google_company_mail.py`

## Step 12: the send protocol `[inline: never send twice, judgment]`

Files: `src/invoicebot/kernel/mail_send.py`, `src/invoicebot/kernel/registry.py`,
`tests/integration/test_kernel_mail_send.py`.

- A module registers an optional mail handler on `Module`: `sent(conn, record, sent_by)`, `failed(...)`,
  `message(...)` and `bounced(...)`; Steps 13 and 14 use the last two.
- `send(task, module, record, draft, sent_by, creator)` runs from `ctx.after_commit` with a `TaskContext` and its own
  transactions (E-D063), never inside the handler's. Order: add the creator's `k_people.email` to cc when set; make
  the Message-ID; commit the `sending` row (the unique index refuses a second live one); save the draft with that id
  and commit its `draft_id` and `thread_id`; `send_draft`; commit `sent`.
- `next_try_at` is a lease: set ahead on insert and before each attempt. The sweep, run by the periodic tick, claims
  a row with `UPDATE ... WHERE next_try_at <= now() RETURNING`, so it never runs beside the first attempt.
- Every move to `sent` is one function: `UPDATE ... WHERE state <> 'sent' RETURNING`; only when a row changed does it
  add the `k_mail_threads` row and call the module's `sent`.
- Before any retry, and before a new send for a record with a `failed` row, `find_sent` (and look in the row's
  thread, which does not lag as search does): found → `sent` (E-D180), nothing more is sent.
- Retries use the delays of `queue/retry.py` and a fixed limit. `StorageRefused`, or the limit with nothing in Sent
  → `failed` and the module's `failed`. After `DraftGone` only lookups follow, never a new draft.
- Cases: happy path; crash after commit before send → sweep sends once; crash after send before commit → sweep finds
  it, no second send; refused → `failed`, record unchanged; limit reached → `failed`; failed but in Sent at the next
  "Enviar" → `sent`, nothing sent; cc with and without an e-mail; two concurrent sends give one mail; the sweep
  during a slow first attempt does nothing; crash after the row, before the draft → sweep saves and sends once;
  `DraftGone` never re-sends; `sent` reported twice calls the module once.

Test: `uv run pytest -q tests/integration/test_kernel_mail_send.py`

## Step 13: the mail watch `[inline: untrusted input, judgment]`

Files: `src/invoicebot/kernel/mail_watch.py`, `src/invoicebot/kernel/wiring.py`, `src/invoicebot/erp_seams.py`,
`src/invoicebot/app.py`, `tests/integration/test_kernel_mail_watch.py`.

- Periodic task every `mail.poll_minutes` (R-Q10): the send sweep, then what is new. A `DRAFT` message is skipped (a
  saved draft shows up as new mail): it is never written to `k_mail_seen`, since it may keep its id once sent, and
  the cursor moves past it. By thread to the registering module; else recorded as seen. Routing a customer's
  unthreaded mail to `sales` (R-Q24) is E5b's. `k_mail_seen` and the handler's writes in one transaction; the cursor moves only past recorded messages and
  drafts.
- No cursor yet: store the current one and route nothing. History refused: search from `checked_at`'s day.
- The wiring builds `CompanyMail` only when `mail` is configured, on the ports in `ModuleDeps`; `app.py` gives the
  mail account a token source from the same list `cli.py` builds its scopes from.
- The retry count of a mail that cannot be routed is in `k_mail_failures`.
- Cases: threaded message routed once across two ticks; handler raises → not seen, cursor stays, retried; one bad
  message does not starve the others forever (after the retry limit it is recorded and logged by id only); expired
  history; unknown sender left; a draft ignored and the cursor past it; a draft saved on one tick and sent from
  Gmail on the next is routed once, as a send; first run; Gmail down → next tick.

Test: `uv run pytest -q tests/integration/test_kernel_mail_watch.py`

## Step 14: own sends, sends from Gmail and bounces `[inline: never send twice, judgment]`

Files: `src/invoicebot/kernel/mail_watch.py`, `src/invoicebot/kernel/mail_send.py`,
`tests/integration/test_kernel_mail_own.py`.

- A `SENT` message (never a `DRAFT`) from the company address in a registered thread is looked up in `k_mail_sends` (R-Q11): `sending` or
  `failed` → `sent`, and the module's `sent` with its `sent_by` (E-D180); `sent` → nothing; no row → the module's
  `message` marked "from Gmail", with its attachment names, and no person.
- A bounce is only a `multipart/report; report-type=delivery-status` with `Action: failed`, from the mail system's
  sender as the spike showed, naming a message the bot sent: it goes to that module's `bounced` (R-Q10). Anything
  else, a "delayed" report included, is not a bounce.
- Cases: each of the four rows; a `failed` row seen after a newer row for the same record was already sent → both
  `sent`, the module told once per row, no new mail; a bounce routed; a delayed report, an unknown id and a report
  from an outside sender naming a known id do nothing; the bot's unsent draft in the thread records nothing.

Test: `uv run pytest -q tests/integration/test_kernel_mail_own.py`

## Step 15: expenses, money in and cash `[inline: money rows, judgment]`

Files: `src/invoicebot/modules/expenses/api.py`, `book.py`, `book_owner.py`, `settings.py`,
`rights.py`, `tests/integration/test_expenses_income.py`.

- `add_income(account, date, amount, currency, concept, ref)` and `correct_income(row, ...)` (R-Q16): a row of kind
  `income` in the "in" column with R-G15's write-once and read-back; the correction by R-G16's unique match, audited;
  a row not found is reported, never guessed. `ventas` may add that kind only (E-D154).
- Today `book.py` writes only rows with an expense and takes the concept from it: an income row stores its own
  concept and is appended, matched and audited without an expense.
- Cash (R-Q17): account `CASH`, book code the setting `expenses.cash_sheet_code` (default `Efectivo`), which is also
  how expense screens name it; no statement and no line in R-G34. It has no currency of its own (`Account.currency`
  is one of two): the payment's currency picks the column. A configured bank account coded `CASH` is refused.
- The owner-row sync (R-G17) does not take an income row for an owner's row or for a payment.
- Cases: row written once across two runs; PEN and USD; cash code from the setting; correction rewrites only its
  row; missing and duplicated rows reported; `ventas` allowed for income and refused for a payment; sync leaves it;
  the pending-row append lands an income row in the sheet; a bank account coded `CASH` is refused.

Test: `uv run pytest -q tests/integration/test_expenses_income.py tests/integration/test_expenses_sync.py`

## Step 16: expenses, refunds and `open_expense` `[inline: money rows, judgment]`

Files: `src/invoicebot/modules/expenses/api.py`, `changes.py`, `expenses.py`, `book.py`,
`tests/integration/test_expenses_refund.py`.

- `add_refund` (R-Q16, E-D145): a payment with direction `in`, proof `Comprobantes/Devolucion_<pp>.<ext>`, a book
  row in the "in" column with the expense's concept. `open_expense(expense_id) -> Button` opens GA-009.
- R-G14 counts a refund as a negative payment everywhere a total or state is derived (card, lists, month check,
  reimbursement copy): search every reader of `expenses_payments`.
- Cases: paid then fully refunded; partial refund; file name and its numbering beside `Pago_`; the row's column and
  concept; R-G16 rewrites the refund row with the others; cancelling clears it; the button opens the card.

Test: `uv run pytest -q tests/integration/test_expenses_refund.py`

## Step 17: expenses, the FACTURA PENDIENTE folder `[inline: renames real folders, judgment]`

Files: `src/invoicebot/modules/expenses/names.py`, `drive.py`, `api.py` (it creates a folder too), `month_check.py`,
`tests/integration/test_expenses_pending_folder.py`.

- A folder the bot creates for an expense that lacks its invoice is named `<NN>_<name> -- FACTURA PENDIENTE`; the
  stored `folder_name` and the book concept stay `<NN>_<name>` (E-D144). The suffix lives once, in `names.py`.
- Finding the expense's folder accepts both names; R-G19 and R-G17 compare without the suffix; R-G19 still reports
  a PENDIENTE folder that holds an invoice.
- `folder_suffixed` is set only when the bot itself created the folder with the suffix, never when it found one:
  the company names folders this way by hand, and those are never renamed (R-G10).
- Invoice filed or "Sin factura": rename to the plain name and clear the flag. The sync retries a row that is
  flagged and no longer lacks its invoice; a failed rename never undoes the filing.
- Cases: new folder suffixed; a second file goes in it, no second folder; both ways of finishing rename it; rename
  fails then the sync does it; an old plain folder and a hand-made suffixed folder untouched; month check clean.

Test: `uv run pytest -q tests/integration/test_expenses_pending_folder.py tests/integration/test_expenses_sync.py`

## Step 18: expenses in the notices and the summary `[inline: owner rule, no worker]`

Files: `src/invoicebot/modules/expenses/daily.py`, `module.py`, `queries.py`, `texts_es.py`,
`tests/integration/test_expenses_summary.py`.

- R-G21's GA-018 is sent at once only when `expenses_missing` is `now`; `summary` gives the line GA-039 / GA-040
  and its pending rows; `off` neither (R-Q3, R-Q5). The default is `summary`, so say in the PR body that the daily
  message moves into the summary at deploy.
- The bank reminder and GA-020 stay as built.
- Cases: the three routes; singular and plural; a non-admin sees own expenses; a row opens its card; a held
  WhatsApp message replaces R-G28's failure.

Test: `uv run pytest -q tests/integration/test_expenses_summary.py tests/integration/test_expenses_daily.py`

## Step 19: catalog additions `[inline: owner rule, no worker]`

Files: `src/invoicebot/modules/catalog/api.py`, `parties.py`, `prices.py`,
`tests/integration/test_catalog_api_emails.py`.

- `set_quote_email(supplier, email)` (`compras`), `add_customer_email(customer, email)` (`ventas`),
  `PriceLine.includes_igv` (R-Q18). The address is checked by the rule the catalog already uses; audited.
- Cases: set and replace; add keeps the others and adds no duplicate; bad address refused; each right and its
  refusal; `latest_prices` returns the stored flag both ways.

Test: `uv run pytest -q tests/integration/test_catalog_api_emails.py`

## Step 20: both channels and the docs `[inline: owner rule, no worker]`

Files: `tests/integration/test_quotations_seams_flow.py`, `docs/architecture.md`, `docs/runbook.md`.

- One flow on Telegram and one on WhatsApp payloads (R-Q19): summary → "Ver pendientes" → a row opens the expense;
  the WhatsApp one starts with the window closed.
- Diagrams: the mail seam and the held messages. Runbook: `operations_folder_id`, the Meta template (P7), what a
  `failed` send means.
- Finish: `py-code-reviewer` and, for the new OAuth scope, outbound calls and mail parsing, `py-security-auditor`.

Test: `uv run pytest -q tests/integration/test_quotations_seams_flow.py`
