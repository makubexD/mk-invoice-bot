# Platform map

One living page for the whole picture: what the bot does, which flows exist, how the ERP modules sit on top, and
where the code does not yet match. Facts are read from the code and cited by file. Any change to a flow, module or
sink updates this page (`tests/unit/test_docs.py` fails when one is missing).

## 1. The idea

The owner drops an invoice (photo or file) into Telegram or WhatsApp. The bot reads it, and the **buyer on the
invoice** (RUC, or DNI for a boleta) decides the flow. Each flow knows what files it needs, where it stores the
result and what it tells the sender. Routing is pure: `src/invoicebot/routing/router.py` takes the first rule in
`routing.rules` whose `when` keys all match the reading (`num_doc_adq`, `tipo_doc_adq`, `ruc_emisor`, `tipo`). No match is BR-R03 (ask) or
BR-R07 (reject), per `routing.unmatched`. A flow the sender's profile does not list is BR-R05; a document type the
flow does not accept is BR-R08.

**Wrong document or buyer (D246).** A document we issued ourselves is refused (BR-E12). A receipt made out to another
company is not filed and offers no flow, only [Corregir cliente] and [Cancelar] (BR-R11). A buyer or a tipo that was
only inferred is asked about before anything is refused on it (BR-R04, BR-R12). If the stored XML names another buyer,
delivery asks first (BR-F30).

**An unknown QR link (D254).** After SUNAT code 1, `qr_link` opens the link in the sandboxed browser, as read and then
with one value written another way (6 tries), downloads the files the page lists and keeps the ones that match. What
worked is saved per issuer and approved by itself at its first receipt when the bot writes the link whole, else after
two (D256), and from then on serves that issuer's receipts with or without a QR. The admins are told every time and
the owner can reject it (BR-S12). An approved link and a veto are also kept as a file in the ops repo,
`learned_links/<ruc>.json` (D255, R-5.11): the bot only opens an issue, at that approval or veto, the ops repo's
workflow (`deploy/ops-repo/`) writes the file, and only `invoicebot learned-links-load` reads it back, to rebuild the
links after a lost database. `qr_link` stands aside only for an issuer whose store card names an `active` portal or
`manual`; a card on a `todo` or `broken` portal leaves the issuer to it. A receipt fetched by its issuer's approved
link closes that issuer's `PORTAL_MISSING` gap and its issue (D257).

**A taught link probes a filed receipt when none waits (D273).** `probe_invoice` picks the newest waiting receipt, else the
issuer's newest `DONE` or `BATCHED` one; on a filed receipt the probe is a look only (no file, no state move, no message
to its sender, and an entry learned only for an approved link), so a store whose receipts were all saved can still be flagged person-only.

