# Receipt download, phase 1: Perunio behind the SUNAT answer

Roadmap: `docs/plan-receipt-download.md`.

## For the owner to decide

Each has a default, and the steps below are written with it.

1. **SUNAT code 3** ("authorized"). You said Perunio runs only after code 1, but R-4.4 counts 3 as found too.
   Default: code 1 only.
2. **Fetch by typed key** (R-S11) also calls Perunio. The SUNAT check needs the date and the total, which a typed key
   does not have, so gating it would stop it working. Default: not gated.
3. **The wait.** Perunio keeps its place after the mailbox search (R-S6), whose schedule runs 5 min, 1 h, 6 h and
   24 h, so it may first run about 31 hours later. Default: keep the order.
4. **A late confirmation.** SUNAT can answer "not found" first and "found" on a re-check 24 to 72 hours later. If the
   fetch chain has ended by then, nothing restarts it; [Reintentar] does. Default: leave it.
5. **SUNAT does not answer.** At validation that schedules no re-check, so Perunio does not run for that receipt.
   Default: leave it; [Reintentar] does not ask SUNAT again.

6. **The unknown QR link notice.** Default: the admins get the whole link as soon as `qr_url` is blocked, written so
   it cannot be tapped or previewed (`hxxps://portal[.]example[.]pe/...`). Telegram would otherwise fetch the page to
   build a preview, and the link comes from a photo. The other choices: the host only, a tappable link with the
   preview turned off (a channel change), or only when the chain ends without the file.
7. **Receipts SUNAT is never asked about.** It is asked only when the buyer read is one of our RUCs. With no buyer
   read and the flow picked by hand, Perunio does not run. Default: leave it; correcting the buyer asks SUNAT.
8. **A PDF already paid for** (kept after a typed key or a failed save) also waits for code 1, so the sender may be
   asked for a file the bot holds. Default: it waits.

## Step 1: Amend the specs `[inline: rule wording, judgment]`

Files: `specs/05-open-questions.md`, `specs/02-requirements.md`, `specs/erp/mvp1/spec.md`.

- D250: Perunio in the fetch chain runs only when the stored SUNAT answer is code 1 (owner, 2026-12-23: read, then
  SUNAT confirms, then Perunio). List the eight questions above as open with their defaults. For the typed key, say
  that today's behaviour (no check) stays until the owner answers; leave R-S11's text unchanged. Also record: kept
  paid files wait for code 1 too; a follow-up, before the validez API is ever turned on, that its re-check compares
  only the count, so an edit during the call can store the old values' answer (the apiperu path guards this).
- R-S5: add the gate, kept files included.
- R-4.4: note that with no answer at validation, Perunio does not run.
- `specs/02-requirements.md` R-5.2: add `perunio` to the list of fetchers (as R-S5 defines it) and to the default
  flow A order after `email_inbox`, as `specs/03-design.md` already has it.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: Gate Perunio on SUNAT code 1 `[inline: money, a paid call]`

Files: `src/invoicebot/pipeline/fetch.py`, `tests/integration/test_pipeline_fetch.py`, `docs/platform-map.md`,
`docs/manual/sunat.md`, `config/example.yaml`.

In `handle`, after `load_reading`, when the flow lists `PERUNIO_FETCHER`, read `sunat_answer(conn, job.invoice_id)` on
the connection already open. Unless it equals `(1,)`, leave `perunio` out of the registry passed to `_step`. Record no
attempt. Each job reads the answer again; a chain that already ended needs [Reintentar]. Log `perunio_gated` with the
SUNAT code on the "step done" line (it means "not confirmed at this job"). Say in the map, in the manual's section on
turning `perunio` on and in the `example.yaml` comment on what `perunio` needs: it runs only after SUNAT code 1, so
with the SUNAT check off it never runs from the chain.

Cases, flow `[qr_url, perunio, manual]`, `qr_url` answering `no_url`:

- Code 1: Perunio runs.
- Code 0, 2, 3 or 4, a stored status with a null code, and never asked: no `perunio` attempt, `MANUAL_REQUIRED`.
- Code 0 at the Perunio turn ends `MANUAL_REQUIRED`; then code 1 is stored and `retry_documents` runs: Perunio runs.
- Code 0 while `qr_url` runs, then 1 before the next job: Perunio runs.

Existing Perunio tests in the file get a stored code 1 (`test_failed_commit_keeps_the_paid_download_for_the_next_run`
among them).

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py tests/integration/test_pipeline_perunio_admin.py`

## Step 3: Send the admins a blocked QR link `[inline: user-facing copy]`

Files: `src/invoicebot/pipeline/fetch.py`, `src/invoicebot/pipeline/outgoing.py`,
`src/invoicebot/rules/messages_es.py`, `src/invoicebot/rules/catalog.py`, `specs/06-business-rules.md`,
`docs/platform-map.md`, `tests/integration/test_pipeline_fetch.py`.

Add BR-F31 to `specs/06-business-rules.md` with its catalog entry and text in this step, as the parity test needs: WHEN
`qr_url` is blocked for an invoice, the admins get one notice per fetch round with the invoice number and the link,
defanged. No state change, and the sender's messages do not change. BR-F02 does not change. The message key is exactly
`BR-F31`. Add it to the platform map.

Where the `qr_url` attempt is recorded as `GUARD_BLOCKED`, call `queue_admin_alert` in the same transaction, when
`reading.document_url` is set. Give `queue_admin_alert` an optional `invoice_id` and pass it, so `invoice forget`
removes the row. The link is untrusted: keep only printable characters (`str.isprintable`), write `http` as `hxxp` and
every `.` as `[.]`, cut at 300 characters and end a cut link with `…`. No button. A blocked redirect reports the first
link, so the wording says the link "no se pudo seguir", not why.

Cases:

- A link on an unknown host: one notice per admin with `#id` and the defanged link, sent before the chain ends, and the
  outbox row carries the invoice id.
- No `qr_url` attempt blocked: no notice.
- A 1,000-character link is cut and ends with `…`.
- A line break and a right-to-left override are removed.
- A later job of the same round queues no second notice.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py tests/unit/test_rules_parity.py tests/unit/test_messages_es.py`

## After merge (host, not a code step)

In this order, and only after the owner's GO:

1. Check that the live secret `perunio_api_key` exists, `sunat.port` is `mk_sunat`, `/admin` → SUNAT is on
   "Original", the SUNAT check is on (`sunat.apiperu.enabled` or the validez API), and the account has credits.
2. Deploy.
3. Add `perunio` to the live flow A `fetchers`, after `email_inbox`. The live config is the owner's (R-S6). Flow B
   (Trabajo) stays without it (E-D018).
4. On the next flow A receipt from an issuer with no portal, confirm the file arrives and read the credits left.
