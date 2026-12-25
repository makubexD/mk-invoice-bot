# A captured company receipt opens its expense, phase 1: groundwork

Roadmap: `docs/plan-erp-capture-gastos.md`. Today a company receipt that capture delivers needs `/gastos` again to
reach Gastos. This phase builds what that change needs and changes nothing a person sees: no task runs, no message is
new and no existing row is rewritten. Phase 2 (`docs/plan-erp-capture-gastos-2.md`) wires it.

Worked example, used by both phases with synthetic names and RUCs: factura FF02-2830 of a restaurant, 29/10/2026,
S/ 112.80, a vendor not yet in the catalog. The soles bank line of 29/10/2026 is money out, S/ 115.80, unlinked and
answered "Es un gasto". Result after phase 2: folder `Facturas/2026/10/Compras - Pagos/09_<name>` with the PDF in its
root, a book row dated 29/10/2026 with out 115.80 and concept `(09_<name>) -- FF02-2830 [+3 DE PROPINA]`, and the
line linked to that row.

## Design notes

- **No event exists.** `events/` is empty, so a periodic task polls (E-D050, every minute).
- **Capture stores no currency.** Nothing writes `invoices.moneda`, and only fetched or imported invoices have
  `razon_social`. The lookup must not filter on either. Test rows are built as capture builds them (`create_invoice`
  and `save_reading`), never with a hand-written `moneda`.
- **The PDF.** Delivery deletes capture's files (R-9.7). A flow with `chat_documents: [pdf]` keeps a copy under
  `data_dir/docs/<invoice id>` for 30 days (`ops.retention_days.chat_documents`), read through
  `pipeline.chat_docs.kept_documents`. Gastos copies it into `data_dir/expenses/captured` when it takes the receipt.
  The folder is not `expenses/staging`, whose orphan sweep (`drive._remove_orphans`) would delete it.
- **The number.** Every Gastos document is `serie-numero` without leading zeros (`reading.doc_from_text`,
  `changes.number_taken` compares exactly). `FF02-00002830` from capture is `FF02-2830` everywhere here.
- **Rollback.** The tip is kept in its own table, `expenses_tips`, and not in a column of `expenses_expenses`: the
  previous image reads expenses with `SELECT *` into a dataclass, and one more column would break its Gastos screens
  after `0090` (as `0033` did). With a new table the previous image runs on the new schema, as the project rule asks.
- **Capture's id.** The column that holds capture's invoice id is `capture_id`, not `invoice_id`: a guard test
  (`tests/integration/test_store_reset.py`) asks every table with a column named `invoice_id` to be in one of
  `store/forget.py`'s lists, and none fits (a primary key cannot be emptied, and the purged list is the tables with
  a foreign key to `invoices`). So `invoice forget` and `reset` leave these rows; phase 2's task removes the ones
  not yet opened when their invoice is gone.
- **Ids.** Rules R-G57 to R-G61, decisions E-D838 to E-D848, texts GA-612 to GA-627, migration `0090`. They were free
  on 2026-12-24, here and on every `origin` branch; check again before step 1.

## Step 1: spec rules and decisions `[inline: spec wording]`

Files: `specs/erp/mvp4a/spec.md`. The texts rows of section 4 are not added here: the catalog test compares them with
`texts_es.py`, which phase 2 step 1 changes together with them.

Add a subsection `### Captured company receipts (E4f)` in section 2, in the file's style, saying that phase 2 builds
it:

- **R-G57** Which receipts. Once a minute Gastos takes each delivered factura or boleta whose buyer RUC is the
  company's and that arrived after the task first ran, once per capture invoice id. It leaves without a message: a
  receipt that has a claim of its own, in any state (a refused claim files nothing, R-U14, and neither does its
  receipt here); a document a claim of another receipt holds (any state but `rejected`; matched by issuer RUC, type,
  series and number); a document
  already taken under another invoice (the oldest wins); one already in Gastos, that is, a not cancelled expense of
  that vendor with that number, or a book row not `gone` that cites the number (zeros ignored) with money out from the
  total to the tip ceiling. While an expense of the vendor waits for its invoice, paid nothing or about that total, no
  other is opened: GA-616 once.
- **R-G58** Which payment. A candidate is an open line of a matched statement: money out, not ITF or fee, no pending
  difference, unanswered or answered "later" or "expense" (never `sale` or `gone`), with no open unknown-line question,
  not held by another receipt's question, not refused for this receipt, and with no unlinked book row of its account
  and amount within 3 days. Its account is of the receipt's currency; with the currency unknown, any account. Exactly
  one exact amount within 3 days is the payment. With none, exactly one on the receipt's date, above the total by at
  most `expenses.tip_limit_percent` (default 15), is total plus tip.
- **R-G59** A confirmed tip is kept on the expense. Its rows end ` [+{tip} DE PROPINA]` (a whole amount without
  decimals, else two) in every concept form, and it does not count towards "pagado de más".
