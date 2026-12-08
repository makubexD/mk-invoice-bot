# Turning on the ERP modules

What is built but off, in the order to turn it on. The server commands are in [the runbook](runbook.md) (§19 unless said
otherwise); this page says what each step needs. Settings are named, never their values.

- **[server]**: only possible on the server today. Whoever looks after the server does it.
- **[/admin]**: done in the chat, by the owner or an admin.

## Where things stand (2026-12-08)

- On: capture and `admin`.
- Off: `receipts`, `catalog`, `bank`, `expenses`, `sales`, `results`, `exports`, `purchases`.
- Set: the bot's Telegram name and WhatsApp number (so invites work).
- Unset: every `modules.*` section a module needs, `mail`, `operations_folder_id`, `notices.whatsapp_template`. Each
  step also names the secrets and `google.accounts` entries it needs.
- SUNAT lookups use the fake port (`sunat.port` is not set) and the SUNAT validity check is off
  (`sunat.validez_api.enabled: false`).
- The live image is one merge behind `main` (the exports follow-ups). Deploy before the first step.

| Order | What               | Why here                                                    |
| ----- | ------------------ | ----------------------------------------------------------- |
| 1     | Real SUNAT lookups | Without them no supplier can be added by RUC.               |
| 2     | `catalog`          | Suppliers, customers and products for everything after it.  |
| 3     | `bank`             | Statements in place before the first month check of Gastos. |
| 4     | `expenses`         | The Gastos book; sales and purchases pay into it.           |
| 5     | `receipts`         | Needs `expenses`: an approved receipt is an expense.        |
| 6     | `sales`            | Quotations; needs the company mailbox and the proforma.     |
| 7     | `results`          | Read only; needs `sales`.                                   |
| 8     | `exports`          | Needs an accepted quotation.                                |
| 9     | `purchases`        | Parts of it are not built.                                  |

## Every time a module is turned on

`/admin` cannot turn a module on or off. Each turn-on is:

1. **[server]** Add the module to `enabled` and its section to `erp.yaml` (`config/erp.example.yaml` shows the shape).
2. **[server]** `uv run python scripts/check_erp_config.py <erp.yaml>`. It checks only `catalog`, `bank` and `expenses`:
   for the others, `ok` proves nothing.
3. **[server]** Sign the Google accounts in again (runbook §1, copy the token into the container). The permissions asked
   depend on which modules are on. The owner may have to accept Google's screen.
4. **[server]** Restart, then `invoicebot telegram commands` (the Menú).
5. **[server]** Check the log. No output is good:

   ```sh
   podman logs --since 5m "$APP" 2>&1 | grep -E "ERP modules rejected|ERP module .* stays off|erp\.yaml (rejected|names)|cannot start|bank password secret missing"
   ```

A wrong value or an unknown key in **any** module's section turns **every** module off, `/admin` included (a pasted link
where an id belongs is enough). Capture keeps working. Only a _missing_ key in `sales`, `purchases`, `exports` or
`results` turns off just that one.

"Ajustes" shows a module's settings only once it is on, so the first values always go in `erp.yaml`. Later changes made
in "Ajustes" win over the file.

## 1. Real SUNAT lookups (a setting, not a module)

**Before:** a Perunio API key. Lookups of a RUC come from the local SUNAT list and cost nothing, but the app asks for
the key to start with the real port.

**You provide:** the key, typed on the server, never in a chat.

**[server]** Store `perunio_api_key` in the secret store, **then** set `sunat.port: mk_sunat` in `config.yaml` and
reload (runbook §20, §22). In the other order the whole app does not start. Check the free disk space, then run one
SUNAT list refresh with addresses (§9).

**Know before:** with the real port, a document key (RUC, series and number) typed into capture starts a **paid**
Perunio download, even without the `perunio` fetcher (runbook §20, "Fetch by key"). Add that fetcher only if photos
should also use paid downloads.

**First check:** in step 2, adding a supplier by RUC shows its legal name.

## 2. `catalog` (Catálogo)

**Before:** step 1. Before real data, the runbook's pre-prod gate (§19, "Before real data"): a test bot with its own
database, a hand test on the phone of whoever will keep the catalog, one trial load and one merge undone.

**You provide:**

- Who keeps the catalog.
- The company's own anexo codes and addresses.
- For the first load: the Google account, the Drive folder with the old invoices and sheets, what each one holds, and
  which senders' mail to read.

**[server]** `catalog` in `enabled`; every setting has a default. The first load needs `modules.catalog.load`, then
`invoicebot catalog-load --drive <folder id>` (`--dry-run` first), with its own read-only Google sign-in, revoked
afterwards.

**[/admin]** "Permisos" → "Ver permisos" → the person → "Dar Catálogo". "Ajustes" → "Empresa" → anexos; "Horarios" →
"Hora revisión SUNAT".

**First check:** `/catalogo` shows the counts of suppliers, customers, products and doubts. Add one supplier by RUC.