**A store page only a person can use (D270).** An approved taught link whose probe of the same version ended in
reCAPTCHA, hCaptcha or a refused `http` hop (`probe_protocol.person_only`; the guard's reason is in `report_json`) is
_person-only_. Its BR-F07 and BR-F13 bullet says so (BR-F04's text) instead of "todavía no sé consultarlo"; BR-F13, with
the link button, also asks for the PDF. BR-F22 has a variant that names the reason and asks for the PDF when the flow
takes a PDF upload, and goes only to the profile that proposed the link, or to anyone once the link is approved. The
store's `PORTAL_MISSING` gap and issue close at the approval or the probe's end, and later receipts raise none.

**Perunio on the sender's choice (BR-F32, D261).** In flow B, when a digital PDF is in hand and the XML is not found, BR-F07 offers [🔎 Probar con Perunio] after SUNAT code 1; a press runs one new round with Perunio alone, asking for the XML only. After a Perunio try that ended `missing_docs` (maybe charged, R-S5), flow A's first notice (BR-F13) and BR-F07 add the retry line and the button too (with SUNAT code 1; a later `not_found` or `timeout` does not hide the try, and the button survives [📎 Te envío el PDF]), the press works while the receipt is still `FETCHING_DOCS` (the round that runs Perunio alone ends the mailbox looks of the old round, and the reply says so), and rounds started by /reprocesar, [🔄 Reintentar] or an edit leave Perunio out. A press belongs to the round it starts: any later round (a retry, [📎 Te envío el PDF], an edit, a taught portal's retry) ends the sender's choice first and runs the flow as configured, so a call that ended in a timeout leaves no press behind that could pay without a new one (the same press then works again). A press or an edit that is still committing makes a running fetch job write nothing, and a paid call whose job was superseded still records its `missing_docs` once it returns (a round that starts while the call is still running can reach Perunio, noted in security-notes). Every edit that routes again ends the sender's choice, and so does every later round (a retry, [📎 Te envío el PDF], a taught portal's retry, a round with nothing to fetch). A chosen round's choice is spent when its call ends `missing_docs`. A Perunio call that ended `missing_docs` or `ok` but whose result is not stored (its job was superseded, the invoice moved on, or its commit failed) is recorded as an unconfirmed `missing_docs` try, so only a press pays again; when a newer round began meanwhile, the try is dated before that round and its own press still pays its call (two presses, two calls). A file the free fetchers found while a press landed, with the reading unchanged, is kept and filed and the press's job then exits on the state: no paid call, but the reply "Pido … a Perunio" has already gone and Perunio never runs (accepted). Flow B's `fetchers` never list it.

**A QR link not followed (BR-F31).** When nothing followed the link (`qr_url` blocked it and `qr_link` did not run or
found nothing), the admins get the link as plain text, to tap or copy, with no preview asked for (D253). The sender's
messages do not change.

**Trusted buyers (D248, D277).** A QR that names exactly our own RUC, our own RUC read by OCR when the QR names the
issuer, and the owner's DNI on a boleta, route with no question.

## 2. Flows

The docs call them by name (RK EXPORT, CIGNIUM); the config uses the flow key. Only the key exists in code.

| Flow (doc name) | Config key        | Serves                                      | Required files                                                                        | Stores                                                                                                   | Switch    |
| --------------- | ----------------- | ------------------------------------------- | ------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- | --------- |
| A, RK EXPORT    | `personal_google` | owner's company invoices (tipos 01, 03)     | `required_docs: [pdf]`; a fetched XML is not kept (D242); manual uploads `[pdf, xml]` | Google Drive folder and a Sheets row (`google_drive`, `google_sheets` sinks)                             | see below |
| B, CIGNIUM      | `work_microsoft`  | employer reimbursements (facturas)          | `required_docs: [xml, pdf]`                                                           | OneDrive folder, filled Excel template, mail to HR (`onedrive_folder`, `excel_template`, `mailer` sinks) | see below |
| C               | `personal_dni`    | boletas issued to the owner's DNI (tipo 03) | none (`fetchers: []`, `required_docs: []`)                                            | one Google Sheets row only (`google_sheets` sink, `account: owner`)                                      | see below |

**XML (D242, owner 2026-12-22).** Only flow B (the employer's reimbursements) needs an XML. Elsewhere it is never
needed or asked for. What each way in does with one today:

| Way in                      | You give it                       | XML                                                                                                | Result                  |
| --------------------------- | --------------------------------- | -------------------------------------------------------------------------------------------------- | ----------------------- |
| Flow A capture              | photo, PDF                        | not asked; a fetched one is not kept but may confirm the reading (BR-F16), an uploaded one is kept | Drive folder, Sheet row |
| Flow B capture              | photo, PDF                        | required: fetched, else asked for                                                                  | OneDrive, Excel, mail   |
| Flow C, people's receipts   | photo, PDF                        | never                                                                                              | Sheet row or expense    |
| Expenses: new or proof      | photo, PDF                        | refused                                                                                            | Drive folder, book row  |
| Expenses: attach invoice    | PDF, photo, XML                   | optional                                                                                           | filed on the expense    |
| Expenses: batch mail filing | mail attachments                  | optional: a PDF with no XML is read and filed                                                      | Drive, book             |
| Bank statements, tax        | PDF, zip (tax image)              | never                                                                                              | Drive                   |
| Purchases, sales attach     | PDF, XML (image too in purchases) | optional                                                                                           | request or sale folder  |
| Exports                     | PDF, image, XML                   | issuing creates it                                                                                 | filed on the operation  |
| Catalog first load          | Drive, mail                       | a source, as spreadsheets are                                                                      | catalog rows            |

**Owner rules (D243, 2026-12-23).** What the owner expects, so it is not asked again. "Not built" means the code does
not do it yet.

```
Flow B:  photo -> read -> SUNAT: does it exist? -> get PDF + XML -> store -> mail -> summary
                                                   (portal, mailbox, Perunio)
         reading or download fails -> the sender sends PDF + XML (flow B only)

Bank:    new statement -> compare with the sheet
         missing line        -> add
         already typed       -> skip, never twice
         doubt or difference -> flag in chat, wait for the owner; never delete or overwrite
         clean run           -> summary of the changes
```

| Rule                                                                             | State                              |
| -------------------------------------------------------------------------------- | ---------------------------------- |
| Providers send no XML; outside flow B it is never asked for                      | built (D242), except purchases     |
| Purchases file the PDF alone and compare only the total                          | not built                          |
| Every receipt issued to the company is validated with SUNAT, never ours          | built for capture (D244), off      |
| SUNAT validation answers only whether a receipt exists; it returns no PDF or XML | fact: downloads stay as above      |
| The sheet mirrors the bank statement                                             | check against the code per feature |

**SUNAT existence check (R-4.4, D244).** Off until `sunat.apiperu.enabled` is set, and unused while the validez API is
on. Capture asks apiperu at validation about each receipt issued to the company, and again when one was not found. It
sends the issuer's RUC, type, series, number, issue date and total, nothing else. The plan has 100 calls a month; a
used-up quota or a refused token alerts the admins (BR-O12). Mailbox filing, purchases and ERP receipt users do not
check yet.
A receipt whose link (QR, printed address or strip) is Bizlinks' public query page is fetched free, PDF and XML, through
that page's form by `portal_registry`, with no question and before Perunio; the issuer is then remembered as a Bizlinks
store (D267).
The paid `perunio` fetcher runs from the fetch chain only after SUNAT answers code 1 for the receipt, so with the
check off it never runs from the chain; the fetch by typed key does not check (D250). For an issuer with no portal and no taught link it runs right after
`portal_registry`, and the store's gap opens at once and stays open (D259); any other receipt asks it after the
mailbox's first look, before the mailbox's long wait (D260).
A flow's `email_inbox` may name more mailboxes under `also`: they are searched together, one that is down does not
stop the others, and the admins are told which account needs a sign-in (D278).
SUNAT code 0 keeps the invoice in `VALIDATING` with no download (BR-V01, D260); a re-check that answers code 1 or 3 starts
the fetch chain. When the last re-check still finds no receipt, the fields read only doubtfully from the print are
flagged, the admins are told to review it (BR-V01, D246) and the invoice goes to `MANUAL_REQUIRED` (BR-V07), where
[Reintentar] asks SUNAT again.

**Decision flow.** Every yes and no of a company receipt, from the photo to the expense, is drawn in
`docs/architecture.md` ("Decision flow of a company receipt"), with the owner's expected order (2026-12-28: read,
SUNAT check, known store link or the invoice's link, the teach question, Perunio last) and where the code differs:
Perunio is in the live flow A chain since 2026-12-28 (an unknown store asks it right after the portal lookup and opens
its gap at once, D259), and a receipt SUNAT confirmed with no PDF anywhere reaches Gastos with its photo (D260).

**A sent PDF (D261).** A PDF that has a text layer (page 1, `extraction.pdf_min_text_chars` characters or more,
R-2.15) is read from its text with no OCR and marked as the digital document; a scan is OCR'd and still searched for.
The SUNAT check runs as for a photo (D243). In flow A a digital PDF is the whole document, so the chain is skipped
(`pipeline/fetch.py`, `pipeline/flow_docs.py`); in flow B it counts as the PDF, so the chain looks only for the XML
and BR-F07 names only what is missing. Flow B has no "Perunio or send it" choice yet. The pictures are in
`docs/architecture.md` ("A sent PDF").

**Early filing (R-5.9, D251).** In a flow with `deliver_without_docs` on (ships `false`), a receipt SUNAT answers with
code 1 is filed before its PDF: the job step `file_pending`, queued before `fetch`, uploads the photos to Drive and
writes the Sheet row with `PDF pendiente`. The invoice keeps its state, and delivery later updates the same row by
`Clave`. When that row stops matching a live invoice (cancel, or a changed key or sheet), the admins are told to check
it (BR-D30); the bot does not delete it. When the row still matches but SUNAT no longer answers code 1 after
an edit, the admins are told to check it (BR-D31).

**Kept cases (R-2.16, D245).** Every downloaded photo of every flow and user is copied to
`<data_dir>/learning/<invoice id>/`, and the extract step adds a record of the reading. Delivery and housekeeping
leave them; `invoice forget --purge` and a data reset remove them. They never leave the host. The same two
commands remove Gastos's copy of a captured receipt's PDF (`<data_dir>/expenses/captured/<invoice id>.pdf`, R-G61);
the rows of `expenses_captured` are left, and so are the vendors remembered in `expenses_captured_dropped`
(R-G68).

**Switches.** There is no per-flow enable flag. A flow is live when it is under `flows:` in `config/example.yaml`
(shape in `src/invoicebot/config/models.py`, `flows.<name>`), a rule in `routing.rules` points at it, and the
sender's `profiles.<p>.flows` lists it. Which files a flow needs is the per-flow key `required_docs`. The owner's
/admin docs choice is stored as a `k_settings` row `capture/docs/<flow>` and at runtime replaces the file's
`required_docs` (`kernel/capture_docs.py` `effective_flow`); when a choice is stored, editing `required_docs` in
config has no effect. Only flows with fetchers (`capture_flows`) get the choice; flow C has none. Vision fallback
is opt-in per flow.

**Buyer identities and rules** (`config/example.yaml`): `owner.ruc`, `owner.dni`, `work.ruc`; BR-R01 owner RUC to
`personal_google`, BR-R02 work RUC to `work_microsoft`, BR-R10 owner DNI with tipo 1 to `personal_dni`.

**Delivery code.** Flows A and C: `pipeline/deliver_google.py`; flow B: `pipeline/deliver.py`; dispatch by the flow's first
sink kind in `pipeline/deliver_dispatch.py`, registered in `app.py` (`_deliver_registry`, `_deliverers_by_flow`).

### Flow C and a different Google account

The owner wants flow C on a Google account other than the company one. What the code does today: each Google sink
names an `account`, and `google.accounts` maps an account name to an email. `app.py` (`_google_tokens`) builds one
token set per account and `auth/providers.py` (`google_scopes_for`) derives each account's scopes from the sinks that
name it. So a second account for flow C needs no code change, only these steps in order: add the account under
`google.accounts`; set the flow C sink's `account:` to it; sign it in (`invoicebot auth-google --account <account>`); run
`invoicebot google-setup --flow personal_dni` so that account creates its own sheet (flow C's sink has `existing: false`,
so the account only gets the `drive.file` scope and cannot see a sheet the `owner` account created); put the printed
`spreadsheet_id` in the config.

What is missing: all accounts share one OAuth client and one secret store (`google_client_secret`,
`auth/google_oauth.py:oauth_clients`) and one age identity for the tokens. If the second account belongs to someone
else, that person still signs in through the same client (the chat sign-in, R-K42). See the gaps below.

### Bare PDF with receipts waiting (D262)

A PDF with no quote, while receipts wait in `MANUAL_REQUIRED`, is queued as a new invoice flagged `bare_pdf`
(`pipeline/intake.py`). After extract the route step reads its natural key: a waiting receipt holding it takes the
PDF as its file (`pipeline/bare_pdf.py`, an `attach_upload` job) and the copy is cancelled; another key routes as
a new receipt; an unreadable key keeps D102 (one waiting takes it, several get BR-D14).
BR-D14 carries one button per waiting receipt and "Es otro comprobante" (`pipeline/upload_choice.py`, D263): a tap
links the upload to that receipt or starts a new one from the PDF.

A lone **digital** PDF whose key a receipt still fetching (`FETCHING_DOCS`, `WAITING_CAPTCHA`) holds is that receipt's
file too (D269): the person downloaded it from the store's page and dropped it with no button. Route folds it
(`bare_pdf.take_digital_pdf`), `attach_upload` stores it and, when nothing else is missing, delivers the receipt
(`pipeline/fetch_exit.py`, shared with "📎 Te envío el PDF"); with the XML still missing the receipt keeps fetching for
it. A scan saved as PDF stays BR-E04.

D271 completes it: a PDF with an unreadable key counts fetching receipts as BR-D14 candidates (one candidate takes it),
and a lone PDF quoting a fetching receipt's notice goes to that receipt, scan or not (`bare_pdf.hand_pdf_to_fetching`).

### D. Adding a flow

1. Add `flows.<name>` (`label`, `accepted_tipos`, `fetchers`, `required_docs`, `deliver_without_docs` (required, no
   default), `manual_uploads`, optional `chat_documents` and `reimbursement`, `sinks`, and `email_inbox` when
   `fetchers` contains `email_inbox`).
2. Add a rule under `routing.rules`; its id needs a message in `MESSAGES` in `src/invoicebot/rules/messages_es.py`
   (the only placeholder name is `flow`, e.g. `{flow.label}`), an entry in `RULES` in
   `src/invoicebot/rules/catalog.py` (`tests/unit/test_rules_parity.py` enforces it) and a row in
   `specs/06-business-rules.md`.
3. Add the flow to `profiles.<p>.flows` for the senders who may use it.
4. Use the existing sink kinds (`google_drive`, `google_sheets`, `onedrive_folder`, `excel_template`, `mailer`), but
   the flow's **first** sink must be `google_drive`, `google_sheets` or `onedrive_folder`: `_deliverers_by_flow`
   registers a deliverer from the first sink only, and `excel_template` and `mailer` run only inside the OneDrive
   deliverer. A flow whose first sink has no handler is skipped, logged at INFO only, so its invoices are quietly not
   delivered. A new sink kind is code: a model in the sink union (`config/models.py`), a handler, and a line in
   `_deliver_registry` (`app.py`).
5. Tests: `tests/unit/test_routing_router.py`, `tests/unit/test_config_models.py`, `tests/unit/test_app_wiring.py`,
   `tests/integration/test_pipeline_route.py`; `tests/integration/test_flow_dni.py` is the pattern for a small flow.
6. Update this page.

## 3. The ERP layer

The ERP modules live in `src/invoicebot/kernel/` and `src/invoicebot/modules/<name>/`, behind the front door in
`api/intake_route.py`. They never edit capture's `pipeline/` or `rules/`. Every module is a package registered in
`modules.AVAILABLE` through its `build` (`src/invoicebot/modules/__init__.py`); ten of twelve modules have a public
`api.py` (exports and inbox do not).

```mermaid
flowchart TB
    channels["channels: telegram, whatsapp, console"] --> router["routing: buyer RUC or DNI picks the flow"]
    router --> flowA["flow A personal_google"]
    router --> flowB["flow B work_microsoft"]
    router --> flowC["flow C personal_dni"]
    flowA --> sinkG["sinks: google_drive, google_sheets"]
    flowB --> sinkM["sinks: onedrive_folder, excel_template, mailer"]
    flowC --> sinkC["sink: google_sheets"]
    channels --> kernel["kernel: modules, people, areas, outbox"]
    kernel --> modules["ERP modules (on top of the RK side)"]
    modules --> erpG["erp_google: ERP Google access"]
    flowA & flowB & flowC -. "delivered receipts made out to the company (read-only)" .-> modules
```

Switching a module: `enabled:` in `config/erp.yaml` (template `config/erp.example.yaml`), the owner's `switch/<name>`
setting from chat or /admin (`kernel/module_setup.py`), or the host command `invoicebot module on|off|original
<name>` (`module_switch.py`). A change applies at the next restart (the chat switch restarts the bot itself; `invoicebot module` does not); a module that would not start or that others
depend on is refused (`kernel/module_control.py`).

| Module      | Purpose                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | Flow it belongs to      | On/off                         |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------- | ------------------------------ |
| `admin`     | who the people are and which areas each holds (R-K18)                                                                                                                                                                                                                                                                                                                                                                                                                                            | cross-cutting           | `enabled:` (on in the example) |
| `bank`      | monthly bank statements (R-G29)                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | RK side (company books) | `enabled:`                     |
| `catalog`   | suppliers, customers, products, prices; first load `invoicebot catalog-load`                                                                                                                                                                                                                                                                                                                                                                                                                     | RK side                 | `enabled:`                     |
| `expenses`  | business expenses, documents, payments, the books                                                                                                                                                                                                                                                                                                                                                                                                                                                | RK side                 | `enabled:`                     |
| `exports`   | export operations from container to closed shipment, issuing through SUNAT (needs `sales`)                                                                                                                                                                                                                                                                                                                                                                                                       | RK side                 | `enabled:`                     |
| `inbox`     | company mail nobody else took (needs the `mail` section and the company mailbox; linking a mail to an expense needs `expenses`; admin only; with `modules.inbox.mail_invoices` on, a vouched mail, or a listed sender's unproven one the admin answered yes to once (R-I23), with an invoice PDF to the company goes into capture by itself after SUNAT confirms it, only when the sender is a Gastos vendor (kind vendor, admin-set address) whose RUC is the invoice's issuer, R-I14 to R-I22) | RK side                 | `enabled:`                     |
| `partner`   | guest desk for colaboradores (needs `catalog`)                                                                                                                                                                                                                                                                                                                                                                                                                                                   | RK side                 | `enabled:`                     |
| `purchases` | asking suppliers for prices and ordering (R-Q51)                                                                                                                                                                                                                                                                                                                                                                                                                                                 | RK side                 | `enabled:`                     |
| `receipts`  | where approved people's receipts are filed (R-U2; needs `expenses`)                                                                                                                                                                                                                                                                                                                                                                                                                              | RK side                 | `enabled:`                     |
| `results`   | container and month results (needs `sales`; owner only)                                                                                                                                                                                                                                                                                                                                                                                                                                          | RK side                 | `enabled:`                     |
| `sales`     | quotations to customers and what they pay                                                                                                                                                                                                                                                                                                                                                                                                                                                        | RK side                 | `enabled:`                     |
| `tax`       | tax months, export IGV refunds, the accountant's tax mail (an unverified sender is proposed to the admin first, E-D881) and the SUNAT bank-line proposal (needs `expenses`; admin only)                                                                                                                                                                                                                                                                                                          | RK side                 | `enabled:`                     |

"RK side" means the company's own books (flow A's owner). The code does not tie a module to flow A: no module imports
a flow, and `modules/admin/texts_es.py` is the only ERP module file that names `personal_google`. See the gaps.

**A vendor's refund (R-G77, E-D886).** An expense paid above its invoice gets "Llegó devolución" on its card (`screens_refund.py`: amount, account, day, proof, then `add_refund`). An unknown inflow equal to the overpaid amount of exactly one expense is proposed as that refund before the plain question (`refunds.py`, `ask_next`; the line is held in `k_line_holds` under the holder `expenses_refund`, and only that holder's answer releases it; `screens_refund_line.py` takes the yes or no). Yes links the line to the refund's one book row; no asks the plain question once.

**Unknown bank lines** (`modules/expenses/unknown.py`, `screens_unknown.py`) are asked one at a time. After **Cobro de
cliente** the unlinked plain book rows of the same account, direction and amount dated within `sale_offer_days`
(default 7) are offered (E-D824): a tap links the line to the row in the database only, **Ninguna** leaves the line
open and **Deshacer** removes the link.

**Month of an expense** (`modules/expenses/api.py` `create_expense`, `month_move.py`, E-D896). Folder and number take the month of the first payment, in every path; `invoicebot expenses-month-move` (`expenses_move.py`) previews and then moves an expense that is not in that month, and `reconcile-month-done` counts `wrong_month`. **Month numbering** (`month_renumber.py`, E-D897): `invoicebot expenses-month-renumber YYYY-MM [--retire NUMBER] [--apply]` numbers a month's live expenses from 01 with no gap (hand-made folders keep their number); cancelled and `--retire`d trial expenses take numbers from `names.RETIRED_FROM` (900) up, which `next_nn` and `number_gaps` ignore; `reconcile-month-done` also counts `number_gaps` and `outdated_names`.

**Captured company receipts** (`modules/expenses/capture_task.py`, R-G57 to R-G69). Every minute Gastos takes the
receipts capture delivered that are made out to the company. The lookup (`kernel/capture_lookup.py`) is read-only
and goes by the buyer's RUC, never by a flow name; receipts from before the task's first run are never taken. Gastos
keeps its own copy of the PDF, opens the expense, writes the book row and the order folder with the PDF, and links
the bank line that paid it. A new vendor, its category and a tip are asked first; a receipt that several bank lines
could pay gets a list, and one with no matching bank line waits and says why once; there the person may say "Pagada por el banco" (R-G76): the expense opens at once with one payment from the account they name and no bank line, the statement links its line later, and GA-723 is said once if the statements show none. A receipt SUNAT confirmed that no source gave a PDF for (`MANUAL_REQUIRED`, code 1, photo kept) is taken too:
its expense opens with the photo as the document and the invoice marked missing (GA-713), and the PDF, when the
same capture invoice later gets it, is filed on that expense (`capture_late.py`, D260). Capture's Sheet row is
unchanged; its Drive files are not copied but moved (the first point below).

- **One home for a receipt's files (D265, E-D882, `capture_rest.py`, `drive.py`).** Capture's Drive sink of the
  company's flow is set to the company's own tree: the account `invoices_a` and the month's tray,
  `Facturas/<YYYY>/<MM>/Compras - Pagos/00_Por registrar` (`config/example.yaml`). It remembers each file it
  uploads (`capture_drive_files`) and uploads it once; a file of the same name with other bytes is never taken
  for its own. At "Registrar", Gastos moves that same Drive file into the
  expense's folder under its final name, in place of uploading its own copy: the PDF as the invoice, each photo as
  `Foto_<serie-número>.jpg` (`_2`, `_3`), the XML under its own name. The same happens when the receipt joins an
  expense that waits (R-G63), when the daily search or a GA-020 pick files a captured PDF (R-G20) and when a PDF
  arrives late (D260). Only a file Gastos' own Google account uploaded is moved; when it is gone or Drive refuses,
  Gastos uploads its copy of the PDF, and a photo or XML with no copy is left out. The file keeps its Drive id, so
  capture's link to it stays good; the folder link capture stored still opens the tray.
- **What leaves the tray without an expense (E-D882, `capture_task.py`).** The task's last pass moves to
  `Facturas/<YYYY>/<MM>/Compras - Pagos/00_No es gasto`, the month of the receipt's date, the files of a receipt
  that was dropped, that Gastos already had, or whose expense got its invoice from elsewhere, and those of a
  receipt made out to another buyer, a delivered note (07, 08) or a cancelled receipt with no row in Gastos
  (`expenses_foreign_moved` remembers it). A file whose bytes the expense already
  holds goes to Drive's bin instead, the reader's photo of an expense that carries Gastos' copy of it among them;
  a dropped receipt's files are never binned. A move that fails is tried again the next minute; one Drive refuses
  is logged and left. A boleta with no buyer RUC stays in the tray. Neither `00_…` folder is ever read as an
  expense folder (`names.nn_prefix`, `names.folder_key`).

- **The currency (R-G58, `candidates.pdf_currency`).** It is capture's when capture read one. Else it is the kept
  PDF's, by either of two readings: the one that files a PDF with no XML, or, when that finds no invoice, a
  narrower one that answers only when the text holds both RUCs, the receipt's number and its total, names one
  currency (in the amount in words, a "moneda" line or the total's own symbol) and writes no other
  (`pdf_invoice.stated_currency`). With neither, the currency stays unknown and a line of any
  account may pay the receipt.
- **A line under its own question (R-G58, E-D877, `capture_open._usable`).** The receipt wins: a bank line whose
  unknown-line question is sent and unanswered is proposed to the receipt like a free line. Taking it links the
  line (`bank_api.link_line`), which closes the question: it leaves the pending list and its buttons answer as stale.
  Only a line another receipt holds still keeps a receipt waiting in silence.
- **The questions (R-G60, `screens_captured.py`).** The category question names the receipt (GA-661). A new vendor's
  short name is proposed with "Usar ese nombre"; a name the person writes is repeated back first (GA-659) and saved
  only by "Sí, guardar", and writing another name changes it.
- **The closing message (R-G60, R-G67, `capture_open.py`).** GA-617, GA-618 and GA-652 name the folder, the payment
  and the book row, and carry two links, "Abrir carpeta" and "Abrir libro", in place of written addresses
  (`TaskContext.notify_links`). The book linked is the spreadsheet the row is on.
- **The payment proof (R-G69, E-D863, `capture_proof.py`, `screens_attach.py`).** An expense opened from a capture
  and paid from a bank account expects its payment proof; one paid in cash expects none. Right after the closing
  message, and before the tip's offer, GA-664 says the proof can be sent, with the button "Enviar constancia". It
  opens no question of its own. A photo sent next, while GA-664 is the last thing told and still within the front door's focus window, is held and asked once (GA-726: "Es la constancia" or "Es otro comprobante", `proof_offer.py`, R-G54); a PDF, a photo that quotes a capture message or any file sent after another message is read as a receipt. A tap on GA-727 whose filing fails keeps the question; one that finds the proof filed or dropped says so (GA-730) and reads the photo as a receipt. A tap on the button asks for the file (GA-011) and saves it
  as `Comprobantes/Pago_<pp>.<ext>`, and GA-057 names the saved file, in one message with a button back to the card and the GA-711 line when nothing is left (as for any document filed
  with "Adjuntar" that is not the invoice, R-G13); once the proof is filed or dropped, the button answers as an old one. The proof
  is never required: the expense, its book row and its bank link are complete without it.
- **The proof from the owner's own mail reply (R-G79, E-D892, `mail_proof.py`, `screens_mail_proof.py`).** An expense
  opened from an invoice the mail scan registered (expense -> `expenses_captured` -> `inbox_invoice_reads` ->
  `inbox_mail.thread_id`) holds GA-664 back (`expenses_mail_offers`) and, in the capture task's run, looks in the thread for
  files of messages the company mailbox SENT. Each file is read with `reading.read_proof`; amount, currency and day equal to
  a payment files it as the proof (GA-752) only when it also reads as a bank voucher and the other side's earlier
  messages were read whole (`CompanyMail.every_file`); anything else is asked once (GA-753, `gas_mproof_<id>_y|n`), one
  question at a time per thread. Every decided file
  is a row of `expenses_mail_proofs` keyed by message and digest, which also keeps one file off two expenses. The chat
  offer goes out only when the thread holds nothing. The tax module's own mail proof (R-TX15) is separate.
- **The expected proof in the reminder (R-G11, R-G21).** While it is expected, the proof is a missing document of the
  expense, "constancia de pago": on its card, in "Pendientes", in the summary's count and in the daily reminder
  (GA-018). "Adjuntar", then "Constancia de pago", files it at any time; "Ya no falta" drops it. Nothing else ends
  the reminder.
- **The folder's structure (R-G10, `drive.py`).** Every expense folder, captured or typed, is made with the
  subfolder `Comprobantes`, where the payment proofs go; the invoice sits at the folder's own level. `Guias` and
  `Cotizaciones` are made at their first file.
- **The folder's name (R-G9, R-G27, `names.folder_name`).** `<NN>_<short name>`, or `<NN>_<label>_<short name>` when
  the expense's category has a label in `expenses.folder_labels` (category id to label, none by default). The name is
  fixed when the expense opens, and the book concept carries it.
- **Where a book row goes (R-G15, E-D862, `book.append_pending`).** Every row the bot writes in the book (expenses,
  fees, ITF, movements, money in) is placed by its date in column B: right above the first dated row that follows
  the last row dated on or before it. The row and its values go in one insert request
  (`GoogleSheetRows.insert_row`), and the stored numbers of the rows under it go up by one. The latest row, and a
  row with no date or dated before the whole book, is written after the last row with no insert. The mail filing
  (R-9.16) writes its rows with its own code and is not changed.

- **Several payments (R-G64, `screens_captured_pick.py`).** When more than one line fits (several of the exact
  total, or several with a tip), the receipt is told GA-636 or GA-637 once: a row for each line and "Ninguno de
  esos". The list is a waiting text: it takes no question slot and holds no line, and it is said again when the
  lines that fit change. A row's tap goes on as "Registrar" does, with that line. "Ninguno de esos" refuses every
  line shown, for good. While a list stands, the unknown-line question does not ask about its lines by itself.
- **Another payment (R-G65, `screens_captured_pick.py`).** For an admin, GA-615 carries "Elegir el pago" for a receipt paid with
  another amount or on another day. It lists the bank's open lines of money out up to 31 days before or after the
  receipt, the nearest amount first; a line that is not of the exact total is confirmed once more (GA-642). The expense opens in
  the month of the line's day with the line's amount, and no tip is assumed. GA-623 and GA-627 do not carry it, and a person who is not an admin is told GA-647, GA-615 without it: the list shows the bank's open lines.
- **A payment in another currency (R-G67, `screens_captured_other.py`).** A receipt in dollars paid from a soles
  account, or the reverse, is a person's word: the bot never proposes or takes such a line by itself. The first page
  of "Elegir el pago" and GA-641 carry "Pagos en otra moneda" when the receipt's currency is known and an active
  account has another one. It lists the open lines of money out of those accounts up to 31 days before or after the
  receipt, the nearest day first. Every pick is confirmed with GA-651, which names both amounts and the rate they
  imply, with no limit on that rate. The expense opens in the month of the line's day with the line's amount in the
  line's currency, its invoice is filed in the receipt's currency, and GA-652 closes it with both amounts. No tip is
  assumed or offered.
- **A proof's amount (R-G4, E-D885, `screens_proof.py`).** In "Nuevo gasto" and "Registrar pago", an amount read
  from a proof whose text shows another amount is shown first (GA-731): "Sí" keeps it, a typed amount replaces
  it. A proof with one amount goes on with no extra question.
- **A receipt from abroad (R-G78, E-D887, `reading.py`, `screens_proof.py`, `screens_new.py`).** In "Nuevo gasto", a
  proof with an "Invoice number" or "Receipt number" line and no Peruvian document number (`ProofReading.receipt_no`)
  takes its amount from the "Amount paid" line and its date from "Date paid", only when it names the month. Once the amount, the date and the seller are known, GA-744 shows them
  with the number; a typed amount or date replaces the one shown and asks again. "Sí" adds an unknown seller with no RUC question
  and offers no open expense (R-G75). The category press opens the expense, records its payment and files the receipt
  as its document in one transaction: kind `recibo` (migration 0108), `Recibo_<number>.<ext>`, no `Pago_` copy, book
  row `(NN_Name) -- <number>`, GA-747. A number that seller already has saves nothing (GA-746). "No es del exterior"
  goes on as R-G4. "Registrar pago" only gains the "Amount paid" amount and the month-first date. The compare with the Drive
  files (`reconcile_compare.py`) skips these rows and files, unless the number is shaped like a series and number.
- **A receipt from abroad taken from a listed mail (R-G80, R-I24, E-D893, `screens_abroad_mail.py`, `mail_receipt.py`, `mail_door.py`, `inbox/door.py`).**
  A pending mail with a verified sender and a PDF shows "Registrar como gasto" (BZ-118, built by
  `expenses_api.abroad_mail_button`, a `gas_abroadmail_<entry id>` button), with no file read before the tap (R-I10). The
  press lands in expenses with expenses' own ctx: it reads the mail's PDFs (`company_mail.attachments`), `mail_receipt.choose`
  takes the paid one (`ProofReading.paid`: an "Amount paid" above zero; the "Receipt" file first), and `advance()` opens a
  `flow="new"` draft whose proof is `{"mail", "message_id", "name", "sha256"}` (`screens_proof.mail_proof`). `payment_of`
  fetches the mail again and finds the file by digest; `_create` checks the mail is still listed and verified through the
  `MailDoor` port (expenses may not import inbox; `modules/__init__.py` wires `inbox.door.DOOR`), and after the save
  `MailDoor.link` marks the mail `linked` (`inbox_mail.linked_via = 'abroad_mail'`) in the same transaction. "No es del
  exterior" ends a mail draft (GA-762).
  Phase B (R-G81, R-I25, E-D894; migration 0113): the same transaction lists the sender on the seller
  (`mail_listing.list_address` -> `catalog.api.list_receipt_address` -> `vendor_mail.list_for_receipt`: a vendor with no
  RUC may list for this act, at most 9, never an address of another vendor, never a seller with a RUC (R-I22), each result audited as `vendor_mail_listed`
  or `vendor_mail_not_listed`), records the moment in `catalog_vendor_mail_listed` (an address with no row is never
  automatic) and sets `inbox_mail.address_done_at`. `inbox/pickup.py` (periodic task `pick_up_addresses`, every 10 minutes)
  lists the address of each mail linked by the button and not dealt with (`MailDoor` is not used: inbox calls
  `expenses_api.pick_up_mail_address`); a mail linked by hand has no `linked_via` and is never touched. The seller's
  Catálogo card shows such addresses (CA-257).
  Automatic (R-G81, R-I25): `inbox/auto.py` (periodic task `auto_receipts`, every minute, only with `mail_invoices` on)
  takes the oldest 5 pending mails that `records.auto_candidates` finds (verified, a PDF, no `auto_state`, fewer than 3
  failed tries, a sender a vendor with no RUC listed BEFORE the mail was received) and offers each to
  `expenses_api.auto_register_mail(task, slot, id)` in its own run; an exception is counted (`records.auto_failed`) and
  the others go on. `mail_auto_run.register` (no import of the api: it takes `Ops` from it) reads the mail's PDFs once
  (`company_mail.attachments`, at most 5 of 10 MB), then, in one transaction with the mail row locked, asks
  `mail_auto.decide` (PURE: `Auto` or `Ask(reason)`; facts from `catalog.api.vendors_holding_address`, the vendor's latest
  expenses, `changes.number_taken` and the book rows' concepts; the mail's To and Cc addresses come from
  `inbox_mail.recipients`, migration 0114, and a mail not sent to the company address, `Seams.company_address`, asks with
  GA-791) and, for an `Auto`, writes the expense (`created_by`
  `mail:abroad`), its filed receipt, `MailDoor.link`, `address_done` and `auto_state = 'registered'` in one savepoint;
  an `Ask` writes `auto_state = 'asked'` and tells the owner once with GA-764 (`mail_auto_notice.py`), except the silent
  reasons (unverified, unlisted, older than the listing). The last amount a PERSON confirmed is the latest standing
  expense whose `created_by` is not `mail:abroad`. The limit is `expenses.auto_receipt_limit_percent` (20).
  After the commit `mail_auto_notice.registered` queues GA-763 (seller, number, amount, date, account, category)
  in its own transaction, so a failure there is logged and never undoes the expense; its buttons are `gas_autofix_<id>`
  ("Corregir", GA-129) and `gas_autovoid_<id>` ("Anular"). `screens_auto_mail.py` asks once more (GA-766, GA-769),
  then `mail_annul.annul` cancels the expense (a payment is normally a bar to that, R-G12): a pending row the sheet
  never got is deleted with its payment, a row on the sheet gets a refund (`direction = 'in'`) of the same amount, and
  `after_message` syncs it. "Anular" then calls `MailDoor.refuse` (mail stays `linked`, `auto_state = 'refused'`);
  "Corregir" calls `MailDoor.reopen` (mail `pending`, `refused`) and runs `screens_abroad_mail.open_mail` on it. Both
  need the admin's "cancel" right and an expense whose `created_by` is `mail:abroad` and whose mail is `registered`
  (`MailDoor.registered_mail`, row locked), else GA-767.
  More asks (review): `mail_auto.Book` carries what the books say (number taken, number in a book row, number of an
  annulled automatic expense, an open expense of the same amount, months the bank closed or matched); numbers are
  compared letters-and-digits only (`changes.normal_number`) and held with `changes.lock_number` (an advisory lock
  until the commit, taken by `file_document` for every invoice and by the automatic decision). `Paper.untidy`
  (more than one paid receipt, more than 5 PDFs, a skipped PDF) asks; the mailbox and the reader have 120 s limits.
  `MailDoor.auto_told` lets one address tell the admin of a doubt once a day. If GA-763 fails, `_plain` sends GA-788.
  The first "Sí" shows the address (GA-790). `mail_annul` refuses what is not the registration's own (GA-767, GA-784).
  The statement's line (R-G81): `reconcile._reconcile` first asks `matching.bank_day_links` for each row of a standing
  `mail:abroad` expense (`_registered_rows`) with one ordinary money-out line of its amount 0 to 4 days later and no rival
  row, keeps those in one open month (`_settled_on_bank_day`), gives them to `save_matches` with the ordinary matches, and
  after the save `_move_days` calls `book_owner.correct_day` (cell B of the sheet row, audit `day_corrected`) to make the
  row hold the bank's day; a failure there is logged and leaves the day, never the link.
- **Joining two expenses of one order (R-G74, R-G75, `screens_join.py`, `screens_other_payment.py`).** One order
  paid in two transfers and entered twice is joined from the card. "Unir con otro gasto" (`join`, rights of "Anular")
  lists the payee's other open expenses (`queries.joinable`, GA-690); a pick (`joinpick`) shows the confirmation
  (GA-692) naming the one that stays: the one with the invoice, else by invoice state, else the pressed one
  (`changes.join_plan`, which also refuses: other vendor, other currency, both invoiced, cancelled, adopted, a tip,
  a link, with GA-697 to GA-703). "Unir" (`joinok`) calls `api.join_expenses` → `changes.join`: in one transaction
  the payments, the documents (not the invoice) and the book rows pass to the survivor, the other is cancelled as
  "Anular" does and recorded in `expenses_joins`; a second press raises `ExpenseMoved` and changes nothing. After the
  commit `after.after_message(rewrite=True)` renames the moved rows to the survivor's folder by the usual rewrite
  (row id and bank link kept, E-D865; a failed write is retried by the sync). Drive files stay where they are
  (R-G10). The closed card is GA-706: "Anulado" and "Unido con {kept}" (GA-704), with no invoice line.
  Prevention: in "Nuevo gasto", once the proof is read and the payee taken, `queries.awaiting_payment` finds the
  payee's expenses waiting for an invoice or paid short (at most 3); GA-705 asks if it is another payment of one
  (`ownpay` continues as "Registrar pago" on it) or "No, es otro gasto" (`ownno`, as before), once per draft.
- **Documents for a hand-typed row (R-G70 to R-G73, `hand_rows.py`, `screens_hand.py`, `hand_rewrite.py`).** `/gastos`
  → "Fila pendiente" lists the owner's pending rows (`expenses.hand_candidates`, `hand_rows.adoptable`), six to a
  page, with "Dos filas" (two rows, one invoice) and "Otra fila" (a typed word, also a row that cites a wrong
  document, `expenses.hand_search`). Picking adopts the row: one expense marked `adopted` (migration 0094), tied to the
  owner row by `expense_id`, one payment and no new book row; "Cancelar" undoes it while nothing is filed. A vendor the catalog lacks is asked with the steps of "Nuevo gasto" (GA-668, E-D869). The hand
  folder is found by the row's own `NN_` and name, else the bot makes one (GA-675, GA-676). The invoice is a PDF sent in chat
  or tapped in "Facturas carpeta" (read in place, no copy); its total, typed or read whole from the PDF's text (R-G13), must equal the row's amount (one row may exceed
  it by the tip limit and R-G66's offer asks), else GA-671. Filed, `book_owner.correct_concept` rewrites column C and
  the row key together, so the bank line keeps its row (E-D865); `sync._rewrite_stale` retries a failed write. The
  mail path skips adopted rows (`mailbox_filing._read_book_lines`). A payment proof alone goes to `Comprobantes` through
  "Adjuntar".
- **The tip afterwards (R-G66, `capture_tip.py`, `screens_captured_tip.py`).** After an opening by hand or "Sí,
  adjuntarla", an expense with no tip that is paid above its invoice's total gets GA-643 with "Es propina". The tap
  writes the difference as the expense's tip (R-G59): the rows are rewritten and it no longer shows as paid over.
- **Cash (R-G62).** Each waiting text carries a cash button, and the receipt keeps looking for a bank line until it
  is tapped; while any line fits, the button answers as an old one. After the tap, and the category and a new vendor's name when they are missing, the expense opens in the
  month of the receipt's date with one payment from the cash account: the receipt's total on the receipt's date, with
  no proof file and no bank line. Cash is never assumed.
- **The expense that already waits (R-G63, `capture_attach.py`).** While an expense of the vendor waits for its
  invoice, no second one is opened: the receipt's PDF goes on that expense through the daily invoice search's own
  filing (`invoices.file_candidate`), with no question when nothing is in doubt, else after one tap on GA-631 ("Sí,
  adjuntarla"). "No, es otro gasto" lets the receipt look for its own payment. An expense paid only in another
  currency than the receipt's holds the receipt too (R-G67), when one of its payments is at most 31 days from the
  receipt's date and no other receipt holds it. No amount is compared, so it is never filed alone: GA-631 asks, or
  GA-616 is said when Gastos has no copy of the PDF.
- **The daily invoice search** (`invoices.py`, R-G20) leaves out, for an expense, a document GA-631 asked about for
  it or a person refused for it: that pair is not asked twice.
- **Not an expense (R-G68, `screens_captured_drop.py`).** Every text about a receipt that has no expense yet ends with "No es un gasto". The tap drops that receipt: it is never asked about again, nothing is written to the book or to Drive, and its bank line is free. A receipt Gastos has by then is not dropped. An admin's answer carries "Ninguno es un gasto", which remembers the vendor's RUC (`expenses_captured_dropped`) and drops its waiting receipts; a later receipt of that vendor is dropped with no message, until "Deshacer" takes the vendor back. The daily invoice search still leaves a dropped receipt's document out for the expense GA-631 asked about or GA-616 named, and finds it for any other.

## 4. Sinks and channels

| Sink module                            | Purpose                                                                                                                                         |
| -------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `google_drive`                         | Drive REST client; the invoice folder                                                                                                           |
| `google_sheets`                        | Sheets REST client; one row per invoice (`sheet_rows`)                                                                                          |
| `onedrive_folder`                      | OneDrive folder with PDF, XML and manifest                                                                                                      |
| `onedrive` (helper, not a sink kind)   | OneDrive drive client through Graph                                                                                                             |
| `excel_template`                       | fills the pinned Excel template (`xlsx_patch`, `xlsx_formula`, `expr`)                                                                          |
| `mailer`                               | invoice mail: graph, smtp, inbox_rule, laptop_outlook, dry_run (`mailer_graph`, `mailer_smtp`, `eml`, `laptop_job`, `mail_body`, `mail_bounce`) |
| `drive_files`, `folders`, `google_api` | shared helpers for the sinks above                                                                                                              |

The ERP's own Google access (company mail and Drive) is in `src/invoicebot/erp_google/`, not a sink.

One more place is written outside the sinks: the ops repo's `learned_links/<ruc>.json`, one file per issuer with an
approved learned link or a veto (D255, R-5.11). The bot does not write it. It queues an issue (outbox, channel
`github`, op `learned_link`) when the link is approved, which can be at its first receipt (D256), or vetoed, and the
ops repo's workflow validates the issue again and writes the file by pull request. Nothing in the bot reads the
files except `invoicebot learned-links-load`, run by hand after a restore.

**Where store knowledge lives (D258).** The ops repo is its one home: the learned links today, and the store cards
(`stores/<ruc>.yaml`) and portal files (`portals/<key>.yaml`) as `docs/plan-stores-one-place.md` moves them. The
bot reads a clone of the ops repo on its host (`$LIVE_ROOT/ops-repo`, mounted at `/app/runtime-directory`).
`deploy-live.sh` fetches it, runs the new image's `check_config.py --directory` over a snapshot and only then moves
the clone, so a bad card stops the deploy before anything changes. This repo holds no card.

**Gaps that end by themselves (D257).** The daily digest lists the digest kinds and, every `realert_days`, each open
gap of another kind, so an open gap is never silent. Besides the re-check at a start (D157), a `PORTAL_MISSING` gap
closes when a receipt is fetched by its issuer's approved learned link, and a `PARSER_MISS` gap when a receipt of its
issuer is read whole; a person-only store's `PORTAL_MISSING` gap closes too (D270).
The `PORTAL_MISSING` alert carries [🔗 Enseñar el portal]: an admin's press asks for the link and the next typed link is proposed to the owner as BR-S06 does, with no receipt waiting (D276).

Channels (`src/invoicebot/channels/`): `telegram`, `whatsapp`, `console` (rehearsal), `fake` (tests). The pipeline sees
only canonical messages (`channels/base.py`); wiring is in `src/invoicebot/wiring/`.

## 5. Gaps: where the code does not match the picture

- **Idle conversations (R-K47, E-D873).** Every open focus of every module is warned after `idle_minutes` (2) of
  silence, warned again as the last time after two gaps and closed after three, by `kernel/question_sweep.py` (a loop
  run every minute). A pending file (K-010, K-011) goes to capture as "Es una factura" would send it at the close, or
  is dropped for a database person; any other step closes saying what was kept and that what was typed unconfirmed
  was not saved (K-039). Each warning has the buttons "Sigo aquí" and "Necesito más tiempo" (`idle_more_minutes`, 2;
  `kernel/idle_press.py`); both numbers are /admin → Ajustes → Horarios settings (`kernel/idle_settings.py`, the host
  file is the default), read live at each sweep and press. A warning names the place and the close gives the way back, both from the module's `way_back` port
  (`kernel/way_back.py`; the fallback is the module's title and first command). Every module implements the port
  with `by_step` (its `way.py`: a place text per step, a default for any other; the way back is its command). The place
  names the screen, not the record, and no module gives record buttons yet (follow-up).
  A way table's keys are checked against the module's own step strings (`tests/unit/test_way_back.py`). The place
  keeps the module name ("Gastos, esperando el total") because the close message has no heading and must stand alone.
  The clock starts at the bot's answer and never runs while the bot works (owner, 2026-12-29): a handler that leaves
  `after_commit` jobs marks the focus `k_working` (`front_door._mark_after_commit`), the sweep skips it
  (`IDLE_DUE_SQL`, `QUESTIONS_DUE_SQL`), and the end of the jobs (`after.AfterCommit._run`) or a step the job moves
  (`message_context` stamps with the database clock) starts the clock from that moment. A menu or card with no step
  open is not warned or closed; a file sent then goes to capture unasked (`front_door` `Pass` with no focus).
- **Waits outside `k_focus` (survey 2026-12-29; capture is not under R-K47).** Four waits take a typed or pressed
  answer without a focus. None is warned; each ends on its own clock: a question to the sender
  (`WAITING_FOR_USER`) is parked as `PENDING_USER` after `question_timeout_h` (24 h) with BR-S08 and a button to
  resume (`pipeline/park.py`); a captcha ask expires after `ask_user_timeout_s`, drops the image and moves the fetch
  on (`pipeline/captcha_timeout.py`, D209); a payment proposal is closed as expired after `PROPOSAL_MAX_AGE_HOURS`
  when pressed late (`pipeline/payments.py`); a Google sign-in link expires by `expires_at`. Nothing is lost at any
  end, so no capture change is needed for the idle warnings.
- **Places that still need an XML (D242).** Purchases' SUNAT download (`purchases/screens_invoice.py` `_pair`) asks
  for PDF and XML, because the XML is the only source of the invoice's lines; a PDF sent by hand is filed without one
  (E-D297). The `/admin` docs screen can also set any flow with fetchers to require XML.
- **RK XML requirement.** It is a setting: `flows.personal_google.required_docs` (and the owner's /admin docs
  choice). The /admin choice is stored as a `k_settings` row `capture/docs/<flow>` and at runtime replaces the
  file's `required_docs` (`kernel/capture_docs.py` `effective_flow`); when a choice is stored, editing
  `required_docs` in config has no effect. Only flows with fetchers (`capture_flows`) get the choice; flow C has
  none. Matches the picture.
- **Flow C on its own Google account.** Partly. The sink's `account:` can name another account today, but there is one
  OAuth client and one secret store for the whole bot, not per flow. Question for the owner: is the second account
  yours (another Gmail you sign in with) or another person's? Another person's account needs that person to sign in
  through the same client; check the consent-screen mode (not verified here).
- **Adding a flow takes config plus small code edits.** A new flow is config plus two small code edits under
  `rules/` (an id in `RULES`, a message in `rules/messages_es.py`) plus a row in `specs/06-business-rules.md`. A
  new sink kind also needs a model, a handler and a registry line.
- **No per-flow on/off flag.** A flow is switched off by removing its routing rule or its profile entry. Question for
  the owner: do you want an `enabled` key?
- **Modules are not tied to flow A in code.** The picture says modules extend flow A; the code only keeps them apart
  from `pipeline/` and `rules/`, and a module does not read the flow config. Nothing breaks, but "which flow a module
  belongs to" is a convention kept in this table.
- **Flow names.** The docs say RK EXPORT and CIGNIUM; config and code say `personal_google` and `work_microsoft`.
