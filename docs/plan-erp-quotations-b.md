# Plan: ERP sales, part 1: quoting and sending (E5b `erp-sales`)

Spec: `specs/erp/mvp2b/spec.md`, R-Q21 to R-Q23, R-Q25 to R-Q36, R-Q46, R-Q48 to R-Q50, with §3, §4 (`sales_`), §5
"Ventas" and E-D135, E-D136, E-D151, E-D157, E-D158. The rest of E5b (customer mail, replies, lapse, payments, Por
cobrar, cancelling, summary lines) is `docs/plan-erp-quotations-b-2.md`. Lane `quotations`.

## Preconditions

Check all of these before Step 1. If one does not hold, stop and say which.

| Needed          | What this plan uses from it                                                                                                                                                                                                 |
| --------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| E5a built       | `docs/plan-erp-quotations-a.md` finished and merged: number series, storage additions, `exchange_rate`, notices, summary source, company mail (draft, send, watch, bounces), `add_customer_email`, `PriceLine.includes_igv` |
| Admin A5 merged | the ERP limits and schedules in Ajustes (admin spec)                                                                                                                                                                        |
| Admin A6 merged | Cuentas (the accounts behind `sales.default_account`), Mensajes → Correos and Hojas (VE-2xx and VE-3xx editable)                                                                                                            |

Not needed to build, needed before `sales` is turned on: P1 to P8 of the spec, a `mk-sunat-api` release with the
exchange rate (until then every foreign-currency customer gets VE-020), and part 2 finished. Until then `sales` stays
out of the host config.

Not in E5b at all, E5c adds them through `purchases.api`: "Pedir a proveedor" (VE-112, on VE-007 and VE-027), a cost
from a confirmed purchase (R-Q26), the open purchases of a cancelled sale (VE-085) and `sale_changed` (R-Q66). Show no
such button, and import nothing from `purchases`.