- **R-G60** Opening. With no question only when: the vendor is in the catalog as a supplier or a vendor, not hidden,
  with a last used category still listed;
  the currency was read; exactly one line has the exact total within 3 days, unanswered or answered "expense"; no other
  receipt that is waiting, asked or ready fits that line; and the statements are in, for every active account of the
  currency, of each month the payment window touches (the 3 days before and after the receipt's date: a receipt of
  the 31st can be paid on the 2nd). Otherwise one message asks (GA-612, or GA-613 with a tip), with "Registrar" or "Sí,
  con propina", "No es ese pago" and "Después". After the tap only the missing category (R-G6's list) and a new
  vendor's short name are asked. A refused line is never proposed again for that receipt. One open question per
  person, oldest receipt first. The sender is asked and told when they hold `gastos`, else the owner. GA-617 (GA-618
  with no PDF) names the payment linked, once the row is on the sheet; an expense whose row the owner removed or that
  is held closes with no message. A tap that ends with nothing registered is answered. No container question.
- **R-G61** Waiting. With no candidate and the statements of R-G60's months not in for every active account of the
  currency, GA-623 once; once in, GA-615 once, or GA-627 in its place when the book already has a row of money out
  that could be this payment (the total within 3 days, or total plus a tip on the receipt's date): the person is
  not sent to `/gastos` to write it a second time. A waiting receipt is looked at again each run. Gastos keeps its
  own copy of the PDF from when it takes the receipt until the receipt is done or its invoice is forgotten.

In R-G14 add "(a confirmed tip is left out, R-G59)". In R-G27 add `tip_limit_percent`. In section 3 add the tables
`expenses_captured`, `expenses_captured_start` and `expenses_tips` (step 2 gives the columns), and say that
`invoice forget` and `reset` leave the rows of `expenses_captured`. In section 5 add:

- E-D838 (2026-12-24, owner): captured company receipts open their expense; chosen by buyer RUC, not by flow; start
  marker on the invoice's `created_at`, set at the task's first run.
- E-D839: such an expense takes the month of its payment date. R-G8 is unchanged for `/gastos`.
- E-D840: exact total first, then a tip on the receipt's own date; limit 15%.
- E-D841: the document is `serie-numero` without leading zeros, as every Gastos document; comparisons with book rows
  ignore zeros.
- E-D842: the PDF is Gastos's own copy of the one capture keeps for "Ver documentos"; without it the invoice stays
  missing.
- E-D843: claimed documents, documents already on an expense or a book row, and a vendor's expense waiting for its
  invoice are left alone. A receipt's own claim counts in every state, `rejected` too (refused, or its expense
  annulled); another receipt's claim on the same document counts in every state but `rejected`.
- E-D844: the tip is a row of `expenses_tips`, not a column of the expense, so the previous image still reads
  expenses after `0090`.
- E-D845: the person asked is the sender with `gastos`, else the owner.
- E-D846: capture stores no currency; it is read from the PDF. Unknown: every account, always asked, never PEN by
  default.
- E-D847: opening with no question needs every condition of R-G60; one question too many is cheap, a wrong link is not.
- E-D848: captured expenses do not ask the container question in this phase.

Test: `npx prettier --check specs/erp/mvp4a/spec.md`

## Step 2: migration `0090` `[worker]`

Files: `migrations/versions/0090_captured_receipts.py`, `tests/integration/test_expenses_schema.py`,
`tests/integration/expenses_db.py`.

Migration, `down_revision = "0089"`, plain SQL through `op.execute`. `upgrade`:

```sql
CREATE TABLE expenses_captured_start (
    id boolean PRIMARY KEY DEFAULT true CHECK (id),
    since timestamptz NOT NULL DEFAULT now());
CREATE TABLE expenses_captured (
    capture_id bigint PRIMARY KEY,  -- capture's invoice id, no foreign key; not named invoice_id (design notes)
    state text NOT NULL CHECK (state IN ('waiting','asked','ready','opened','done','known')),
    sender text NOT NULL,
    ruc text NOT NULL,
    issuer_name text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('factura','boleta')),
    doc text NOT NULL,
    total numeric(14, 2) NOT NULL CHECK (total > 0),
    currency text CHECK (currency IN ('PEN','USD')),  -- NULL: not known
    issued_on date NOT NULL,
    person text,
    account_code text, year integer, month integer, nn integer,  -- the proposed bank line
    CHECK (num_nulls(account_code, year, month, nn) IN (0, 4)),  -- a whole line or none
    refused text[] NOT NULL DEFAULT '{}',  -- CODE:YYYY-MM:NN the person said no to
    category_id bigint,
    expense_id bigint REFERENCES expenses_expenses (id),
    tapped boolean NOT NULL DEFAULT false,  -- a person's tap still waits for its answer
    told text);  -- id of the last waiting text sent, NULL for none
CREATE INDEX expenses_captured_document ON expenses_captured (ruc, kind, doc);
CREATE TABLE expenses_tips (
    expense_id bigint PRIMARY KEY REFERENCES expenses_expenses (id),
    tip numeric(12, 2) NOT NULL CHECK (tip > 0));
```

`downgrade` (the schema test of this file downgrades to `0027` and upgrades again):

```sql
DROP TABLE expenses_tips;
DROP TABLE expenses_captured;
DROP TABLE expenses_captured_start;
```

`_EXPENSES_TABLES` in `expenses_db.py` gets `expenses_tips` and `expenses_captured` (both before
`expenses_expenses`) and `expenses_captured_start`. `test_clear_expenses_empties_every_expenses_table` also fills and
checks the three new tables.

Cases:

- R-G57: `expenses_captured` refuses state `"x"`, kind `"nota"`, total 0 and currency `"EUR"` (`CheckViolation`);
  accepts each of the six states and a NULL currency.
