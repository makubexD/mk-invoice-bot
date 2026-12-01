# Plan: ERP phase E4a · erp-expenses (part 1 of 3)

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp4a/spec.md` (scope row E4a, requirements R-G1–R-G28, data "migration
`0026_expenses`", texts K-008, K-009, GA-001–GA-025, decisions E-D027–E-D046; R-G29–R-G35 are E4b's and R-G36–R-G39
E4c's). Mock-ups: operations page, sections 2 "Numbering" and 8 "Expenses and the bank sheet"; platform chat page,
sections 4b "Categories" and 6 "A photo arrives in the middle of a quotation".

E4a does not fit in 20 steps, so it is split like E3a's plan:

- Part 1, this file: the schema (merged alone, so E4b can start), the area `gastos`, the kernel's list-row description,
  the storage seam, the two `catalog.api` additions (E-D046), and the expense rules with `expenses.api`. Nothing
  reaches the chat yet.
- Part 2, `docs/plan-erp-expenses-2.md`, written when this part merges: the `GA-` texts, the module and its Menú command
  `gastos`, the screens of R-G3–R-G14 and R-G22, rights on the screens (R-G23), the file question (R-G26) and channel
  parity (R-G28).
- Part 3, `docs/plan-erp-expenses-3.md`, written when part 2 merges: the Google adapters and Drive scope, the kernel's
  periodic job and the sync job (R-G9 retries, R-G15–R-G18), the daily tasks (R-G17's daily read, R-G19, R-G20 with the
  read-only capture lookup, R-G21), app wiring, the `erp.yaml` check (R-G27), the runbook and the first runs against
  the owner's real folders and book.

Lane setup:

- Starts when E1b (`docs/plan-erp-mvp0-people.md`) and E3a (`docs/plan-erp-catalog.md` and
  `docs/plan-erp-catalog-2.md`) are merged: the expense category is a catalog category, vendors are catalog parties and
  daily tasks come from R-C21, so E4a never starts on E1b alone (E-D044). If `migrations/versions/0025_catalog.py` or
  `src/invoicebot/modules/catalog/api.py` is missing on `main`, stop and tell the coordinator.
- Worktree `~/WorkspaceMaku/Development/invoice-bot-wt/expenses`, branch `erp/expenses` from the updated `main`.
- In that shell: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_expenses_test`. Under
  pytest-xdist (`-n`), `tests/integration/conftest.py` gives each worker its own `erp_expenses_<worker>_test`
  database, created and migrated there; the targeted test commands below run without `-n`.
- Never touch the live bot, its database, its secrets, a deploy script, the owner's Drive or the owner's sheets. No test
  reaches the network: Drive, Sheets and the mailbox are fakes (Step 6), RUC lookups run on `FakeSunat`.

The capture session may still be changing these files. Read them, never edit them:

- `pipeline/*`, `rules/*`, `queue/outbox.py`
- `specs/05-open-questions.md`, `specs/06-business-rules.md`

Fixtures use synthetic RUCs only (`tests/synthetic_rucs.txt`, checked by `scripts/check_fixtures.py`) and the RUC table
of `docs/plan-erp-catalog.md` with its `catalog_fake_sunat()`. Names in tests are the spec's own placeholders ("Grifo
Sur", "Banco A"); no real vendor, account or folder id appears in a test or an example.

Two spec gaps are settled here as *(derived)* choices, and the coordinator carries them back to the spec:

- R-G7 and R-G15 use the accounts of R-G30, which is E4b's `bank` section. Part 1 reads only `code`, `name`,
  `currency`, `sheet_code` and `active` from `modules.bank.accounts` of `erp.yaml` and ignores the other keys; E4b owns
  that section's full model and validation.
- R-G5 searches suppliers and vendors and R-G3 shows the vendor's short name, but E-D046 adds only `create_vendor` and
  `categories(purpose)`. Step 9 lets the existing `catalog.api.search` and `get_supplier` serve the area `gastos` and
  the kind `vendor` instead of adding a third function.

Shapes several steps share. They are defined in the step named, and later steps use them as written here:

- In `kernel/storage.py`, Step 6: `StorageUnavailable(Exception)` (a retry may fix it); `DriveItem(id: str, name: str,
  is_folder: bool)`; `Cell = str | Decimal | None`; the protocols `Folders` (`child`, `children`, `ensure_folder`,
  `put_file`), `SheetValues` (`read`, `write`, `replace_tab`, `hide_row`), `MailSearch` (`search`, `files`,
  `download`) and `FileReader` (`text`, `invoice_xml`); `MailHit`, `MailFile`, `InvoiceFacts`. `ModuleDeps` (E3a,
  `kernel/wiring.py`) gains keyword fields with defaults: `folders: Folders | None = None`, `sheets: SheetValues | None
  = None`, `mail: Mapping[str, MailSearch] = {}` (by Google account), `reader: FileReader | None = None`, `media:
  Mapping[ChannelName, MediaSource] = {}`, `data_dir: Path | None = None`.
- In `tests/integration/expenses_fakes.py`, Step 6: `FakeFolders`, `FakeSheet`, `FakeMail`, `FakeReader`.
- In `modules/expenses/settings.py`, Step 9: `Account(code, name, currency, sheet_code, active)`, `BookSettings
  (spreadsheet_id, tab, first_row=7)`, `CopySettings(spreadsheet_id, tab)`, `ExpenseSettings` and
  `ExpenseSettings.from_erp(erp)`, `account_for(settings, currency) -> Account | None`.
- In `modules/expenses/names.py`, Step 10: `number_text`, `nn_text`, `folder_name`, `short_name_of`, `nn_prefix`,
  `concept`, `parse_concept -> ParsedConcept(nn, name, doc) | None`, `date_text`, `parse_date_text`, `money`,
  `doc_text`, `invoice_file_name`, `proof_file_name`, `payment_state`, `number_query`, `month_of`.
- In `modules/expenses/reading.py`, Step 11: `ProofReading(amount: Decimal | None, currency: str | None, paid_on: date |
  None, payee: str | None)`, `read_proof(text, today)`, `doc_from_name(name)`, `doc_from_text(text)`.
