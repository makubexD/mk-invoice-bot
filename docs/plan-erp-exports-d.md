# Plan: E6d, issuing the guide, the export invoice and its credit note

Owner GO 2026-12-09 (E-D610): run on the happy path, against the fake issuer. The gate is waived, step 14 (the real
adapter) is deferred, and step 17 stays open. Nothing reaches SUNAT: the only issuer is the fake, refused in production.

Spec: `specs/erp/mvp3/spec.md` R-E36 and R-E40 to R-E48, with "What `mk-sunat-api` lacks" (L1 to L9), "What the owner
must provide" (O1 to O6) and E-D600 to E-D609. Roadmap: `docs/plan-erp.md`, E6.

Rules for every step: tests use the fake issuer only; no certificate, credential, real RUC or real XML enters the
repository; the CLAUDE.md "Done means" commands pass. A step that adds an import contract adds it in `.importlinter`.

## Step 1: Gate on the library and the owner `[inline: gate waived by E-D610]`

Files: `docs/plan-erp-exports-d.md`.

Waived by the owner (E-D610); see "Gate record" at the end. Original text, for the day a real issuer exists: check, and stop with the missing items named if any fails:

- `mk-sunat-api` has a tag whose `docs/contract-erp.md` covers L1 to L9.
- The series formats of R-E40, and what the test service can be asked (L5), are confirmed.
- The owner confirms O1 to O4 and has put the XML of O5 in the private samples folder.

Then compare the released surface and the values it requires with steps 2, 6 and 14. Write the tag and the differences
under a heading "Gate record" at the end of this file, and edit the later steps to match. A value the bot does not hold
(district codes, product or unit codes, country code) needs a step of its own before step 6: add it, and its spec
rows, before going on. `catalog/` may be in another lane's hands.

Test: `plan-next --check docs/plan-erp-exports-d.md`.

## Step 2: The issuer port and its fake `[worker]`

Files: `src/invoicebot/sunat/issue_port.py`, `src/invoicebot/sunat/fake_issuer.py`,
`.importlinter`, `tests/unit/test_fake_issuer.py`.

Add `invoicebot.modules.exports.** -> invoicebot.sunat.issue_port` to the seams contract. Standard library only, like `sunat/port.py`. Frozen dataclasses:

- `Invoice`: series, number, issued_on, customer name, tax id, address, country, currency, lines (quantity, unit,
  description, unit price, amount), total, observation.
- `CreditNote`: series, number, issued_on, the invoice's number, and the `Invoice` data it reverses.
- `Guide`: series, number, issued_at, origin address and anexo, terminal name, RUC and address, DAM, container, seals,
  gross kg, pallets, cases, carrier name, RUC and MTC, plates with TUC, driver name, DNI and licence.
- `Prepared`: doc (`F001-12`), kind, environment, xml bytes (`repr=False`), sha256.
- `Answer`: state (`accepted`, `rejected`, `pending`, `absent`), code, message, notes, cdr, pdf, ticket, and `matches` (whether SUNAT's record is the XML asked about; none when it cannot tell).

Errors: `IssueNotSent(reason)` with reason `unavailable`, `access` or `data` (nothing left), and
`IssueUnclear(ticket)` (it may have left, or SUNAT says the number is already registered:
`duplicate=True`). `Issuer` Protocol: `kinds() -> frozenset[str]`,
`prepare(document) -> Prepared`, `send(prepared) -> Answer`, `status(prepared, ticket) -> Answer`; `status` raises
`IssueNotSent("unavailable")` when SUNAT cannot be asked. The Protocol's docstring says a `send` of the same
`Prepared` twice never registers two documents (shown by the fake; the real one depends on L9), and that `send` and
`status` refuse a `Prepared` of another environment than the issuer's. `FakeIssuer` plays scripted outcomes per call and records what it got.

Tests: the same `Prepared` sent twice registers one document; `status` of a never-sent one is `absent`; a scripted
`IssueUnclear` that did register is `accepted` by `status`; `repr(Prepared)` holds no XML; `send` and `status` of another environment's `Prepared` are refused.

Test: `uv run pytest -q tests/unit/test_fake_issuer.py`.

## Step 3: The switch (R-E40) `[worker]`

Files: `src/invoicebot/modules/exports/settings.py`, `tests/unit/test_exports_issuing_config.py`.

`modules.exports.issuing`: `kinds` (default empty) and `environment` (`test` default, `production`). It is read from the
ERP config file and is none of the /admin items. The series are /admin settings (E-D610, step 3b). The
`env` cross-check is step 15's, where both configs meet.

Tests: no key gives no kinds and `test`; an unknown kind or key is refused; `issuing` is not among the module's /admin settings and a stored setting row
cannot change it.

Test: `uv run pytest -q tests/unit/test_exports_issuing_config.py`.

## Step 3b: The series and the "falta" rows (E-D610) `[worker]`

Files: `src/invoicebot/modules/exports/settings.py`, `module.py`, `issue_setup.py`,
`tests/unit/test_exports_issue_setup.py`.

Three /admin settings (Ajustes → Embarques) `exports.issuing_series_guide`, `_invoice`, `_credit_note`, empty until the
owner types them, validated to R-E40's formats (`F` and 3 characters for an invoice and a credit note, `T` and 3 digits
for a guide; `E001` and `EG07` refused; one series not shared by two kinds). `issue_setup.missing(...)` is a pure function
returning what is "falta" per kind: the series, each secret name of the issuer (certificate, its password, SOL user,
SOL password) and the real issuer; /admin shows one read-only row per item, "falta" or "puesto", never a value.