## 3. `bank` (Estados de cuenta)

**Before:** nothing else switched on, but it uses the Gastos Google account.

**You provide:**

- The statements Drive folder.
- Per account: name, currency, last four digits, its folders, whether statements are by month or by date range, the
  first month wanted, its code in the Gastos book, and the PDF password if it has one.
- A list of the old file names, so the bot recognises the months you already have.

**[server]** `modules.bank` (folder and accounts). Also write the **whole** `modules.expenses` section of step 4, but
leave `expenses` out of `enabled`: the check script refuses a partial one. Store each password as a `bank_…` secret.

**[/admin]** "Ajustes" → "Archivos" → "Carpeta de estados"; "Horarios" → "Aviso estados"; "Cuentas" (name, book code, on
or off). A new account or any other field is **[server]**. Changing a book code makes the check of past months compare
the new code with old rows (E-D254, still open). Give "Admin" only to people allowed to know the statement passwords.

**First check:** `/admin` → "Estados de cuenta" lists the missing months. Send one PDF: it answers with the account, the
month and the saved name. Have the first real one checked on the server.

## 4. `expenses` (Gastos)

**Before:**

- The Gastos book is up to date. The previous month is checked once and saved; after day 3 it runs at once.
- Dates in column B show `dd/mm/yyyy`; nothing below the last movement in columns A to K.
- A first run on **copies**, with a test bot and database. On the live bot a test expense writes real rows.
- `bank` on, with last month's statements filed.

**You provide:** the invoices folder, the book and its tab, the accountants' copy (a different file; the bot overwrites
that whole tab), and which mailbox receives invoices.

**[server]** Finish `modules.expenses` (`account`, `mailbox_account`, `facturas_folder_id`, `book`, `accountants_copy`),
add `expenses` to `enabled`, sign both accounts in.

**[/admin]** "Permisos" → "Ver permisos" → the person → "Dar Gastos". "Ajustes" → "Archivos" (book, first row, copy,
invoices folder), "Horarios", "Gastos" (cash name, days to search an invoice).

**First check:** use a **real** payment that has to be recorded anyway: an expense with a payment cannot be cancelled.
`/gastos` → "Nuevo gasto" → send its payment proof. A few minutes later the accountants' copy matches the book; retire
the copy macro then.

**Know before:**

- Each new year: make the tab, then change **both** the book and the copy in "Ajustes". Never rename old tabs.
- A mailed invoice is only offered, never filed alone; its sender can be forged.