- In `modules/expenses/records.py`, Step 12: frozen dataclasses `Expense` (every `expenses_expenses` column), `Payment`,
  `Document`, `BookRow` (every column of their tables); `NewPayment(amount: Decimal, currency: str, paid_on: date,
  account: Account, proof_ext: str | None)`; `Tx = Callable[[], AbstractAsyncContextManager[AsyncConnection[Any]]]`
  (a transaction factory, like E3a's `TaskContext.transaction`); `ExpensesEnv(folders: Folders, sheets: SheetValues,
  settings: ExpenseSettings, data_dir: Path, tz: ZoneInfo)`. In `modules/expenses/audit.py`, Step 12:
  `audit_change(conn, now, actor, action, number, detail)`, always module `expenses`, subject `expense:<number>`, or
  `book:<book row id>` for a row with no expense.
- In `modules/expenses/rights.py` and `queries.py`, Step 14: `ExpensesDenied(action)`, `Scope(all: bool, creators:
  frozenset[str])`, `PendingRow(expense_id, number, short_name, missing: tuple[str, ...], created_by, created_at)`.
- In `modules/expenses/book.py`, Step 16: `BOOK_LOCK` (one `asyncio.Lock`; every function that reads or writes the book
  holds it, so the bot's own book work never interleaves in the process), `row_values(row: BookRow) -> list[Cell]`
  (columns A to G), `same_values(cells, row) -> bool`.

Every store function is async, takes `conn` and never commits, except the functions that take a `Tx`: those open
their own short transactions around each Drive or Sheets call, so a Google failure never rolls back what the database
already holds (R-G9). Every change audits through `audit_change` in the transaction that makes it (R-G25).

## Step 1: Migration 0026 `[worker]`

Files: `migrations/versions/0026_expenses.py` (new), `tests/integration/test_schema.py`,
`tests/integration/expenses_db.py` (new), `tests/integration/test_expenses_schema.py` (new).

1. Revision `"0026"`, down revision `"0025"`, expand-only (spec §3). Ids are `bigint GENERATED ALWAYS AS IDENTITY
   PRIMARY KEY`; times `timestamptz`; `created_by`, `filed_by` are profile ids (`text`); money `numeric(12,2)`;
   currencies `text CHECK (... IN ('PEN','USD'))`.
   - `expenses_months`: `year smallint`, `month smallint CHECK (month BETWEEN 1 AND 12)`, `last_nn integer NOT NULL
     DEFAULT 0`, `PRIMARY KEY (year, month)`.
   - `expenses_expenses`: `number text NOT NULL UNIQUE CHECK (number ~ '^G-[0-9]{4}-[0-9]{2}-[0-9]{2,3}$')`, `nn
     integer NOT NULL CHECK (nn > 0)`, `UNIQUE (year, month, nn)`, `party_id bigint NOT NULL REFERENCES
     catalog_parties`, `category_id bigint NOT NULL REFERENCES catalog_categories`, `folder_name text NOT NULL`,
     `invoice_state text NOT NULL DEFAULT 'missing' CHECK (invoice_state IN ('missing','filed','not_applicable'))`,
     `invoice_kind text CHECK (invoice_kind IN ('factura','boleta'))`, `CHECK (invoice_state <> 'filed' OR
     (invoice_doc IS NOT NULL AND invoice_file_id IS NOT NULL))`, `state text NOT NULL DEFAULT 'open' CHECK (state IN
     ('open','cancelled'))`, `CHECK ((state = 'cancelled') = (cancelled_at IS NOT NULL))`, the other spec columns
     nullable.
   - `expenses_documents`: `expense_id bigint NOT NULL REFERENCES expenses_expenses`, `kind text NOT NULL CHECK (kind
     IN ('invoice','guia','quote','payment_proof','other'))`, `expected boolean NOT NULL`, `file_id`, `file_name`,
     `label` nullable.
   - `expenses_payments`: `expense_id` as above, `amount numeric(12,2) NOT NULL CHECK (amount > 0)`, `paid_on date NOT
     NULL`, `account_code text NOT NULL`, `proof_document_id bigint REFERENCES expenses_documents`.
   - `expenses_book_rows`: `origin text NOT NULL CHECK (origin IN ('bot','owner','backfill'))`, `idem_key text NOT
     NULL UNIQUE`, `sheet_code text NOT NULL`, `row_date date`, `date_text text NOT NULL`, `concept text NOT NULL`, the
     four amounts nullable, `tag text`, `occurrence integer NOT NULL DEFAULT 1 CHECK (occurrence > 0)`, `sheet_row
     integer CHECK (sheet_row >= 7)`, `state text NOT NULL CHECK (state IN ('pending','present','gone'))`, `payment_id
     bigint UNIQUE REFERENCES expenses_payments`, `expense_id bigint REFERENCES expenses_expenses`, `parsed_nn integer`,
     `parsed_name text`, `parsed_doc text`, `synced_at timestamptz`; `CHECK (origin <> 'bot' OR payment_id IS NOT
     NULL)`; an index on `(sheet_code, date_text, concept)`.
   - `expenses_checks`: `year`, `month`, `ran_at timestamptz NOT NULL`, `result jsonb NOT NULL`.
   - `bank_statements` (E4b's, created here so E4b adds no migration of its own): the spec's columns, `total_in`,
     `total_out`, `closing_balance numeric(14,2)` nullable, `month smallint CHECK (month BETWEEN 1 AND 12)`, `UNIQUE
     (account_code, year, month)`.
   - `ALTER TABLE k_grants DROP CONSTRAINT k_grants_area_check, ADD CONSTRAINT k_grants_area_check CHECK (area IN
     ('admin','ventas','compras','embarques','gastos'))`; `k_invites_areas_check` the same way with `areas <@
     ARRAY['ventas','compras','embarques','gastos']::text[]` and the `cardinality(areas) > 0` part kept. The constraint
     names are read from `pg_constraint` before writing the step; if E1b or E3a named them differently, use those names.
   - `catalog_parties_kind_check` widened the same way to `kind IN ('supplier','customer','vendor')`; the existing
     `kind <> 'supplier' OR ...` checks stay, so a vendor's RUC and verification are optional.
   - Seed: group `('Gastos operativos','expenses')` and its categories Combustible, Peajes y estacionamiento,
     Alimentación, Salud, Impuestos y bancos, Otros.
   - Downgrade drops the new tables (children first), deletes the seeded categories and group, and restores the three
     checks to their 0025 form.
2. `tests/integration/expenses_db.py` (helpers, no tests): `async clear_expenses(conn)` deletes every row of the six
   `expenses_` tables and `bank_statements`, children first, and resets `expenses_months`; it runs before E3a's
   `clear_catalog` in any fixture that uses both (the expense foreign keys point at catalog rows). `async
   add_party(conn, short_name, *, kind="vendor", ruc=None) -> int` and `async category_id(conn, name) -> int` (a seeded
   category by name).
3. `EXPECTED_TABLES` in `test_schema.py` gains the six `expenses_` tables and `bank_statements`.
4. Test cases in `test_expenses_schema.py` (an autouse fixture calls `clear_expenses`, then `clear_catalog`):
   - group `Gastos operativos` exists with purpose `expenses` and exactly the six categories;
   - a `catalog_parties` row of kind `vendor` without `ruc` inserts; kind `other` → CHECK violation;
   - a `k_grants` row with area `gastos` inserts; `finanzas` → CHECK violation; a `k_invites` row with areas
     `{gastos}` inserts, `{admin}` still → CHECK violation;
   - two expenses with number `G-2026-11-14` → unique violation; the same `(year, month, nn)` with another number →
     unique violation; number `G-2026-11-4` → CHECK violation;
   - `invoice_state 'filed'` without `invoice_file_id` → CHECK violation; `state 'cancelled'` without `cancelled_at` →
     CHECK violation;
   - a book row of origin `bot` without `payment_id` → CHECK violation; two rows with one `idem_key` → unique
     violation; `sheet_row` 6 → CHECK violation;
   - a payment with `amount` 0 → CHECK violation; currency `EUR` → CHECK violation;
   - two `bank_statements` for one account and month → unique violation;

Test: `uv run pytest -q tests/unit/test_migrations_single_head.py tests/integration/test_schema.py
tests/integration/test_expenses_schema.py`

## Step 2: Merge the migration `[inline: lane gate for E4b]`

Files: none.

Push `erp/expenses`, open the PR "feat: expenses schema (E4a, part 1a)", run the repo's `py-code-reviewer` on it, fix,
and merge when `pr-ready` exits 0 (spec scope row E4b: it starts once E4a's migration is on `main`). Then
`git switch -c erp/expenses-core origin/main` in the same worktree and carry on. Tell the coordinator the merge sha.

Test: `gh pr list --head erp/expenses --state merged --json number -q length` prints `1`.

## Step 3: The `gastos` area `[worker]`

Files: `src/invoicebot/kernel/registry.py`, `tests/unit/test_kernel_access.py`,
`tests/integration/test_kernel_store.py`.

R-G1: `gastos` joins R-K11's business areas, so "Permisos" grants it and invites offer it; the owner and every
`admin: true` profile hold it through `areas_for`, which already returns every area for them.

1. `AREAS = ("admin", "ventas", "compras", "embarques", "gastos")`; `AREA_TITLES["gastos"] = "Gastos"`.
2. Admin's "Permisos" (E1b Step 15) and the invite's area choice (E1b Step 14) read their areas from `AREAS`. If either
   keeps its own list, add `gastos` there, after `embarques`. A test of E1b that lists every area by hand gains
   `gastos` (find them with `uv run pytest -q tests -k "permisos or invite"`).
3. Test cases:
   - `areas_for("owner", frozenset())` and `areas_for("admin", frozenset())` hold `gastos`;
   - `areas_for("member", frozenset({"gastos"}))` → `{"gastos"}`; `may_revoke("admin", "gastos")` → False;
     `may_revoke("member", "gastos")` → True;
   - `AREA_TITLES["gastos"] == "Gastos"`; `[a for a in AREAS if a != "admin"]` → ventas, compras, embarques, gastos;
   - in `test_kernel_store.py`: `grant(conn, "p-1", "gastos", ...)` then `granted_areas` → `{gastos}`; revoking it
     removes it.

Test: `uv run pytest -q tests/unit/test_kernel_access.py tests/integration/test_kernel_store.py`

## Step 4: List rows with a description, on WhatsApp `[worker]`

Files: `src/invoicebot/channels/base.py`, `src/invoicebot/channels/whatsapp/payloads.py`,
`src/invoicebot/channels/whatsapp/transport.py`, `tests/unit/test_row_description.py` (new).

R-G3 adds to R-K16's list row an optional description, shown under the title on WhatsApp (at most 72 characters).

1. `Button` gains a last field `description: str | None = Field(default=None, max_length=72)`. A reply button never
   shows it; only a list row does.
2. `list_payload`: a row with a description is `{"id", "title", "description"}`; without, as today.
3. `_free_form_payload`: a message whose buttons carry any description is sent as a list even with 3 or fewer rows
   (reply buttons have no description, so the text under the title would be lost).
4. Test cases:
   - `Button(id="a", title="G-2026-11-14", description="Grifo Sur")` builds; a 73-character description →
     `ValidationError`; no description → `None`;
   - `list_payload` with that row → the row dict holds `"description": "Grifo Sur"`; a row without one has no
     `description` key;
   - an `OutboundMessage` with two described rows → `_free_form_payload` gives an interactive `list`, not `button`;
     two rows without descriptions → `button` as before; four rows without → `list` as before;
   - `OutboundMessage.model_validate(msg.model_dump(mode="json"))` keeps the description (the outbox stores the
     payload as JSON).

Test: `uv run pytest -q tests/unit/test_row_description.py tests/unit/test_whatsapp_payloads.py`

## Step 5: List rows with a description, on Telegram `[worker]`

Files: `src/invoicebot/channels/telegram/transport.py`, `tests/unit/test_row_description.py`.

Telegram's inline buttons have no description, so R-G3 puts one `{title} · {description}` line per described row in
the message text.

1. A helper `_with_row_lines(text, buttons) -> str`: when any button has a description, the text gains `"\n\n"` and one
   line `f"{b.title} · {b.description}"` per described button, in button order, joined by `"\n"`; else the text is
   unchanged. `_payload` and `_document_request` send that text (the caption limit check runs on it).
2. Test cases:
   - two described rows → text `"Hola\n\nG-2026-11-14 · Grifo Sur\nG-2026-11-15 · Peaje Norte"`, and the keyboard
     shows only the titles;
   - one described and one plain row → one line, for the described one;
   - no description → the text is exactly the message text, as before;
   - a text whose added lines pass `TEXT_MAX_CHARS` → `PermanentSendError`, as for any long text.

Test: `uv run pytest -q tests/unit/test_row_description.py tests/unit/test_telegram_transport.py`

## Step 6: The storage seam `[worker]`

Files: `src/invoicebot/kernel/storage.py` (new), `src/invoicebot/kernel/wiring.py`,
`tests/integration/expenses_fakes.py` (new), `tests/integration/test_expenses_fakes.py` (new).

R-G2: the module is given storage and mailbox protocols and never imports Google code. They live in `kernel`, which a
module may import; their Google implementations are part 3's.

1. `kernel/storage.py`, standard library only, the shapes listed above:
   - `Folders`: `async child(parent_id, name) -> DriveItem | None` (an exact, non-trashed name; never creates);
     `async children(parent_id) -> list[DriveItem]`; `async ensure_folder(parent_id, name) -> str` (the existing
     folder's id, else a new one); `async put_file(folder_id, name, data: bytes, mime) -> str` (the new file's id).
   - `SheetValues`: `async read(spreadsheet_id, tab, first_row, last_row: int | None, first_col, last_col) ->
     list[list[Cell]]` (one list per row from `first_row`, each padded with `None` to the column count; numbers as
     `Decimal`, text as `str`, empty as `None`; `last_row=None` reads to the tab's last row with a value); `async
     write(spreadsheet_id, tab, row, first_col, values: Sequence[Cell]) -> None` (raw values: a `str` stays text, a
     `Decimal` is a number); `async replace_tab(spreadsheet_id, tab, rows) -> None` (values only from `A1`, every cell
     past them cleared); `async hide_row(spreadsheet_id, tab, row) -> None`.
   - `MailSearch`: `async search(term, top) -> list[MailHit]`, `async files(message_id) -> list[MailFile]`, `async
     download(message_id, file_id, max_bytes) -> bytes`; `MailHit(id, received_at: datetime, subject: str)`,
     `MailFile(id, name, mime, size)`.
   - `FileReader`: `async text(data: bytes, mime) -> str` (a PDF's text layer, else OCR in the helper process, R-9.2);
     `invoice_xml(data: bytes) -> InvoiceFacts | None` (a UBL invoice read by capture's hardened parser);
     `InvoiceFacts(ruc, kind: Literal["factura", "boleta"], serie, numero: int, total: Decimal | None, currency: str |
     None, issued_on: date | None)`.
   - Every Google failure a retry may fix surfaces as `StorageUnavailable`.
2. `ModuleDeps` gains the six keyword fields of the shared shapes. Existing callers (`ModuleDeps(port, ruc)`) are
   unchanged.
3. `tests/integration/expenses_fakes.py`, in-memory and synchronous inside:
   - `FakeFolders(root_id="root")`: a tree of `DriveItem`s; `mkdir(path: str) -> str` seeds a path like
     `"root/2026/11/Compras - Pagos/03_Otro"`; `ensure_folder` and `put_file` record `calls`; `fail(method, times=1)`
     makes the next calls raise `StorageUnavailable`; `files_in(folder_id) -> dict[str, bytes]`.
   - `FakeSheet`: `grid[(spreadsheet_id, tab)]` is a `dict[int, list[Cell]]` of rows (A is index 0); `seed(ss, tab,
     row, values)`; `writes: list[tuple[str, str, int, str, tuple[Cell, ...]]]`; `fail(method, times=1)`;
     `after_write: Callable[[], None] | None` (runs after each write, so a test can change the grid in between);
     `hidden: set[tuple[str, str, int]]`.
   - `FakeMail(messages)` and `FakeReader(texts: Mapping[bytes, str], xml: Mapping[bytes, InvoiceFacts])`.
4. Test cases in `test_expenses_fakes.py` (no database):
   - `FakeFolders.mkdir("root/2026/11/Compras - Pagos/03_Otro")` → `child(root, "2026")` finds it; `children` of
     `Compras - Pagos` → one folder `03_Otro`; `ensure_folder` twice with one name → one id;
   - `fail("put_file")` → the next `put_file` raises `StorageUnavailable`, the one after succeeds;
   - `FakeSheet.read` of rows 7–9 with only row 8 seeded → three rows, rows 7 and 9 all `None`, padded to the width;
     `last_row=None` stops at the last seeded row;
   - `write(..., 10, "C", ["x"])` changes only column C of row 10 and is logged in `writes`;
   - `replace_tab` with 2 rows over a grid of 5 → rows 3–5 gone;
   - `ModuleDeps(FakeSunat({}, {}), "20999999990")` builds with `folders is None` and `mail == {}`.

Test: `uv run pytest -q tests/integration/test_expenses_fakes.py tests/integration/test_kernel_wiring.py`

## Step 7: `catalog.api.create_vendor` and `categories(purpose)` `[worker]`

Files: `src/invoicebot/modules/catalog/rights.py`, `src/invoicebot/modules/catalog/parties.py`,
`src/invoicebot/modules/catalog/api.py`, `tests/integration/test_catalog_vendor.py` (new).

E-D046 amends R-C20's closed list with these two functions, so `expenses` reaches the catalog only through `api`.

1. `rights.py`: `Action` gains `add_vendor`, `view_payees`, `pick_categories`; `gastos` → exactly those three; `admin`
   keeps every action. No other area gains them.
2. `parties.py`: `add_vendor(conn, *, short_name, ruc, legal_name, estado, condicion, address, verification,
   checked_at, actor, now) -> Party` [`vendor_added`, subject `vendor:<id>`]: kind `vendor`, currency `PEN`, no
   category; every field but `short_name` may be None.
3. `api.py`:
   - `VendorInvalid(reason)`, `VendorExisting(party)`, `VendorNotFound()`, `VendorCreated(party)`; `create_vendor(conn,
     areas, port: SunatPort, *, short_name, ruc: str | None, actor, now)` [`add_vendor`] returns one of them. `ruc`
     None → `VendorCreated` with only the short name (GA-006 "Sin RUC"). Else, through `lookup_supplier` (R-C5,
     R-C6): `Invalid` → `VendorInvalid(reason)`, nothing written; `Existing(party)` (a supplier or vendor with that
     RUC) → `VendorExisting(party)`, nothing written; `Unknown` → `VendorNotFound()`, nothing written (the port is
     authoritative); `Found(facts)` → `add_vendor` with the facts and `verification_for(facts)`; `NoAnswer` →
     `add_vendor` with the RUC and `verification "unverified"` (the daily recheck of R-C21 then picks it up only if it
     reads vendors too: `unverified_suppliers` gains kind `vendor`).
   - `categories(conn, areas, purpose: Literal["catalog", "expenses"]) -> list[Category]` [`pick_categories`]: the
     visible categories of that purpose's groups, group name then name.
4. Test cases (`catalog_fake_sunat()`; `clear_catalog` autouse):
   - `create_vendor(conn, {"gastos"}, fake, short_name="Grifo Sur", ruc=None, ...)` → `VendorCreated`, kind `vendor`,
     `ruc` None, one `vendor_added` audit row;
   - `ruc="20000000001"` → `VendorCreated` with legal name `CAJAS EJEMPLO S.A.C.`, `verification "verified"`, short
     name `Grifo Sur`;
   - `ruc="20000000002"` → `VendorInvalid("el dígito verificador no cuadra")`, `fake.calls == []`;
   - a supplier with `20000000010` stored → `VendorExisting` with that supplier, no write;
   - `ruc="20000000079"` → `VendorNotFound`, no row; `"20000000036"` → `VendorCreated`, `unverified`;
   - `create_vendor(conn, {"compras"}, ...)` → `CatalogDenied("add_vendor")`;
   - `categories(conn, {"gastos"}, "expenses")` → the six seeded categories under `Gastos operativos`;
     `categories(conn, {"gastos"}, "catalog")` → the catalog's, none of the six; a hidden category is left out;
   - `categories(conn, {"ventas"}, "expenses")` → `CatalogDenied`;
   - `unverified_suppliers` lists an unverified vendor.

Test: `uv run pytest -q tests/integration/test_catalog_vendor.py tests/integration/test_catalog_rights_audit.py`

## Step 8: Payees for `gastos` in catalog search `[worker]`

Files: `src/invoicebot/modules/catalog/search.py`, `src/invoicebot/modules/catalog/api.py`,
`tests/integration/test_catalog_payee_search.py` (new).

R-G5 searches suppliers and vendors by short name, legal name and RUC, accent- and case-insensitive, and R-G3 shows the
vendor's short name. The existing `search` and `get_supplier` serve that (see the gap note above).

1. `Hit.kind` gains `"vendor"`; `search(..., kinds)` accepts `vendor` over the vendor's `short_name`, `legal_name` and
   `ruc`, by the same word rule. Order: `supplier`, `vendor`, `customer`, `product`, `category`. A vendor hit's
   `detail` is its legal name, or `""`.
2. `api.search`: areas allowed `view_payees` add `supplier` and `vendor` to the kinds.
3. `api.get_supplier(conn, areas, party_id)`: a supplier with `view_suppliers` or `view_payees`; a vendor with
   `view_payees`; otherwise `CatalogDenied` as today. A customer id → None.
4. Test cases (supplier `Grifo Sur S.A.C.` with RUC `20000000010`, vendor `Peaje Norte` without RUC, vendor `Ávila
   Taller`, customer `Cliente Uno`):
   - `search(conn, {"gastos"}, "grifo")` → one supplier hit; `"20000000010"` → the same; `"peaje"` → the vendor hit;
     `"AVILA"` → `Ávila Taller`;
   - `search(conn, {"gastos"}, "cliente")` → `[]` (no customer kind for `gastos`);
   - `search(conn, {"compras"}, "peaje")` → `[]` (vendors are `gastos` and admin only); `search(conn, {"admin"},
     "peaje")` → the vendor;
   - `get_supplier(conn, {"gastos"}, <vendor id>)` → the vendor; `get_supplier(conn, {"compras"}, <vendor id>)` →
     `CatalogDenied`; `get_supplier(conn, {"gastos"}, <customer id>)` → None;
   - a hidden vendor is not found.

Test: `uv run pytest -q tests/integration/test_catalog_payee_search.py tests/integration/test_catalog_api.py`

## Step 9: The expenses package and its settings `[worker]`

Files: `src/invoicebot/modules/expenses/__init__.py` (new, docstring only),
`src/invoicebot/modules/expenses/settings.py` (new), `tests/unit/test_expenses_settings.py` (new).

R-G27 places the settings in `erp.yaml`; like the catalog's, they are read from `modules.expenses`. Two keys are
*(derived)*: `account`, the Google account that writes the Facturas folders and the book (R-G27 names only the
mailbox's), and `daily_at`, the time of the daily tasks.

1. Pydantic models, `extra="forbid"`, frozen:
   - `BookSettings(spreadsheet_id: str, tab: str, first_row: int = Field(7, ge=7))`; `CopySettings(spreadsheet_id,
     tab)`;
   - `ExpenseSettings(account: str, facturas_folder_id: str, book: BookSettings, accountants_copy: CopySettings,
     mailbox_account: str, month_check_day: int = Field(3, ge=1, le=28), copy_delay_minutes: int = Field(5, gt=0,
     le=60), daily_at: time = time(7, 30), accounts: tuple[Account, ...] = ())`;
   - `Account(code: str, name: str, currency: Literal["PEN", "USD"], sheet_code: str, active: bool = True)`,
     `extra="ignore"` (E4b's keys such as `last4` or `format` pass through unread).
2. `ExpenseSettings.from_erp(erp)`: `erp.modules.get("expenses")` missing → `ValueError("modules.expenses is
   missing")`; `accounts` from `erp.modules.get("bank", {}).get("accounts", [])`. Two accounts with one `code` →
   `ValueError` naming it.
3. `account_for(settings, currency) -> Account | None`: the one active account with that currency, else None (R-G7: none
   or several means the person picks, GA-005). `active_accounts(settings) -> tuple[Account, ...]`.
4. Test cases:
   - a full `expenses` section → parses, `first_row == 7`, defaults 3, 5 and 07:30;
   - without `facturas_folder_id` → `ValidationError`; `month_check_day: 0` and `29` → error; `book.first_row: 6` →
     error; an unknown key → error;
   - no `expenses` section → `ValueError`;
   - `bank.accounts` with `BA-PEN` (PEN), `BA-USD` (USD) and an inactive `BB-PEN` (PEN), each with an extra `last4`
     key → `account_for("USD")` is `BA-USD`, `account_for("PEN")` is `BA-PEN`; making `BB-PEN` active →
     `account_for("PEN")` None; no `bank` section → `accounts == ()`;
   - two accounts with code `BA-PEN` → `ValueError` naming `BA-PEN`.

Test: `uv run pytest -q tests/unit/test_expenses_settings.py`

## Step 10: Numbers, names and concepts `[worker]`

Files: `src/invoicebot/modules/expenses/names.py` (new), `tests/unit/test_expenses_names.py` (new).

Pure functions for R-G8, R-G10, R-G14, R-G15, R-G17 and R-G22.

1. Functions:
   - `nn_text(nn)`: two digits, three past 99; `number_text(year, month, nn)` → `G-2026-11-14`;
   - `folder_name(nn, short_name)` → `f"{nn_text(nn)}_{clean}"`, `clean` the short name with `/` and `\` turned into
     `-`, control characters dropped, runs of spaces collapsed, trimmed; `short_name_of(folder_name)` → the part after
     the first `_`;
   - `nn_prefix(name) -> int | None`: `^(\d{1,3})_` (hand-made folders may use one digit, private note a6);
   - `concept(folder_name, invoice_state, doc)`: `(14_Grifo Sur) -- F001-123` when filed, `(14_Grifo Sur) -- FACTURA
     PENDIENTE` when missing, `(14_Grifo Sur) -- SIN FACTURA` when not applicable;
   - `parse_concept(text) -> ParsedConcept(nn: int, name: str, doc: str | None) | None`: `^\s*\((\d{1,3})_([^)]+)\)\s*
     (?:--\s*(.*))?$`; `doc` with spaces removed and upper-cased, None when empty;
   - `date_text(d)` → `14/11/2026`; `parse_date_text(text) -> date | None` (`d/m/yyyy` or `dd/mm/yyyy`);
   - `money(amount, currency)` → `S/ 1,200.00`, `USD 1,200.00` (spec §4);
   - `doc_text(serie, numero)` → `F001-123`; `invoice_file_name(kind, doc)` → `Factura_F001-123.pdf`,
     `Boleta_B001-9.pdf`; `proof_file_name(pp, ext)` → `Pago_01.jpg`;
   - `payment_state(paid: Decimal, currency, invoice_total: Decimal | None)` (R-G14): no total → `pagado S/ 1,200.00`;
     below → `pago parcial`; equal → `pagado`; above → `pagado de más`;
   - `number_query(text, today) -> tuple[int, int, int] | None` (R-G22): `G-2026-11-14`, `2026-11-14`, `11-14` (the
     current year), `14` (the current month); anything else → None;
   - `month_of(received_at, tz) -> tuple[int, int]`: the local year and month (E-D007).
2. Test cases:
   - `nn_text(7)` → `07`; `nn_text(100)` → `100`; `number_text(2026, 11, 14)` → `G-2026-11-14`;
   - `folder_name(14, "  Grifo  Sur/Norte ")` → `14_Grifo Sur-Norte`; `short_name_of("14_Grifo Sur")` → `Grifo Sur`;
   - `nn_prefix("03_Otro")` → 3; `nn_prefix("7_x")` → 7; `nn_prefix("Otro")` → None; `nn_prefix("1234_x")` → None;
   - `concept("14_Grifo Sur", "missing", None)` → `(14_Grifo Sur) -- FACTURA PENDIENTE`; `"filed", "F001-123"` →
     `(14_Grifo Sur) -- F001-123`; `"not_applicable"` → `(14_Grifo Sur) -- SIN FACTURA`;
   - `parse_concept("(14_GRIFO SUR) -- f001 - 123")` → `(14, "GRIFO SUR", "F001-123")`; `"(3_Peaje) "` → `(3, "Peaje",
     None)`; `"ITF"` → None;
   - `date_text(date(2026, 11, 4))` → `04/11/2026`; `parse_date_text("4/11/2026")` → that date; `"31/02/2026"` → None;
   - `money(Decimal("1200"), "PEN")` → `S/ 1,200.00`; `money(Decimal("12.5"), "USD")` → `USD 12.50`;
   - `payment_state(Decimal("1200"), "PEN", None)` → `pagado S/ 1,200.00`; with total 1500 → `pago parcial`; 1200 →
     `pagado`; 1000 → `pagado de más`;
   - today 2026-11-30: `number_query("G-2026-11-14")` → `(2026, 11, 14)`; `"11-14"` → `(2026, 11, 14)`; `"14"` →
     `(2026, 11, 14)`; `"2025-13-01"` → None; `"Grifo"` → None;
   - `month_of(datetime(2026, 12, 1, 3, 0, tzinfo=UTC), ZoneInfo("America/Lima"))` → `(2026, 11)`.

Test: `uv run pytest -q tests/unit/test_expenses_names.py`

## Step 11: Reading a payment proof and an invoice number `[worker]`

Files: `src/invoicebot/modules/expenses/reading.py` (new), `tests/unit/test_expenses_reading.py` (new).

R-G4 reads amount, currency, date and payee from the proof's text (the OCR itself is `FileReader.text`, part 2 calls
it); R-G13 takes the invoice's series and number from the file name or the PDF's text. Reading is a help, never a gate
(E-D045): a field the rules below do not find is None, and the screen asks it.

1. `read_proof(text, today) -> ProofReading`:
   - money is `S/`, `S/.`, `US$`, `USD` or `$` followed by a number with `,` thousands and `.` decimals; `S/` means
     `PEN`, the others `USD`;
   - amount: the first money on a line holding `monto`, `importe` or `total` (case- and accent-insensitive) or on the
     line after it; else the only money in the text; several unlabelled amounts → None;
   - date: the first `dd/mm/yyyy` or `d mmm yyyy` with Spanish month abbreviations (`ene` … `dic`, `set` and `sep`
     both September); a date after `today` → None;
   - payee: the text after a label `destinatario`, `beneficiario`, `para`, `enviado a`, `a nombre de` on the same line
     (after `:`) or the next non-empty line, trimmed, at most 60 characters;
2. `doc_from_name(name)` and `doc_from_text(text) -> tuple[Literal["factura", "boleta"], str] | None`: the first
   `\b([FBE][A-Z0-9]{3})\s*-\s*0*(\d{1,8})\b` (upper-cased first), `F` or `E` → factura, `B` → boleta, the doc as
   `doc_text`.
3. Test cases (synthetic texts written in the test file):
   - `"Constancia de transferencia\nMonto transferido\nS/ 1,200.00\nFecha\n14 nov 2026 10:32\nDestinatario\nGrifo Sur
     SAC"` → `(Decimal("1200.00"), "PEN", date(2026, 11, 14), "Grifo Sur SAC")`;
   - `"Importe: US$ 350.50\nFecha: 03/11/2026\nBeneficiario: Peaje Norte"` → `(350.50, "USD", 2026-11-03, "Peaje
     Norte")`;
   - `"S/ 20.00\nS/ 5.00"` with no label → amount None, currency None;
   - `"Yape\nS/ 45\n12 set 2026\nPara: Ana"` → `(45, "PEN", 2026-09-12, "Ana")`;
   - a date `01/12/2026` with today 2026-11-30 → `paid_on` None;
   - no payee label → payee None;
   - `doc_from_name("F001-00000123.pdf")` → `("factura", "F001-123")`; `"b001-9 boleta.pdf"` → `("boleta",
     "B001-9")`; `"scan.pdf"` → None;
   - `doc_from_text("FACTURA ELECTRÓNICA\nE001 - 45")` → `("factura", "E001-45")`.