Tests: no series is "falta"; a valid one is accepted and a malformed one refused; a shared series is refused; a
secret name absent from the store is listed "falta" and its value never appears in the text.

Test: `uv run pytest -q tests/unit/test_exports_issue_setup.py`.

## Step 4: The attempts and numbers (R-E43) `[worker]`

Files: `migrations/versions/<next>_exports_issues.py`, `src/invoicebot/modules/exports/issues.py`,
`tests/integration/test_exports_issues.py`.

Tables `exports_issues` and `exports_series` as in spec §4. Functions on the caller's connection, no commit:
`reserve` (next number and the `waiting` row), `take_waiting` (`FOR UPDATE SKIP LOCKED`), `mark_sent` (with the signed
XML), `ticket`, `answer`, `filed`, `due_to_ask`, `unresolved(operation_id, kind)`. Times from `now()`.

Tests: two reserves of one series give 1 and 2; `test` and `production` number apart; a second unresolved attempt for
the same operation and kind is refused by the database; after `rejected` a new one is allowed and takes the next
number; two connections taking waiting rows never get the same one.

Test: `uv run pytest -q tests/integration/test_exports_issues.py`.

## Step 5: Texts (spec §5) `[worker]`

Files: `src/invoicebot/modules/exports/texts_es.py`, `tests/unit/test_text_samples.py`.

Add EM-090 to EM-099, EM-543 to EM-555 with the spec's exact words, their kinds and their samples (R-A14).

Test: `uv run pytest -q tests/unit/test_text_samples.py`.

## Step 6: The data to send (R-E41, R-E42) `[worker]`

Files: `src/invoicebot/modules/exports/issue_data.py`, `tests/unit/test_exports_issue_data.py`.

Pure functions: from the facts EM-024 and EM-047 already gather, build `Guide`, `Invoice` or `CreditNote`; return the
names of missing values instead when any is missing; render EM-090's lines; give a digest of the data without the
number and date, which covers kind, environment and series.

Tests: a complete operation gives an `Invoice` with one line per proforma line, IGV none and the observation of R-E24;
a customer with no tax id or address is listed as missing; a line with no price is missing; a guide with no DAM is
missing; a `CreditNote` carries the original lines and total; the digest changes with a seal, a quantity, the payment
terms, the environment or the series, and not with the day.

Test: `uv run pytest -q tests/unit/test_exports_issue_data.py`.

## Step 7: When "Emitir" is offered (R-E40, R-E41) `[worker]`

Files: `src/invoicebot/modules/exports/issue_rules.py`, `tests/unit/test_exports_issue_rules.py`.

One pure function per kind over the operation's state, the filed documents, the switch, the issuer's `kinds()` and the
person's role. No sums: R-E41 looks only at who issued each filed document.

Tests, each "not offered": not an admin; kind not listed; issuer lacks the kind; closed, cancelled or sale cancelled;
guide done, "Va al puerto" or a guide file filed; an invoice made in SOL filed, even with a SOL note for all or part of it; a credit note made in SOL filed (no
credit note either); an attempt of that kind given up 23 hours ago, or one ended with EM-555 at any age; terms "Crédito 30 días"; a credit note for an invoice made in
SOL, of another environment, or already reversed; an unresolved attempt. "Offered": invoice again after the bot's accepted credit note reversed its first, and any kind 25 hours after a given-up
attempt.

Test: `uv run pytest -q tests/unit/test_exports_issue_rules.py`.

## Step 8: "Emitir" and the confirmation (R-E42, R-E43) `[inline: user-facing]`

Files: `src/invoicebot/modules/exports/screens_issue.py`, `screens_guide.py`, `screens_invoice.py`, `module.py`,
`screens.py` (the issuer in `Seams`), `tests/integration/test_exports_issue_chat.py`.

