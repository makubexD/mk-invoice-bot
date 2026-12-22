# Plan: mail filing from the PDF alone, and the guía (R-9.16)

Brief `1222-1658-catalog-1222-1710-expenses-filing-from-pdf-and-guia`. Branch `expenses-filing-pdf-guia-1222`.
Spec: `docs/mailbox-filing.md` section 1b (written first). Tooling only; nothing is deployed or applied.

Design: a PDF no XML pairs with is read with the existing text reader. `reading.doc_from_text` gives the number,
`reading.read_proof` the amount and currency; the issuer is the first RUC in the text that is not the buyer's.
A guía PDF becomes its own `ok` row of kind `guia`; the filer already puts any row's PDF in its folder, so only
the planner needs to name the guía on the invoice's book concept.

## Step 1: read an invoice from PDF text `[worker]`

Files: new `src/invoicebot/modules/expenses/pdf_invoice.py`, new `tests/unit/test_pdf_invoice.py`.
Pure functions, no I/O, module docstring citing R-9.16:

- `@dataclass(frozen=True) class PdfInvoice`: `doc: str`, `kind: str` (`Factura` or `Boleta`), `issuer: str`,
  `total: Decimal`, `currency: Literal["PEN","USD"]`.
- `@dataclass(frozen=True) class PdfUnreadable`: `field: str` (`number`, `total`, `currency`, `issuer`, `buyer`).
- `read_invoice(text: str, buyer_ruc: str, today: date) -> PdfInvoice | PdfUnreadable`: number from
  `reading.doc_from_text(text)` (None -> `number`); amount and currency from `reading.read_proof(text, today)`
  (either None -> `total`); RUCs are every `\b(10|15|17|20)\d{9}\b` in the text; `buyer_ruc` not among them ->
  `buyer`; issuer = first RUC that is not `buyer_ruc`, none -> `issuer`. Check order: number, total, issuer, buyer
  stops at the first missing. A buyer RUC present but different is `buyer` too (it is not `owner.ruc`).
- `guia_number(text: str) -> str | None`: first match of `\b(E[GV]\d{2})\s*[-‐‑–—−]\s*(\d{1,8})\b` as `EG01-123`
  (upper-case), only when `reading.doc_from_text(text)` is None (an invoice text is never a guía).
  The words "guía de remisión" alone do not give a number: None.
  Tests (every case, synthetic RUCs `20000000001` issuer and `20000000002` buyer): full invoice -> PdfInvoice with
  each field; boleta text `B001-5` -> kind `Boleta`; no number -> `number`; two different amounts and no "total"
  label -> `total`; no RUC besides the buyer -> `issuer`; buyer absent -> `buyer`; only the issuer RUC and a different
  buyer RUC `20000000003` -> `buyer`; USD text -> USD; guía text `EG01-0000123` -> `EG01-123`;
  guía text that also has `F001-9` -> None; text with only "guía de remisión" -> None.
  Test: `uv run pytest -q tests/unit/test_pdf_invoice.py`.

## Step 2: classify reads an unpaired PDF `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_dry_run.py`, `tests/unit/test_mailbox_dry_run.py`.
In `_invoice_rows`, replace the `for pdf in unpaired` `no xml` row: read each unpaired PDF with `reader.read`,
text empty -> `needs-human`, reason `pdf unreadable: text`. A guía text (`pdf_invoice.guia_number`) is skipped here
(step 3 handles it). Otherwise `pdf_invoice.read_invoice(text, buyer_ruc, today)`: `PdfUnreadable` ->
`needs-human`, `pdf unreadable: <field>`, name from `_anonymous_name`; `PdfInvoice` -> same folder, name, duplicate
rules and `seen` set as an XML row (factor the shared part into one helper, no copy), reason `read from pdf` for
status ok (duplicate keeps its reason), with `issuer`, `file_position`, `doc`, `total`, `currency` set. `today` is a new
`today: date` argument of `classify`, `read_mail` and `scan`'s `Run` (`Run.today`); the CLI passes the database date
it already uses for `since` or `date.today()` where no other exists (name it in the PR). The `no xml` reason leaves
the code; existing tests that expect it change to the new reasons.
Tests: PDF-only mail with a readable invoice text -> one `ok` row, reason `read from pdf`, fields set; buyer other
-> `pdf unreadable: buyer`; no total -> `pdf unreadable: total`; empty text -> `pdf unreadable: text`; the same
doc twice in one mail -> second `duplicate`, `same mail`; an XML mail still reads the XML (unchanged).
Test: `uv run pytest -q tests/unit/test_mailbox_dry_run.py tests/unit/test_cli_mailbox_dry_run.py`.

