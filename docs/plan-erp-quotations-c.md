# Plan: ERP purchases, part 1: asking and ordering (E5c `erp-purchases`)

Spec: `specs/erp/mvp2b/spec.md`, R-Q51 to R-Q63, R-Q66, R-Q74, R-Q76 to R-Q78 and the cost of R-Q26, with §3, §4
(`purchases_`), §5 "Compras" and E-D130, E-D146 to E-D148, E-D155, E-D160, E-D161. Payments that open the expense,
refunds, the supplier invoice, Por pagar, cancelling and the summary lines are `docs/plan-erp-quotations-c-2.md`.
Lane `quotations`.

## Preconditions

Check all of these before Step 1. If one does not hold, stop and say which.

| Needed          | What this plan uses from it                                                                                         |
| --------------- | ------------------------------------------------------------------------------------------------------------------- |
| E5a built       | number series, storage additions, notices, summary source, company mail and its hooks, `set_quote_email`, cash      |
| E5b built       | both `docs/plan-erp-quotations-b*.md` finished and merged: module `sales`, the typed-line parser, "the IGV setting" |
| Admin A4 merged | the list setting (pairs of catalog products), for `purchases.assembly` in part 2                                    |

Not needed to build, needed before `purchases` is turned on: P1 to P8 of the spec (P2: the Gastos sheet up to date;
P8: `expenses` and `bank` enabled) and part 2 finished. Until then `purchases` stays out of the host config and
`sales` shows nothing of it.