Test: `uv run pytest -q tests/unit/test_expenses_reading.py`

## Step 12: Opening an expense `[worker]`

Files: `src/invoicebot/modules/expenses/records.py` (new), `src/invoicebot/modules/expenses/audit.py` (new),
`src/invoicebot/modules/expenses/expenses.py` (new), `tests/integration/test_expenses_open.py` (new).

R-G8, R-G11 and R-G25: the number, its lock and the rows written with it, in the caller's transaction.

1. `records.py` and `audit.py` as in the shared shapes.
2. `open_expense(conn, *, year, month, folder_nns: Collection[int], party_id, short_name, category_id,
   invoice_expected: bool, payment: NewPayment | None, actor, now) -> Expense`:
   - `INSERT INTO expenses_months (year, month) VALUES (...) ON CONFLICT DO NOTHING`, then `SELECT last_nn ... FOR
     UPDATE` (the per-month lock; a second opener of that month waits for the first commit);
   - `nn` = one more than the highest of `last_nn`, `max(folder_nns)` and the highest `nn` stored for that month;
     `last_nn` set to `nn`;
   - the expense: `number_text`, `folder_name(nn, short_name)`, `invoice_state` `missing` (with an expected
     `invoice` document) or `not_applicable` (no invoice document) by `invoice_expected`;
   - with a payment: the payment row; its proof document (kind `payment_proof`, `expected` false, `file_name`
     `proof_file_name(1, ext)`, `file_id` None) when `proof_ext` is set; its book row: origin `bot`, `idem_key`
     `f"pay:{payment.id}"`, `sheet_code` the account's, `row_date` and `date_text` of `paid_on`, `concept(...)`, the
     amount in `out_pen` or `out_usd` by currency, state `pending`, `expense_id` and `payment_id` set;
   - without a payment: no payment, no proof document, no book row (R-G4);
   - audit: `expense_opened` with `{"fields": {number, party_id, category_id, invoice_state}}`, and `payment_added`
     with amount, currency, date and account when a payment was given.