**Still to decide, not blocking:** who records bank movements that are not expenses (needed only for the later "Libro de
bancos" switch); the wording of a few Gastos messages.

## 5. `receipts` (Recibos)

A person sends a receipt, you approve it, and you pay it back from the expense it becomes.

**Before:** `expenses` is on. The company RUC in `config.yaml` must be right: only receipts bought to it are accepted.

**You provide:** who may send receipts. There is no folder, tab or other setting of its own.

**[server]** Add `receipts` to `enabled` (no `modules.receipts` section); then the turn-on steps.

**[/admin]** "Permisos" → "Ver permisos" → the person → "Dar Recibos" (or invite them, or approve their request to
join).

**First live test**, with a second Telegram account that has only "Recibos" (your own photos follow your capture
flows):

1. From that account, send a factura or boleta made to the company. It is asked "¿La pagaste tú?". Press "Sí, la
   pagué" and write what it was for in one line.
2. You get the file and a card. Press "Aprobar" and pick the category. The expense appears with the file as its
   invoice, and nothing is in the book yet. The sender is told.
3. `/reembolsos` → the claim → "Registrar pago". On the expense, register the payment and send the transfer proof. Now
   the book has its row.
4. Within a minute the sender is told it was repaid, and `/reembolsos` no longer lists it.

**Know before:**

- No SUNAT validity shows on the card while the check is off. Check a receipt on SUNAT's site before approving it, or
  have the check turned on first (**[server]**: SUNAT API credentials in the secret store and
  `sunat.validez_api.enabled: true`).
- A claim is in soles unless the document came with its XML. Compare the card with the file.
- A part payment leaves the claim open.

## 6. `sales` (Ventas)

**Before:** `catalog`, `bank` and `expenses` on; the book up to date.

**You provide:**

- The proforma as a Google Sheet, with your letterhead and bank details drawn in it, and the named ranges listed in the
  runbook ("Quotations: the proforma template"), shared with the Gastos Google account. The name of the tab that becomes
  the PDF.
- The company mailbox, and a Drive folder for quotations and purchases in the Gastos account's Drive.
- Customers with their e-mail in the catalog.

**[server]** `mail.account` (pin its address under `google.accounts` in `config.yaml`), `operations_folder_id`,
`modules.sales.proforma_templates.es` and `proforma_tab`. The mailbox sign-in lets the bot read and send mail.

**[/admin]** "Permisos" → "Ver permisos" → the person → "Dar Ventas" and "Correo". "Ajustes" → "Ventas" (number prefix,
validity days, margin, usual account). "Mensajes": payment terms (VE-303), the mail texts (VE-201 to VE-203) and the
signature (VE-204).

**First check:** this uses real data (a quotation number, a catalog customer). `/ventas` → "Nueva cotización" to a test
customer with a throwaway address of yours → "Ver PDF" → "Enviar" → reply to the mail → "Aceptó, sin pago". Also send
one with "Enviar" to an address that does not exist and see that the bounce is reported (a bounce of a mail sent from
Gmail itself is not seen). Afterwards "Anular" the test quotations and hide the test customer ("Ocultar cliente" in
Catálogo; an address cannot be removed): otherwise later mail from it counts as that customer's.

**Decide before turning on:**

1. Money in favour applied to a send stays applied if that mail bounces. Keep it?
2. "Corregir correo" adds the new address. Should it replace the old one? (The chat cannot remove an address.)
3. Confirm what happens when only some recipients bounce (VE-108).
4. A customer's reply is trusted by its sender address alone. Accept?

## 7. `results` (Resultados)

**Before:** `sales` on and working (the bot only checks that it is listed).

**You provide:** nothing.

**[server]** `results` in `enabled`.

**[/admin]** "Ajustes" → "Gastos" → "Categorías embarque" (owner only): expenses in these categories ask for their
container.

**First check:** `/resultados`. Only the owner sees it.

## 8. `exports` (Embarques)

**Before:** `sales` on with an accepted quotation; `expenses` on (it provides the document reading); the loading places
and anexo codes in the catalog (no anexo, no guide).

**You provide:** the letterhead lines, the seller block, and a logo, header and signature image (PNG or JPEG, up to 3
MB; send transparent ones as files). The spec expects the images; the bot makes the PDF without them.

**[server]** `exports` in `enabled`, sign in again.

**[/admin]** "Mensajes": EM-301 (letterhead) and EM-304 (seller; without it no packing PDF). "Ajustes" → "Embarques"
(loading time, weight, Incoterm, port, notice hours, who sees amounts, the images). "Permisos" → "Ver permisos" → the
person → "Dar Embarques" or "Dar Contenedor".

**First check:** accept a test quotation; within minutes the admin is asked to confirm the container. "Confirmar", pick
the loading place, open it in `/embarques`. Afterwards "Anular embarque", then "Anular" the quotation in Ventas (files
stay in Drive). A quotation accepted in the last 7 days is asked about too.

**Know before:** mail to the forwarder and issuing guides or invoices are not available: send documents by hand and
issue in SOL. Check the first real DAM reading by eye, and a seal made only of digits is never flagged.

**Decide:** should a typed number or invoice total wait for the admin; should results show the proforma amount while a
typed one waits?

## 9. `purchases` (Compras): not yet

Not built: confirming an order by mail, asking for changes, the thread view, reminding a supplier, later versions, using
the supplier's PDF as the quotation, reacting to a changed sale, refunds and credit notes. Paying works ("Solo pagar")
and writes a real Gastos row.

When it is built: `expenses`, `bank`, `mail` and `operations_folder_id` as for sales, supplier quote e-mails in the
catalog, then "Permisos" → "Ver permisos" → the person → "Dar Compras", and "Ajustes" → "Compras".

## Optional: WhatsApp notices outside the 24-hour window

Leave `notices.whatsapp_template` unset: each template message is paid. If ever wanted, it needs a template approved by
Meta (**[server]**) and "Ajustes" → "WhatsApp" → "Pagar plantillas" (owner only).

## What `/admin` cannot do yet, and what to do about it

Recommended, not built, most useful first:

| #   | Today on the server                                      | Recommendation                                                                                                        |
| --- | -------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| 1   | Which modules are on, and why one failed (log only)      | A "Módulos" screen showing on, off and the reason. Small.                                                             |
| 2   | One bad value turns every module off, `/admin` included  | Turn off only the bad module. Make the check script check every module. Small; do it before 3.                        |
| 3   | Turning a module on or off, and its first settings       | An on/off switch in "Módulos" that lets you fill the missing settings first. A switch alone would not be enough.      |
| 4   | Folders, sheets, proforma and tab, mailbox, new accounts | Put them in "Ajustes", editable while the module is off (part of 3).                                                  |
| 5   | The Menú after a module is turned on or off              | Publish it automatically. Small.                                                                                      |
| 6   | Google sign-in, also when a token expires                | A sign-in link in the chat. Needs a fixed web address first (the tunnel's changes) and another kind of Google client. |
| 7   | Perunio credits left                                     | Show them in `/admin`. Small.                                                                                         |

Keep on the server: secrets (bank passwords, API keys, tokens), first loads, deploys, backups and restores. Without 6, a
new module that needs new Google permissions still needs the server once.
