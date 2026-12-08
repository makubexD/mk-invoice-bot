# ERP exports E6a: send a held quotation's new version

The quotation mail (merged from `main`) sends only a quotation in state `draft`. R-E20 (`specs/erp/mvp3/spec.md`) also
sends a held quotation's new version, which stays `accepted`. Today "Enviar" there does nothing and says nothing.
Branch `erp/exports-a`, PR #183: not merged until these steps are done.

The rule for "may be sent" is the one for "may be edited": `records._EDITABLE_SQL` in `modules/sales/records.py`.

## Step 1: send a held version `[inline: state rules across the mail paths]`

Files: `src/invoicebot/modules/sales/mail_records.py`, `drafts.py`, `mail_events.py`,
`records.py`, `specs/erp/mvp3/spec.md`, `tests/integration/test_sales_held.py`.

- A sent held version is not editable or sendable again (R-Q36); releasing it leaves the quotation `sent`.
- `_STAMP_SQL`, `_CURRENT_SQL`, `drafts._keep_draft` and `set_sent_from_gmail` follow the editable rule instead of
  `state = 'draft'`.
- A held version that was sent keeps the quotation `accepted`, its money and `agreed_version` unchanged.
- Cases: "Enviar" on a held v2 sends one mail and the quotation stays `accepted`; v2 sent by hand from Gmail is marked
  sent; with closed versions "Enviar" answers VE-178 and sends nothing.
- Test: `uv run pytest -q tests/integration/test_sales_held.py tests/integration/test_sales_send.py`.

## Step 2: a bounce of a held version, and two small findings `[inline: state rules]`

Files: `src/invoicebot/modules/sales/mail_records.py`, `mail_events.py`, `drive.py`, `texts_es.py`, both specs,
`tests/integration/test_sales_held.py`, `tests/integration/test_sales_mail_events.py`.

- A bounce of a held version's mail unsends that version and sends VE-179 (VE-086 says "Borrador") as R-Q46 does; the quotation stays
  `accepted` (`_UNSEND_SQL` matches only `sent` today).
- VE-042 names as history the highest earlier version that is not discarded, not `version - 1`.
- `save_pdf` of a frozen version must not hand a fresh export to a send as if it were the stored PDF: refuse it.
- Rename `test_closed_versions_answer_ve098` to `..._ve178`.
- Cases: bounce of held v2 gives VE-179, state `accepted`; after v2 is discarded, sending v3 names v1.
- Test: `uv run pytest -q tests/integration/test_sales_held.py tests/integration/test_sales_mail_events.py`.