- R-G57: a row with only the required columns has `refused` empty, `tapped` false and `told` NULL.
- R-G58: a row with an `account_code` and no `year`, `month` or `nn` is refused (`CheckViolation`); all four set, and
  all four NULL, are accepted.
- R-G57: `expenses_captured_start` accepts one row; a second raises `UniqueViolation`; `since` is filled by the
  database.
- R-G59: `expenses_tips` refuses `tip = 0` (`CheckViolation`), a second row of one expense (`UniqueViolation`) and
  an expense id that does not exist (`ForeignKeyViolation`); accepts `3.00`.
- R-G57: the downgrade and upgrade test of the file still passes (it now crosses `0090`).

Test: `uv run pytest -q tests/integration/test_expenses_schema.py tests/unit/test_migrations_single_head.py tests/integration/test_store_reset.py tests/integration/test_store_forget.py`

## Step 3: the tip mark in a concept `[worker]`

Files: `src/invoicebot/modules/expenses/names.py`, `tests/unit/test_expenses_names.py`.

Add `tip_mark(tip: Decimal) -> str`, returning `[+3 DE PROPINA]` for a whole amount and `[+2.50 DE PROPINA]`
otherwise (no thousands separator). `concept(folder, invoice_state, doc, tip: Decimal | None = None)` appends a space
and the mark when `tip` is set, in all three forms. `parse_concept` removes a trailing mark from the document part
before it drops spaces and upper-cases, so R-G17 and the document comparisons read the same number as before. A
module constant holds the mark's regular expression, next to `_CONCEPT`.

Cases (R-G59):

- `tip_mark`: `3.00` gives `+3`; `2.50` gives `+2.50`; `0.10` gives `+0.10`; `1200` gives `+1200`.
- `concept("09_Resto", "filed", "FF02-2830", Decimal("3.00"))` is `(09_Resto) -- FF02-2830 [+3 DE PROPINA]`;
  `missing` gives `(09_Resto) -- FACTURA PENDIENTE [+3 DE PROPINA]`; `not_applicable` gives
  `(09_Resto) -- SIN FACTURA [+3 DE PROPINA]`; no tip gives today's text.
- `parse_concept` of the first is `(9, "Resto", "FF02-2830")`; of the pending one, the same doc as without the mark; a
  concept that is only `(09_Resto) -- [+3 DE PROPINA]` has `doc` None.
- `linked_concept` on the pending concept with a tip keeps the mark at the end.

Test: `uv run pytest -q tests/unit/test_expenses_names.py`

## Step 4: one home for the document comparison key `[worker:low]`

Files: `src/invoicebot/modules/expenses/names.py`, `src/invoicebot/modules/expenses/sheet_compare.py`,
`tests/unit/test_expenses_names.py`.

Move `sheet_compare._doc_key` to `names.doc_key(doc: str) -> str`, body unchanged, and import it in
`sheet_compare.py`. Step 19 is its second user.

Cases (R-G57): `F001-000123` gives `F001-123`; `F001-0` and `F001-000` give `F001-0`; `ABC` stays `ABC`.

Test: `uv run pytest -q tests/unit/test_expenses_names.py tests/unit/test_sheet_compare.py`

## Step 5: a payment carries its tip `[worker]`

Files: `src/invoicebot/modules/expenses/records.py`, `src/invoicebot/modules/expenses/expenses.py`,
`src/invoicebot/modules/expenses/queries.py`, `tests/integration/test_expenses_open.py`.

In `records.py`, `NewPayment` gets `tip: Decimal | None = None` after `direction`, and `Expense` gets
`tip: Decimal | None = None` after `folder_suffixed`: it is not a column of `expenses_expenses`, each query below
supplies it.

In `expenses.py` add the constant
`EXPENSE_COLUMNS = "e.*, (SELECT t.tip FROM expenses_tips t WHERE t.expense_id = e.id) AS tip"`. `get` and
`by_number` select `EXPENSE_COLUMNS` from `expenses_expenses e` in place of `*`, and `queries._expenses` selects it in
place of `e.*`: these are the three reads into `class_row(Expense)`. `_insert_expense`, when `new.payment` has a
tip, also inserts `(expense id, tip)` into `expenses_tips` and returns `dataclasses.replace(expense, tip=tip)`; with
no payment or no tip it writes no row there. `_insert_book_row` passes `expense.tip` to `names.concept`. No
signature of `create_expense` or `open_expense` changes.

Cases (R-G59):

- open with a payment of 115.80 and tip 3.00: the returned expense's `tip` is 3.00, and so is that of
  `expenses.get`, of `expenses.by_number` and of the one a query through `queries._expenses` returns (call
  `queries.of_parties` for its party when that returns expenses, else `_expenses` itself); the pending
  row's `out_pen` is 115.80 and its concept is `(NN_name) -- FACTURA PENDIENTE [+3 DE PROPINA]`.
- open with a payment and no tip, and with no payment: `tip` is None on all four, `expenses_tips` has no row and
  the concept is as today.

Test: `uv run pytest -q tests/integration/test_expenses_open.py`

## Step 6: the mark survives a rewrite `[worker]`

Files: `src/invoicebot/modules/expenses/changes.py`, `src/invoicebot/modules/expenses/book.py`,
`tests/integration/test_expenses_changes.py`.

