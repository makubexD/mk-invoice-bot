# An invoice PDF that arrives by mail goes into capture by itself (inbox R-I14 to R-I21)

Brief 1230-1729 (owner, via lane-recon; the owner's GO is standing). Branch `erp/mail-pdf-capture-1230`.
Spec first: R-I14..R-I21 in `specs/erp/inbox/spec.md`; E-D093, E-D035 and R-G20 in `specs/erp/mvp4a/spec.md` amended.
ERP code only (`kernel/`, `modules/`) plus the one door file `api/register_invoice.py` (an optional keyword);
capture's `pipeline/` and `rules/` are not edited. The worker is off: every step is `[inline: worker unavailable]`.
Test commands run only the step's own files (owner rule 2026-12-14); CI runs the suite.

## Design notes

1. **Where the hook runs.** `Intake.keep` runs inside the watcher's transaction and has no mail port; a download, a
   helper run and a SUNAT call there would hold a connection and a raised error would roll back the "seen" row. So
   `keep` only marks the kept row `scan = 'todo'` (switch on, verified, a `.pdf` name, not oversized; an ignored
   sender is not kept at all). A one-minute `PeriodicTask("scan_mail")` of the inbox does the I/O outside any
   transaction: download through `deps.company_mail.attachments`, read through `deps.reader`, ask SUNAT through
   `deps.validator`, then register in one short transaction.
2. **Link record.** Migration `0106_inbox_mail_invoices` (expand only): columns on `inbox_mail` (`scan`, `scan_at`,
   `scan_tries`, `capture_id`, `scan_note`) and a ledger table `inbox_invoice_reads` (one row per PDF judged: the
   limit counters and the dedupe ledger). A registered mail gets `state='seen'`, `decided_by='mail-invoice'`,
   `capture_id`; it leaves the list through the existing view.
3. **R-G20 not re-offering.** New read-only `capture_lookup.held(conn, ruc, docs)` (an invoice of any profile, state
   not FAILED/CANCELLED); the scan's dedupe and `modules/expenses/invoices._found` both use it.
4. **Limits and switch** in `modules.inbox` of `erp.yaml`: `mail_invoices` (false), `max_pdfs_per_mail` (3),
   `max_reads_per_day` (40), `max_registered_per_day` (10), `max_pdf_bytes` (5 MiB, never above capture's PDF cap).
   Counters are ledger rows of the last 24 hours on the database clock. A missing or bad section gives the defaults
   (off). A restart applies a change; a live `/admin` toggle is out (YAGNI).
5. **SUNAT first** (the brief's "capture checks SUNAT before it saves" is not so: capture saves, then validates and
   may message the sender). The scan asks SUNAT through a new `ModuleDeps.validator` (apiperu) and registers only on
   a confirmation. Otherwise the mail stays listed with `scan_note='unconfirmed'`, card line "SUNAT no la confirma",
   no chat message. No answer retries 3 times 10 minutes apart, then `sunat_down`. No validator: the scan is off.
6. **Issue date.** `read_pdf` gives no date and apiperu needs one: add `read_issue_date` next to it. A miss fails
   safe (the mail stays listed).
7. **One message.** `CaptureRegistrar.register(..., ack: Callable[[int], str] | None = None)`: when given, its text
   is the one BR-S09 row (a callable, so an untrusted subject is never `.format`ted). Wording BZ-050.
8. **Dedupe** inside the intake lock: a held key or a ledger `registered` row means no register, no SUNAT call, no
   message; the mail is closed with the holder's id.
9. **Look-back** button "Buscar facturas" (the label cap is 20): goes to the mailbox (`search_since`, 30 days, at
   most 300 ids), takes only messages the watcher never saw (`never_routed`) and kept rows with `scan IS NULL`;
   claimers are not re-run on old mail. Admin only.
10. **Only verified mail** is scanned; unverified mail stays listed with its warning.
11. **Untrusted PDF:** byte cap before any read, `%PDF-` magic, at most N PDFs per mail, one PDF in memory at a
    time, page cap and sandbox of the existing helper, `read_pdf` in `asyncio.to_thread`, no network, nothing from
    the text logged.

Conflicts with the brief (told to the owner in the PR): the ack is BR-S09 (not BR-A01); the door gets an optional
keyword; capture does not check SUNAT before saving; R-I4 and R-I10 are amended; the look-back button label is
shortened; unverified mail is skipped; claimers are not re-run on old mail.

## Step 1: Spec and decisions `[inline: worker unavailable]`

Files: `specs/erp/inbox/spec.md`, `specs/erp/mvp4a/spec.md`.

Change: inbox spec gets R-I14 (kept, verified mail with a PDF is scanned after its commit), R-I15 (each PDF read
with the digital reader up to the limits; only an invoice to the company RUC goes on; anything else stays listed,
silent), R-I16 (SUNAT first; only a confirmation registers; else the card line, no message), R-I17 (dedupe, no
message), R-I18 (one message with sender and subject; capture's acknowledgement is that message), R-I19 (the
registered mail leaves the list; its card says "Registrada como #NNN"), R-I20 (look-back button, 30 days, admin
only), R-I21 (limits and switch); texts BZ-050..058 and BZ-115; decisions E-D650..E-D655 (grep that the ids are
free in every spec); R-I4, R-I6 and R-I10 amended. mvp4a: E-D093 and E-D035 cross-reference E-D650; R-G20 leaves
out a mailed document whose number capture holds. Test: none (docs); run `uv run pytest -q tests/unit/test_docs.py`.

## Step 2: Migration 0105 and the schema list `[inline: worker unavailable]`

Files: `migrations/versions/0106_inbox_mail_invoices.py`, `tests/integration/test_schema.py`,
`tests/integration/inbox_chat.py`.

Change: `inbox_mail` columns `scan text NULL CHECK (scan IN ('todo','busy','done'))`, `scan_at timestamptz NULL`,
`scan_tries smallint NOT NULL DEFAULT 0`, `capture_id bigint NULL`, `scan_note text NULL`; table
`inbox_invoice_reads (id identity PK, message_id, position smallint, issuer NULL, doc NULL, outcome CHECK
IN ('registered','held','unconfirmed','not_invoice','too_big'), capture_id NULL, at timestamptz DEFAULT now(),
UNIQUE (message_id, position))`; unique partial index on `(issuer, doc) WHERE outcome='registered'`; index on `at`;
`CREATE OR REPLACE VIEW inbox_open` as in 0066 (new columns last). Downgrade drops them. Harness `_TABLES` and the
schema table list gain the ledger. Test: `uv run pytest -q tests/integration/test_schema.py
tests/integration/test_inbox_records.py`. Cases: upgrade from 0105 and the previous image's explicit column
`SELECT` on `inbox_open` still works; two `registered` rows with one (issuer, doc) are refused; two rows with one
(message_id, position) are refused; a `scan` value outside the three is refused.

## Step 3: The settings `[inline: worker unavailable]`

Files: `src/invoicebot/modules/inbox/settings.py`, `config/erp.example.yaml`,
`tests/unit/test_inbox_settings.py`.

Change: frozen pydantic `InboxSettings` (`extra="forbid"`) with the five keys and bounds of note 4, `from_erp(erp)`
(missing section gives defaults), `LOOK_BACK_DAYS = 30`; a commented `modules.inbox` block in the example.
Test: `uv run pytest -q tests/unit/test_inbox_settings.py`. Cases: no section gives defaults, switch off;
`{mail_invoices: true}` gives True and other defaults; an unknown key fails; `max_pdfs_per_mail: 0` fails;
`max_pdf_bytes: 100` fails; a bad `modules.inbox` loads through `usable_erp_config` with it rejected and the
switch off.

## Step 4: Capture's held numbers; R-G20 leaves them out `[inline: worker unavailable]`

Files: `src/invoicebot/kernel/capture_lookup.py`, `src/invoicebot/modules/expenses/invoices.py`,
`tests/integration/test_capture_lookup_held.py`, `tests/integration/test_expenses_invoices.py`.

Change: `capture_lookup.held(conn, ruc, docs) -> dict[str, int]` (doc to the oldest holding invoice id; any
profile; state not FAILED/CANCELLED; read-only). `invoices._found` drops a `mailed` candidate whose doc is held.
Test: `uv run pytest -q tests/integration/test_capture_lookup_held.py tests/integration/test_expenses_invoices.py`.
Cases: an in-flight invoice with the same serie and a zero-padded number is held; a CANCELLED or FAILED one is not;
another profile's invoice is held; another issuer's same number is not; a mailed candidate held in flight is not
offered; the same number cancelled is offered as before; a DONE capture invoice still files as before.

## Step 5: The door takes the message text `[inline: worker unavailable]`

Files: `src/invoicebot/api/register_invoice.py`, `src/invoicebot/kernel/wiring.py`,
`tests/integration/test_register_invoice.py`.

Change: `register(conn, profile_id, channel, pdf, *, ack=None)`; with `ack` the queued BR-S09 row's text is
`ack(invoice_id)`, same `rule_id`, same addressee; without it the path is unchanged. The `InvoiceRegistrar`
Protocol gets the keyword. Test: `uv run pytest -q tests/integration/test_register_invoice.py` and `uv run mypy src`.
Cases: no `ack` gives the standard text; with `ack` one BR-S09 row with the callable's text and no second ack; a
text with `{` and `}` is queued verbatim; a refused file still raises `InvoiceRefused` and writes nothing.

## Step 6: Read the issue date `[inline: worker unavailable]`

Files: `src/invoicebot/modules/expenses/pdf_invoice.py`, `tests/unit/test_pdf_invoice.py`.

Change: `read_issue_date(text, today) -> date | None`: the one date after a "fecha de emisión" label in the title
block, day first, never after `today`; None for none or two differing labelled dates. `read_pdf` is unchanged.
Test: `uv run pytest -q tests/unit/test_pdf_invoice.py -k issue_date`. Cases (synthetic): `Fecha de Emisión:
18/12/2026` gives 2026-12-18; `FECHA EMISIÓN 18-12-2026` the same; a label with no date, two differing dates, a
future date, a due date alone, and no label all give None.

## Step 7: The SUNAT check reaches the module `[inline: worker unavailable]`

Files: `src/invoicebot/kernel/wiring.py`, `src/invoicebot/app.py`, `tests/integration/inbox_chat.py`.

Change: `ModuleDeps.validator: Validator | None = None`; `app.py` passes the apiperu validator (the pipeline's own
builder; check building it twice has no side effect or share the instance); `chat_for` accepts optional `reader`,
`validator` and `registrar`. Test: `uv run pytest -q tests/integration/test_inbox_intake.py` and
`uv run mypy src && uv run lint-imports`. Cases: existing inbox tests pass unchanged; `ModuleDeps()` without a
validator is valid.

## Step 8: The scan's rows and counters `[inline: worker unavailable]`

Files: `src/invoicebot/modules/inbox/records.py`, `tests/integration/test_inbox_records.py`.

Change (caller's connection, never commit): `keep(..., scan=False)`; `claim_scan` (re-open `busy` older than 30 min,
then the newest `todo` verified, not oversized, `scan_at` null or older than 10 min, `FOR UPDATE SKIP LOCKED`, set
`busy`); `finish_scan`; `retry_scan` (third try sets `done` with `sunat_down`); `defer_scan`; `close_registered`;
`note_unconfirmed`; `log_read` (idempotent); `reads_today`; `registered_today`; `registered_for`; `get_any`;
`Entry` gains `capture_id` and `scan_note`. Test: `uv run pytest -q tests/integration/test_inbox_records.py`.
Cases: `keep(scan=True)` gives `todo`, default NULL, an ignored sender no row; `claim_scan` returns the newest todo
and skips unverified, oversized, NULL-scan and recently tried rows; two concurrent claims give one winner; a stale
`busy` is claimable; three `retry_scan` end `done`/`sunat_down`; `close_registered` takes the row off `inbox_open`
and `get_any` still returns it; counters ignore rows older than 24 hours; the unique index refuses a second
`registered` row for one (issuer, doc).

## Step 9: The keep path marks the mail `[inline: worker unavailable]`

Files: `src/invoicebot/modules/inbox/intake.py`, `src/invoicebot/modules/inbox/module.py`,
`tests/integration/test_inbox_intake.py`.

Change: `Intake(scan=False)`; `keep` passes `scan=` when verified, not oversized and a `.pdf` name exists.
`build()` reads `InboxSettings`; scan is on only with the switch and `company_mail`, `reader`, `invoices` and
`validator` present, else one warning naming the missing piece. Test: `uv run pytest -q
tests/integration/test_inbox_intake.py`. Cases: switch off keeps `scan IS NULL` (existing tests green); on with a
verified PDF mail gives `todo`; unverified, no PDF, oversized give NULL; an ignored sender gives no row; a mail
claimed by another module never reaches `keep`; on with `validator=None` warns once and does not scan.

## Step 10: Choosing and reading the PDFs `[inline: worker unavailable]`

Files: `src/invoicebot/modules/inbox/mail_invoices.py`, `tests/unit/test_inbox_mail_invoices.py`.

Change (no database): `pick_pdfs(files, max_pdfs, max_bytes)` (magic `%PDF-`, name or MIME, MIME forced, over-cap
counted `too_big`, first N kept); `read_invoice(reader, pdf, company_ruc, today)` (text through the reader,
`read_pdf` in `asyncio.to_thread`, needs `read_issue_date`); `reading_of(...)` (a `Reading` with issuer, tipo,
serie, numero, date, total, buyer); `natural_doc`. Test: `uv run pytest -q tests/unit/test_inbox_mail_invoices.py`.
Cases: an oversized PDF is dropped without calling the reader; a `.pdf` without the magic is dropped; a PDF with an
octet-stream MIME is kept; five PDFs with a cap of 3 keep the first three; an XML is never read; an invoice to the
company returns invoice and date; another buyer, a statement or quotation, and a text with no date give None;
`reading_of` has no missing required field; a slow `read_pdf` does not block the event loop.

## Step 11: The scan task `[inline: worker unavailable]`

Files: `src/invoicebot/modules/inbox/scan.py`, `src/invoicebot/modules/inbox/module.py`,
`src/invoicebot/modules/inbox/texts_es.py`, `tests/integration/test_inbox_scan.py`.

Change: `Scanner` with `run(task, *, drain=False)` as in notes 1, 5, 7, 8 and 11: stop at `max_reads_per_day`; claim a
mail; download outside any transaction (`StorageUnavailable` retries, `StorageRefused` finishes); pick and read the
PDFs one at a time; for an invoice take the intake lock, apply dedupe, then SUNAT with no connection held (None
retries, not confirmed notes `unconfirmed`), then lock again, re-check, enforce `max_registered_per_day` (else
defer), register with `ack`, log, close the mail. Any other error logs only the type and place and retries; the
task never raises. The channel is the admin's last inbound channel. A `PeriodicTask("scan_mail", 1 minute)` only
when the scan is on. Texts BZ-050 (`📥 Llegó una factura por correo de {sender}: "{subject}". La estoy leyendo
(#{id}).`), BZ-051 (`✅ Registrada como #{id}.`), BZ-052 (`⚠ SUNAT no la confirma.`), BZ-053 (`ℹ No pude consultar a
SUNAT; no la registré.`). Test: `uv run pytest -q tests/integration/test_inbox_scan.py -k "not look_back"`.
Cases: a verified mail with an invoice PDF to the company and SUNAT code 1 gives one capture invoice, one `extract`
job, the mail closed with `capture_id`, one BR-S09 row for the admin with sender and subject and no other message;
another buyer, a non-invoice PDF and a mail with no PDF give nothing (no SUNAT call); the same invoice mailed twice
or as two PDFs registers once with one SUNAT call; an invoice capture already holds gives no register and no
message; SUNAT code 0, 2 or 4 registers nothing and notes `unconfirmed`; a validator returning None three times ends
`sunat_down`; `max_registered_per_day=1` leaves the second mail `todo` until 25 hours later; `max_reads_per_day=2`
reads two of five and calls the reader no more; switch off adds no task and no change; an oversized PDF never
reaches the reader; `StorageUnavailable` retries without a message and the task does not raise; a subject with
`{x}` and `*bold*` is delivered verbatim.

## Step 12: The card names the receipt `[inline: worker unavailable]`

Files: `src/invoicebot/modules/inbox/screens.py`, `src/invoicebot/modules/inbox/texts_es.py`,
`tests/integration/test_inbox_screens.py`.

Change: the card reads through `records.get_any`; an open mail with `scan_note` shows BZ-052 or BZ-053 in the
warning slot; a registered mail's card shows BZ-051 with only `Volver`; the filing screens keep answering BZ-042
for a registered mail. Test: `uv run pytest -q tests/integration/test_inbox_screens.py
tests/unit/test_inbox_texts.py`. Cases: an `unconfirmed` card ends with the SUNAT line and keeps its buttons; a
`sunat_down` card shows BZ-053; a registered mail's old open-button press shows "Registrada como #NNN" and `Volver`;
its link press answers BZ-042; it is absent from the list and the counts; the text catalog test passes.

## Step 13: The look-back button `[inline: worker unavailable]`

Files: `src/invoicebot/kernel/leftover_mail.py`, `src/invoicebot/modules/inbox/screens_scan.py`,
`src/invoicebot/modules/inbox/records.py`, `src/invoicebot/modules/inbox/texts_es.py`
(plus `module.py`, the screen registration, and `tests/integration/test_inbox_scan.py`).

Change: kernel `never_routed(conn, mail)`; `records.queue_look_back` (a closed row, `decided_by='look-back'`,
`scan='todo'`) and `requeue_unscanned(conn, days)`; the admin button "Buscar facturas" (BZ-115, LABEL) answers
BZ-054 and does the work after commit: `search_since` 30 days (`StorageUnavailable` gives BZ-057), at most 300 ids,
skip what is already known, routed, ours, a report, a draft, spam, trash, a registered thread, oversized,
unverified, an ignored sender or without a PDF name; then `requeue_unscanned`, then `scanner.run(drain=True)`, then
BZ-055 with the counts (BZ-058 when a limit stopped it). Switch off or no scan gives BZ-056. One audit row. Texts
BZ-054..058, BZ-115. Test: `uv run pytest -q tests/integration/test_inbox_scan.py -k look_back
tests/unit/test_inbox_texts.py`. Cases: a 12-day-old unseen mail with an invoice PDF is registered with one message
and one summary and never listed; a 40-day-old mail is not read; a mail the watcher saw and a module claimed is not
read; an unverified, no-PDF or ignored-sender mail does nothing; a kept row with `scan IS NULL` is registered by the
press; pressing twice registers nothing more; switch off gives BZ-056 with no mailbox call; `search_since` raising
gives BZ-057; a limit mid-run gives BZ-058 and the rest stays `todo`.

## Step 14: The whole chain through the watcher `[inline: worker unavailable]`

Files: `tests/integration/test_inbox_mail_invoice_flow.py`, `tests/integration/inbox_chat.py` (helpers only).

Change: tests only, through the real watcher, `keep`, the periodic scan, a real `CaptureRegistrar`, a fake mailbox,
fake channel, reader and validator. Test: `uv run pytest -q tests/integration/test_inbox_mail_invoice_flow.py`.
Cases (the brief's acceptance list): an invoice PDF to the company registers one capture invoice and the admin gets
one message with sender and subject; another buyer, a non-invoice PDF and a mail with no PDF register nothing and
send nothing; the same invoice mailed twice registers once; over the daily limit nothing more registers and the
mail stays listed; switch off is identical to today; a mail claimed by tax, bank, partner or exports never reaches
this path; R-G20 offers no GA-020 for an invoice registered and in flight and no GA-044 follows; once DONE it files
by the usual rule; nothing from this path duplicates capture's own later message.

## Step 15: Map, manual and known gaps `[inline: worker unavailable]`

Files: `docs/platform-map.md`, `docs/manual/erp-modules.md`, `specs/erp/inbox/spec.md`.

Change: the platform map's inbox row and capture diagram show "mail PDF to capture (R-I14)" with the table, the
periodic task and the button; the manual section for `/correo` covers the switch, limits, what the admin sees for
each outcome, how to turn it off, the warning that a PDF's content is checked only by SUNAT's existence check, and
the live-proof steps; known gaps: a scanned PDF with no text layer is not read, look-back does not re-run the
claimers, a `todo` row held by a limit has no expiry. Test: none (docs); run `uv run pytest -q
tests/unit/test_docs.py`.

## Step 16: The untrusted file's tests `[inline: worker unavailable]`

Files: `tests/integration/test_inbox_scan_security.py`, `tests/unit/test_inbox_mail_invoices.py` (additions).

Change: tests only. Test: `uv run pytest -q tests/integration/test_inbox_scan_security.py
tests/unit/test_inbox_mail_invoices.py`. Cases: a PDF one byte over `max_pdf_bytes` never reaches the reader and
leaves a `too_big` row, nothing sent; a configured cap above capture's PDF cap is clamped to capture's; a PDF over
the page cap through the real helper is silent "not an invoice" (helper marker if one exists); the helper argv
starts with the sandbox prefix and its environment holds no secret; a text naming a URL makes no HTTP request
(a recording `MockTransport` sees zero); a hostile subject and sender (`\u202e`, links, `*`, `_`, 5,000 characters)
reach the message cleaned and cut; a valid PDF from an unverified sender is not scanned; a mail with 50 attachments
reads only `max_pdfs_per_mail` and calls `attachments()` once; a failing scan's log holds the error type and place
only, never a file name, subject or text.

## Finish (not a step)

`py-code-reviewer` and `py-security-auditor` on the whole diff (Opus, high), then CI runs the suite (owner rule:
never the full suite locally). Gate: `uv run ruff check src tests scripts migrations deploy/ops-repo`,
`uv run ruff format --check ...`, `uv run mypy src`, `uv run lint-imports`. Live proof (the owner's): switch on,
restart, one tap on "Buscar facturas", then E001-1156 reaches `DONE` with BR-D16 and GA-623 "Pagada por el banco".

## Open risks

R1 the door edit needs the owner's nod; R2 look-back skips the claimers; R3 unverified mail is skipped, so check the
18/12 mail's flag before the live proof; R4 `read_issue_date` is a new heuristic (fails safe, test on the real
layout without committing it); R5 two SUNAT calls per registered invoice; R6 capture can still speak later for an
annulled or duplicate invoice; R7 the switch is not live (a restart); R8 ledger has no purge; R9 the first message
goes to the admin's last channel; R10 SUNAT proves existence, not that the attached PDF is the real file.

## Review amendments (Opus plan review, binding; they override the steps above)

1. **Migration is 0106** (main has `0105_portal_teach_asks`): `revision="0106"`, `down_revision="0105"`. Downgrade follows 0066:
   drop the view, drop the columns and table, recreate the view. Step 2 also lists `tests/integration/test_inbox_records.py`.
2. **Step 1** also amends R-W19 in `specs/erp/results/spec.md` (the door is no longer "never on its own": point to R-I14 and
   E-D650). `docs/architecture.md` is updated in Step 15.
3. **Reader (Step 6 is dropped, risk R4 gone).** The scan reads with capture's own PDF reader: `ModuleDeps.capture_pdf:
PdfReader | None` from `app._extract_pdf_reader(...)` (wired in Step 7), returning a full `Reading`; "to the company" is
   `pipeline.validate.qualifies`. The scan writes each PDF to `data_dir/tmp` and deletes it after. The scan checks the
   Reading's required fields itself before `Validator.check`, because `check` returns None both for "no answer" and for "a
   field is missing". Step 10 shrinks to `pick_pdfs` plus the field check. Steps are renumbered by skipping 6.
4. **Ack (Step 5).** `register(..., *, ack: bool = True)`; with `False` no BR-S09 row is queued and the inbox queues BZ-050
   through `task.notify` in the same transaction. The channel: use `last_inbound_channel(...) or recipient_channel(...)`
   (question-sweep precedent). Update register's "no BR-S01 queue cap" comment to name `max_registered_per_day`.
5. **Settings.** A bad `modules.inbox` section is NOT dropped by `usable_erp_config`: `build()` wraps
   `InboxSettings.from_erp` in `try/except ValidationError`, logs key names only, uses defaults with the switch off. The test
   moves from Step 3 to Step 9. `build()` clamps the byte cap: `min(settings.max_pdf_bytes, invoices.max_pdf_bytes)`.
6. **Validator wiring (Step 7).** Build the module's validator only when `_sunat_secrets_problem(cfg, store) is None`, else
   None; a test that a missing apiperu token still fails closed (503), not a startup crash.
7. **Step 4.** `held()` returns id and state. `_found` drops a mailed candidate only when held by a not-yet-DONE invoice (a DONE
   invoice whose PDF was purged must still be offered); the scan's dedupe uses any state but FAILED/CANCELLED. Test file is
   `tests/integration/test_kernel_capture_lookup.py`. The ledger's partial unique index is only the race guard; dedupe reads live
   state through `held()`.
8. **Step 13 splits:** 13a kernel `never_routed` in `kernel/mail_watch.py` (message not in `k_mail_seen`) with its test; 13b
   `records.queue_look_back`, `requeue_unscanned` with `test_inbox_records.py`; 13c `screens_scan.py`, `module.py`,
   `texts_es.py`, `test_inbox_scan.py`. Filter ids against `k_mail_seen` and `inbox_mail` in one query before any `read()`.
   BZ-115 needs the label range in `texts_es.py` widened to `range(102, 116)`.
9. **Texts tests.** Steps 11 and 13c also run `tests/unit/test_inbox_texts.py`, with samples for every new placeholder.
10. **Step 16 is folded** into Steps 10 and 11 (tests live with their code).
11. **Step 11:** register as `task.owner` (must pass `can_register`); fixture cleans the capture `invoices`, `files`, `outbox`
    and `jobs` rows the tests create.
12. **Note 11:** memory is bounded by `google.max_message_bytes` (Gmail returns all files at once), not one PDF at a time.
13. **Known gaps (Step 15):** unverified mail (R3: DMARC/DKIM) is skipped, a manual register button is a follow-up; the keep gate
    checks the `.pdf` name while `pick_pdfs` also accepts the MIME.
