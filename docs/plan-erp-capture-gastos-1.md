# A captured company receipt opens its expense, phase 1

Roadmap: `docs/plan-erp-capture-gastos.md`. Today a company receipt that capture delivers needs `/gastos` again to
reach Gastos. After this phase Gastos opens it: expense, book row, invoice PDF in the order folder, bank line linked.

The worked example, with synthetic names and RUCs in tests: factura FF02-2830 of the restaurant, 29/10/2026,
S/ 112.80, a vendor not yet in the catalog. The soles bank line of 29/10/2026 is money out, S/ 115.80, unlinked and
already answered "Es un gasto". Result: folder `Facturas/2026/10/Compras - Pagos/09_<name>` with the PDF in its root,
a book row dated 29/10/2026 with out 115.80 and concept `(09_<name>) -- FF02-00002830 [+3 DE PROPINA]`, and the line
linked to that row.

The worker is off (owner, 2026-12-22): every step runs in the main session, `Route: inline:worker unavailable` for
the `[worker]` ones.

## Design notes

- **No event exists.** `events/` is empty, so a periodic task polls (E-D050, every minute).
- **The PDF.** Delivery deletes capture's files (R-9.7). A flow with `chat_documents: [pdf]` keeps a copy under
  `data_dir/docs/<invoice id>` for 30 days; the kernel lookup reads it through `pipeline.chat_docs.kept_documents`.
  `.importlinter` allows this (the kernel already imports `pipeline`, and modules may import it indirectly), so no
  new seam is wired in `erp_seams.py`. With no copy the expense opens with its invoice missing.
- **States** of `expenses_captured`: `waiting` (no single payment yet), `asked`, `ready` (everything known, not yet
  opened), `opened` (expense exists, filing or telling left), `done`, `known` (already in Gastos).
- **Retry.** Opening is one transaction. Filing the PDF, writing the row to the sheet and telling come after it, and
  each is skipped when already done, so a run after a failure never makes a second expense or row.
- **Rollback.** The new column `expenses_expenses.tip` is expand-only and passes the health check of the previous
  image, but that image reads expenses with `SELECT *` into a dataclass without the field, so its Gastos screens
  fail. The same happened with `0033`. Roll forward instead of back.
- **Ids.** Rules R-G57 to R-G60, decisions E-D838 to E-D845, texts GA-612 to GA-622, migration `0090`. Check that
  they are still free before step 1.

## Texts (proposals: the owner reads them before step 13)

| Id     | Text                                                                                                                                           | Buttons           |
| ------ | ---------------------------------------------------------------------------------------------------------------------------------------------- | ----------------- |
| GA-612 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. Pago en {account} el {paid}: {amount}. ¿La registro en Gastos?                         | GA-620, "Después" |
| GA-613 | Llegó la {kind} {doc} de {issuer}: {total}, del {date}. Pago en {account} el {paid}: {amount}, con {tip} de propina. ¿Es así?                  | GA-621, "Después" |
| GA-614 | ¿Con qué nombre corto guardo a {issuer}? Escríbelo, o toca el botón para usar "{name}".                                                        | GA-622, "Después" |
| GA-615 | Llegó la {kind} {doc} de {issuer}: {total}. No encuentro un solo pago en el banco para ella. La registro cuando aparezca; si no, usa /gastos.  |                   |
| GA-616 | Llegó la {kind} {doc} de {issuer}. El gasto {number} de ese proveedor espera su {kind}: adjúntala ahí.                                         |                   |
| GA-617 | Registré la {kind} {doc} de {vendor} en {path}. Fila {row} del libro: {concept}. Carpeta: {folder} Libro: {book}                               |                   |
| GA-618 | Registré el gasto de {vendor} en {path}. Fila {row} del libro: {concept}. No tengo guardado el PDF: adjúntalo. Carpeta: {folder} Libro: {book} |                   |
| GA-619 | SUNAT no reconoce el RUC de {issuer}. Regístralo con /gastos.                                                                                  |                   |
| GA-620 | Registrar                                                                                                                                      | (button title)    |
| GA-621 | Sí, con propina                                                                                                                                | (button title)    |
| GA-622 | Usar ese nombre                                                                                                                                | (button title)    |

`{kind}` is "factura" or "boleta". "Después" is the existing later button (`screens.later_button`). The category
question reuses GA-007, with that button as its last row.

## Step 1: spec rules, decisions and texts `[inline: spec wording and texts the owner reads]`

Files: `specs/erp/mvp4a/spec.md`.

