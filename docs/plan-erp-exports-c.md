# Plan: ERP exports, part 3: the forwarder's mail (E6c `erp-exports-mail`)

Spec: `specs/erp/mvp3/spec.md`, R-E31 to R-E35 and the mail rows of its changes table. Lane `exports`.

## Preconditions

`docs/plan-erp-exports-b.md` finished and merged, and E5a's mail built and merged: `CompanyMail`, the send of R-Q9 and
the watch of R-Q10 (`docs/plan-erp-quotations-a.md`, steps 11 to 14). If not, stop and say so. The rules for every step
are those of part 1. Before turning it on: P6.

Read the built mail code first (`kernel/mail.py`, the send and watch modules, the module's mail hooks): this plan was
written against their requirements, not their code. Where a name below differs, follow the code.

## Step 1: what a read mail gives `[inline: untrusted input, kernel port]`

Files: `src/invoicebot/kernel/mail.py`, `erp_google/company_mail.py`, `tests/unit/test_erp_google_company_mail.py`.

- Recipients (to and cc), the text body (plain, or stripped from HTML with table rows kept as lines), capped, whether the sender is verified (R-E31), and
  `attachment(message_id, index)` with the size limit checked before the bytes are fetched.
- Cases: an HTML table gives `Label: value` lines; an oversized body is cut; an oversized attachment is refused; a
  header with several addresses and display names parses; DMARC fail, and an authentication header the sender wrote
  itself, are not verified.
- Test: `uv run pytest -q tests/unit/test_erp_google_company_mail.py`.

## Step 2: a module claims senders `[inline: routing, kernel]`

Files: `kernel/registry.py`, the watch module, `tests/integration/test_kernel_mail_watch.py`.

- A module may say which senders are its own; asked after the customer cards (R-E31).
- Cases: a forwarder address reaches `exports`; one also on a customer card goes to `sales`; module off, it is left.
- Test: `uv run pytest -q tests/integration/test_kernel_mail_watch.py`.

## Step 3: reading a saved file back `[inline: kernel port]`

Files: `kernel/storage.py`, `erp_google/drive.py`, `tests/unit/test_erp_google_drive.py`, the storage fakes.

- `Folders.read_file(file_id)`, size-capped, for attachments. Skip the step, and say so, if it exists.
- Test: `uv run pytest -q tests/unit/test_erp_google_drive.py`.

## Step 4: the table and the setting `[inline: schema]`

Files: `migrations/versions/<next>_exports_mail.py`, `modules/exports/records.py`, `settings.py`, `module.py`,
`tests/integration/test_schema.py`, `tests/unit/test_admin_setting_ids.py`.

- `exports_mail` and `exports.forwarder_emails` (a list of addresses, validated).
- Cases: a bad address refused in /admin; the schema test.
- Test: `uv run pytest -q tests/integration/test_schema.py tests/unit/test_admin_setting_ids.py`.

## Step 5: linking a booking `[inline: untrusted input, judgment]`

Files: `modules/exports/mail_in.py`, `screens_mail.py`, `module.py`, `handler.py`,
`tests/integration/test_exports_mail_link.py`.

- R-E31: by thread, by booking number as a whole token, else EM-070 or EM-071. The thread is registered on linking.
- Cases: the same mail twice acts once; a booking number inside a longer number does not match; two waiting operations
  ask; "Ninguna" leaves it; the first answer wins; a later thread with the booking number links itself; an unverified sender is asked, with EM-081.
- Test: `uv run pytest -q tests/integration/test_exports_mail_link.py`.

## Step 6: reading the body `[inline: untrusted input, parser]`

Files: `modules/exports/mail_text.py`, `mail_in.py`, `screens_mail.py`,
`tests/unit/test_exports_mail_text.py`, `tests/integration/test_exports_mail_load.py`.

- Pure readers for a loading date and hour, unit data (through `unit.py`) and an inspection notice; R-E34's EM-072 to
  EM-074. Nothing changes without a tap.
- Cases: day with month name and `19hr`; no hour; a quoted older message below the reply is ignored; a changed date
  gives EM-073; the same date again is silent.
- Test: `uv run pytest -q tests/unit/test_exports_mail_text.py tests/integration/test_exports_mail_load.py`.

## Step 7: incoming files and receipts `[inline: untrusted files]`

Files: `modules/exports/mail_in.py`, `screens_mail.py`, `drive.py`, `tests/integration/test_exports_mail_files.py`.

- R-E34's attachments and R-E35 (EM-075, EM-076, EM-082; "Registrar pago" is sales' button, only for who may change
  the quotation). The watch calls the handler inside its transaction: only record there, and fetch, save and read after
  commit, retried if it fails.
- Cases: a ticket changes nothing until "Usar"; "No es eso" leaves it in `5_Correos`; an
  executable or oversized file is not saved; the attachment's name never becomes a path.
- Test: `uv run pytest -q tests/integration/test_exports_mail_files.py`.

## Step 8: replying to everyone `[inline: outbound mail, security]`

Files: `modules/exports/mail_out.py`, `screens_send.py`, `module.py`, `handler.py`,
`tests/integration/test_exports_mail_send.py`.

- R-E32: recipients, the screen EM-077 with new addresses marked, "Editar texto", the kernel send, and the module's
  sent, failed and bounced hooks (EM-078, EM-079).
- Cases: the company address is not a recipient; a retried send leaves once; an address added by the last message is
  marked; the recipients sent are exactly those shown (a newer message asks again); a non-admin cannot send the BL
  approval.
- Test: `uv run pytest -q tests/integration/test_exports_mail_send.py`.

## Step 9: each mail on its screen `[inline: outbound mail]`

Files: `modules/exports/screens_load.py`, `screens_version.py`, `screens_send.py`, `screens_bl.py`,
`screens_invoice.py`, `tests/integration/test_exports_mail_screens.py`.

- "Enviar" beside each by-hand button for EM-202 to EM-208, R-E33's load notice as a new thread registered to the operation, and "Correos" in "Más". A sent packing
  list and invoice close the versions as "Ya los envié" does.
- Cases: each mail with its attachments; no booking thread means no "Enviar"; a contact with no address keeps the copy
  text.
- Test: `uv run pytest -q tests/integration/test_exports_mail_screens.py`.

## Step 10: docs and finish `[inline: finish]`

Files: `docs/architecture.md`, `docs/runbook.md`, `docs/plan-erp.md`, `tests/integration/test_exports_flow.py`.

- A flow from the forwarder's first mail to the approved BL.
- Full gate of `CLAUDE.md`, then `py-code-reviewer` and `py-security-auditor` on the whole diff (mail input, outbound
  recipients, attachments).
- Test: `uv run pytest -q tests/integration/test_exports_flow.py`.