## Step 3: the guía row `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_dry_run.py`, `tests/unit/test_mailbox_dry_run.py`.
Add `guia: str | None = field(default=None, compare=False)` to `Row` (the guía's number on a guía row; the
guía numbers filed with an invoice on its row as `guia_docs: tuple[str, ...] = field(default=(), compare=False)`).
In `classify`, after the invoice rows: each unpaired PDF with a guía number: exactly one invoice row with status
`ok` or `duplicate` in the mail -> a row kind `guia`, folder of that invoice (`None` when the invoice has none),
name `Guia_<number>.pdf`, status `ok`, reason `guia of invoice`, `file_position` its position, `guia` set; and
the invoice row gets `guia_docs` with the numbers. Zero or several invoice rows -> `needs-human`,
`guia: several invoices` (several) or `guia: no invoice` (none). Two guías with the same number -> second `duplicate`
`same mail`. CSV and the stored table do not change (compare=False fields are runtime only).
Tests: one invoice + one guía -> three-row mail: invoice `ok` with `guia_docs == ("EG01-5",)`, guía row `ok`;
two invoices + guía -> `guia: several invoices`; guía alone -> `guia: no invoice`; duplicate guía number.
Test: `uv run pytest -q tests/unit/test_mailbox_dry_run.py`.

## Step 4: the book concept names the guía `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_filing_plan.py`, `tests/unit/test_mailbox_filing_plan.py`.
`_book_cells`: when `row.guia_docs` is not empty the concept is `(<issuer>) -- <doc>, <guia numbers sorted,
comma separated>` through `names.linked_concept` rules if they fit, else the f-string; a guía row (`attachment_kind`
`guia`) still returns no book cells (already so: kind is not `invoice`). The pending-row link path keeps using
`doc` only for matching. `plan_message` identity is unchanged, so a guía row is one more plan with a file and no
book. Stored rows come back from the table without `guia_docs`; the planner takes it from the fresh rows (the
rows it plans), so no schema change.
Tests: invoice row with `guia_docs=("EG01-5",)` -> concept `(20000000001) -- F001-1, EG01-5`; without -> as before;
a guía row -> no book cells, no skip reason; message with invoice + guía rows plans two files and one book.
Test: `uv run pytest -q tests/unit/test_mailbox_filing_plan.py`.

## Step 5: filing proof and docs `[worker]`

Files: `tests/integration/test_mailbox_filing.py`, `docs/mailbox-filing.md`.
Integration test with the existing fakes: a PDF-only invoice mail plus a guía PDF, run id stored from the dry run,
`mailbox-file --apply` -> two Drive files (`Factura_F001-1.pdf`, `Guia_EG01-5.pdf`) in the invoice folder, one book
row whose concept is `(20000000001) -- F001-1, EG01-5`; undo trashes both and clears the row. Docs: in section 4
table add the reasons `read from pdf`, `guia of invoice`, `pdf unreadable: <field>`, `guia: several invoices`,
`guia: no invoice`; remove any text saying a PDF with no XML is never filed.
Test: `uv run pytest -q tests/integration/test_mailbox_filing.py`.

## Step 6: review fixes, the reader `[worker]`