The buttons on EM-024, EM-047 and EM-050, EM-090 with "Emitir ahora" and "Cancelar", and the one transaction of
R-E43. Nothing calls the issuer's `send` here.

Tests: switch off, no "Emitir" anywhere and the screens read as today; the tap stores one `waiting` attempt with the
approver and answers EM-091; a second tap answers EM-098 and stores nothing; a changed seal between screen and tap
answers EM-097; so does the old button after a rejected or abandoned attempt, spending no number; the tap writes an
audit row with series and number and without XML; in `test` the screen ends with EM-547; a non-admin's tap stores nothing; missing values answer EM-099; data over the limit is sent first
without buttons.

Test: `uv run pytest -q tests/integration/test_exports_issue_chat.py`.

## Step 9: Sending (R-E43) `[inline: a document must never leave twice]`

Files: `src/invoicebot/modules/exports/issue_task.py`, `module.py`,
`tests/integration/test_exports_issue_task.py`.

The 30-second task: take one waiting attempt, `prepare`, store the XML and mark `sent`, commit, then `send` outside
any transaction. Before that, with the operation locked, check the switch, environment, R-E41 and the 15 minutes of
R-E43, closing the attempt as `not_sent` otherwise. A ticket answer is stored as `ticketed` in the transaction that
records the send's return.

Tests: the row is `sent` with its XML, committed, when the fake's `send` is entered (read from another connection);
`IssueNotSent` ends `not_sent` with EM-094 and its reason; `IssueUnclear` ends `unclear` with EM-095; a cancelled
task leaves `sent`; two runs at once call `send` once; the switch turned off, the environment changed, the sale cancelled
after the tap or an attempt waiting 16 minutes sends nothing; a ticket answer ends `ticketed` with no EM-095; each
send and answer writes an audit row with series and number and without XML.

Test: `uv run pytest -q tests/integration/test_exports_issue_task.py`.

## Step 10: Accepted and rejected (R-E44) `[inline: files and money]`

Files: `src/invoicebot/modules/exports/issue_filed.py`, `issue_task.py`,
`tests/integration/test_exports_issue_filed.py`.

File the XML, CDR and PDF with `drive.py`'s naming (R-E9) and finish the step through the same functions an upload
uses. Keep the answer in the row before filing, so a Drive outage retries the filing and never the sending.

Tests: an accepted invoice is filed, its number and total recorded as read, the step done, EM-092 with the notes; an
accepted guide stops its reminders; an accepted credit note enters the sum of EM-052; a rejection shows code and text
cut to one line of 200 characters and leaves the step open; a Drive failure is filed on the next run with one `send`
call.

Test: `uv run pytest -q tests/integration/test_exports_issue_filed.py`.

## Step 11: Unclear answers (R-E45) `[inline: a document must never leave twice]`

Files: `src/invoicebot/modules/exports/issue_task.py`, `screens_issue.py`,
`tests/integration/test_exports_issue_unclear.py`.

Tests: an attempt left `sent` past the call's time-out becomes `unclear`; asked every 5 minutes and no sooner;
`accepted` on asking is filed with no second `send`; an "already registered" answer is `unclear`, never
`rejected`; a ticket is asked each run and is `unclear` after 30 minutes; `absent` before 15 minutes shows nothing new; after 15 minutes
EM-096 once; unanswerable for 30 minutes, EM-096 once; "Reintentar" sends the same sha256 and number; "Reintentar" after a change of environment is refused;
a ticket still processing 30 minutes after `unclear` gets
EM-096; after "already registered", an accepted answer that does not match or cannot be compared files nothing and tells EM-555;
without `duplicate`, a status that does not match does the same, also while `giving_up` or in the 24-hour watch; an
attempt ended with EM-555 is not asked again; after "Reintentar" a second absent or unanswerable send gets a new
EM-096 (it clears `warned_at`, `unanswered_since` and `unclear_at`); "La haré en SOL" only stores `giving_up`; the next run files an accepted one, shows EM-093 for a
rejected one, else ends `abandoned` (EM-551 after absent, EM-552 when unanswerable or still processing) and the upload
works again; a restart while `giving_up` is picked up; an abandoned one that appears within 24 hours is filed with EM-553, after 24 hours it is not asked; retry and giving up
write audit rows; without a tap, `send` is never called a second time. Move time by
editing the rows, not the clock.

Test: `uv run pytest -q tests/integration/test_exports_issue_unclear.py`.

## Step 12: What waits for an answer (R-E46) `[inline: judgment across screens]`

Files: `src/invoicebot/modules/exports/screens_files.py`, `screens_guide.py`, `screens_unit.py`,
`screens_version.py`, `screens_card.py`, `screens_invoice.py`, `screens_issue.py`, `reminders.py`, `mail_files.py`, `tests/integration/test_exports_issue_blocks.py`.

