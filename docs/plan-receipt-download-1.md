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

6. **The unknown QR link notice.** Default: the admins get the whole link as plain text, as soon as `qr_url` is
   blocked, so you can open it and teach the portal. A chat app may make it tappable, and it comes from a photo. The
   other choices: the host only, or only when the chain ends without the file.

## Step 1: Amend the specs `[inline: rule wording, judgment]`

Files: `specs/05-open-questions.md`, `specs/02-requirements.md`, `specs/erp/mvp1/spec.md`.

- D250: Perunio in the fetch chain runs only when the stored SUNAT answer is code 1 (owner, 2026-12-23: read, then
  SUNAT confirms, then Perunio). List the six questions above as open with their defaults. For the typed key, say
  that today's behaviour (no check) stays until the owner answers; leave R-S11's text unchanged.
- R-S5: add the gate.
- `specs/02-requirements.md` R-5.2: add `perunio` to the list of fetchers (as R-S5 defines it) and to the default
  flow A order after `email_inbox`, as `specs/03-design.md` already has it.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: Gate Perunio on SUNAT code 1 `[inline: money, a paid call]`

Files: `src/invoicebot/pipeline/fetch.py`, `tests/integration/test_pipeline_fetch.py`, `docs/platform-map.md`.

In `handle`, when the flow lists `PERUNIO_FETCHER`, read `sunat_answer(conn, job.invoice_id)` on the connection already
open. Unless it equals `(1,)`, leave `perunio` out of the registry passed to `_step`. Record no attempt, so a later job
asks again and can run it. Log `perunio_gated` with the SUNAT code on the "step done" line. Update the map: Perunio
needs code 1, so with the SUNAT check off it never runs from the chain.

Cases, flow `[qr_url, perunio, manual]`, `qr_url` answering `no_url`: code 1, Perunio runs; code 0, 2, 3 or 4, no
Perunio attempt and `MANUAL_REQUIRED`; stored status with a null code, the same; never asked, the same; code 0 at one
job and 1 at the next, Perunio runs at the second. Existing Perunio tests in the file get a stored code 1; so does any other test that fails only because it lacks one.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py tests/integration/test_pipeline_perunio_admin.py`

## Step 3: Send the admins a blocked QR link `[inline: user-facing copy]`

Files: `src/invoicebot/pipeline/fetch.py`, `src/invoicebot/rules/messages_es.py`, `src/invoicebot/rules/catalog.py`,
`specs/06-business-rules.md`, `tests/integration/test_pipeline_fetch.py`.

Add BR-F31 to `specs/06-business-rules.md` with its catalog entry and text in this step, as the parity test needs: WHEN
`qr_url` is blocked for an invoice, the admins get one notice with the invoice number and the link. No state change,
and the sender's messages do not change. BR-F02 does not change.

Where the `qr_url` attempt is recorded as `GUARD_BLOCKED`, call `queue_admin_alert` with BR-F31 in the same
transaction, when `reading.document_url` is set. The link is untrusted: send it as plain text with no button, cut at
300 characters, with control characters and line breaks removed. A blocked redirect reports the first link, so the
wording says the link "no se pudo seguir", not why.

Cases: a link on an unknown host, one notice per admin with `#id` and the link, sent before the chain ends; no
`qr_url` attempt blocked, no notice; a 1,000-character link is cut; a link with a line break arrives on one line; a
later job of the same chain queues no second notice.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py tests/unit/test_rules_parity.py tests/unit/test_messages_es.py`

## After merge (host, not a code step)

In this order, and only after the owner's GO:

1. Check that the live secret `perunio_api_key` exists, `sunat.port` is `mk_sunat`, and the account has credits.
2. Deploy.
3. Add `perunio` to the live flow A `fetchers`, after `email_inbox`. The live config is the owner's (R-S6). Flow B
   (Trabajo) stays without it (E-D018).
4. On the next flow A receipt from an issuer with no portal, confirm the file arrives and read the credits left.