Files: `src/invoicebot/modules/expenses/pdf_invoice.py`, `tests/unit/test_pdf_invoice.py`.
From the review of #699 (a wrong total must never be filed as `ok`):

- Total: its own reader. A candidate line is one whose folded text has `importe total`, `total a pagar`,
  `importe a pagar`, `total general` or `total venta`, and none of `op.`, `gravad`, `inafect`, `exonerad`, `gratuit`,
  `igv`, `isc`, `detrac`, `anticipo`, `descuento`, `percep`, `retenc`. Its money is read by
  `reading.read_proof` on that line plus the next one. Exactly one distinct (amount, currency) among the candidates
  gives the total; none or two different is `PdfUnreadable("total")`. A bare `Total`, `Monto`, `Importe`
  line is no candidate.
- Issuer and buyer: the issuer is the first RUC in the text. If that is `buyer_ruc` the PDF is the owner's own sale:
  `PdfUnreadable("buyer")`. The buyer RUC must also appear after the issuer's; else `buyer`. A text with no RUC is
  `issuer`.
- Guía: a PDF is a guía when its folded title (first 5 non-blank lines) has `guia de remision` or `guia remision`.
  Its number is the first match of `\b(E[GV]\d{2}|[TV]\d{3})\s*-\s*(\d{1,8})\b` (upper-case, zeros dropped);
  an invoice number elsewhere in the text (a related invoice) does not change that. A guía title with no number
  is `PdfUnreadable("guia number")` through a new `read_pdf(text, buyer_ruc, today) -> PdfInvoice | PdfGuia |
PdfUnreadable` (`PdfGuia(number: str)`) used by the classifier; keep `read_invoice` for the invoice path.
- Currency is not a separate unreadable field (it comes with the money).
  Tests: every probe case of the review: `Total Op. Gravada S/ 100.00` then `Importe Total S/ 118.00` -> 118.00;
  `Total IGV: S/ 7.20` alone -> `total`; `Monto de detracción: S/ 120.00` then `Importe Total S/ 1,000.00` ->
  1000.00; `Total Anticipos S/ 50.00` alone -> `total`; item header `Importe` then `2 Tornillos S/ 40.00` -> `total`;
  two `Importe Total` lines with different amounts -> `total`; same amount twice -> read; owner first -> `buyer`;
  buyer absent -> `buyer`; guía `T001-45` with `Doc. relacionado: F001-123` and a title -> `PdfGuia("T001-45")`;
  invoice that mentions "guía de remisión" below its title -> invoice; `EG01-0000005` -> `EG01-5`.
  Test: `uv run pytest -q tests/unit/test_pdf_invoice.py`.

## Step 7: review fixes, the classifier `[worker]`

Files: `src/invoicebot/modules/expenses/mailbox_dry_run.py`, `tests/unit/test_mailbox_dry_run.py`.