Pass `expense.tip` to `names.concept` in `changes.file_invoice`, `changes.mark_no_invoice` and `book.concept_of`.

Cases (R-G59):

- an expense with tip 3.00 and a pending row, then `file_invoice`: the row's concept is
  `(NN_name) -- F001-123 [+3 DE PROPINA]`.
- the same with `mark_no_invoice`: `(NN_name) -- SIN FACTURA [+3 DE PROPINA]`.
- `book.concept_of` of that filed expense equals the row's concept, so a sync does not rewrite it.

Test: `uv run pytest -q tests/integration/test_expenses_changes.py`

## Step 7: the mark in the messages that show a concept `[worker]`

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

## Step 8: a tip is not "pagado de más" `[worker]`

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

## Step 9: the kernel lookup of company receipts `[worker]`

Files: `src/invoicebot/kernel/capture_lookup.py`, `tests/integration/test_kernel_capture_lookup.py`.

Add, leaving `delivered` and its tests as they are:

```python
CAPTURED_DIRECTORY = "expenses/captured"  # under data_dir: Gastos's copies; ops forget and reset remove them

@dataclass(frozen=True)
class CompanyQuery:
    ruc: str
    since: datetime
    data_dir: Path
    skip: Collection[int] = ()

@dataclass(frozen=True)
class CompanyReceipt:
    invoice_id: int
    sender: str            # invoices.profile_id
    issuer_ruc: str        # str(ruc_emisor), a BIGINT in the table
    issuer_name: str       # "" when nothing names it
    kind: str              # "factura" or "boleta", from _KINDS
    doc: str               # "FF02-2830": upper-cased series, number without leading zeros
    total: Decimal
    currency: str | None   # moneda when it is PEN or USD, else None (capture writes none)
    issued_on: date        # invoices.fecha
    pdf_path: Path | None

async def company_receipts(conn, query: CompanyQuery) -> tuple[CompanyReceipt, ...]
async def existing(conn, ids: Collection[int]) -> frozenset[int]   # the ids still in invoices
```

`company_receipts` is one `SELECT` over `invoices i LEFT JOIN padron p ON p.ruc = i.ruc_emisor`, ordered by `i.id`:
`state` DONE, `tipo` in 01 and 03, `ruc_adq = query.ruc`, `created_at >= query.since`, `id` not in `query.skip`,
`ruc_emisor`, `serie`, `numero`, `fecha` not NULL, `total > 0`, and no claim: none of its own in any state (a
refused claim files nothing, R-U14), and none of another receipt on the same document unless it is `rejected`:

```sql
NOT EXISTS (SELECT 1 FROM receipts_claims c WHERE c.invoice_id = i.id
    OR (c.state <> 'rejected' AND c.ruc = i.ruc_emisor::text AND c.tipo = i.tipo
        AND upper(c.serie) = upper(i.serie) AND ltrim(c.numero, '0') = ltrim(i.numero, '0')))
```

`invoice forget` empties a claim's `invoice_id`, so a receipt forgotten and sent again is a new invoice with no
claim of its own, and a `rejected` claim of the old one does not hold it.

The issuer name is `COALESCE(i.razon_social, p.razon_social, i.fields_json #>> '{fields,razon_social,value}',
i.fields_json #>> '{fields,nombre_emisor,value}', '')`. A `numero` of digits goes through
`extract.qr_payload.canonical_numero`. `pdf_path` is the first `application/pdf` of
`kept_documents(query.data_dir, id)`, else None, read in `asyncio.to_thread`. Only `SELECT`; no commit. The module
docstring says that it also reads the kept copies, and reads the module table `receipts_claims`, as `store/forget.py`
already names it.

Cases (R-G57), synthetic RUCs, rows built with `create_invoice` and `save_reading` and then set to DONE, never a
hand-written `moneda`:

- a factura and a boleta of the company with a kept PDF are both returned; numero `2830` of series `FF02` (capture
  stores numbers without leading zeros) is `FF02-2830`; `currency` is None; `pdf_path` is the kept file.
- defensive, a form capture does not write today: numero `00002830` is also `FF02-2830`.
- the name: from `padron` when the reading has none, from the reading's `nombre_emisor` when `padron` has no row, `""`
  when neither has it.
- left out, one case each: another buyer RUC, state not DONE, tipo 07, `created_at` before `since`, id in `skip`,
  total NULL.