3. `get(conn, expense_id) -> Expense | None`, `by_number(conn, year, month, nn) -> Expense | None`, `payments(conn,
   expense_id)`, `documents(conn, expense_id)`, `book_rows(conn, expense_id)`.
4. Test cases (vendor `Grifo Sur`, category `Combustible`, account `BA-PEN` with sheet code `BCP S/`):
   - 2026-11, no folders, a PEN payment of 1200.00 on 2026-11-14 with proof `jpg` → number `G-2026-11-01`, folder
     `01_Grifo Sur`, one payment, a proof document `Pago_01.jpg` with `expected` false, one pending book row with
     `date_text` `14/11/2026`, `out_pen` 1200.00, `concept` `(01_Grifo Sur) -- FACTURA PENDIENTE`, `idem_key`
     `pay:<id>`; two audit rows;
   - `folder_nns={1, 2, 14}` → nn 15; then a second expense with `folder_nns={3}` → nn 16;
   - a USD payment → `out_usd` set, `out_pen` None;
   - no payment → no payment, no book row, no proof document; an expected invoice document;
   - `invoice_expected=False` → `invoice_state not_applicable`, no invoice document;
   - the transaction rolled back → `last_nn` unchanged and the next opener gets the same nn;
   - two connections: A opens and holds its transaction, B's `open_expense` for the same month runs as a task and is
     still waiting after 0.2 s; A commits → B gets nn + 1;
   - nn 99 stored, then one more → `G-2026-11-100`, folder `100_Grifo Sur`;
   - `by_number(conn, 2026, 11, 15)` → that expense.