One guard in `screens_issue.py`, called by each entry, the mail's "Usar" included.

Tests: each action of R-E46, with an attempt in each unresolved state, answers EM-098 and changes nothing; a booking
upload still works; no loading reminder is sent while a guide attempt is unresolved; a sale cancelled meanwhile files an accepted document and tells EM-554.

Test: `uv run pytest -q tests/integration/test_exports_issue_blocks.py`.

## Step 13: The test environment (R-E47) `[worker]`

Files: `src/invoicebot/modules/exports/issue_filed.py`, `screens_send.py`,
`tests/integration/test_exports_issue_test_env.py`.

Tests: an accepted `test` document is saved with `_PRUEBA` in its name; the step stays open; no number, total or
`exports_files` row of its kind; EM-052's sum is unchanged; EM-092 ends with EM-547; the file is in neither EM-053's links nor the forwarder mail's attachments.

Test: `uv run pytest -q tests/integration/test_exports_issue_test_env.py`.

## Step 14: The adapter over the released library (R-E48) `[inline: secrets and an outbound request]` DEFERRED (E-D610)

No tagged `mk-sunat-api` can issue, so there is nothing to pin. Not built in this run.

Files: `src/invoicebot/sunat/mk_issuer.py`, `src/invoicebot/sunat/mk_adapter.py`, `pyproject.toml`, `uv.lock`,
`.importlinter`, `tests/unit/test_mk_issuer.py`.

The new pin also changes the library capture's `mk_adapter.py` uses, and `.importlinter` lets only that module import
`mk_sunat`: add the new one.

Pin the tag of the gate record (`py-add-package`). Map the port to the library and its errors to `IssueNotSent` or
`IssueUnclear`; anything not proven unsent is unclear. Secrets through a scoped view of its own.

Tests, against `httpx.MockTransport`: each library error maps as the gate record says; a time-out after the request
left is `IssueUnclear`, and so is "already registered", with `duplicate`; a status
whose record differs from the XML has `matches` false; `environment` picks the matching host; no secret or XML in a log record, an error's text or a
`repr`.

Test: `uv run pytest -q tests/unit/test_mk_issuer.py tests/unit/test_sunat_mk_adapter.py tests/unit/test_sunat_factory.py`.

## Step 15: Wiring `[inline: composition root]`

Files: `src/invoicebot/kernel/wiring.py` (`ModuleDeps`), the composition root, `.importlinter`,
`tests/integration/test_exports_issue_wiring.py`.

Build the issuer whenever the `issuing` key is present, even with no kinds, so earlier attempts are still asked about;
a host without the key builds none, and the task still
runs for unresolved rows, which are unanswerable (R-E45). A missing secret, or `production` without `env: production`, leaves issuing
off and tells the admin; the module still runs and R-E45 offers EM-096 for what is unresolved. The fake issuer is
refused with `env: production`.

Tests: no key, no issuer; empty `kinds` still asks about an unresolved attempt; the key removed, or the environment moved,
with an unresolved attempt gives EM-096; a missing secret and `production` in
development each offer nothing and tell the admin; the fake in production is refused.

Test: `uv run pytest -q tests/integration/test_exports_issue_wiring.py`.

## Step 16: Config example and guides `[worker]`

Files: `config/example.yaml`, `docs/turn-on.md`, `docs/runbook.md`, `docs/architecture.md`.

The commented-out `issuing` key with synthetic series; turning a kind on (secrets, `test`, live check, `production`);
what to do with an attempt that stays unclear.

Test: `uv run pytest -q tests/unit/test_docs.py`.

## Step 17: Live check, owner present `[inline: real SUNAT, owner decides]`

Files: `docs/plan-erp-exports-d.md`.

Stop and ask the owner first; without them, leave this step open. Per kind: one document in `test`, compare its XML
and PDF with the SOL sample of O5; only then, on the owner's word, one real document in `production` on a real
shipment, checked in SOL. A kind with no test service goes straight to that, said beforehand. Record the results in
"Gate record" with no real number, name or RUC.

Test: `plan-next --check docs/plan-erp-exports-d.md`.

## Finish

`py-code-reviewer` and `py-security-auditor` on the whole diff (Opus), before step 17.

## Gate record

Waived by the owner's GO of 2026-12-09 (E-D610). Not available today, each one a "falta" in the bot, never a blocker:

- L1 to L9: a tagged `mk-sunat-api` release whose `docs/contract-erp.md` covers issuing.
- O1 to O4: the owner's series, the digital certificate and its password, the SOL user and password.
- O5: the SOL sample XML in the private samples folder.
- The test service answers (L5) and the series formats as SUNAT states them.