- `_pdf_row` uses `pdf_invoice.read_pdf`; a `PdfGuia` is a `_Guia`.
- Guía file name `Guia_<invoice doc>_<guía number>.pdf` (two suppliers' `EG01-5` no longer collide).
- A guía belongs to the distinct invoice keys (issuer, doc) among the `ok`/`duplicate` invoice rows: exactly one key
  is needed (a second copy of the same invoice in the mail is not a second invoice); `guia_docs` goes on the row that
  is `ok`. If that one invoice is an inventory duplicate (already filed), the guía is `needs-human`, reason
  `guia: invoice already filed`. Several keys -> `guia: several invoices`; none -> `guia: no invoice`.
- A repeated guía number is marked `duplicate`/`same mail` only when its row is `ok`; a `needs-human` row keeps its reason.
  Tests: two copies of one invoice + guía -> guía `ok`; invoice already in the inventory + guía -> `guia: invoice
already filed`; two suppliers' guías with the same number -> different names; repeated number after `no invoice`
  keeps `guia: no invoice`; the name carries the invoice doc.
  Test: `uv run pytest -q tests/unit/test_mailbox_dry_run.py tests/unit/test_mailbox_filing_plan.py`; the integration
  test in `tests/integration/test_mailbox_filing.py` changes its expected guía file name and must still pass.

## Step 8: second review fixes, stricter reader `[worker]`

Files: `src/invoicebot/modules/expenses/pdf_invoice.py`, `tests/unit/test_pdf_invoice.py`, and the fixtures of
`tests/unit/test_mailbox_dry_run.py` / `tests/integration/test_mailbox_filing.py` only if a rule below breaks them.
The rule: when in doubt the PDF is `needs-human`; a wrong `ok` is the only failure that matters.

- Total: the label must be a whole word phrase (no letter before it, and not after `sub`/`sub `/`sub-`: `SUB TOTAL VENTA` is
  no label), and the money must be on the label line itself, after the label, exactly one money on that line (two
  moneys on the line -> not a candidate). Never read the next line. Check order stays: label present and no `_NOT_TOTAL` word.
  A line `IMPORTE TOTAL (INC. IGV) S/ 1,180.00` is refused (it holds `igv`); that is accepted. The `_NOT_TOTAL` words
  match whole words (`isc` no longer matches `fiscal`). A money with no symbol is not read.
- Credit and debit notes: a title (first 8 non-blank lines) with `nota de credito` or `nota de debito` ->
  `PdfUnreadable("credit note")`.
- Guía: the title is the first 8 non-blank lines. It is a guía only when it has `guia de remision` or
  `guia remision` and has neither `factura` nor `boleta` in it. The number is the first guía-number match in the
  title lines; none in the title -> `PdfUnreadable("guia number")`.
- Buyer: the buyer RUC must be the second distinct RUC in the text (the issuer is the first). Anything else is `buyer`.
  Tests: `SUB TOTAL VENTA S/ 1,000.00` then `TOTAL S/ 1,180.00` -> `total`; `IMPORTE TOTAL` then `Monto detraccion
S/ 94.40` -> `total`; label line without money -> `total`; header `Valor venta Importe Total` over a money line -> `total`;
  two moneys on the label line -> `total`; `IMPORTE TOTAL: S/ 118.00` -> 118.00; text with `fiscal` on the total line
  reads; credit note with `FC01-45` and with `F001-45` -> `credit note`; invoice with `Guia de remision remitente:
T001-45` below `FACTURA ELECTRONICA F001-123` -> invoice; guía title with the address `Mz T101-5` after the number
  -> the title's number; buyer printed third -> `buyer`.
  Test: `uv run pytest -q tests/unit/test_pdf_invoice.py tests/unit/test_mailbox_dry_run.py tests/unit/test_mailbox_filing_plan.py tests/integration/test_mailbox_filing.py`.

## Step 9: third review fixes, ambiguity is needs-human `[worker]`

Files: `src/invoicebot/modules/expenses/pdf_invoice.py`, `tests/unit/test_pdf_invoice.py`, and fixtures of the two
other test files only if a rule breaks them. A PDF is read only when it is unambiguous; anything else is `needs-human`.

- Credit/debit note: on the whole text with whitespace collapsed to single spaces and folded: `nota de credito`,
  `nota credito`, `nota de debito`, `nota debito` or `documento que modifica`, or a document number with a series
  starting `FC`, `FD`, `BC` or `BD` -> `PdfUnreadable("credit note")`.
- Total: every line with a label (the labels `importe total`, `total a pagar`, `importe a pagar`, `total general`;
  `total venta` is dropped) and none of the `_NOT_TOTAL` words (add `cuota`, `pendiente`) is a candidate. If the
  text has no candidate, or any candidate has no symbol-bearing money after its label, or exactly-one-money fails,
  or a money is written with an apostrophe thousands separator (`1'180.00`), or two candidates differ ->
  `total`. All candidates agreeing is the total.
- Number: all document-number matches (`reading.DOC` on the upper-case text) must be one distinct number;
  two different ones (an address `B201-3` and the invoice) -> `number`.
- Issuer and buyer: exactly two distinct RUCs in the text; the first is the issuer, the second must be `buyer_ruc`;
  any other count -> `issuer` (one or none) or `buyer` (three or more, or the second is not `buyer_ruc`).
- Guía: the guía phrase in the title (first 8 non-blank lines, whitespace collapsed) and no word `factura` or `boleta`
  anywhere in the text. The phrase in the title together with `factura`/`boleta` anywhere ->
  `PdfUnreadable("guia or invoice")`. Number: the first guía-number match in the collapsed title lines.
  Tests: one per case: credit note title on line 9, wrapped `NOTA DE\nCREDITO`, `NOTA  DE  CREDITO`, `FC01-12`,
  `Documento que modifica`; `Importe Total S/ 1'180.00` -> `total`; `Importe Total: 118.00` (no symbol) next to
  `Cuota 1 importe a pagar S/ 59.00` -> `total`; `Total Venta S/ 100.00` next to `Importe Total 118.00` -> `total`
  (`total venta` no label, the unsymbolled line is a candidate); a candidate pair 118.00 and 118.00 -> read; order
  number `20241234567` before the buyer -> `buyer` (three RUCs); issuer box after the buyer with only two RUCs ->
  `buyer`; address `B201-3` plus `F001-5` -> `number`; invoice with `Guia de remision: T001-45` in line 3 and
  `FACTURA` later -> `guia or invoice`; guía citing `Factura F001-1` -> `guia or invoice`; plain guía -> guía.
  Update section 1b of `docs/mailbox-filing.md` to say: the title is the first eight non-blank lines; the six rules above in one
  short bullet each. Test: the same four files as step 8.

## Step 10: anchor the PDF reader after the fourth review `[worker:high: reasoning: each rule must refuse, not guess]`

Files: `src/invoicebot/modules/expenses/pdf_invoice.py`, `tests/unit/test_pdf_invoice.py`, `docs/mailbox-filing.md`
(section 1b). Test: `uv run pytest -q tests/unit/test_pdf_invoice.py tests/unit/test_mailbox_dry_run.py`.
Wrong-ok cases to close, each gets one test that now reads `needs-human` (the issuer `20000000001`, buyer `20000000002`):

- Total line: whole line = label then one money with symbol, nothing else (`TOTAL A PAGAR 59.00 EFECTIVO S/ 100.00`,
  `Importe Total: 1,180.00   Vuelto: S/ 20.00` -> `total`). Whitespace in the line collapsed before the label search
  (`IMPORTE  TOTAL`, tab). Refuse `-S/ 1,180.00` and `(S/ 1,180.00)`.
- Not-total words add `retenid\w*`, `percibid\w*`, `detraid\w*`, `saldo`, `neto`, `en soles`, `en dolares`; any other
  line starting with `total` and holding a money is a competing candidate (plain `TOTAL S/ 5,000.00` next to prose
  `...importe total S/ 10,000.00` -> `total`; `TOTAL US$ 100.00` + `Importe total en soles S/ 375.00` -> `total`).
- Number and kind: taken only from the title; exactly one distinct number there; the title must hold `factura` or
  `boleta` as a word agreeing with the series kind, else `number`. `ESTADO DE CUENTA`, `COTIZACION ... Ref. factura
anterior F001-99` -> `needs-human`. `Serie: F001 Numero: 777` (no DOC match) -> `number`.
- Issuer RUC: match with `(?<!\d)` and `(?!\d)` instead of `\b` (`RUC20000000001` is found); an RUC on a line with
  `transportista`, `cliente` or `adquiriente` is never the issuer.
- Guía number: exactly one distinct guía number in the title, else refuse (`Guia remitente: EG01-5` + `V001-9`).
- `_guia_state`: also `ambiguous` when `reading.DOC` matches anywhere in the text (letter-spaced
  `F A C T U R A` or `FACT.` title citing a guía).
  Update section 1b to say each rule in one bullet.

## Step 11: close the fifth review's wrong-ok cases `[worker]`

Files: `src/invoicebot/modules/expenses/pdf_invoice.py`, `tests/unit/test_pdf_invoice.py`, `docs/mailbox-filing.md`
(section 1b). Test: `uv run pytest -q tests/unit/test_pdf_invoice.py tests/unit/test_mailbox_dry_run.py`.
Every case gets one test that now reads `needs-human` (issuer `20999999991`, buyer `20100000001`, header = company line,
RUC, `FACTURA ELECTRONICA`, `F001-00000123`, buyer line with its RUC):

- Label at the line start: a candidate line must begin with the label (after a leading `:` or `-`); text before it refuses
  the whole read (`Fondo de garantia 5% del importe total: S/ 59.00` after `Valor venta S/ 1,180.00`; `Orden de compra 4500
importe total: S/ 5.00` -> `total`).
- Deductions: when any line holds `detrac`, `retenc`, `percep`, `anticipo` or `neto`, a `total a pagar` or `importe a
pagar` line is not a candidate (only `importe total` and `total general` are). `Importe Total (IGV incluido): S/
1,180.00` + `Detraccion 12%: S/ 141.60` + `Total a pagar: S/ 1,038.40` -> `total`.
- Competitors: a line with a total word and a money-less amount (`TOTAL 1,180.00`) refuses; a total-word line whose money is
  on the next non-blank line competes (`TOTAL` then `S/ 1,180.00` then `Total a pagar: S/ 1,038.40` -> `total`); a line
  with `igv` and a total word and a money competes whatever its tax wording; `Precio de venta S/ 1,180.00` + `Retencion 3%`
  - `Total a pagar: S/ 1,144.60` -> `total` (deduction rule above).
- Currency: `en soles` / `en dolares` lines holding a money compete, not dropped (`Importe total en dolares: US$ 100.00` +
  `Total a pagar: S/ 370.00` -> `total`); a line with folded `moneda` naming soles or dolares that disagrees with the read
  currency refuses (`Moneda: DOLARES` + `Importe Total: S/ 100.00` -> `total`).
- Issuer: eleven digits split by spaces or dots (`20 999 999 991`, `20.555.555.551`) count as a RUC-like group; one found
  next to two real RUCs refuses (`buyer`). Add `transportes`, `transporte`, `ose`, `proveedor de servicios electronicos` to
  the forbidden words.
- Number: refuse when any other `reading.DOC` number appears in the full text than the title's one, or the title line holding
  it has `anticipo`, `relacionad`, `referencia` or `modifica` (`Factura de anticipo: F001-00000099` in the title with the real
  number after line 8; two invoices in one PDF -> `number`).
- Guía: a title with `transportista` refuses (`guia number`); an all-zero number refuses (`EG01-00000000`).
  Update section 1b with one bullet per rule.

## Step 12: close the sixth review's cases `[worker]`

Files: `src/invoicebot/modules/expenses/pdf_invoice.py`, `tests/unit/test_pdf_invoice.py`, `docs/mailbox-filing.md`
(section 1b). Test: `uv run pytest -q tests/unit/test_pdf_invoice.py tests/unit/test_mailbox_dry_run.py`.
Header H = company line, `RUC 20999999991`, `FACTURA ELECTRONICA`, `F001-00000123`, buyer line with `RUC 20100000001`.

- Split RUC groups: a group split by spaces or dots counts only toward the three-or-more RUC refusal when, with the
  separators removed, it has a RUC prefix (10, 15, 17, 20) and holds no money shape `\d+\.\d{2}`; otherwise it is ignored
  (H + `1 NIU 2 500.00 1000.00` and H + `Cta. Banco de la Nacion 00 123 456789` + a total -> `ok`). A split group is never
  returned as issuer or buyer: `_read_issuer` refuses unless the issuer matches `_RUC` exactly (`R.U.C. 20.999.999.991`
  as the only issuer RUC -> `issuer`; item row `1 NIU 2 500.00 1000.00` with no issuer RUC in the text -> `issuer`).
- Total IGV: an `igv` line competes only when it also holds a total label (`importe total`, `total a pagar`, `total
general`) or an includes word (`incluid`, `inc.`, `incluye`, `con igv`, `c/igv`). H + `Op. Gravada: S/ 1,000.00` +
  `Total IGV: S/ 180.00` + `Importe Total: S/ 1,180.00` -> `ok` 1180; `Importe Total (IGV incluido): S/ 1,180.00` +
  `Detraccion 12%: S/ 141.60` + `Total a pagar: S/ 1,038.40` -> still `total`. Update the test that locked the old behavior.
- Guia number: a title line holding a guia number that matches the related words (`anticipo`, `relacionad`, `referencia`,
  `modifica`) or `remitente` refuses (`guia number`): `Documento relacionado: EG01-00000055` + `V001-00000045`, and
  `Guia remitente referencia EG01-00000055` -> `guia number`. A plain `GUIA DE REMISION REMITENTE` title line with only
  its own number still reads.
- Currency words on a `moneda` line: dollars = `dolar`, `dolares`, `usd`, `us$`, `dollar`, `dollars`; soles = `sol`,
  `soles`, `pen`; whole words. `Moneda: DOLAR AMERICANO` and `Moneda: USD` with `Importe Total: S/ 100.00` -> `total`.
- Issuer forbidden words add `pse`, `autorizado`, `resolucion`, `representacion`. `Autorizado mediante PSE NUBEFACT RUC
20600000001` first with the issuer RUC absent -> `issuer`.
- Bare amount: on a total-word line any `\d{2,}` run without a symbol counts as a bare amount (`TOTAL 1038` after
  `Importe Total: S/ 1,180.00` -> `total`).
  Each case one test, docstring starting `R-9.16`. Update section 1b with one bullet per rule.

## Step 13: undo the evidence-dropping rules of step 12 `[worker]`

Files: `src/invoicebot/modules/expenses/pdf_invoice.py`, `tests/unit/test_pdf_invoice.py`, `docs/mailbox-filing.md`
(section 1b). Test: `uv run pytest -q tests/unit/test_pdf_invoice.py tests/unit/test_mailbox_dry_run.py`.
Principle: a rule may only add refusals; none may drop a line or a RUC from consideration. Header H as in step 12.

- IGV lines: deny by default. An `igv` line with a total word and a money competes, except the plain tax line: after
  folding, `total igv`, `igv total` or `igv` + optional rate text (`18%`, `(18.00%)`) then optional `:` then exactly one
  money. Remove `_IGV_COMPETES`. Cases -> `total`: H + `Total incl. IGV: S/ 1,180.00` + `Ret. 3%: S/ 35.40` + `Total a
pagar: S/ 1,144.60`; `Total inc IGV: US$ 100.00` + `Importe total: S/ 370.00`; `Total + IGV: S/ 1,180.00` +
  `Importe total: S/ 1,000.00`; `IGV S/ 180.00   TOTAL S/ 1,180.00` + `Importe total: S/ 1,000.00`. Still `ok` 1180:
  `Op. Gravada: S/ 1,000.00` + `Total IGV: S/ 180.00` + `Importe Total: S/ 1,180.00`, and the same with `IGV Total`.
- PSE lines: stop skipping them. A RUC on a line with `pse`, `autorizado` or `resolucion` still counts toward the
  three-or-more refusal but can never be the issuer or the buyer (like the forbidden words); remove `representacion` from
  that list. Cases: the Agencia de aduana + `Representacion impresa ... emitida por EMPRESA SAC RUC 20999999991` text
  -> `buyer`; `EMPRESA SAC RUC 20999999991 Autorizado mediante Resolucion 0340050005315` + `NUBEFACT SA 20600000001` ->
  `buyer`. The step 12 PSE test (`Autorizado mediante PSE NUBEFACT RUC 20600000001` first, issuer absent) stays `issuer`.
- Guía title regex: allow `electronica` between `remision` and `remitente` (`GUIA DE REMISION ELECTRONICA REMITENTE
EG01-00000055` -> reads `EG01-55`).
- Currency word: on a `moneda` line read the currency word only in the text right after `moneda` and an optional `:`,
  up to two spaces or the end (`Moneda: SOLES  Tipo de cambio US$ 1 = S/ 3.70` -> `ok` PEN; `Moneda: DOLARES` + `Importe
Total: S/ 100.00` -> still `total`).
  Each case one test, docstring starting `R-9.16`; update the step 12 tests that locked the old behavior. Update section
  1b with one bullet per rule.

## Step 14: close the seventh review's three wrong-ok cases `[worker]`

Files: `src/invoicebot/modules/expenses/pdf_invoice.py`, `tests/unit/test_pdf_invoice.py`, `docs/mailbox-filing.md`
(section 1b). Test: `uv run pytest -q tests/unit/test_pdf_invoice.py tests/unit/test_mailbox_dry_run.py`.
Principle as step 13: only add refusals. Header H as in step 12; issuer 20999999991, buyer 20100000001.

- Issuer swap removed (`_read_issuer`): if the first party RUC is on a forbidden line, return `PdfUnreadable("issuer")`;
  delete the swap branch. Case -> `issuer`: `FACTURA ELECTRONICA F001-00000123` + `Cliente: OWNER RUC 20100000001` +
  `Almacen destino RUC 20555555551` + `Importe Total: S/ 1,000.00`. Update any step 10-13 test that locked the swap.
- Money two lines down (`_competing_money`): a total-word line with no money whose next non-blank line has neither money
  nor a bare amount now returns `None` (refuse) instead of `set()`, unless that line is a total word, not-total word or
  non-competing word (those keep `set()`). Case -> `total`: `TOTAL` + `SOLES` + `S/ 1,180.00` + `Importe Total: S/ 1,000.00`.
- Hyphenated RUC: `_SPLIT_RUC` separator class also allows `-` (`20-55555555-1` counts toward the three-or-more
  refusal). Case -> `buyer`: H + a third RUC written `20-55555555-1`.
  Each case one test, docstring starting `R-9.16`. One bullet per rule in section 1b.
- Not done, noted in the PR: pay-line and not-total-word drops (steps 9 and 11 design), guía issuer check (needs a
  classifier plan), R-9.16 citation (owner question).

## Step 15: split RUC search finds overlapping groups `[worker]`

Files: `src/invoicebot/modules/expenses/pdf_invoice.py`, `tests/unit/test_pdf_invoice.py`. Test: `uv run pytest -q
tests/unit/test_pdf_invoice.py tests/unit/test_mailbox_dry_run.py`. Step 14's `-` in `_SPLIT_RUC` lets a match start at
digits before a hyphen; it is discarded and `finditer` skips the RUC-like group inside it (`Ref: 123-20 555 555 551`
found nothing). In `_ruc_matches` find overlapping groups: `_SPLIT_RUC` with a lookahead `(?=(...))` and
`match.group(1)`, or retry one character after each discarded match; keep every group that counted before.
Cases -> `buyer` (H + two RUCs as step 14, `Importe Total: S/ 118.00`): a line `Ref: 123-20 555 555 551`; a line
`1-20-55555555-1`. Each one test, docstring starting `R-9.16`.

## Step 16: finish `[inline: review and PR]`

ruff, format, mypy, lint-imports, `py-code-reviewer` again, merge on `pr-ready`.