Test: `uv run pytest -q tests/integration/test_expenses_open.py`

## Step 13: Payments, documents and states `[worker]`

Files: `src/invoicebot/modules/expenses/changes.py` (new), `tests/integration/test_expenses_changes.py` (new).

R-G11 to R-G14 and R-G12's "Anular", on the database only (Drive and the book are Steps 15 to 18). Each function
audits (R-G25) and raises `ValueError` before any write when the expense is cancelled.

1. Functions:
   - `add_payment(conn, expense_id, payment, *, actor, now) -> Payment` [`payment_added`]: as in Step 12, the proof
     named `proof_file_name(pp, ext)` with `pp` = the expense's payment count, and the book row's concept the
     expense's current one;
   - `expect_document(conn, expense_id, kind, label, *, actor, now)` [`document_expected`]: kind `guia` or `other`
     (another kind → `ValueError`), `expected` true, no file;
   - `file_document(conn, expense_id, *, kind, label, file_id, file_name, actor, now) -> Document`
     [`document_filed`]: fills the oldest expected, unfiled document of that kind (and that label for `other`), else
     adds a filed document with `expected` false; kind `invoice` → `ValueError` (use `file_invoice`);
   - `file_invoice(conn, expense_id, *, kind, doc, total, currency, file_id, file_name, actor, now)`
     [`invoice_filed`]: the invoice fields, `invoice_state filed`, the invoice document filled, and the concept of the
     expense's `pending` book rows set to the new concept (a `present` row is the book's, Step 17 rewrites it);
   - `mark_no_invoice(conn, expense_id, *, actor, now)` [`marked_no_invoice`]: refused (`ValueError`) once filed;
     `invoice_state not_applicable`, pending rows' concept `-- SIN FACTURA`;
   - `change_category(conn, expense_id, category_id, *, actor, now)` [`category_changed`];
   - `cancel(conn, expense_id, *, actor, now)` [`cancelled`]: refused (`ValueError`) when the expense has a payment;
     `state cancelled`, `cancelled_at = now`, number and folder kept (R-G8, R-G12);
   - `set_folder(conn, expense_id, folder_id)` and `set_document_file(conn, document_id, file_id)` (for Step 15; no
     audit: they record where Drive put what the audit already holds);
   - `missing(conn, expense_id) -> tuple[str, ...]`: `factura` when the invoice is missing, then each expected
     unfiled document: `guía` for `guia`, `cotización` for `quote`, its label for `other`; empty for a cancelled
     expense;
   - `paid(conn, expense_id) -> dict[str, Decimal]`: the sum per currency.
