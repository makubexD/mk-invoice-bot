# Plan: no XML needed outside flow B

Owner, 2026-12-22 (D242): outside flow B (the employer's reimbursements) the bot never needs an XML and stops
depending on it. Today `fetchers/portal.py` and `fetchers/email_inbox.py` succeed only with a matching XML, so a
PDF-only invoice in flow A waits on retries and then asks for the PDF. Mailbox filing already reads a PDF with no XML.

## Design

- A fetcher is told whether the flow needs an XML, from the flow's effective `required_docs` (so an `/admin` choice
  that asks for XML still holds). Flow B behaves exactly as today.
- Without an XML, a PDF is accepted only when its own text names the invoice: serie-numero (any zero padding), and for
  a mailbox attachment also the issuer RUC, since mail is unsigned. A PDF with no readable text is not accepted.
- Steps 1 to 4 make PDF-only downloads work. Step 5 then drops the XML outside flow B.

## Step 1: tell the fetchers whether XML is needed `[worker]`

Files: `src/invoicebot/fetchers/base.py` (`FetchInvoice.xml_required: bool = True`),
`src/invoicebot/pipeline/fetch.py` (set it from the effective flow), `tests/integration/test_pipeline_fetch.py`.

Cases: flow with `required_docs: [pdf]` gives false; with `[xml, pdf]` gives true; an `/admin` choice adding XML gives
true.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py`

## Step 2: does this PDF name the invoice `[worker]`

Files: `src/invoicebot/fetchers/pdf_match.py` (new, text through the `kernel.files.FileReader` port, so PDF parsing stays
in the sandboxed helper; fetchers may not import `filetext`, which imports `pipeline`),
`tests/unit/test_fetchers_pdf_match.py` (new, fake reader).

`async names_invoice(reader: FileReader, data: bytes, invoice: FetchInvoice, *, need_issuer: bool) -> bool`.

Cases: `F001-123` and `F001-00000123` match numero `123`; `F001-1234` does not; another serie does not; with
`need_issuer`, the RUC present is true and absent is false; no text, encrypted or broken PDF is false.

Test: `uv run pytest -q tests/unit/test_fetchers_pdf_match.py && uv run lint-imports`

## Step 3: portal accepts a PDF alone `[worker]`

Files: `src/invoicebot/fetchers/portal.py` (optional `reader: FileReader | None`, none means XML as today),
`src/invoicebot/app.py` (pass a `HelperReader`), `tests/integration/test_fetchers_portal.py`.

Cases: XML not required and a PDF naming the invoice is `OK`; a PDF naming another invoice is `MISSING_DOCS`; XML
present and mismatching is still `XML_MISMATCH`; XML required and PDF only is still `MISSING_DOCS`.

Test: `uv run pytest -q tests/integration/test_fetchers_portal.py`

## Step 4: mailbox fetcher accepts a PDF alone `[worker]`

Files: `src/invoicebot/fetchers/email_inbox.py` (same optional `reader`), `src/invoicebot/app.py` (pass it),
`tests/unit/test_fetchers_email_inbox.py`.

The XML search runs first, as today. Only with no XML match and XML not required: try PDF attachments whose name
matches, at most 5 downloads within the PDF cap, newest mail first, `need_issuer=True`.

Cases: PDF only with serie-numero and RUC is `OK` with one file; without the RUC is `NOT_FOUND_YET`; a matching XML
still wins; XML required and PDF only is unchanged.

Test: `uv run pytest -q tests/unit/test_fetchers_email_inbox.py`

## Step 5: drop the XML outside flow B `[inline: changes what a flow keeps and confirms]`

Files: `src/invoicebot/pipeline/fetch.py`, `src/invoicebot/pipeline/deliver_google.py`,
`tests/integration/test_pipeline_fetch.py`.

A fetched XML is not stored or delivered when the flow does not require it. **This gives up BR-F16 in flow A** (the XML
confirming the read amounts, D202); `docs/plan-erp-sunat-check.md` covers part of that. Check what reads the sheet's
XML column before changing it.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py tests/integration/test_flow_a.py`

## Step 6: expenses file a PDF with no XML `[inline: decides what is filed without a person]`

Files: `src/invoicebot/modules/expenses/candidates.py`, `mail_filing.py`, `api.py`, `invoices.py`, `module.py`,
`records.py`, `screens.py` (the company RUC and the job's day reach the reading),
`tests/unit/test_expenses_first_pdf.py` (new).

`first_pdf` with no matching XML reads the PDF with `pdf_invoice.read_pdf`, as the batch filing does; number, total,
currency and issuer must all be read, else it stays as today. This covers the inbox link and the R-G20 search.

Cases: PDF only, all read, is a candidate; a value unread is none; vendor RUC different is none; XML pair unchanged.

Test: `uv run pytest -q tests/unit/test_expenses_first_pdf.py`

## Step 7: purchases accept the factura without an XML `[inline: not built, owner question]`

Not built. `purchases_fetched.xml` is `NOT NULL`, and the XML is the only source of the invoice's lines, which the
difference check against what was bought uses (`purchases/check.py`); asking SUNAT for the PDF alone would lose them.
Purchases does not hard-depend on the XML: a PDF sent by hand is filed with a typed number and total (E-D297), and
SUNAT never blocks the filing (E-D661). Owner question in the PR: keep the pair, or take the PDF alone without the
lines.

## Step 8: docs `[inline: spec text]`

Files: `specs/02-requirements.md` (R-5.1, R-5.6), `specs/06-business-rules.md` (BR-F16), `docs/platform-map.md`
(the XML table and remove the gap), `config/example.yaml` (the D142 comment on flow A).

Test: `uv run pytest -q tests/unit/test_docs.py`