Rules for every step: never use `mk-exec`. ERP code never edits `pipeline/` or `rules/`. Read the real names E5a and
the admin phases built before using them; this plan names behaviour, not their functions. Drive, Sheets, Gmail and
SUNAT are never called inside the handler's transaction: use `ctx.after_commit` with its own transactions (E-D063).
Done also means `uv run ruff check src tests scripts migrations`,
`uv run ruff format --check src tests scripts migrations`, `uv run mypy src` and `uv run lint-imports` pass.
Integration tests need Postgres, with this lane's own `TEST_DATABASE_URL`. Every test docstring starts with its
requirement id. Public repo: only invented data (§5's names, `COT-2027-007`, `example.com`), no real ids. Every text
is a catalog id (R-Q1), every change writes an audit row (R-Q20). Screens stay within P1 and are tested on Telegram
and WhatsApp payloads (R-Q19). A new decision takes the next free `E-D` id when its step runs (check
`specs/erp/*/spec.md` on a fresh `origin/main` and the open branches); this plan calls them by name.

**Amendment, 2026-12-07 (coordinator).** E5a's mail steps (its steps 1 and 11 to 14) are not built: they wait for the
owner's Gmail check. This overrides the "E5a built" row for this run:

- Build now: steps 1 to 5, 7 to 12, 15 and 16.
- Leave for later: steps 6, 13, 14 and 17, and any part of another step that needs the mail port (the Gmail draft,
  "Enviar", "Ver hilo", the thread). Offer no button for a part that is left out.
- `sales` stays out of the host config. This partial set is reviewed and merged without `Plan-Done`.

## Step 1: the sales migration `[inline: owner rule, no worker]`

Files: `migrations/versions/<next>_sales.py`, `tests/integration/test_schema.py`, `specs/erp/mvp2b/spec.md`.

- The one migration of E5b, plain SQL, after the head when this step runs (`uv run alembic heads`): `sales_quotes`,
  `sales_versions`, `sales_lines`, `sales_receipts`, `sales_shares`, `sales_events` as in §4.
- Additions, written into §4 and recorded in §6 as "the sales schema additions": `sales_events.attachments` jsonb (Gmail attachment id, cleaned name, `file_id` null until saved); `sales_versions.file_digest` (what
  the bot last wrote in the file, R-Q31) and `send_started_at`; `sales_quotes.accepted_at` and `lapsed_at` (VE-406,
  R-Q37); `sales_mail_requests` (`message_id` primary key, `thread_id`, `customer_id`, `contact`, `lines` jsonb,
  `asked_to`, `quote_id` null, `dismissed_by` null, `created_at`): R-Q24 asks before any record exists.
- No foreign key to another module's table (R-Q20). Money is `numeric`, as §4 gives it.
- Cases: the tables and columns exist; a second version with the same number for a quote, a second quote with the
  same `number` and a second share of one receipt for one quote are refused.

Test: `uv run pytest -q tests/integration/test_schema.py tests/unit/test_migrations_single_head.py`

## Step 2: the module's frame and the home screen `[inline: wiring and contracts, judgment]`

Files: `src/invoicebot/modules/sales/__init__.py`, `module.py`, `handler.py`, `settings.py`, `texts_es.py`,
`src/invoicebot/modules/__init__.py` (`AVAILABLE`), `src/invoicebot/erp_seams.py`, `.importlinter`, `config/erp.example.yaml`,
`tests/unit/test_sales_settings.py`, `tests/integration/test_sales_home.py`, `src/invoicebot/modules/bank/api.py`, `specs/erp/mvp2b/spec.md`.

- Area `ventas`, command `ventas` (VE-109), prefix `ven_`, headings "Ventas" and "Ventas · {number}" (R-Q21).
  Registered as the other modules are. No `sales.api` (R-Q50).
- Host config `modules.sales.proforma_templates` (language → file id, `es` required) and `proforma_tab`, parsed by the module as the other modules parse theirs;
  `operations_folder_id` and `mail` are needed too. Missing any: the module is not built and the log says which key.
- Settings of §3 declared: `sales.number_prefix`, `validity_days`, `margin_pct`, `default_account` (an active
  account of A6, else the first USD one).
- R-Q26 needs the IGV rate before E5c declares `purchases.igv_pct` (§3). First look for a rate that already has a
  home and how A3 ties a setting to its module; then declare the key once, where both modules read it, so E5c does
  not declare it again. Record that in §6 as "the IGV setting".
- Contracts: `sales` imports only `kernel`, `channels.base`, `sunat.port`, `catalog.api`, `expenses.api`,
  `bank.api`; no other module imports `sales` (R-Q20).
- Home VE-001: VE-101, VE-102 (admin: VE-103), VE-104 with the count, VE-105 (`open_catalog`), VE-106. Rows whose
  screen is not built yet answer the home again.
- Cases: each config key read, unknown key refused, a missing one turns only `sales` off; the home for a `ventas`
  holder and for the admin; refused without `ventas`.
- Accounts (code, name, currency, sheet code, active) are read today only inside `expenses`. If A6 did not expose
  them through an api, add a read-only reader to `bank.api`.
- Update §3's two host keys to `modules.sales.*`.

Test: `uv run pytest -q tests/unit/test_sales_settings.py tests/integration/test_sales_home.py && uv run lint-imports`

## Step 3: the Ventas texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/sales/texts_es.py`, `tests/unit/test_sales_texts.py`.

- Every VE id of §5 with its default word for word, its kind and sample, labels marked as labels (E-D169, R-Q1),
  VE-1xx to VE-5xx included. Not VE-085, VE-112, VE-171 and VE-172: they have no caller until E5c.
- Cases: the catalog's ids and texts equal §5's table without those four (the test parses §5); each placeholder has
  a sample; every filled label is at most 20 characters (VE-109 excepted).

Test: `uv run pytest -q tests/unit/test_sales_texts.py`

## Step 4: records, rights and the number `[inline: money records, judgment]`

Files: `src/invoicebot/modules/sales/records.py`, `rights.py`, `audit.py`, `tests/integration/test_sales_records.py`.

- Frozen dataclasses and store functions that take the connection and never commit: create a quote with its version 1,
  read, lock `FOR UPDATE`, replace a version's lines and total, set terms, validity days, margin and rate.
- The number is the kernel series with `sales.number_prefix` and the opening day's year in the owner's zone (R-Q22).
  Create takes the operations folder's names as an argument; the caller reads them before the transaction.
- Rights (R-Q49): own quotations and those of a person covered for `ventas` (R-K20); admin all. One predicate, used
  by every screen and every button.
- Cases: number and version 1 created together; rolled back leaves no gap; each right and its refusal; cover; every
  change audited with the number and the fields.
- Money: a line's amount is quantity × price rounded half up to 2 decimals; the total is the sum of those amounts.
  Case: 4-decimal prices.

Test: `uv run pytest -q tests/integration/test_sales_records.py`

## Step 5: the proforma file `[inline: untrusted file input, judgment]`

Files: `src/invoicebot/modules/sales/proforma.py`, `drive.py`, `docs/runbook.md`, `tests/unit/test_sales_proforma.py`, `specs/erp/mvp2b/spec.md`, `src/invoicebot/kernel/storage.py`, `src/invoicebot/erp_google/drive.py`, `tests/unit/test_erp_google_drive.py`, `tests/integration/test_sales_proforma_lock.py`, `src/invoicebot/modules/sales/texts_es.py`, `tests/unit/test_sales_texts.py`, `tests/integration/expenses_fakes.py`, `tests/integration/test_bank_intake.py`, `src/invoicebot/sinks/google_drive.py`, `tests/unit/test_sinks_drive_files.py`.

- Folder `<operations folder>/<number>_<customer short name>/1_Cotizacion/`, the name cleaned for Drive; copy the
  language's template as `<number>_proforma_v<n>` (R-Q30).
- Named ranges, listed once in this module and in the runbook (P5): `quote_number`, `quote_date`, `customer`,
  `lines` (quantity, unit, product, price, amount), `total`, `terms`, `valid_until`. Values are written raw, never as
  formulas. Cost, margin and rate have no range (E-D135).
- Read back (R-Q31): compare lines, total and terms with `file_digest`. A difference is a hand edit: return the
  file's lines, total and terms as data. Unreadable numbers, too many rows or too long a cell are an error, never
  guessed. A line whose product does not match keeps its text with no product.
- The record takes the terms too, so the mail never says other terms than the PDF: record in §6 as "hand-edited
  terms".
- PDF: export `sales.proforma_tab` only, saved beside the file as `<number>_proforma_v<n>.pdf`.
- Cases: names and folders; the ranges written, with no cost anywhere in them; a customer name starting `=` stays
  text; no edit; edited quantity, price, terms; an added row; a bad number; over the caps.
- `lines` is always written at its full height, padded with empty rows, so a removed line leaves nothing behind;
  more lines than the range holds are refused with a new text VE-091, added to §5.
- Look a name up before creating: an existing file or PDF of that version is reused or replaced, never duplicated.
- One write job per quotation at a time (advisory lock), writing the record's state read inside it; its case is an
  integration test, as it needs Postgres.
- Cases: remove a line → no row left, no VE-090; too many lines; a retried copy and export make no second file.
- `Folders` can only create: add `replace_file(file_id, data, mime)`, for a file the bot created only (R-G10), and
  add it to every test double of the protocol. The preview and the send's export both replace the version's one PDF.

Test: `uv run pytest -q tests/unit/test_sales_texts.py tests/unit/test_sinks_drive_files.py tests/unit/test_erp_google_drive.py tests/integration/test_sales_proforma_lock.py tests/unit/test_sales_proforma.py`

## Step 6: the record's Gmail draft `[inline: outbound mail, judgment]`

Files: `src/invoicebot/modules/sales/mail_draft.py`, `src/invoicebot/kernel/mail_send.py`,
`tests/integration/test_sales_mail_draft.py`, `tests/integration/test_kernel_mail_send.py`, `src/invoicebot/erp_google/company_mail.py`, `tests/unit/test_erp_google_company_mail.py`.

- With each version: save a Gmail draft (E-D136), to the customer's e-mails, subject VE-201, or a reply in the
  record's thread when it has one. Keep `draft_id` and `thread_id`, and register the thread for `sales` **now**, so a
  send made from Gmail is seen (R-Q11). Gmail down or no address: keep the record, make the draft at send.
- Kernel send takes an existing draft id to replace, and moving a row to `sent` accepts a thread already registered.
- A draft that is gone at send: look in the thread for a company mail sent after that draft was saved and recorded neither in `k_mail_sends` nor in `sales_events`. Found: handle it as sent from Gmail (Step 14) and send nothing. Not found: make a new draft. Either way clear `draft_id`.
- Today's plan for E5a raises `DraftGone` only from `send_draft`: saving over a gone draft must raise it too.
- Cases: draft and thread kept; reply in a customer thread; replaced, not duplicated; gone and not sent → new one;
  gone and sent → nothing leaves; Gmail down leaves a usable record.
- Case also: a customer thread holding an older company reply still sends.

Test: `uv run pytest -q tests/unit/test_erp_google_company_mail.py tests/integration/test_sales_mail_draft.py tests/integration/test_kernel_mail_send.py`

## Step 7: "Nueva cotización" `[inline: screens, user-facing]`

Files: `src/invoicebot/modules/sales/screens_new.py`, `handler.py`, `tests/integration/test_sales_new.py`, `src/invoicebot/modules/catalog/api.py`, `specs/erp/mvp2b/spec.md`, `src/invoicebot/modules/sales/texts_es.py`, `tests/unit/test_sales_texts.py`.

- VE-002, search customers (R-C4): one hit VE-003 with "Es este" and "Otro cliente", several VE-004, none VE-005.
- "Es este" clears the step in the handler's transaction, so a double press makes one record. After commit: read the
  operations folder's names (`Folders.children`), then in one new transaction take the number and create the record
  (customer's currency, terms VE-303, validity setting), then folder, file and draft (Steps 5 and 6), and ask VE-006.
- Names unreadable: no record and no number (R-Q22 needs them); answer with a new text VE-092 (try again), added to §5. A later Drive failure keeps the record; the next write creates what is missing. "Copiar para otro" and
  "Revisar borrador" create records through this same function.
- Cases: the three search results; the list cap with VE-177; double press; folder names unreadable; folder or file
  creation fails then recovers.
- `catalog.api.search` pages suppliers before customers, so a first page can hold no customer: add a customers-only
  search to the api (part of "the catalog lookups", amending R-Q18). Case: nine matching suppliers and one customer.

Test: `uv run pytest -q tests/unit/test_sales_texts.py tests/integration/test_sales_new.py`

## Step 8: the typed-line parser `[inline: owner rule, no worker]`

Files: `src/invoicebot/modules/sales/lines.py`, `tests/unit/test_sales_lines.py`.

- One line each: `<quantity> <product>` or `<product> x <quantity>` (R-Q25). Quantity positive, thousands separator
  accepted. Returns parsed and unread lines; caps lines per message and their length. Part 2 reuses it on mail.
- Cases: `200 gaseosa 500` → 200, "gaseosa 500"; `gaseosa 500 x 200` → the same; `1,200 caja` → 1200; empty lines
  skipped; `gaseosa` and `0 gaseosa` unread; over the caps.

Test: `uv run pytest -q tests/unit/test_sales_lines.py`

## Step 9: matching the lines to products `[inline: screens, user-facing]`

Files: `src/invoicebot/modules/sales/screens_lines.py`, `handler.py`, `src/invoicebot/modules/catalog/api.py`,
`specs/erp/mvp2b/spec.md`, `tests/integration/test_sales_match.py`, `tests/integration/test_catalog_api_match.py`.

- `catalog.api` exposes only search, and the matcher that tells an exact or alias hit (`catalog/match.py`, R-C13,
  R-C14) is private. Add one read-only function to the api that runs it on a typed name and returns the product taken
  or the candidates. R-Q18 says no other catalog change: amend it and record it in §6 as "the catalog lookups".
- One exact or alias hit is taken; several, a list; none, VE-009 with "Crear producto" (VE-010, VE-011,
  `create_product`, VE-012), "Buscar parecido" (VE-013), "Quitar línea". Unread line: VE-008.
- Quantities are in the product's export unit. All resolved: VE-007 with "Poner precios ya" and "Salir (borrador)".
  A draft never expires; focus timeout leaves it. Each write goes through the hand-edit check (VE-090).
- Cases: each branch; two unknown products asked one after the other; create then continue; remove; leave and reopen.
- "Buscar parecido" searches products only, for the same reason as Step 7.

Test: `uv run pytest -q tests/integration/test_sales_match.py tests/integration/test_catalog_api_match.py`

## Step 10: cost and suggested price `[inline: money arithmetic, judgment]`

Files: `src/invoicebot/modules/sales/pricing.py`, `tests/unit/test_sales_pricing.py`, `src/invoicebot/modules/catalog/api.py`, `tests/integration/test_catalog_api_match.py`, `specs/erp/mvp2b/spec.md`.

- Cost per export unit in soles without IGV (R-Q26): the newest `latest_prices` line (tie: lowest), without IGV by
  `includes_igv` and the IGV setting, a USD price converted with the rate of its date, times the product's factor.
  No price or no rate: no cost.
- Suggested = cost × (1 + margin/100) ÷ rate, 2 decimals half up (R-Q27); soles: no rate. Margin shown =
  (sale in soles − cost) ÷ cost. `Decimal` only.
- Cases: with and without IGV; USD price with its date's rate and with none; factor 12; two suppliers; soles; EUR
  with no rate; a line with no cost left out of the cost and margin.
- `latest_prices` requires `view_prices`, which `ventas` lacks. Do not grant it (it would open prices in Catálogo):
  add a read-only cost lookup to `catalog.api` for `ventas` ("the catalog lookups"). Case: a seller with only
  `ventas` gets a cost.
- Amend R-Q18 and the §6 entry for this lookup.

Test: `uv run pytest -q tests/integration/test_catalog_api_match.py tests/unit/test_sales_pricing.py`

## Step 11: the price screens `[inline: screens, internal costs]`

Files: `src/invoicebot/modules/sales/screens_prices.py`, `handler.py`, `tests/integration/test_sales_prices.py`, `specs/erp/mvp2b/spec.md`.

- Foreign currency: VE-018 ("Usar sugerido", "Cambiar % o T.C." VE-021, "Escribir precios" VE-023); no SUNAT rate:
  VE-020 with no wait or retry; a currency other than USD always VE-020. Soles: VE-019, VE-022. Lines with no cost
  are typed (VE-028). Then VE-024, VE-025 or VE-026. `cost_pen`, `margin_pct` and `rate` are stored on the version.
- Cost and margin only to the quotation's `ventas` people and the admin (R-Q49).
- Cases: each screen; typed prices matched by name, an unmatched one asked again; another seller sees nothing; the
  rate is asked after the commit; the file written holds no cost, margin or rate.
- A person covering the creator sees what the creator sees (R-Q49). Case.
- R-Q26 and R-Q49 say "own quotations": record in §6 as "costs under a cover" that a covered one counts.

Test: `uv run pytest -q tests/integration/test_sales_prices.py`

## Step 12: terms, the send card and "Editar" `[inline: screens, user-facing]`

Files: `src/invoicebot/modules/sales/screens_send.py`, `handler.py`, `tests/integration/test_sales_send_card.py`.

- VE-029, "Usar estas", "Cambiar texto" (VE-030, this quotation only), VE-031 (R-Q28). A line without a price:
  VE-027, "Escribir precio", "Quitar línea" (R-Q29).
- Card VE-032 with the validity date as if sent today (R-Q34), "Enviar", "Editar", "Ver PDF" (VE-043). "Editar"
  (VE-033): Precios, Cantidades (VE-036), Condiciones de pago, Validez (VE-034), Idioma del PDF (VE-035, only with
  more than one template, a new copy in that language), Volver (R-Q32).
- Cases: each edit rewrites the file; a hand edit met by a chat edit → VE-090, nothing written over it, no send
  buttons; the longest card fits 1024; the admin edits another's draft.
- The card's PDF and "Ver PDF" are a preview export made then, after commit, to the version's one PDF file.

Test: `uv run pytest -q tests/integration/test_sales_send_card.py`

## Step 13: sending `[inline: never send twice, judgment]`

Files: `src/invoicebot/modules/sales/send.py`, `module.py`, `tests/integration/test_sales_send.py`, `handler.py`.

- "Enviar" locks the quote, refuses a second live send, stamps `send_started_at`, commits. After commit: read the
  file; a hand edit → VE-040 with "Enviar así", "Ver PDF", "Cancelar" (changes nothing). Write date and validity
  only, export the PDF, store `valid_until` and `pdf_name`, attach to the draft, kernel send (R-Q33).
- Body VE-202 or VE-203 with the signature VE-204 (`{sender}`: who tapped).
- While a send is pending (a kernel `sending` row, or a fresh start stamp) no edit, cancel or second send is offered or accepted. The whole send job runs under one `asyncio.timeout`, and a stamp is stale only well after it. Just before the kernel send the job locks the version and goes on only if its own stamp is still the current one and it is a draft. `failed`, a failed export and VE-040's "Cancelar" clear the stamp.
- The `sent` hook: state "Enviada", locked, `sent_by`; VE-037 (customer thread), VE-038 (new) or VE-042 (version
  2 on); `quote_sent` (VE-088) to the admin when someone else sent. The printed validity date stands even when a
  retry sends it the next day: record in §6 as "the printed date wins".
- No e-mail: VE-039. Export or send failure: stays "Borrador", VE-041.
- Money in favour (R-Q33, E-D355): the `sent` hook, with the quotation locked and in its own transaction, calls
  `payments._apply_favor` (make it public); Step 14 does the same for a send made in Gmail. Nothing moves while the
  draft is edited. Cases: a higher total takes the favour (share grows, `favor_applied` audit row); an equal or lower
  total moves nothing; a favour larger than the increase keeps the rest; a draft raised and lowered again before
  sending moves nothing.
- Cases: new thread and reply; version 2; no e-mail; export fails; refused by Gmail; two presses one mail; hand edit
  both ways; crash after the stamp; the creator in cc, also when the admin sends; notice not sent to the admin who sent it.
- Case: a slow first job and a second "Enviar" after the stamp went stale → one mail.

Test: `uv run pytest -q tests/integration/test_sales_send.py`

## Step 14: sent from Gmail, and bounces `[inline: never send twice, judgment]`

Files: `src/invoicebot/modules/sales/mail_events.py`, `module.py`, `tests/integration/test_sales_mail_events.py`, `handler.py`.

- The `message` hook for a mail the bot did not send (R-Q11): a `gmail_sent` event (VE-524) with no person; when it
  carries the current version's PDF name, the version is sent at that time.
- The `bounced` hook (R-Q46): version and quote back to "Borrador", unlocked, `bounced_at`, `draft_id` cleared, a `bounce` event; VE-086
  (reason VE-512 or VE-513) at once to the sender and the creator, once each, with "Corregir correo" (VE-087,
  `add_customer_email`, the send card), "Ver tarjeta", "Más tarde". The next send reaches the corrected address.
- Cases: with and without the PDF name; routed once; bounce then correct then send leaves one mail; a bounce of an older version or
  of a cancelled quote changes no state.
- Only a current version still in "Borrador" counts: set `sent_at`, no `sent_by`, `valid_until` from that day
  (R-Q34), "Enviada" and locked. A later forward with the same PDF changes nothing. Case.

- Before sales registers its mail handler (found in review, 2026-12-08): a bounce is trusted on its `From` header,
  with received Spam and Trash ignored. Check a real Gmail report's `Authentication-Results` and require them.
- The same change adds R-Q24's routing: a message with no registered thread is recorded as seen and never read again.

Test: `uv run pytest -q tests/integration/test_sales_mail_events.py`

## Step 15: the card and the lists `[inline: screens, user-facing]`

Files: `src/invoicebot/modules/sales/screens_card.py`, `handler.py`, `tests/integration/test_sales_card.py`.

- VE-051 with the rows that fit its state (R-Q48); VE-052 own, or all for the admin, newest first, VE-520 and
  VE-521, the creator for the admin; 10 rows with "Más" (R-Q19). "Ver hilo" answers VE-016, "Ver PDF" VE-043.
- A card is opened by a `ven_` button id (used by "Ver pendientes" and, later, Por pagar), with the rights check.
- Cases: the rows per state; paging; a button for another's quotation refused; row titles within 20 characters.

Test: `uv run pytest -q tests/integration/test_sales_card.py`

## Step 16: "Nueva versión" and "Copiar para otro" `[inline: version history, judgment]`

Files: `src/invoicebot/modules/sales/versions.py`, `handler.py`, `tests/integration/test_sales_versions.py`, `records.py`, `specs/erp/mvp2b/spec.md`.

- "Nueva versión": version n+1 with the lines, terms and file copied, same number and thread, state "Borrador",
  VE-049; a sent version and its PDF are never changed (R-Q36).
- "Copiar para otro": pick a customer, new number, folder, file and draft, from any version. Prices are kept only
  when the currency is the same.
- Cases: history kept; a double press makes one version; copy to another currency; payments stay on the quote.
- `pay_state` is recomputed whenever the current total changes (except "Cerrada con nota"). Case: paid, new version
  with a higher total → partial, back in Por cobrar.
- Record the price rule of "Copiar para otro" in §6 as "copied prices".

Test: `uv run pytest -q tests/integration/test_sales_versions.py`

## Step 17: both channels and the docs `[inline: owner rule, no worker]`

Files: `tests/integration/test_sales_quote_flow.py`, `docs/architecture.md`, `docs/runbook.md`.

- One flow on Telegram and one on WhatsApp payloads: home → customer → lines → prices → terms → send → card → new
  version. Diagram of the quotation's states and send. Runbook: the template, its named ranges and tab.
- Finish: `py-code-reviewer` and, for mail and file input, `py-security-auditor`.

Test: `uv run pytest -q tests/integration/test_sales_quote_flow.py`