2. Test cases (an expense opened as in Step 12 with one PEN payment):
   - `add_payment` of 300.00 → `Pago_02.jpg`, a second pending book row; `paid` → `{"PEN": 1500.00}`;
   - `expect_document(..., "guia", None)` → `missing` → `("factura", "guía")`; `file_document(kind="guia", ...)` →
     `("factura",)`; `expect_document(..., "invoice", ...)` → `ValueError`;
   - `file_document(kind="other", label="Acta")` with nothing expected → a filed document, `expected` false;
   - `file_invoice(..., doc="F001-123", total=1500.00, ...)` → `invoice_state filed`, both pending rows' concept
     `(01_Grifo Sur) -- F001-123`, `missing` → `()`; one `invoice_filed` audit row with the doc;
   - `mark_no_invoice` on a filed expense → `ValueError`; on a fresh one → pending row concept `(02_Grifo Sur) -- SIN
     FACTURA`, `missing` → `()`;
   - `cancel` on an expense with a payment → `ValueError`; on one without → `state cancelled`, number kept; the next
     `open_expense` of that month takes the next nn; `add_payment` on it → `ValueError`; `missing` → `()`;
   - `change_category` → stored, audit detail `{"fields": {"category_id": <id>}}`.

Test: `uv run pytest -q tests/integration/test_expenses_changes.py`

## Step 14: Who sees what `[worker]`

Files: `src/invoicebot/modules/expenses/rights.py` (new), `src/invoicebot/modules/expenses/queries.py` (new),
`tests/integration/test_expenses_queries.py` (new).

R-G23 and the lists of R-G3, R-G21 and R-G22.

1. `rights.py`: `Action = Literal["create", "view", "change", "cancel", "change_category"]`; `allowed(areas, action,
   *, person, created_by=None, covered=frozenset()) -> bool`: neither `gastos` nor `admin` → False; `admin` → True;
   `create` → True; `view` and `change` → `created_by == person` or `created_by in covered`; `cancel` and
   `change_category` → `created_by == person`. `require(...)` raises `ExpensesDenied(action)`.