- its own claim (`invoice_id` is the receipt's) in `asking`, `pending`, `approved` or `closed` leaves it out.
- its own claim `rejected` by the approver leaves it out; its own claim `rejected` because its expense was annulled
  leaves it out.
- a claim of another invoice id with the same document, numero written `2830` against `00002830`, leaves it out;
  the same claim `rejected`: the receipt is returned.
- a `rejected` claim whose `invoice_id` is NULL (its invoice was forgotten) with the same document: returned.
- no docs folder, and a folder with only a photo: returned with `pdf_path` None.
- `existing` returns the ids that are there and not a deleted one.

Test: `uv run pytest -q tests/integration/test_kernel_capture_lookup.py`

## Step 10: find a vendor by RUC without writing `[worker:low]`

Files: `src/invoicebot/modules/catalog/api.py`, `tests/integration/test_catalog_vendor.py`.

Add `async def vendor_by_ruc(conn, areas, ruc: str) -> parties.Party | None`: `require(areas, "add_vendor")`, then
`parties.party_by_ruc(conn, ruc)`. It returns what `create_vendor` would answer as `VendorExisting`: the party with
that RUC of any kind (a customer too), hidden or not. Its docstring says so, and that the caller decides what a kind
other than `supplier` or `vendor`, or a hidden party, means (phase 2: it is the payee, as it is when `/gastos` is
given that RUC, but the receipt is never opened without a question).

Cases (R-G60): a vendor with that RUC is returned; a customer with that RUC is returned with `kind` `customer`; a
hidden vendor is returned with its `hidden_at`; an unknown RUC gives None; areas without the right raise
`CatalogDenied`; no row is written and the SUNAT port is not used.

Test: `uv run pytest -q tests/integration/test_catalog_vendor.py`

## Step 11: the tip limit setting `[worker:low]`

Files: `src/invoicebot/modules/expenses/settings.py`, `tests/unit/test_expenses_settings.py`,
`config/erp.example.yaml`, `docs/manual/erp-modules.md`.

`ExpenseSettings` gets `tip_limit_percent: int = Field(15, ge=0, le=100)` with a one-line comment (R-G58). It is not
added to `/admin`. Add `#   tip_limit_percent: 15` to the expenses block of the example config and its row to the
expenses settings table of the manual, as the neighbouring keys are written.

Cases (R-G58): a section without the key gives 15; 0 and 100 are accepted; -1 and 101 are refused.

Test: `uv run pytest -q tests/unit/test_expenses_settings.py`

## Step 12: Gastos's own copy of a receipt's PDF `[worker]`

Files: `src/invoicebot/modules/expenses/drive.py`, `tests/integration/test_expenses_drive.py`.

In `drive.py`, next to the staging helpers, with `CAPTURED_DIRECTORY` from `kernel.capture_lookup`:

```python
def keep_captured(data_dir: Path, invoice_id: int, source: Path) -> bool
def read_captured(data_dir: Path, invoice_id: int) -> bytes | None
def sweep_captured(data_dir: Path, keep: Collection[int]) -> None
```

`keep_captured` reads `source` (a `FileNotFoundError` returns False: capture purged it after the lookup), makes the
folder with `_STAGING_DIR_MODE`, unlinks a leftover `<id>.pdf.part`, writes it with `_write_staged` and renames it to
`<id>.pdf` with `os.replace`. `read_captured` uses `_read_staged` and gives None when the file is absent.
`sweep_captured` unlinks every `<id>.pdf` and `<id>.pdf.part` whose id is not in `keep`; no folder is no error.
`sync_files` and `_remove_orphans` are not touched.

Cases (R-G61):

- keep then read gives the same bytes; the file has mode 0600 and the folder 0700.
- keeping twice, and keeping over a leftover `.part`, succeeds.
- a missing source returns False and writes nothing.
- `sweep_captured` with `keep` holding one of two ids removes the other and its `.part`; with no folder does nothing.

Test: `uv run pytest -q tests/integration/test_expenses_drive.py`

## Step 13: forget and reset remove the copy `[worker]`

Files: `src/invoicebot/ops/forget.py`, `src/invoicebot/ops/reset.py`, `src/invoicebot/kernel/capture_lookup.py`,
`tests/integration/test_ops_forget.py`, `tests/integration/test_ops_reset.py`.

In `ops/forget.py`, `_plan_files` adds `data_dir / CAPTURED_DIRECTORY / f"{id}.pdf"` to the derived candidates, next
to the `DOCS_DIRECTORY` one, so the dry run counts it and `--purge` removes it. In `ops/reset.py`, `HOST_FOLDERS`
gets `CAPTURED_DIRECTORY`. Amended while running the plan (2026-12-25): `.importlinter` forbids `ops` to import the
kernel (`ops-below-kernel`), so the constant moves from `kernel/capture_lookup.py` to `ops/forget.py`, `ops/reset.py`
imports it from there, and `kernel.capture_lookup` re-exports it for the modules, as `kernel.registry` does with
`DailyTime` (R-C2). `_seed_host` in `test_ops_reset.py` needs `mkdir(parents=True)` for the nested folder.

Cases (R-G61):

- forget, dry run: the copy of that invoice is counted and still there; with `--purge`, gone; another id's copy stays.
- reset: the dry run lists the folder; the real run empties it; `expenses/staging` is untouched.

Test: `uv run pytest -q tests/integration/test_ops_forget.py tests/integration/test_ops_reset.py`

## Step 14: one home for the shown folder path `[worker:low]`

Files: `src/invoicebot/modules/expenses/drive.py`, `src/invoicebot/modules/expenses/screens_new.py`.

No behavior changes. Move the path text of `screens_new._confirm` to `drive.shown_path(expense) -> str`
(`Facturas/{month}/{MONTH_FOLDER}/{folder_name_to_show(expense)}`) and use it there. Phase 2 is its second user.

Cases (R-G57): the existing tests of the file pass unchanged.

Test: `uv run pytest -q tests/integration/test_expenses_new_channels.py`

## Step 15: one home for the owner's areas `[worker:low]`

Files: `src/invoicebot/modules/expenses/rights.py`, `src/invoicebot/modules/expenses/invoices.py`.

No behavior changes. Move `_OWNER_AREAS` of `invoices.py` to `rights.OWNER_AREAS` and use it there. Step 19 and
phase 2 are its second users.

Cases (R-G57): the existing tests of the file pass unchanged.

Test: `uv run pytest -q tests/integration/test_expenses_invoices.py`

## Step 16: the currency of a kept PDF `[worker]`

Files: `src/invoicebot/modules/expenses/candidates.py`, `tests/unit/test_expenses_first_pdf.py`.

Add, reusing the module's reader path (`_read`, then `_from_text` in `asyncio.to_thread`); no second reader:

```python
async def pdf_currency(  # six arguments, the lint limit
    reader: FileReader | None, data: bytes, ruc: str, doc: str, total: Decimal, company: Company | None
) -> str | None
```

It builds `file = MediaFile(data, "application/pdf", "factura.pdf")` and returns None unless `_is_pdf(file)` (the
`%PDF-` check `first_pdf` makes). It returns the candidate's currency only when the text is read for issuer `ruc`
and company `company`, and the candidate's `doc` equals `doc` (`"FF02-2830"`) and its `total` equals `total`: a
kept file of another receipt must not name this one's currency. Otherwise None.

Cases (R-G58), with the file's `FakeReader`:

- a text of factura `F001-123` with `Importe Total: S/ 30.00`, asked for `F001-123` and total 30.00, gives `PEN`;
  the same in dollars gives `USD`.
- total 31.00, another document number (`F001-124`), another issuer RUC, a text that does not name the company, an
  empty text, data that does not start with `%PDF-`, `reader` None and `company` None each give None.

Test: `uv run pytest -q tests/unit/test_expenses_first_pdf.py`

## Step 17: the pure rules `[worker]`

Files: `src/invoicebot/modules/expenses/capture_pick.py` (new), `src/invoicebot/modules/expenses/matching.py`,
`tests/unit/test_expenses_capture_pick.py` (new).

No database, no clock. In `matching.py` only rename the constant `_MAX_DAYS` to `MAX_DAYS` (its uses there too):
`covered` below is its second user. `bank_api.OpenLine` has `code`, `year`, `month`, `line` (`nn`, `day`,
`description`, `direction`, `amount`), `answer`, `asked` and `difference_row`.

```python
@dataclass(frozen=True)
class Wanted:
    total: Decimal
    issued_on: date
    codes: frozenset[str]            # accounts whose lines may have paid it

@dataclass(frozen=True)
class Pick:
    line: bank_api.OpenLine
    tip: Decimal                     # 0 when the amount is the total

def ceiling(total: Decimal, limit_percent: int) -> Decimal      # total * (100 + limit) / 100
def key_of(line: bank_api.OpenLine) -> bank_api.LineKey
def under_question(line: bank_api.OpenLine) -> bool             # line.asked and line.answer is None
def fits(line, wanted: Wanted, limit_percent: int) -> Decimal | None          # the tip, or None
def pick_payment(wanted: Wanted, lines: Sequence[bank_api.OpenLine], limit_percent: int) -> Pick | None
def silent_line(pick: Pick, wanted: Wanted, lines: Sequence[bank_api.OpenLine], rivals: Sequence[Wanted],
                limit_percent: int) -> bool
def total_text(total: Decimal, currency: str | None) -> str     # names.money, else f"{total:,.2f}"
def proposed_name(legal_name: str) -> str | None
def codes_for(accounts: Iterable[Account], currency: str | None) -> frozenset[str]
def covered(issued_on: date, codes: Collection[str], months_in: Collection[tuple[str, int, int]]) -> bool
```

`codes_for` (`Account` is `settings.Account`): the codes of the active accounts of `currency`, or of every active
account when it is None. It is the one place that says which accounts may have paid a receipt.

`covered`: true when, for every code and for the `(year, month)` of every day from `issued_on - MAX_DAYS` to
`issued_on + MAX_DAYS` (`matching.MAX_DAYS`), `(code, year, month)` is in `months_in`. The caller passes the months
whose statement is matched or that were closed without one. A line counts as the payment up to `MAX_DAYS` away, so a
receipt of the 31st needs the next month too before "there is exactly one line" or "there is no line" is true. No
codes: true.

`fits`: the line's code is in `wanted.codes`, direction `out`, `difference_row` None, `answer` in (None, `later`,
`expense`) and `matching.kind_of` is `other` (build a `matching.Line` from the statement line). Then 0 when the amount
equals the total and `matching.within_auto_window(day, issued_on)`; else `amount - total` when the day is the
receipt's date and `total < amount <= ceiling`; else None. `under_question` is not part of `fits`.