Add a subsection `### Captured company receipts (E4f)` in section 2 with:

- **R-G57** Once a minute Gastos takes each delivered factura or boleta whose buyer RUC is the company's and that
  arrived after the task first ran. It handles each once (`expenses_captured`). One already on an expense (same
  issuer RUC and number, zeros ignored) is left without a message. A receipt claimed for reimbursement is never
  taken. When the vendor has an expense waiting for its invoice, paid nothing or about that total, no second one is
  opened: GA-616 once.
- **R-G58** The payment is an unlinked outgoing bank line of the receipt's currency. Exactly one with the exact total
  within 3 days is certain. With none, exactly one on the receipt's date, above the total by at most
  `expenses.tip_limit_percent` (default 15), is proposed as total plus tip and confirmed by a tap. Anything else
  sends GA-615 once and is looked at again each run.
- **R-G59** A confirmed tip is kept on the expense. Its rows end ` [+{tip} DE PROPINA]` (a whole amount without
  decimals, else two) in every concept form, and it does not count towards "pagado de más".
- **R-G60** A known vendor with a last used category and a certain payment is opened with no question. Otherwise one
  message says what was found; after its tap only the missing category (R-G6's list) and the new vendor's short name
  are asked. The sender is asked and told when they hold `gastos`, else the owner. GA-617, or GA-618 with no PDF,
  follows once the row is on the sheet.

In R-G14 add "(a confirmed tip is left out, R-G59)". In R-G27 add `tip_limit_percent`. In section 3 add the tables
`expenses_captured` and `expenses_captured_start` and the column `tip` of `expenses_expenses` (step 2 gives the
columns). In section 4 add the eleven texts of the table above, exactly (GA-613's `{tip}` is money, `S/ 3.00`). In
section 5 add:

- E-D838 (2026-12-24, owner): captured company receipts open their expense; chosen by buyer RUC, not by flow; start
  marker on the invoice's `created_at`, set at the task's first run.
- E-D839: such an expense takes the month of its payment date. R-G8 is unchanged for `/gastos`.
- E-D840: exact total first, then a tip on the receipt's own date; limit 15%.
- E-D841: the document is `serie-numero` with the number padded to 8 digits; "already in Gastos" ignores zeros.
- E-D842: the PDF is the copy capture keeps for "Ver documentos"; without it the invoice stays missing.
- E-D843: claimed receipts and a vendor's expense waiting for its invoice are left alone.
- E-D844: the tip is a column of the expense; the previous image cannot read expenses after `0090` (as `0033`).
- E-D845: the person asked is the sender with `gastos`, else the owner.

Test: `npx prettier --check specs/erp/mvp4a/spec.md`

## Step 2: migration `0090` and the tip field `[worker]`

Files: `migrations/versions/0090_captured_receipts.py`, `src/invoicebot/modules/expenses/records.py`,
`tests/integration/test_expenses_schema.py`, `tests/integration/expenses_db.py`.

Migration, `down_revision = "0089"`, plain SQL through `op.execute`:

```sql
CREATE TABLE expenses_captured_start (
    id boolean PRIMARY KEY DEFAULT true CHECK (id),
    since timestamptz NOT NULL DEFAULT now());
CREATE TABLE expenses_captured (
    invoice_id bigint PRIMARY KEY,  -- capture's invoice id, no foreign key
    state text NOT NULL CHECK (state IN ('waiting','asked','ready','opened','done','known')),
    person text,
    account_code text, year integer, month integer, nn integer,
    category_id bigint,
    expense_id bigint REFERENCES expenses_expenses (id),
    waiting_told boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT now());
ALTER TABLE expenses_expenses ADD COLUMN tip numeric(12, 2) CHECK (tip > 0);
```

`Expense` gets `tip: Decimal | None = None` after `folder_suffixed` (the code reads expenses with `SELECT *`, so the
column and the field arrive together). `_EXPENSES_TABLES` in `expenses_db.py` gets `expenses_captured` (before
`expenses_expenses`) and `expenses_captured_start`.

Cases:

- after migrating, `expenses_captured` refuses state `"x"` (`CheckViolation`) and accepts each of the six.
- `expenses_captured_start` accepts one row; a second raises `UniqueViolation`; `since` is filled by the database.
- an expense with `tip = 0` is refused; with `NULL` and `3.00` accepted, and `expenses.get` returns it on `tip`.

Test: `uv run pytest -q tests/integration/test_expenses_schema.py tests/unit/test_migrations_single_head.py`

## Step 3: the tip mark in a concept `[worker]`

Files: `src/invoicebot/modules/expenses/names.py`, `tests/unit/test_expenses_names.py`.

Add `tip_mark(tip: Decimal) -> str`, returning `[+3 DE PROPINA]` for a whole amount and `[+2.50 DE PROPINA]`
otherwise (no thousands separator). `concept(folder, invoice_state, doc, tip: Decimal | None = None)` appends a space
and the mark when `tip` is set, in all three forms. `parse_concept` removes a trailing mark from the document part
before it drops spaces and upper-cases, so R-G17 and the document comparisons read the same number as before. A
module constant holds the mark's regular expression, next to `_CONCEPT`.

Cases (R-G59):

- `tip_mark`: `3.00` gives `+3`; `2.50` gives `+2.50`; `0.10` gives `+0.10`; `1200` gives `+1200`.
- `concept("09_Resto", "filed", "FF02-00002830", Decimal("3.00"))` is
  `(09_Resto) -- FF02-00002830 [+3 DE PROPINA]`; `missing` gives `(09_Resto) -- FACTURA PENDIENTE [+3 DE PROPINA]`;
  `not_applicable` gives `... SIN FACTURA [+3 DE PROPINA]`; no tip gives today's text.
- `parse_concept` of the first is `(9, "Resto", "FF02-00002830")`; of the pending one, the same doc as without the
  mark; a concept that is only `(09_Resto) -- [+3 DE PROPINA]` has `doc` None.
- `linked_concept` on the pending concept with a tip keeps the mark at the end.

Test: `uv run pytest -q tests/unit/test_expenses_names.py`

## Step 4: a payment carries its tip `[worker]`

Files: `src/invoicebot/modules/expenses/records.py`, `src/invoicebot/modules/expenses/expenses.py`,
`tests/integration/test_expenses_open.py`.

`NewPayment` gets `tip: Decimal | None = None` after `direction`. In `expenses.py`, `_insert_expense` writes
`expenses_expenses.tip` from `new.payment.tip` (NULL with no payment), and `_insert_book_row` passes `expense.tip`
to `names.concept`. No signature of `create_expense` or `open_expense` changes.

Cases (R-G59):

- open with a payment of 115.80 and tip 3.00: the expense's `tip` is 3.00, the pending row's `out_pen` is 115.80 and
  its concept is `(NN_name) -- FACTURA PENDIENTE [+3 DE PROPINA]`.
- open with a payment and no tip, and with no payment: `tip` is NULL and the concept is as today.

Test: `uv run pytest -q tests/integration/test_expenses_open.py`

## Step 5: the mark survives a rewrite `[worker]`

Files: `src/invoicebot/modules/expenses/changes.py`, `src/invoicebot/modules/expenses/book.py`,
`tests/integration/test_expenses_changes.py`.

Pass `expense.tip` to `names.concept` in `changes.file_invoice`, `changes.mark_no_invoice` and `book.concept_of`.

Cases (R-G59):

- an expense with tip 3.00 and a pending row, then `file_invoice`: the row's concept is
  `(NN_name) -- F001-00000123 [+3 DE PROPINA]`.
- the same with `mark_no_invoice`: `-- SIN FACTURA [+3 DE PROPINA]`.
- `book.concept_of` of that filed expense equals the row's concept, so a sync does not rewrite it.

Test: `uv run pytest -q tests/integration/test_expenses_changes.py`

## Step 6: the mark in the messages that show a concept `[worker]`

Files: `src/invoicebot/modules/expenses/door.py`, `src/invoicebot/modules/expenses/screens_attach.py`,
`tests/integration/test_expenses_attach_channels.py`.

`door.shown` passes `expense.tip` to `names.concept`; the two `names.concept` calls in `screens_attach.py` (filed,
and no invoice) do the same with the expense they already loaded. `screens_new._confirm` is left: an expense opened
there never has a tip.

Cases (R-G59), on Telegram and WhatsApp as the file's other tests:

- an expense with tip 3.00 and no invoice gets its PDF attached: GA-014 shows the concept ending
  `[+3 DE PROPINA]`, and so does the book row.
- the same expense marked "Sin factura": GA-024 shows `SIN FACTURA [+3 DE PROPINA]`.

Test: `uv run pytest -q tests/integration/test_expenses_attach_channels.py`

## Step 7: a tip is not "pagado de más" `[worker]`

Files: `src/invoicebot/modules/expenses/screens_card.py`, `src/invoicebot/modules/expenses/month_check.py`,
`tests/integration/test_expenses_month_check.py`, `tests/integration/test_expenses_card_channels.py`.

In `screens_card._state`, when the sums are in the invoice's currency, pass `sums[currency] - (expense.tip or 0)` to
`payment_state`. In `month_check._overpaid`, compare `paid - (expense.tip or Decimal(0))` with the invoice total.

Cases (R-G59):

- total 112.80, paid 115.80, tip 3.00: the card says `pagado`; the month check does not list it.
- the same plus a second payment of 1.00: the card says `pagado de más`; the check lists it.
- no tip, paid 115.80: listed and `pagado de más`, as today.
- tip 3.00, paid 115.80, no invoice yet: the card shows `pagado S/ 115.80`.

Test: `uv run pytest -q tests/integration/test_expenses_month_check.py tests/integration/test_expenses_card_channels.py`

## Step 8: the kernel lookup of company receipts `[worker]`

Files: `src/invoicebot/kernel/capture_lookup.py`, `tests/integration/test_kernel_capture_lookup.py`.

Add, leaving `delivered` as it is:

```python
@dataclass(frozen=True)
class CompanyQuery:
    ruc: str
    since: datetime
    data_dir: Path
    skip: Collection[int] = ()
    only: int | None = None

@dataclass(frozen=True)
class CompanyReceipt:
    invoice_id: int
    sender: str          # invoices.profile_id
    issuer_ruc: str
    issuer_name: str     # razon_social, "" when NULL
    kind: str            # "factura" or "boleta", from _KINDS
    doc: str             # f"{serie}-{numero.zfill(8)}"
    total: Decimal
    currency: str
    issued_on: date
    pdf_path: Path | None

async def company_receipts(conn, query: CompanyQuery) -> tuple[CompanyReceipt, ...]
```

One `SELECT` over `invoices`, ordered by id: `state = DONE`, `tipo` in 01 and 03, `ruc_adq = query.ruc`,
`created_at >= query.since`, `id` not in `skip`, `id = only` when given, `ruc_emisor`, `serie`, `numero`, `total`,
`moneda` and `fecha` not NULL, and `NOT EXISTS (SELECT 1 FROM receipts_claims c WHERE c.invoice_id = i.id)`. Then, in
`asyncio.to_thread`, `pdf_path` is the first `application/pdf` of `kept_documents(query.data_dir, id)`, else None.
Only `SELECT`; no commit. Say in the module docstring that it also reads the kept copies.

Cases (R-G57), with synthetic RUCs:

- a DONE factura and a DONE boleta of the company with a kept PDF are both returned, fields as inserted, numero
  `2830` returned as `FF02-00002830`, `pdf_path` the kept file.
- left out, one case each: another buyer RUC, state not DONE, tipo 07, `created_at` before `since`, id in `skip`,
  id named in `receipts_claims`, total NULL.
- no docs folder, and a folder with only a photo: returned with `pdf_path` None.
- `only` returns that one; `only` of an invoice outside the filters returns nothing.

Test: `uv run pytest -q tests/integration/test_kernel_capture_lookup.py`

## Step 9: find a vendor by RUC without writing `[worker:low]`

Files: `src/invoicebot/modules/catalog/api.py`, `tests/integration/test_catalog_vendor.py`.

Add `async def vendor_by_ruc(conn, areas, ruc: str) -> parties.Party | None`: `require(areas, "add_vendor")`, then
`parties.party_by_ruc(conn, ruc)`. It returns what `create_vendor` would answer as `VendorExisting`.

Cases (R-G60): a vendor with that RUC is returned; an unknown RUC gives None; areas without the right raise
`CatalogDenied`; no row is written and the SUNAT port is not used.

Test: `uv run pytest -q tests/integration/test_catalog_vendor.py`

## Step 10: the tip limit setting `[worker:low]`

Files: `src/invoicebot/modules/expenses/settings.py`, `tests/unit/test_expenses_settings.py`.

`ExpenseSettings` gets `tip_limit_percent: int = Field(15, ge=0, le=100)` with a one-line comment (R-G58). It is not
added to `/admin`.

Cases (R-G58): a section without the key gives 15; 0 and 100 are accepted; -1 and 101 are refused.

Test: `uv run pytest -q tests/unit/test_expenses_settings.py`

## Step 11: the pure rules `[worker]`

Files: `src/invoicebot/modules/expenses/capture_pick.py` (new), `tests/unit/test_expenses_capture_pick.py` (new).

```python
@dataclass(frozen=True)
class Pick:
    line: bank_api.OpenLine
    tip: Decimal          # 0 when the amount is the total

def pick_payment(total: Decimal, issued_on: date, codes: Collection[str],
                 lines: Sequence[bank_api.OpenLine], limit_percent: int) -> Pick | None
def proposed_name(legal_name: str) -> str | None
```

`pick_payment` keeps the lines whose `code` is in `codes`, `direction` is `out`, `difference_row` is None and
`matching.kind_of` is `other` (build a `matching.Line` from the statement line). Exact: amount equal to `total` and
`matching.within_auto_window(line.day, issued_on)`; exactly one gives `Pick(line, Decimal(0))`; two or more give
None. With no exact one: `line.day == issued_on` and `total < amount <= total * (100 + limit_percent) / 100`;
exactly one gives `Pick(line, amount - total)`; else None.

`proposed_name` removes text in parentheses and a trailing company form (`S.A.C.`, `SAC`, `S.A.A.`, `S.A.`, `SA`,
`S.R.L.`, `SRL`, `E.I.R.L.`, `EIRL`, any case), turns an all-capitals text into title case, and returns
`names.clean_short_name` of the rest.

Cases (R-G58):

- one exact line 2 days later: picked, tip 0. 3 days: picked. 4 days: None.
- total 112.80 and a line of 115.80 on the date: tip 3.00. The same line one day later: None.
- 129.72 (exactly 15%): picked. 129.73: None. Limit 0: None.
- an exact line and a tip line: the exact one. Two exact lines: None. Two tip lines: None.
- left out: money in, a code not in `codes`, an ITF line, a fee line, a line with a pending difference question.
- an answered `expense` line is picked.
- `proposed_name`: `RESTAURANTE EL BUEN SABOR S.A.C.` gives `Restaurante El Buen Sabor`; `Bodega Ana E.I.R.L.`
  gives `Bodega Ana`; `INVERSIONES (LIMA) SRL` gives `Inversiones`; a 60-character name is cut to 40; `""` and
  `S.A.C.` give None.

Test: `uv run pytest -q tests/unit/test_expenses_capture_pick.py`

## Step 12: the expenses side of the store `[worker]`

Files: `src/invoicebot/modules/expenses/capture_store.py` (new),
`tests/integration/test_expenses_capture_store.py` (new).

```python
@dataclass(frozen=True)
class Captured:
    invoice_id: int
    state: str
    person: str | None = None
    line: bank_api.LineKey | None = None   # account_code, year, month, nn
    category_id: int | None = None
    expense_id: int | None = None
    waiting_told: bool = False

async def since(conn) -> datetime                      # inserts the marker once, returns it
async def get(conn, invoice_id, *, lock=False) -> Captured | None
async def save(conn, row: Captured) -> None            # upsert every column, updated_at = now()
async def finished(conn) -> list[int]                  # state done or known
async def invoice_in_gastos(conn, ruc: str, doc: str) -> bool
async def awaiting_invoice(conn, ruc: str, currency: str, total: Decimal, ceiling: Decimal) -> str | None
```

No function commits. `invoice_in_gastos` joins `expenses_expenses` to `catalog_parties` by RUC, skips cancelled ones
and compares the upper-cased numbers with the zeros after the hyphen removed. `awaiting_invoice` returns the number
of the oldest not cancelled expense of that RUC with `invoice_state = 'missing'` whose money-out payments in
`currency` add to 0, or to between `total` and `ceiling`.

Cases (R-G57):

- `since` called twice returns the same moment.
- `save` then `get` round-trips every field, with and without a line; a second `save` replaces it.
- `finished` lists only `done` and `known`.
- `invoice_in_gastos`: true for `FF02-2830` on an expense asked as `FF02-00002830`; false for another RUC, another
  series, a cancelled expense.
- `awaiting_invoice`: the number with no payment, with 112.80 and with 115.80 (total 112.80, ceiling 129.72); None
  with 50.00 paid, with the invoice filed, cancelled, or another vendor.

Test: `uv run pytest -q tests/integration/test_expenses_capture_store.py`

## Step 13: the texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/texts_es.py`, `tests/unit/test_expenses_texts.py`.

Add GA-612 to GA-622 to the catalog exactly as the spec rows of step 1, in the file's style. Add to `PIECES`
`capture_go` (GA-620), `capture_tip` (GA-621) and `capture_name` (GA-622), and give the three the kind `LABEL` as
the file does for button titles. Apply the owner's corrections to the table first, in the spec and here.

Cases (R-G60): each new id is in the catalog and equals its spec row; each of the three titles fits 20 characters.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py`

## Step 14: open, file and tell one ready receipt `[worker:high: reasoning: crash-safe order across three transactions, the env lock, Drive and the sheet, where each failure must retry without a second expense, row or message]`

Files: `src/invoicebot/modules/expenses/capture_open.py` (new), `src/invoicebot/modules/expenses/drive.py`,
`src/invoicebot/modules/expenses/screens_new.py`, `tests/integration/test_expenses_capture_open.py` (new).

Move the path text of `screens_new._confirm` to `drive.shown_path(expense) -> str`
(`Facturas/2026/10/Compras - Pagos/09_name`) and use it there.

`capture_open.py`:

```python
async def open_ready(env: ExpensesEnv, task: TaskContext, receipt: CompanyReceipt) -> None
async def find(conn, env: ExpensesEnv, invoice_id: int) -> CompanyReceipt | None   # since marker + only=
```

`open_ready`, with `_OWNER_AREAS` as in `invoices.py`:

1. Under `env.lock`, transaction A, only when the row (locked) is `ready`: `invoice_in_gastos` true: save `known`,
   stop. Load the line with `bank_api.open_line(conn, row.line)` and the vendor with `catalog.vendor_by_ruc`; if
   either is missing or the line's amount is below the total, save `waiting`, stop. `api.create_expense` with
   `person=row.person`, `opened_at=datetime.combine(line.day, time(12), env.tz)` (the payment's month, E-D839),
   `short_name=api.short_name(vendor.short_name)`, `category_id=row.category_id`, and
   `NewPayment(line.amount, account.currency, line.day, account, proof_ext=None, tip=line.amount - total or None)`,
   `account = account_of(env.settings, row.line[0], currency)`. Then `bank_api.link_line(conn, row.line, row_id)`
   with the id of `expenses.book_rows(conn, expense.id)[0]`; False raises and rolls all back. Save `opened` with
   `expense_id`.
2. Still under the lock, transaction B, only when the row is `opened`, the receipt has a `pdf_path` and the expense's
   invoice is missing and it is not cancelled: `api.file_document(kind="invoice", ext="pdf",
mime="application/pdf", invoice=(kind, doc, total, currency))`; `InvoiceAlreadyFiled` is ignored.
3. Outside the lock (the job takes it): `await after.after_message(env, expense_id, person=row.person,
rewrite=True)(task)`.
4. Transaction C: lock the row; if still `opened`, and the expense has a `folder_id` and its first book row is
   `present`, `task.notify` GA-617 (GA-618 when the invoice is still missing) with `record=expense.number`, `path`,
   `row` = `sheet_row`, `concept=book.concept_of(expense)`, `folder=drive_links.folder_url(...)`,
   `book=drive_links.spreadsheet_url(...)` of the row's spreadsheet (else the configured book's), and save `done` in
   the same transaction. Otherwise leave `opened` for the next run.

`StorageUnavailable` and `StorageRefused` are not caught here. Split into one function per transaction.

Cases, with `FakeFolders`, `FakeSheet` and a bank line inserted as `test_expenses_unknown_answers.py` does:

- R-G58: ready, tip line: expense with `month` 10, row out 115.80 dated 29/10/2026 with the tip mark, line linked to
  it, PDF `Factura_FF02-00002830.pdf` in the folder root, folder name with no pending suffix, one GA-617, `done`.
- R-G57: a second call changes nothing: one expense, one row, one message.
- R-G60: `pdf_path` None: expense `missing`, concept `FACTURA PENDIENTE [+3 DE PROPINA]`, GA-618, `done`.
- R-G58: the line was linked meanwhile: no expense, `waiting`, no message.
- R-G57: the invoice is already in Gastos: `known`, no expense.
- R-G60: Drive unavailable at the PDF upload: raises, expense and linked line kept, `opened`; a second call with
  Drive back files it and tells once, still one expense.
- R-G60: the sheet unavailable: `opened`, no message; a second call writes the row once and tells.
- R-G58: Drive unavailable while the month's folders are read: nothing written, still `ready`.

Test: `uv run pytest -q tests/integration/test_expenses_capture_open.py`

## Step 15: the periodic run `[worker]`

Files: `src/invoicebot/modules/expenses/capture_task.py` (new),
`tests/integration/test_expenses_capture_task.py` (new).

`async def run(env: ExpensesEnv, task: TaskContext) -> None`. Return at once when `env.company_ruc` is empty. In one
transaction read `capture_store.since`, `finished` and `capture_lookup.company_receipts`, and
`task.holders(conn, rights.AREA)`. Then for each receipt, oldest first, each in its own transaction with the row
locked, state and message saved together:

1. `ready` or `opened`: `capture_open.open_ready` (after the transaction).
2. `invoice_in_gastos`: save `known`.
3. `asked`: nothing.
4. `awaiting_invoice(..., total, total * (100 + tip_limit_percent) / 100)` names one: GA-616 once
   (`waiting_told`), save `waiting`.
5. `pick_payment` with `codes` = the active `env.settings.accounts` of the receipt's currency and
   `bank_api.open_lines(conn)` read now. None: GA-615 once, save `waiting`.
6. The vendor is `catalog.vendor_by_ruc`; its usual category is `queries.last_category` when it is still among
   `catalog.categories` of both purposes. Both known and `tip == 0`: save `ready`, then `open_ready`. Else save
   `asked` with the line and send GA-613 (tip) or GA-612, with the button `screens.button(f"cap_{invoice_id}",
title)` (`capture_tip` or `capture_go`) and `screens.later_button(task.texts)`.

`person` is the receipt's sender when in the holders, else `task.owner`. Amounts with `names.money`, dates with the
kernel's `date_format(task.settings)`, the account with `format.account_title`. `StorageUnavailable` and
`StorageRefused` from one receipt are logged with the invoice id only and the next is taken; raise `TaskDegraded` at
the end.

Cases:

- R-G57: the first run sets the marker; a receipt created before it is never taken.
- R-G57: a receipt already on an expense: `known`, no message, not read again.
- R-G57: the vendor has an expense waiting for its invoice: GA-616 once over two runs, no expense.
- R-G58: no line: GA-615 once over two runs, `waiting`; the line then added with the same amount: the next run acts.
- R-G58: two receipts of one total and one line: one takes it, the other gets GA-615.
- R-G60: unknown vendor, tip line: `asked`, one GA-613 with the two buttons; a second run sends nothing.
- R-G60: unknown vendor, exact line: GA-612. Known vendor with no earlier expense: GA-612.
- R-G60: known vendor, last category, exact line: opened and `done` with only GA-617.
- R-G60: a sender holding `gastos` is told; a sender without it: the owner is.
- R-G60: Drive unavailable for the first receipt: the second is still handled and the run raises `TaskDegraded`.

Test: `uv run pytest -q tests/integration/test_expenses_capture_task.py`

## Step 16: the questions `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured.py` (new),
`tests/integration/test_expenses_capture_channels.py` (new).

Screens, with `screen`, `step`, `choice`, `pressed`, `ask_at`, `REASK` and `category_page` as `screens_new.py` uses
them. The draft is `screens_proof.new_draft("captured")` plus `invoice_id`.

- `cap` (arg: invoice id; needs no focus): lock the row. It must be `asked`, the presser `row.person` or an admin,
  and `rights.allowed(..., "create")`; the receipt comes from `capture_open.find`. Otherwise `screens_proof.stale`.
  The line no longer open: save `waiting`, `stale`. Vendor and usual category known: finish. Else ask GA-007 at step
  `capcategory` (rows `capcat`, "Más" `capcats`, last row `later_button`).
- `capcat`: the category must be listed. Keep it in the draft. Vendor known: finish. Else ask the name.
- The name question, step `capname`: GA-614 with the button `capuse` when `capture_pick.proposed_name` gives one,
  else GA-028; last row `later_button`. A typed line goes through `names.clean_short_name`; None asks again.
- `capuse` or a typed name: `catalog.create_vendor(ctx.conn, ctx.areas, seams.sunat,
catalog.VendorRequest(name, receipt.issuer_ruc), ...)` inside `seams.slots.hold()`. `VendorCreated` or
  `VendorExisting`: finish. `VendorInvalid` or `VendorNotFound`: GA-619, save `waiting` with `waiting_told`, close
  the focus.
- finish: save `ready` with the category; `ctx.after_commit` a job that loads the receipt and calls
  `capture_open.open_ready`; `ctx.close_focus()`. A failed job is finished by the next periodic run.

`cap` lives under the module's button prefix, so it works with another flow open (R-K8).

Cases, each on Telegram and WhatsApp payloads (R-G28), following `test_expenses_new_channels.py`:

- R-G60: unknown vendor, tip line: tap "Sí, con propina", GA-007, pick a category, GA-614, tap "Usar ese nombre":
  a vendor with the issuer's RUC, one expense, GA-617, row and focus closed.
- R-G60: the same with a typed name; a name with parentheses is asked again.
- R-G60: known vendor with a category, tip line: one tap opens it, no other question.
- R-G60: known vendor without a category: GA-007, then opened, no name asked.
- R-G60: a second tap on the first button after `done`: the stale answer, one expense.
- R-G60: another person without rights taps it: nothing is written.
- R-G58: the line was linked before the tap: `waiting`, no expense.
- R-G60: SUNAT refuses the RUC: GA-619, no vendor, no expense.
- R-G60: "Después" keeps the row `asked`, and the first button still works.

Test: `uv run pytest -q tests/integration/test_expenses_capture_channels.py`

## Step 17: wire it and prove the worked example `[inline: wiring and the end-to-end case]`

Files: `src/invoicebot/modules/expenses/module.py`, `src/invoicebot/modules/expenses/handler.py`,
`tests/integration/test_expenses_capture_flow.py` (new).

`handler.py` imports `screens_captured` as it imports the other screen modules (with their `noqa` reason).
`module.py` adds `PeriodicTask("capture", timedelta(minutes=1), partial(_capture, seams))`, where `_capture` calls
`capture_task.run(seams.env(task.timezone), task)`.

The test runs the registered task of a built module, with 8 folders `01_` to `08_` in
`Facturas/2026/10/Compras - Pagos`, a DONE factura FF02 number 2830 of 29/10/2026 for 112.80 with a kept PDF, and
the line of 115.80 answered `expense`, with the run's clock in December.

Cases:

- R-G58, R-G59: after one run, one tap, a category and a name: expense `G-2026-10-09` in folder `09_<name>` with the
  PDF in its root; one row dated `29/10/2026`, soles out 115.80, concept
  `(09_<name>) -- FF02-00002830 [+3 DE PROPINA]`; the line linked to that row; the card says `pagado`.
- R-G57: a sync and a daily run afterwards change no row, send no GA-021, GA-022 or unknown-line question for it,
  and the monthly check of 2026/10 does not list it as overpaid.
- R-G57: with `company_ruc` empty the task does nothing.

Test: `uv run pytest -q tests/integration/test_expenses_capture_flow.py`

## Step 18: the platform map and the roadmap `[inline: doc wording]`

Files: `docs/platform-map.md`, `docs/plan-erp.md`.

In the platform map's ERP section say: Gastos takes capture's delivered company receipts every minute (read-only, by
buyer RUC, with the kept PDF), opens the expense, writes the book and order folder and links the bank line; capture's
own Drive folder and sheet are unchanged; list the gap that the kept PDF lasts 30 days. Add the arrow to the flow
diagram if it draws the ERP's inputs. In `plan-erp.md` add the row `E4f erp-capture-gastos` to the phases table,
pointing at `plan-erp-capture-gastos.md`.

Test: `npx prettier --check docs/platform-map.md docs/plan-erp.md`

## After merge (host steps)

The session operator does these, with the owner's GO for each removal. None is a worker step.

1. Deploy with `deploy/deploy-live.sh` (it dumps the database first; `0090` runs). Wait one minute so the task sets
   its start marker: receipts from before it, the live test case included, are never taken.
2. Take one more database dump into the backups folder and note its file name. It is the undo of steps 3 and 6.
3. Capture invoice #109: run `invoicebot invoice forget 109` (dry run), then add `--purge --yes`. It removes the
   invoice's database rows (with its messages, jobs and files rows), its host files (the kept PDF among them) and
   frees its duplicate key. Do not use `invoicebot reset`, which wipes every invoice. `--drive` is not for this flow.
   Undo: restore those rows from the dump of step 2; the host files are not recoverable, and the photo is sent again
   anyway.
4. Capture's Drive folder `Comprobantes/2026/10`: move the two files of that receipt to the Drive trash. Undo:
   restore them from the trash (30 days).
5. Capture's sheet, tab "Compras": copy that row's cells to a note, then delete the row. Undo: the sheet's version
   history, or paste the cells back.
6. `learned_links`: `SELECT` the issuer's row, keep the output, then `DELETE FROM learned_links WHERE ruc_emisor`
   equals that issuer. Undo: insert the saved row.
7. Check the bank line of 29/10/2026 is still unlinked and answered "Es un gasto".
8. The owner sends the photo again. Expect capture's usual delivery, then GA-613 within a minute, and after the
   answers GA-617 with expense `09_<name>` of 2026/10.