2. `queries.py`:
   - `scope(conn, person, areas, now) -> Scope`: `all` with `admin`; else `creators` = the person and every person
     they cover now (`kernel.store.covers_of`, E1b), whatever areas the cover names;
   - `pending(conn, scope, *, offset=0, limit=9) -> list[PendingRow]`: open expenses with something missing, oldest
     first (`created_at`, then `id`); `count_pending(conn, scope) -> int`;
   - `visible(conn, scope, expense_id) -> Expense | None`;
   - `of_parties(conn, scope, party_ids, *, offset=0, limit=9) -> list[PendingRow]`: newest first, cancelled ones too
     (R-G22's vendor search; the party ids come from `catalog.api.search`);
   - `missing_by_creator(conn) -> dict[str, list[PendingRow]]`: every open expense with something missing, by creator,
     oldest first (R-G21);
   - `last_category(conn, party_id) -> int | None`: the category of the party's latest expense (R-G6).
3. Test cases (people `ana` and `luis` holding `gastos`, `marta` covering `ana` until tomorrow; expenses by `ana`
   (two missing their invoice, one with nothing missing), by `luis` (one missing), and one cancelled by `ana`):
   - `allowed({"gastos"}, "view", person="luis", created_by="ana")` → False; `person="ana"` → True; `allowed({"gastos"},
     "view", person="marta", created_by="ana", covered={"ana"})` → True; `"cancel"` for `marta` → False; `{"admin"}`
     → True for everything; `{"ventas"}` `"create"` → False;
   - `pending(scope(ana))` → her two, oldest first, each `missing == ("factura",)`, `short_name` `Grifo Sur`;
     `count_pending` → 2; `scope(luis)` → his one; `scope(marta)` → ana's two; `scope(owner)` → all three;
   - after the cover ends, `scope(marta)` → only her own (none);
   - 11 pending expenses → `offset=0` gives 9, `offset=9` gives 2;
   - `visible(scope(luis), <ana's expense>)` → None;
   - `of_parties(scope(ana), [grifo])` → her expenses of that vendor, newest first, the cancelled one included;
   - `missing_by_creator` → `{"ana": [2 rows], "luis": [1 row]}`;
   - `last_category(grifo)` → the category of ana's latest; an unknown party → None.

Test: `uv run pytest -q tests/integration/test_expenses_queries.py`

## Step 15: Folders and files on Drive `[worker]`

Files: `src/invoicebot/modules/expenses/drive.py` (new), `tests/integration/test_expenses_drive.py` (new).

R-G8's folder read, R-G9 and R-G10. The bot names only what it saves and never moves, renames or deletes a file.

1. Functions:
   - `month_nns(folders, root_id, year, month) -> set[int]`: walks `<YYYY>` / `<MM>` / `Compras - Pagos` with
     `child` (never creating); any level missing → empty set; else the `nn_prefix` of every child that has one;
   - `ensure_expense_folder(folders, root_id, expense) -> str`: `ensure_folder` for each missing level, then the
     expense's `folder_name`;
   - `SUBFOLDERS = {"payment_proof": "Comprobantes", "quote": "Cotizaciones", "guia": "Guias"}`; `invoice` and
     `other` sit at the expense folder's own level;
   - `file_name_for(kind, *, doc=None, invoice_kind=None, pp=None, n=None, label=None, ext)`: invoice →
     `invoice_file_name`; payment proof → `proof_file_name(pp, ext)`; *(derived, R-G10 names only the invoice and the
     proofs)* quote → `Cotizacion_<nn_text(n)>.<ext>`, guía → `Guia_<nn_text(n)>.<ext>`, other → the label with `/`
     turned into `-`, then `.<ext>`; `n` counts that kind in the expense from 1;
   - `save_file(folders, expense_folder_id, kind, name, data, mime) -> str`: `ensure_folder` of the subfolder the first
     time it is needed, then `put_file`;
   - `stage_path(data_dir, document_id, ext) -> Path`: `data_dir / "expenses" / "staging" / f"{document_id}.{ext}"`;
     `stage(data_dir, document_id, ext, data)` writes it (directories created, mode 0600);
   - `sync_files(tx: Tx, env, expense_id) -> list[str]`: in short transactions: no `folder_id` →
     `ensure_expense_folder` then `set_folder`; then each document with no `file_id` whose staged file exists →
     `save_file`, `set_document_file`, then the staged file is deleted. Returns the saved names. `StorageUnavailable`
     propagates after committing what already succeeded, so a retry continues where it stopped (R-G9).
2. Test cases (`FakeFolders`, an expense `G-2026-11-14` with folder `14_Grifo Sur` and a staged proof):
   - `month_nns` with `root/2026/11/Compras - Pagos/03_Otro` and `.../12_Peaje` and `.../notas` → `{3, 12}`; no
     `2026` folder → `set()` and no folder created;
   - `sync_files` with nothing on Drive → creates `2026`, `11`, `Compras - Pagos`, `14_Grifo Sur`, `Comprobantes`,
     saves `Pago_01.jpg` there, sets `folder_id` and the document's `file_id`, deletes the staged file;
   - existing `2026/11/Compras - Pagos` → only the expense folder and `Comprobantes` are created;
   - `put_file` failing once → `StorageUnavailable`; `folder_id` is already stored; the second `sync_files` saves the
     file without creating the folder again (`ensure_folder` calls counted);
   - an invoice saved with `save_file(..., "invoice", "Factura_F001-123.pdf", ...)` → at the expense folder's level, no
     subfolder made;
   - `file_name_for("quote", n=2, ext="pdf")` → `Cotizacion_02.pdf`; `("other", label="Acta/entrega", ext="pdf")` →
     `Acta-entrega.pdf`;
   - a staged file with no matching document → left alone.

Test: `uv run pytest -q tests/integration/test_expenses_drive.py`

## Step 16: Book rows, appended once `[worker:high: reasoning: at-most-once append when the process can die between the sheet write and the commit, while identical rows stay legal and the owner may type rows at the same time]`

Files: `src/invoicebot/modules/expenses/book.py` (new), `tests/integration/test_expenses_book_append.py` (new).

R-G15. The book tab belongs to the owner: the bot writes only columns A to G of rows it appends, never rows 1 to 6,
columns H onward or another tab. A row is written once by its `idem_key`; equal rows are legal (repeated equal
transactions are real), so equality alone never proves a row is the bot's.

1. `BOOK_LOCK`, `row_values`, `same_values` as in the shared shapes: A `sheet_code`, B `date_text`, C `concept`, D to G
   the four amounts as `Decimal` or None; `same_values` compares those seven cells (amounts by value, so `1200` equals
   `1200.00`).
2. `append_pending(tx: Tx, sheets: SheetValues, book: BookSettings, now) -> AppendResult(written: list[int], stopped:
   bool)`, under `BOOK_LOCK`, for each `pending` bot row by id:
   - a row with `sheet_row` set (an earlier attempt chose that row and may have written it): read that row; it holds
     the row's values → mark `present`, `synced_at = now`, no write; else clear `sheet_row` and go on as a new row;
   - read columns A to K from `first_row` to the end; the target is one past the last row with any non-empty cell in
     A to K, never before `first_row`;
   - in its own transaction, store `sheet_row = target` (committed before the write, so a crash after the write is
     found by the first rule on the next run);
   - `write(book.spreadsheet_id, book.tab, target, "A", row_values(row))`;
   - read the row back: same values → `present`, `synced_at`, audit `book_row_written` with the row number; different
     (the owner typed into it meanwhile) → leave it `pending` with `sheet_row` set, log a warning with the row id, stop
     the run (`stopped=True`); the next run applies the first rule;
   - `StorageUnavailable` at any call → stop the run, keep what was committed, re-raise.
3. Test cases (`FakeSheet`, rows 1–6 a header, `first_row` 7):
   - an empty tab past the header and one pending row → written at row 7, `writes` holds one `A7` write of seven cells:
     a `str` code, `"14/11/2026"` as a `str`, the concept, `None`, `Decimal("1200.00")`, `None`, `None`; the row is
     `present` with `sheet_row` 7 and one audit row;
   - rows 7–20 filled, row 21 empty, row 23 holding only column K → written at 24; a row 25 holding only column L does
     not count;
   - an owner row equal to the pending row already at 22 → the bot still appends its own row at 24;
   - two pending rows → rows 24 and 25 in id order;
   - `write` raising `StorageUnavailable` → re-raised; the row is `pending` with `sheet_row` 24; next run with row 24
     still empty → written at 24, `writes` counts one successful write;
   - the write lands but the read-back raises (simulated crash) → `pending` with `sheet_row` 24; next run reads row 24,
     finds the values, marks it `present` with no second write;
   - after the failed attempt the owner typed a different row at 24 → next run clears it and appends at 25;
   - `after_write` changing the written row → `stopped`, the row stays `pending`, the second pending row is untouched;
   - no pending rows → no sheet call;
   - no write ever targets a row below 7 or a column past G (checked over every case's `writes`).

Test: `uv run pytest -q tests/integration/test_expenses_book_append.py`

## Step 17: Book rows, cleared when the invoice arrives `[worker]`

Files: `src/invoicebot/modules/expenses/book.py`, `tests/integration/test_expenses_book_clear.py` (new).

R-G16: a `present` bot row whose concept is no longer the expense's (invoice filed, or marked without one) is
rewritten only when uniquely matched. Pending rows already carry the new concept (Step 13).

1. `rewrite_expense(tx, sheets, book, expense_id, now) -> RewriteResult(rewritten: list[int], gone: list[BookRow],
   ambiguous: list[tuple[BookRow, list[int]]])`, under `BOOK_LOCK`, for each `present` bot row of the expense whose
   `concept` differs from `concept(expense...)`:
   - read the row at `sheet_row`: it holds the stored values → write column C there;
   - else read the whole tab from `first_row`: exactly one row holds the stored values → store that `sheet_row`, write
     C there; none → state `gone`, nothing written, the row in `gone` (the caller sends GA-021 once; a row only becomes
     `gone` once); several → nothing written, the row and the candidate row numbers in `ambiguous` (the caller asks
     GA-022);
   - after a write: read C back; equal → update `concept`, `synced_at`, audit `book_row_rewritten` with `{"old": ...,
     "new": ..., "row": n}`; different → log and leave the row for the next run.
2. `rewrite_at(tx, sheets, book, book_row_id, sheet_row, now) -> bool` (the answer to GA-022): the row there still holds
   the stored values → write as above and return True; else False, nothing written.
3. Test cases (an expense with a `present` row at 24, then `file_invoice` with `F001-123`):
   - row 24 unchanged → only `C24` written, `(14_Grifo Sur) -- F001-123`; `concept` updated; one audit row with old
     `(14_Grifo Sur) -- FACTURA PENDIENTE` and the new concept;
   - the owner inserted a row above (the bot's row is now 25, row 24 another) → `sheet_row` 25, `C25` written;
   - the row deleted from the sheet → `gone`, no write; run again → nothing reported a second time;
   - the row duplicated at 25 and 30 (24 changed) → `ambiguous` with `[25, 30]`, no write; `rewrite_at(id, 30)` → True,
     `C30` written; `rewrite_at(id, 31)` with row 31 different → False, no write;
   - `mark_no_invoice` instead → `(14_Grifo Sur) -- SIN FACTURA` written;
   - a row whose concept already matches → no sheet call;
   - a pending row of the expense → not touched by `rewrite_expense`;
   - the read-back differing → `concept` not updated, no audit row.

Test: `uv run pytest -q tests/integration/test_expenses_book_clear.py tests/integration/test_expenses_book_append.py`

## Step 18: The owner's rows `[worker]`

Files: `src/invoicebot/modules/expenses/book_owner.py` (new), `tests/integration/test_expenses_book_owner.py` (new).

R-G17: after each bot write and once a day (both callers are part 3's) the bot reads the book and records the rows it
does not hold. Identical rows are numbered by occurrence; nothing is ever deleted from the database.

1. `sync_owner_rows(tx, sheets, book, now) -> OwnerSync(added: int, gone: list[BookRow], skipped: bool)`, under
   `BOOK_LOCK`:
   - a `pending` bot row with `sheet_row` set exists (an append is unresolved) → `skipped=True`, nothing read;
   - read A to K from `first_row`; rows empty in A to K are ignored; a row's key is its seven `same_values` cells plus
     column K;
   - `present` bot rows are matched first: at their `sheet_row` when it holds their values, else the first unmatched
     sheet row with their values (`sheet_row` updated); a bot row with no match → `gone`;
   - per key, the database's `present` owner rows (occurrences 1..k) take the remaining sheet rows with that key in
     sheet order: rows past k are new owner rows with occurrences k+1, …; owner rows past the sheet's count → `gone`,
     highest occurrence first; matched rows get their current `sheet_row`;
   - a new owner row: origin `owner`, `idem_key` `own:` plus the SHA-256 of the key and `#<occurrence>`,
     `row_date = parse_date_text(B)`, the amounts, `tag` = K, `parse_concept(C)` into `parsed_*`, and `expense_id` when
     the concept names a bot expense: same `nn`, `short_name_of(folder_name)` equal to the parsed name ignoring case and
     accents, and the expense's month the row's month or one of the two before it; such a row never gets a
     `payment_id`;
   - audit `book_row_seen` (subject the expense when linked, else `book:<id>`) for each new row and `book_row_gone`
     for each row that became `gone`.
2. Test cases:
   - rows 7–9 typed by the owner (an ITF row, a customer wire, a fee) and nothing in the database → three owner rows,
     occurrence 1, `sheet_row` 7, 8, 9; run again → `added == 0`;
   - two identical owner rows → occurrences 1 and 2; one removed from the sheet → occurrence 2 `gone`, reported in
     `gone`; next run reports nothing;
   - a bot row at 24, the owner inserts a row at 10 → the bot row's `sheet_row` 25; one new owner row (row 10);
   - a bot row removed by the owner → `gone` once;
   - an owner row equal to a bot row → the bot row keeps its own position, the other is owner occurrence 1;
   - owner row `(14_GRIFO SUR) -- F001-123` dated `02/12/2026` with expense `G-2026-11-14` (`14_Grifo Sur`) → linked;
     the same dated `15/02/2027` → not linked; `(15_Grifo Sur)` → not linked; `payment_id` stays None;
   - a row with date text `pendiente` → `row_date` None, still recorded;
   - a pending bot row with `sheet_row` 30 → `skipped`, no read.

Test: `uv run pytest -q tests/integration/test_expenses_book_owner.py`

## Step 19: `expenses.api` and the import contract `[worker]`

Files: `src/invoicebot/modules/expenses/api.py` (new), `.importlinter`, `tests/integration/test_expenses_api.py` (new).

R-G24: only what part 2's screens also use, each taking the caller's areas for R-G23 (E-D034: E8 later calls
`create_expense` and `add_payment` from Compras).

1. `api.py` (re-exports `ExpensesDenied` and `StorageUnavailable`):
   - `create_expense(conn, areas, env: ExpensesEnv, *, person, opened_at: datetime, party_id, short_name,
     category_id, invoice_expected=True, payment: NewPayment | None = None, proof: bytes | None = None, now) ->
     Expense` [`create`]: `month_of(opened_at, env.tz)`, `month_nns(env.folders, env.settings.facturas_folder_id, ...)`
     read just before (R-G8; `StorageUnavailable` propagates and nothing is written), then `open_expense`, then the
     proof staged under its document id. Drive folder creation and the book append run after commit (part 3's sync;
     part 2 calls `sync_files` and `append_pending` right after the message commits).
   - `add_payment(conn, areas, env, *, person, expense_id, payment, proof: bytes | None, now) -> Payment` [`change`
     on that expense].
   - `file_document(conn, areas, env, *, person, expense_id, kind, label, data, ext, mime, invoice: tuple[str, str,
     Decimal | None, str | None] | None, now) -> Document` [`change`]: the folder ensured and the file saved on Drive
     first (`StorageUnavailable` propagates, nothing recorded; R-G11: the invoice is filed only once its PDF is in the
     folder), then `file_invoice` for kind `invoice` (with `(invoice_kind, doc, total, currency)`) or `file_document`;
     the book rewrite runs after commit.
   - `get_expense(conn, areas, *, person, expense_id) -> Expense | None` [`view`; None when not visible].
   - `open_expenses(conn, areas, *, person, now, offset=0, limit=9) -> list[PendingRow]` [`view`]: `pending` in the
     person's `scope`.
2. `.importlinter`: contract `expenses-internals-private`, type `forbidden`, `allow_indirect_imports = True`,
   `source_modules = invoicebot.modules.admin, invoicebot.modules.catalog`, `forbidden_modules =
   invoicebot.modules.expenses`; and contract `expenses-uses-catalog-api`, `source_modules =
   invoicebot.modules.expenses`, `forbidden_modules = invoicebot.modules.catalog`, `ignore_imports =
   invoicebot.modules.expenses.** -> invoicebot.modules.catalog.api`. `modules-import-seams-only` (E3a) already covers
   `expenses` and allows `kernel`, so `kernel.storage` needs no ignore.
3. Test cases (`FakeFolders` with `root/2026/11/Compras - Pagos/01_Otro` and `02_X`, `FakeSheet`, tz
   `America/Lima`):
   - `create_expense(conn, {"gastos"}, env, person="ana", opened_at=2026-11-14 15:00 UTC, ...)` with a payment and a
     proof → `G-2026-11-03`; the proof file staged; no Drive write yet;
   - `create_expense(conn, {"ventas"}, ...)` → `ExpensesDenied("create")`;
   - `FakeFolders.fail("child")` → `StorageUnavailable`, no expense row, `last_nn` unchanged;
   - `add_payment` by `ana` → ok; by `luis` (`gastos`, not covering) → `ExpensesDenied("change")`; by the owner
     (`admin`) → ok;
   - `file_document(kind="invoice", invoice=("factura", "F001-123", Decimal("1200.00"), "PEN"), data=b"%PDF", ext="pdf",
     ...)` → `Factura_F001-123.pdf` at the expense folder's level on the fake, `invoice_state filed`; with
     `put_file` failing → `StorageUnavailable` and `invoice_state` still `missing`;
   - `file_document(kind="guia", ...)` → saved under `Guias/` as `Guia_01.pdf`;
   - `get_expense` by `luis` → None; by the owner → the expense;
   - `open_expenses` for `ana` → her pending expenses only.
4. `uv run lint-imports` passes; a scratch `from invoicebot.modules.catalog.parties import add_vendor` in
   `modules/expenses/api.py` fails naming `expenses-uses-catalog-api` (checked by hand, not committed).

Test: `uv run pytest -q tests/integration/test_expenses_api.py && uv run lint-imports`

## Step 20: Merge part 1 `[inline: lane gate for part 2]`

Files: none.

Push `erp/expenses-core`, open the PR "feat: expenses rules, book and api (E4a, part 1)", run the repo's
`py-code-reviewer` on it, fix, and merge when `pr-ready` exits 0. Then `git switch -c erp/expenses-2 origin/main` in the
same worktree, write `docs/plan-erp-expenses-2.md` for the coordinator's review, and tell the coordinator the merge sha.

Test: `gh pr list --head erp/expenses-core --state merged --json number -q length` prints `1`.