`pick_payment`: exactly one line with tip 0 gives `Pick(line, 0)`; two or more give None; with none, exactly one with
a tip gives that pick; else None.

`silent_line`: the pick's tip is 0, exactly one of `lines` fits `wanted` (the receipt's own) with 0 and it is the
pick's line, its `answer` is None or `expense`, and no rival fits it.

`proposed_name` removes text in parentheses and a trailing company form (`S.A.C.`, `SAC`, `S.A.A.`, `S.A.`, `SA`,
`S.R.L.`, `SRL`, `E.I.R.L.`, `EIRL`, any case), turns an all-capitals text into title case, and returns
`names.clean_short_name` of the rest.

Cases (R-G58, R-G60):

- one exact line 2 days later: picked, tip 0. 3 days: picked. 4 days: None.
- total 112.80 and a line of 115.80 on the date: tip 3.00. The same line one day later: None.
- 129.72 (exactly 15%): picked. 129.73: None. Limit 0: None.
- an exact line and a tip line: the exact one. Two exact lines: None. Two tip lines: None.
- left out: money in, a code not in `codes`, an ITF line, a fee line, a pending difference, answer `sale`, answer
  `gone`.
- answers None, `later` and `expense` are picked. `under_question` is true only for asked with no answer.
- `silent_line` true for one exact unanswered line, and for answer `expense`; false for answer `later`, a tip pick, a
  second exact line that is in `lines`, and a rival with the same total and date.