Rules for every step: never use `mk-exec`. ERP code never edits `pipeline/` or `rules/`. E5a and E5b were not built
when this plan was written: read their real names first; this plan names behaviour, not their functions. Where a
step says "if it is not there", look, and add only what is missing. Drive, Gmail and SUNAT are not called inside the
handler's transaction (`ctx.after_commit` with its own transactions, E-D063), except where a step says to do as
`expenses` does. Done also means `uv run ruff check src tests scripts migrations`,
`uv run ruff format --check src tests scripts migrations`, `uv run mypy src` and `uv run lint-imports` pass.
Integration tests need Postgres, with this lane's own `TEST_DATABASE_URL`. Every test docstring starts with its
requirement id. Public repo: only invented data (§5's names, `COT-2027-007`, `example.com`), no real ids. Every text
is a catalog id (R-Q1), every change writes an audit row (R-Q20). Screens stay within P1 and are tested on Telegram
and WhatsApp payloads (R-Q19). A new text takes the next free `CP-` id of its range and is added to §5. A new
decision takes the next free `E-D` id when its step runs (check `specs/erp/*/spec.md` on a fresh `origin/main` and
the open branches); this plan calls them by name.

**Amendment, 2026-12-08 (coordinator).** The mail work is not built: E5a steps 1 and 11 to 14, E5b steps 6, 13, 14,
17 and E5b part 2. This overrides the "E5a built" and "E5b built" rows for this run:

- Build now: steps 1, 3, 5, 6, 8 and 9 whole.
- Build now without the mail parts:
  - 2: the parser, the `{lines}` text if shared, the number prefix; no `mail_files.py` (sales has no attachment check).
  - 4: no `mail` requirement yet; add the module's line in `kernel/readers.py`.
  - 7: no `TaskContext` hand-over (only mail hooks call it).
  - 10: no "Ver correo" or "Enviar" on CP-009. A supplier with no quote e-mail gets CP-012 with "Precio a mano" only
    (from Step 11; no "Escribir correo", it leads to a send).
  - 12: no "Ver hilo", "Recordar proveedor" or "Confirmar pedido" row; "Escribir precios" is also offered on a
    "Borrador", the only state a request reaches without mail.
  - 15: typed prices with no reference ("Precio a mano"); no PDF from a mail, no `drive.py` retry.
  - 16: "Aceptar reemplazo" and "Rechazar"; no "Pedir el original".
  - 17: CP-033 with "Solo pagar" only.
  - 18: comparing (R-Q61) only; no "Pedir cambios", no later versions (R-Q62, R-Q63).
  - 19: VE-112 and the purchase cost; no `sale_changed` (R-Q66).
- Leave for later: steps 11, 13 and 14.
- `purchases` stays out of the host config. This partial set is reviewed and merged without `Plan-Done`.

## Step 1: the purchases migration `[inline: owner rule, no worker]`

Files: `migrations/versions/<next>_purchases.py`, `tests/integration/test_schema.py`, `specs/erp/mvp2b/spec.md`.

- The one migration of E5c, plain SQL, after the head when this step runs (`uv run alembic heads`):
  `purchases_requests`, `purchases_versions`, `purchases_lines`, `purchases_payments`, `purchases_credit_notes`,
  `purchases_merma`, `purchases_events` as in §4. No foreign key to another module's table (R-Q20). Money is
  `numeric`.
- Additions, written into §4 and recorded in §6 as "the purchases schema additions":
  - `purchases_requests.currency` (the supplier card's, fixed at creation: R-Q64 compares with it);
    `send_started_at` and `bounced_at` (one live send a request);
    `sent_at` (R-Q73).
  - Version 0 holds the asked lines, so `price`, `total_net`, `total_gross` and `reference` are nullable.
  - `purchases_versions.source_message_id` and `source_attachment` (where the PDF came from) and
    `expense_filed_at` (part 2 files the final PDF into the expense once).
  - `purchases_events.attachments` jsonb, as `sales_events` has.
  - `money_back` is the sum of the request's credit notes.
- Also: unique (`request_id`, `doc`) on `purchases_credit_notes`; `purchases_merma.product_id` and `assembled`
  nullable (a difference found by total has no product); the request's state codes (`draft`, `sent`, `accepted`,
  `rejected`, `cancelled`) written into §4.
- Cases: tables and columns exist; two versions with one number for a request are refused; a state, direction or
  replacement outside §4's values is refused.

Test: `uv run pytest -q tests/integration/test_schema.py tests/unit/test_migrations_single_head.py`

## Step 2: what both sides share moves to the kernel `[inline: refactor across modules, judgment]`

Files: `src/invoicebot/kernel/typed_lines.py`, `src/invoicebot/modules/sales/lines.py` (removed), its importers,
`tests/unit/test_kernel_typed_lines.py`, `specs/erp/mvp2b/spec.md`,
`tests/unit/test_sales_lines.py`,
`src/invoicebot/modules/sales/settings.py`,
`src/invoicebot/kernel/mail_files.py`,
`src/invoicebot/kernel/line_text.py`.

- `purchases` may not import `sales` (R-Q20). Move the typed-line parser (R-Q25) to the kernel, tests with it, no
  behaviour change.
- Look at what else `sales` built privately that purchases needs unchanged: the `{lines}` text with " y {n} más",
  and the check and cleaned name of a mail attachment (by content, size and number caps). Move only those, here.
- The number series prefix (`sales.number_prefix`) is also read by a request with no sale (R-Q51): declare it where
  both modules read it, the way "the IGV setting" was declared. Do not declare the IGV rate again.
- `kernel/mail_files.py` and `kernel/line_text.py` are where those two go, if they are moved at all;
  `test_sales_lines.py` moves with the parser.
- Cases: the moved tests pass unchanged; the `sales` tests pass.

Test: `uv run pytest -q tests/unit/test_kernel_typed_lines.py tests/integration/test_sales_match.py tests/integration/test_sales_replies.py`

## Step 3: what purchases asks the catalog `[inline: rights, judgment]`

Files: `src/invoicebot/modules/catalog/api.py`, `parties.py`, `tests/integration/test_catalog_api_purchases.py`,
`specs/erp/mvp2b/spec.md`.

- Read-only functions for a `compras` holder, added only where the api lacks them: a suppliers-only search (CP-005);
  a supplier's contacts (CP-202 uses the one with role Ventas); a party's visible branches, the branches of any party
  with the service "Almacenaje" or "Carga de contenedor", and one branch by id (R-Q55); a product's category name and
  the categories of the catalog purpose (`categories` needs `pick_categories`, which `compras` lacks: do not grant
  it); the suppliers with a live price in a category (CP-097).
- Amend R-Q18 and the §6 entry E5b recorded as "the catalog lookups"; add no new entry.
- Cases: each function; hidden parties, branches and products left out; refused without `compras`.

Test: `uv run pytest -q tests/integration/test_catalog_api_purchases.py`

## Step 4: the module's frame and the home screen `[inline: wiring and contracts, judgment]`

Files: `src/invoicebot/modules/purchases/__init__.py`, `module.py`, `handler.py`, `settings.py`, `texts_es.py`,
`src/invoicebot/modules/__init__.py`, `src/invoicebot/erp_seams.py`, `.importlinter`, `config/erp.example.yaml`,
`tests/unit/test_purchases_settings.py`, `tests/integration/test_purchases_home.py`.

- Area `compras`, command `compras` (CP-109), prefix `com_`, headings "Compras" and
  "Compras · {number} · {supplier}" (R-Q51). Needs `operations_folder_id` and `mail`; missing one, the module is not
  built and the log names the key.
- Settings of §3: `purchases.default_account` (an active account, else the first PEN one),
  `purchases.unanswered_hours`. `purchases.igv_pct` is "the IGV setting": read it. `purchases.assembly` is part 2's.
- Contracts (R-Q20): `purchases` imports only `kernel`, `channels.base`, `sunat.port`, `catalog.api`,
  `expenses.api`, `bank.api`, and never `sales`; of `purchases`, `sales` imports only `api`; no other module imports
  it.
- Home CP-001: CP-101 (admin: CP-102), CP-103, CP-104, CP-105, CP-106, CP-107 (`open_catalog`), CP-108. Rows whose
  screen is not built yet answer the home again.
- Cases: a missing key turns only `purchases` off; the home for a `compras` holder and for the admin; refused
  without `compras`.

Test: `uv run pytest -q tests/unit/test_purchases_settings.py tests/integration/test_purchases_home.py && uv run lint-imports`

## Step 5: the Compras texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/purchases/texts_es.py`, `tests/unit/test_purchases_texts.py`.

- Every `CP-` id of §5 with its default word for word, its kind and sample, labels marked as labels (E-D169),
  mails, summary lines and value words included.
- Cases: ids and texts equal §5's table (the test parses §5); each placeholder has a sample; every filled label is
  at most 20 characters (CP-109 excepted).

Test: `uv run pytest -q tests/unit/test_purchases_texts.py`

## Step 6: records, money and rights `[inline: money records, judgment]`

Files: `src/invoicebot/modules/purchases/records.py`, `rights.py`, `audit.py`, `money.py`,
`tests/unit/test_purchases_money.py`, `tests/integration/test_purchases_records.py`.

- Frozen dataclasses and store functions on the caller's connection, never committing: create a request with its
  version 0, lock `FOR UPDATE`, add a version with its lines, set the final one.
- A request of a sale takes the sale's number (`from_sale`); alone, the kernel series with the shared prefix, the
  folder names read by the caller before the transaction (R-Q22, R-Q51).
- Money, `Decimal`, 2 decimals half up: a line is quantity × price; the version's typed total is their sum, and the
  other of net and gross follows from the IGV setting and `includes_igv` (R-Q58, E-D161). A line with a REEMPLAZO not
  accepted is left out of both.
- Rights (R-Q77), one predicate for every screen and button: own and covered requests; the admin all; paying,
  refunds and credit notes also need `gastos`.
- Cases: both IGV directions; 4-decimal prices; a rolled-back create leaves no gap; each right and its refusal; a
  cover; audit rows.

Test: `uv run pytest -q tests/unit/test_purchases_money.py tests/integration/test_purchases_records.py`

## Step 7: the door `sales` knocks on `[inline: cross-module seam, judgment]`

Files: `src/invoicebot/kernel/context.py`, `registry.py`, `src/invoicebot/modules/purchases/api.py`,
`tests/integration/test_purchases_api.py`, `tests/integration/test_kernel_hand_over.py`, `specs/erp/mvp2b/spec.md`,
`src/invoicebot/kernel/front_door.py`,
`src/invoicebot/kernel/daily.py`,
`src/invoicebot/kernel/mail_send.py`,
`src/invoicebot/kernel/mail_watch.py`.

- `ModuleContext.set_focus`, replies and audit belong to the module that got the message, so `sales` cannot open a
  `purchases` focus (R-Q52). Add one kernel way to get the same person's context as another registered module, with
  its heading, texts and focus. If E5a or E5b already built one, use it. Record it in §6 as "the hand-over".
- `purchases.api` (R-Q78), nothing else exported: `start_request`, `costs(number)`, `sale_changed`,
  `requests_of(number)`, `cancel(request)`, `open_request(id)`. Build here `costs`, `requests_of` and `open_request`; `start_request` comes with Step 8, the other two with Step 19 and part 2.
- `costs` returns, per product, the final version's price without IGV in the purchase unit, with currency and date,
  from requests "Aceptada" and not cancelled, the newest confirmation winning. It asks no `compras` right: a seller
  sees the cost inside their own quotation (R-Q49), and `sales` checks that.
- The front door stores `ctx.focus` again after a handler returns, so the hand-over must also drop or replace the
  caller's focus, or the `sales` step overwrites the `purchases` one.
- The hand-over has a second form for a `TaskContext` (mail hooks), so a notice goes out under "Compras".
- `costs` is keyed on `asked_product_id`: an accepted REEMPLAZO still gives the sale's product its cost.
- Cases: with two test modules, a press through the front door that hands over leaves the stored focus on the second one; a replaced line's cost; costs of none, one and two requests; a draft or cancelled one gives nothing; the hand-over replies under
  "Compras" and audits as `purchases`.

Test: `uv run pytest -q tests/integration/test_purchases_api.py tests/integration/test_kernel_hand_over.py`

## Step 8: choosing the supplier `[inline: screens, user-facing]`

Files: `src/invoicebot/modules/purchases/screens_supplier.py`, `suggest.py`, `handler.py`, `api.py`,
`tests/integration/test_purchases_supplier.py`, `specs/erp/mvp2b/spec.md`,
`src/invoicebot/modules/purchases/texts_es.py`,
`tests/unit/test_purchases_texts.py`.

- Lines from the sale become purchase units: quantity × the product's factor (R-Q52). `purchases` itself leaves out
  products already in a live request of that number, and lines with no product. Nothing left to ask: a new text.
- Usual supplier (R-Q53): the last confirmed purchase holding any of these products, else the newest
  `latest_prices`. CP-002 ("Añadir otro", "Otro proveedor"), CP-003, CP-004 (CP-513), CP-005. A request takes the
  lines its supplier sells (`suppliers_for_product`); a supplier picked by search that sells none takes all: record
  in §6 as "an unknown supplier's lines".
- "Añadir otro" queues suppliers in the focus; each gets its own request, one after the other (R-Q54).
- Build `api.start_request` here; it checks `compras` itself (Step 6's predicate), whatever button `sales` showed.
- Cases: each branch; without `compras` refused; more than 9
  suppliers paged; a hidden supplier never offered.

Test: `uv run pytest -q tests/integration/test_purchases_supplier.py`

## Step 9: a request with no sale `[inline: screens, user-facing]`

Files: `src/invoicebot/modules/purchases/screens_new.py`, `handler.py`, `tests/integration/test_purchases_new.py`,
`src/invoicebot/modules/purchases/texts_es.py`,
`tests/unit/test_purchases_texts.py`,
`specs/erp/mvp2b/spec.md`.

- "Por producto" (CP-094, then CP-095), "Por categoría" (CP-096, CP-097, CP-095), "Cotización anterior" (CP-098:
  copies a past request's lines and supplier) (R-Q51). Lines through the kernel parser and the catalog matcher E5b
  exposed; quantities are in the purchase unit.
- Unread or unknown lines: reuse §5's wording as E5b does for sales only if `compras` has its own text for it; else
  add one (§5 has none).
- Cases: each of the three ways; several candidates; unknown product; only own or covered past requests offered.

Test: `uv run pytest -q tests/integration/test_purchases_new.py`

## Step 10: place, date and the request ready to send `[inline: screens, user-facing]`

Files: `src/invoicebot/modules/purchases/screens_place.py`, `drive.py`, `handler.py`,
`tests/integration/test_purchases_place.py`,
`src/invoicebot/modules/purchases/texts_es.py`,
`tests/unit/test_purchases_texts.py`,
`specs/erp/mvp2b/spec.md`.

- CP-006: the supplier's last used place first, then its branches and the storage or loading branches, "Otra sede"
  (R-Q55); CP-007, CP-008 (`dd/mm`, the next such date in the owner's zone). The request is saved as "Borrador" with
  its number, then CP-009 with "Ver correo" (CP-010) and "Enviar".
- Folder: the sale's; else `<number>_<supplier short>/` in the operations folder, name cleaned, made after commit and
  reused if there. The folder names for the number are read before the transaction; unreadable: no record, a new
  try-again text.
- Cases: a sale with drinks and boxes makes two requests over two presses (E-D146); no place on record; a past date means next year; 29/02; double press makes one request; Drive down.

Test: `uv run pytest -q tests/integration/test_purchases_place.py`

## Step 11: the request mail `[inline: outbound mail, never send twice]`

Files: `src/invoicebot/modules/purchases/mails.py`, `send.py`, `module.py`, `handler.py`,
`tests/integration/test_purchases_send.py`,
`src/invoicebot/modules/purchases/texts_es.py`,
`tests/unit/test_purchases_texts.py`,
`specs/erp/mvp2b/spec.md`.

- One function builds every purchase mail: subject CP-201, body CP-202 with the CP-203 table, signature CP-213,
  contact of role Ventas or "Hola,". The table's cells and every typed value are HTML-escaped (R-Q56).
- One function sends any of them through the kernel send, new thread or reply in the request's thread, stamping
  `send_started_at` under the request's lock; a second tap while one is live sends nothing.
- The kernel `record` of a send is `<request id>:<kind>`, so a late `sent`, failure or bounce is known by its own
  mail; a thread's record gives the request by its id part. If the kernel hands a hook the thread's record instead
  of the send's, stop and say so.
- As sales does: the send job runs under one `asyncio.timeout`, goes on only while its stamp is current, and a stamp
  is stale only well after that, so a job that died never blocks the request.
- `sent` hook: by the record's kind; the request mail makes it "Enviada" with `sent_at`, CP-011, and `quote_sent`
  (CP-086) to the admin when another sent. Every other tap mail answers CP-064. `failed`: state unchanged and the
  person told (a new text).
- No quote e-mail: CP-012, "Escribir correo" (CP-013, CP-014, `set_quote_email`), "Precio a mano".
- Cases: a crash after the stamp, then a later tap sends once; the mail's subject, body and recipients; markup in a product name stays text; two presses one mail; refused
  by Gmail; no address then one added; creator in copy.

Test: `uv run pytest -q tests/integration/test_purchases_send.py`

## Step 12: the card and the lists `[inline: screens, user-facing]`

Files: `src/invoicebot/modules/purchases/screens_card.py`, `handler.py`, `tests/integration/test_purchases_card.py`,
`src/invoicebot/modules/purchases/texts_es.py`,
`tests/unit/test_purchases_texts.py`,
`specs/erp/mvp2b/spec.md`.

- CP-093 with the rows that fit its state (R-Q74); "Mis compras" CP-089, the admin CP-090, newest first, CP-503,
  10 rows with "Más". "Ver hilo" answers with the thread's link (a new text); "Ver gasto" is `expenses.api.open_expense`.
- A card opens by a `com_` button id (`open_request`), with the rights check. Rows whose screen part 2 builds answer
  the card again.
- Cases: the rows per state and per right; paging; another's request refused; titles within 20 characters.

Test: `uv run pytest -q tests/integration/test_purchases_card.py`

## Step 13: bounces `[inline: never send twice, judgment]`

Files: `src/invoicebot/modules/purchases/mail_events.py`, `module.py`, `handler.py`,
`tests/integration/test_purchases_bounce.py`, `specs/erp/mvp2b/spec.md`,
`src/invoicebot/modules/purchases/texts_es.py`,
`tests/unit/test_purchases_texts.py`.

- A bounce of the request mail (R-Q76): back to "Borrador", `bounced_at`, a `bounce` event;
  CP-085 (CP-519, CP-520) to the sender and the creator, once each, with CP-155 (CP-013, `set_quote_email`, the send
  step), CP-156, CP-131.
- A bounce of any later mail changes no state and tells the same people with a new text, since CP-085 says
  "Borrador": record in §6 as "other bounces".
- The bounced mail's kind comes from its own record, so a request mail that bounces after a later reminder still
  puts the request back.
- Cases: bounce, correct, send leaves one mail; routed once; a bounce of a cancelled request changes nothing.

Test: `uv run pytest -q tests/integration/test_purchases_bounce.py`

## Step 14: the supplier's reply `[inline: untrusted input, judgment]`

Files: `src/invoicebot/modules/purchases/replies.py`, `mail_events.py`, `handler.py`, `module.py`,
`tests/integration/test_purchases_replies.py`,
`src/invoicebot/modules/purchases/texts_es.py`,
`tests/unit/test_purchases_texts.py`,
`specs/erp/mvp2b/spec.md`.

- R-Q57: a `reply` event with the attachments' ids and cleaned names, in the hook's transaction; a `reply` notice
  to the creator and the admin. PDF: CP-019, "Escribir precios", "No es cotización"; after an order "Es la factura",
  "Escribir precios", "Otra cosa". Text only or another file: CP-020, "Esperar" (CP-032), "Escribir precios",
  "Ver correo". "No es cotización" and "Otra cosa": CP-031.
- An XML is offered as the invoice only when part 2 can read it: here it counts as another file. Part 2 Step 8 adds
  the XML branch and "Es la factura".
- Attachments are read by content, capped in size and number, after the commit; the snippet is cut so the text fits
  1024 characters. The bot never decides that a PDF is a quotation (E-D147).
- CP-019 or CP-020 is chosen in the hook from the declared type; each PDF gets its own CP-019, its attachment id in
  the buttons. A file whose content is not what it declared is refused when read, with a new text.
- Cases: each shape; two people answering; a zip ignored; a name with `/` and `..`; a reply to a cancelled request
  has no buttons.

Test: `uv run pytest -q tests/integration/test_purchases_replies.py`

## Step 15: typing the supplier's prices `[inline: money records, screens]`

Files: `src/invoicebot/modules/purchases/screens_prices.py`, `versions.py`, `drive.py`, `handler.py`,
`tests/integration/test_purchases_prices.py`.

- R-Q58: CP-015 every time; CP-016 per line in the request's currency; CP-024, CP-025. Saving makes version n+1,
  `reference` the PDF's name without extension (none for "Precio a mano"), every price to the catalog with
  `add_price` (`quotation` with the reference, or `typed`, with `includes_igv`), in one transaction. CP-026, or
  CP-017 / CP-018 by hand.
- After commit: the PDF, read from the mail again (capped), saved as
  `1_Cotizacion/Proveedores/<number>_compra_<Supplier-short>_<reference>.pdf`, ` (2)`, ` (3)` when taken; `file_id`
  stored; a failure is retried from `module.py` and tells the person.
- Cases: with and without IGV; bad price asked again; validity; a name taken; leave halfway and no version;
  Drive down then up saves one file.

Test: `uv run pytest -q tests/integration/test_purchases_prices.py`

## Step 16: REEMPLAZO `[inline: money state, judgment]`

Files: `src/invoicebot/modules/purchases/replace.py`, `screens_prices.py`, `handler.py`,
`tests/integration/test_purchases_replace.py`.

- Typing `otro` (E-D148): CP-022, the product by the matcher, its price; the line is `pending`, out of the total
  (R-Q59). CP-027 with "Aceptar reemplazo" (CP-029: the offered product takes the line, totals recomputed),
  "Rechazar" (CP-030), "Pedir el original" (CP-028, mail CP-208 on that tap).
- Cases: each answer; two REEMPLAZO lines one after the other; a second press; totals before and after.

Test: `uv run pytest -q tests/integration/test_purchases_replace.py`

## Step 17: ordering `[inline: money state, outbound mail]`

Files: `src/invoicebot/modules/purchases/order.py`, `handler.py`, `tests/integration/test_purchases_order.py`.

- R-Q60: one supplier with prices: CP-033, "Confirmar pedido" (mail CP-204), "Ver correo", "Solo pagar" (no mail).
  Either way "Aceptada", the version final, `confirmed_at`; CP-034, CP-035 or CP-036 ("Pagar", "Más tarde");
  `to_pay` (CP-037) to the admins, never to who confirmed. "Pagar" shows the card until part 2 Step 3.
- Supplier with no bank account on its card: the creator CP-057, the admins CP-058, nothing blocked (R-Q77).
- A failed or bounced order mail leaves it "Aceptada".
- Cases: both buttons; the admin confirming gets no `to_pay`; double press; an offer with a pending REEMPLAZO still
  asks first; `costs` now returns it.

Test: `uv run pytest -q tests/integration/test_purchases_order.py`

## Step 18: comparing, asking changes and new versions `[inline: money state, screens]`

Files: `src/invoicebot/modules/purchases/compare.py`, `changes.py`, `handler.py`,
`tests/integration/test_purchases_compare.py`, `tests/integration/test_purchases_changes.py`.

- R-Q61, only with two or more suppliers asked for the same number and products: once a second has prices, CP-038
  (CP-512, CP-509 to CP-511) by total without IGV; an incomplete offer is never "la menor"; choosing one runs
  Step 17 and the others become "Rechazada" with no mail. "Pedir cambios": CP-041.
- R-Q62: CP-039, CP-040, "Enviar" (CP-206), "Ver correo". The typed line is capped.
- R-Q63: prices typed on a later PDF make n+1; CP-042 against the final one, "Es la final" (CP-043, CP-044),
  "Pedir otro cambio", "Rechazar" (CP-045). New final gross below what was paid: CP-046 with "Llegó devolución",
  "Nota de crédito", "Más tarde" (the first two answer with the card until part 2).
- Cases: ties and incomplete offers; two currencies are compared in soles only with the rate of each date, else shown
  with no "la menor": record in §6 as "comparing two currencies"; a choice made twice; each answer of CP-042.

Test: `uv run pytest -q tests/integration/test_purchases_compare.py tests/integration/test_purchases_changes.py`

## Step 19: the sale asks for its goods `[inline: edits another module, judgment]`

Files: `src/invoicebot/modules/sales/` (`screens_lines.py`, `screens_send.py`, `pricing.py`, `send.py`,
`mail_events.py`, `texts_es.py`), `src/invoicebot/modules/purchases/api.py`, `changes.py`,
`tests/unit/test_sales_texts.py`, `tests/integration/test_sales_purchases.py`,
`specs/erp/mvp2b/spec.md`.

- "Pedir a proveedor" (VE-112) on VE-007 and VE-027 calls `start_request`, shown only to a `compras` holder when
  `purchases` is on (R-Q25, R-Q29, R-Q52). Add VE-112 and drop it from the texts test's exclusion.
- Cost (R-Q26): `costs` first, times the factor, a USD price at its date's rate; else the catalog price as built.
- When version 2 or later is sent, from the bot or from Gmail, `sales` calls `sale_changed`; quantities differing
  from a confirmed purchase send its creator CP-047 with "Pedir cambio" (CP-048, mail CP-207 on "Enviar") and
  "Más tarde" (R-Q66). Nothing is sent by itself.
- With `purchases` off, `sales` behaves exactly as before.
- `sale_changed` compares by `asked_product_id`, with the sale's quantities times the product's factor (R-Q52).
- R-Q78 also names the sale card for `requests_of`, but VE-051 has no place for it: drop "and the sale card" from R-Q78, record it in §6 as "no purchases on the sale card" and name it in the PR body.
- Cases: a `ven_` press on VE-112 through the front door leaves the stored focus on `purchases`; a factor of 12 and a replaced line report no change; CP-047 from a version sent in Gmail is headed "Compras"; each of the three; a seller without `compras` sees no button but gets the purchase cost; same quantities
  send nothing; a removed and an added product; the module off.

Test: `uv run pytest -q tests/unit/test_sales_texts.py tests/integration/test_sales_purchases.py tests/integration/test_sales_prices.py && uv run lint-imports`

## Finish

- `py-code-reviewer` and, for mail and file input, `py-security-auditor` on the whole diff. Say in the PR body that
  `purchases` is off until part 2 is finished.