- `total_text`: `S/ 112.80` for PEN, `USD 1,200.00` for USD, `1,200.00` for None.
- `proposed_name`: `RESTAURANTE EL BUEN SABOR S.A.C.` gives `Restaurante El Buen Sabor`; `Bodega Ana E.I.R.L.`
  gives `Bodega Ana`; `INVERSIONES (LIMA) SRL` gives `Inversiones`; a 60-character name is cut to 40; `""` and
  `S.A.C.` give None.
- `codes_for`, with an active soles account, an active dollar one and an inactive soles one: `PEN` gives the first;
  `USD` the second; None the two active ones; the inactive one is never in it.
- `covered`, one code, receipt of 15/10/2026: true with `(code, 2026, 10)` in; false with only September.
- `covered`, receipt of 31/10/2026: false with October only (the window reaches 03/11); true with October and
  November.
- `covered`, receipt of 01/10/2026: false with October only (the window starts 28/09); true with September and
  October. Receipt of 01/01/2027: needs `(code, 2026, 12)` and `(code, 2027, 1)`.
- `covered`, two codes and the month in for one only: false. No codes: true.

Test: `uv run pytest -q tests/unit/test_expenses_capture_pick.py tests/unit/test_expenses_matching.py`

## Step 18: the store of captured receipts `[worker]`

Files: `src/invoicebot/modules/expenses/capture_store.py` (new),
`tests/integration/test_expenses_capture_store.py` (new).

```python
@dataclass(frozen=True)
class Captured:
    invoice_id: int                           # the column capture_id
    state: str
    sender: str
    ruc: str
    issuer_name: str
    kind: str
    doc: str
    total: Decimal
    currency: str | None
    issued_on: date
    person: str | None = None
    line: bank_api.LineKey | None = None      # account_code, year, month, nn
    refused: tuple[str, ...] = ()             # reconcile.line_key strings
    category_id: int | None = None
    expense_id: int | None = None
    tapped: bool = False
    told: str | None = None

async def since(conn) -> datetime                       # inserts the marker once, returns it
async def get(conn, invoice_id, *, lock=False) -> Captured | None
async def save(conn, row: Captured) -> None             # upsert every column
async def delete(conn, invoice_id) -> None
async def ids(conn) -> list[int]
async def open_rows(conn) -> list[Captured]             # waiting, asked, ready, opened; by capture_id
async def same_document(conn, ruc: str, kind: str, doc: str) -> bool
async def held_lines(conn) -> frozenset[bank_api.LineKey]        # of asked and ready rows
async def release_document(conn, ruc: str, kind: str, doc: str) -> None
```

No function commits. The table's key column is `capture_id`; `Captured.invoice_id` is its name in the code.
`release_document` deletes the `known` rows of that document unless a row of it is `opened` or `done`: when the
receipt that made them duplicates is gone, they are taken again (phase 2 step 4).

Cases (R-G57, R-G58):

- `since` called twice returns the same moment.
- `save` then `get` round-trips every field, with and without a line and with two refused keys; a second `save`
  replaces it; `delete` removes it; `ids` and `open_rows` list what their names say.
- `same_document`: true for the same RUC, kind and doc in any state; false for another kind.
- `held_lines`: the lines of `asked` and `ready` rows only.
- `release_document`: of a `waiting` and a `known` row of one document, only the `known` one is deleted; with an
  `opened` row of the document, and with a `done` one, the `known` row stays; a `known` row of another document
  stays.

Test: `uv run pytest -q tests/integration/test_expenses_capture_store.py`

## Step 19: what Gastos already has `[worker]`

Files: `src/invoicebot/modules/expenses/capture_store.py`, `tests/integration/test_expenses_capture_store.py`.

Add to the module of step 18:

```python
async def awaiting_invoice(conn, ruc, currency: str | None, total, ceiling) -> str | None
async def in_gastos(conn, ruc, doc, currency: str | None, total, ceiling) -> bool
async def unwritten_lines(conn, accounts: Mapping[str, Account]) -> list[bank_api.OpenLine]
async def book_payment(conn, currency: str | None, total, ceiling, issued_on: date) -> BookRow | None
```

No function commits.

- `awaiting_invoice`: the number of the oldest not cancelled expense of that RUC (join `catalog_parties`) with
  `invoice_state = 'missing'` that has no money-out payment, in any currency, or whose money-out payments add to
  between `total` and `ceiling`. For that sum, with a currency only payments in it count; with None, payments of
  either.
- `in_gastos`: true when `catalog.vendor_by_ruc(conn, rights.OWNER_AREAS, ruc)` gives a vendor and
  `changes.number_taken(conn, vendor.id, doc)`; or when a book row with `state <> 'gone'` and `out_pen` (PEN),
  `out_usd` (USD) or either (None) from `total` to `ceiling` cites the document anywhere in its concept: its series,
  a dash and its number, zeros before the number ignored, with no letter or digit before and no digit after. The
  concept is searched whole because its forms differ: `(NN_name) -- documents`, the mailbox row's
  `(issuer) -- documents`, and `(NN_name -- documents)` on a row the mailbox linked.
- `unwritten_lines`: `bank_api.open_lines` of those accounts, without the lines for which
  `matching.match([line], rows_of(conn, account, year, month, linked)[0])` finds a row (`reconcile.rows_of`,
  `linked = bank_api.linked_rows(conn)`): that money is already in the book. Not `matching.offer`, which skips a
  row whose concept reads as a fee.
- `book_payment`: the oldest row of `expenses_book_rows` with `state <> 'gone'` and a `kind` other than `itf`,
  `fee` and `transfer` (written by hand or of an expense: R-G61 names any row of money out) whose money out (`out_pen` for PEN, `out_usd` for USD, either for
  None) equals `total` with `row_date` within `matching.MAX_DAYS` days of `issued_on`, or is above `total` and at
  most `ceiling` with `row_date = issued_on`: the amounts and days `capture_pick.fits` takes for a bank line. Such
  a row is linked to its bank line, or hides it from `unwritten_lines`, so the receipt finds no payment; phase 2
  then says GA-627 and not GA-615.

Cases (R-G57, R-G58, R-G61):

- `awaiting_invoice`: the number with no payment, with 112.80 and with 115.80 paid (total 112.80, ceiling 129.72);
  None with 50.00 paid, with the invoice filed, cancelled, or another vendor; currency None counts a USD payment of
  112.80, and with PEN that expense gives None (it is paid, and not in soles).
- `in_gastos`: true for an expense of the vendor with `FF02-2830`; false for another RUC, series or a cancelled one.
  True for a book row `(03_Resto) -- FF02-00002830` with out 115.80, and for one with a tip mark; false when its out is
  50.00, when it is `gone`, or when it is money in. True for a mailbox row `(20000000001) -- FF02-2830`, also with a
  guide after it, for a linked row `(02_Resto -- FF02-2830)` and for the number alone; false for `FF02-28301` and
  `XFF02-2830`.
- `unwritten_lines`: a line with an unlinked row of the same account and amount 2 days away is left out, and so is
  one whose row reads `MANTENIMIENTO DEL LOCAL`; 4 days away, another account or a linked row keeps it.
- `book_payment` (total 112.80, ceiling 129.72, receipt of 29/10/2026, PEN): a hand row of soles out 112.80 dated
  31/10 or 01/11 (3 days) is returned, and so is one of 115.80 or 129.72 (the ceiling) dated 29/10, a row with an
  `expense_id` and a row of kind `movement`; None for 112.80 dated 02/11 (4 days), 115.80 dated 30/10 (a tip only on
  the date), 130.00 on the date, a `gone` row, money in, a dollar row, and a row of kind `itf`, `fee` or `transfer`.
  Currency None: the dollar row of 112.80 is returned. Two rows fit: the older.

Test: `uv run pytest -q tests/integration/test_expenses_capture_store.py`

## Step 20: the platform map says what forget and reset remove `[inline: doc wording]`

Files: `docs/platform-map.md`.

Step 13 changed what `invoice forget --purge` and `reset` remove. Where the map lists that, add Gastos's copies of
captured receipts' PDFs (`data_dir/expenses/captured`), and that the rows of `expenses_captured` are left. Nothing
else: the flow itself is drawn in phase 2, when it exists.

Test: `npx prettier --check docs/platform-map.md`

## Changed by the finish review

One round, after `py-code-reviewer` and `py-security-auditor` read the whole diff (0 Critical, 1 High). Step 19's
text above already says what the code does now.

- **A mailbox row counts as "already in Gastos"** (High). `in_gastos` read a document only from `(NN_name) -- ...`,
  so the bot's own `(issuer) -- documents` row was not seen and phase 2 could have opened a second expense. The
  re-review found the same for a row the mailbox links, `(NN_name -- documents)`, so the concept is now searched
  whole for the document.
- **`awaiting_invoice`**: an expense paid only in the other currency is no longer "paid nothing".
- **`book_payment`** follows R-G61 as written: any standing row of money out, of an expense too (the plan had
  limited it to hand rows), and never an ITF, a fee or a transfer.
- **`unwritten_lines`**: a row whose concept reads as a fee hides its line like any other (R-G58 has no exception).
- **`capture_pick.proposed_name`** reads the first 200 characters of a legal name, spaces collapsed: the two patterns
  took 19 seconds on a hostile name of 16,000 characters. A company form with a dot missing (`S.A.C`, `SAC.`) goes too.
- **Gastos's copies** (`drive.keep_captured`, `read_captured`, `sweep_captured`) do nothing when a link stands in
  the folder's path; `invoice forget --purge` also removes `<id>.pdf.part`; a kept folder purged while
  `capture_lookup` lists it gives a receipt with no PDF, not an error.
- Not changed: `capture_store._SAVE` still names its columns a second time (a nit; the plain statement reads better
  than a built one, and `test_save_then_get_returns_every_field` catches a drift). Refunds are not taken off an
  expense's payments in `awaiting_invoice` (the rule says money out).
