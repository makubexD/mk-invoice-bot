# Turning on the ERP modules

What is built but off, in the order to turn it on. The server commands are in [erp-modules](erp-modules.md) unless said
otherwise; this page says what each step needs. Settings are named, never their values.
The steps to try by hand once a module is on are listed at the top of [live-run](live-run.md#manual-steps).

- **[server]**: only possible on the server. Whoever looks after the server does it.
- **[/admin]**: done in the chat, by the owner or an admin. Changes in "Módulos" and "Datos" are the owner's alone.

**Everything here happens on the live bot, with the live account (owner's decision, 2026-12-15).** There is no trial
stack and no test bot: the owner is the bot's only user and admin, so a first check is done with real data you can
undo, as each step says. The old trial stack is [optional and unused](#optional-and-unused-the-trial-stack); skip it.
Because the bot writes real rows and sends real mail, read "[Before any mail leaves](#before-any-mail-leaves-the-recipient-allowlist)"
before `sales`, `purchases` or `exports`.

## Where things stand (2026-12-14)

- On: capture, `admin` and `catalog`. `catalog` was turned on on 2026-12-14; its first load has not run (step 2); deploy the R-C23 fix, merged
  after that day's last deploy, before running it.
- Off: `receipts`, `bank`, `expenses`, `sales`, `results`, `exports`, `purchases`, `inbox`, `tax`.
- The live image was deployed from `main` on 2026-12-14. Deploy again before using anything merged since.

The next three were last checked on 2026-12-08:

- Set: the bot's Telegram name and WhatsApp number (so invites work).
- Unset: every `modules.*` section a module needs, `mail`, `operations_folder_id`, `notices.whatsapp_template`. Each
  step also names the secrets and `google.accounts` entries it needs.
- SUNAT lookups use the fake port (`sunat.port` is not set, and the owner has not stored a choice under "SUNAT" in
  `/admin`) and the SUNAT validity check is off (`sunat.validez_api.enabled: false`).

| Order | What               | Why here                                                    |
| ----- | ------------------ | ----------------------------------------------------------- |
| 1     | Real SUNAT lookups | Without them a supplier added by RUC stays "sin verificar". |
| 2     | `catalog`          | Suppliers, customers and products for everything after it.  |
| 3     | `bank`             | Statements in place before the first month check of Gastos. |
| 4     | `expenses`         | The Gastos book; sales and purchases pay into it.           |
| 5     | `receipts`         | Needs `expenses`: an approved receipt is an expense.        |
| 6     | `sales`            | Quotations; needs the company mailbox and the proforma.     |
| 7     | `results`          | Read only; needs `sales`.                                   |
| 8     | `exports`          | Needs `sales` and an accepted quotation.                    |
| 9     | `purchases`        | Needs the mailbox and supplier addresses.                   |
| 10    | `inbox`            | Lists only the mail no other module takes.                  |
| 11    | `tax`              | Needs `expenses`: a month is paid by a bank-book row.       |

## What only the owner can do, per module (2026-12-09)

The switch itself is no longer one of them: the host can run `invoicebot module on|off <name>` (manual, ERP modules, "Switching a
module from the server"), which stores the same switch as the chat with `--yes` (without it, it only says what would happen) but does not restart the bot: the switch applies at the next start, so restart the app after it. `invoicebot module original <name> --yes` removes the stored choice so `erp.yaml` decides again. Audited as `module_switched` with `via: cli`. What
remains is data the bot cannot invent. This is a summary, not the list: each module's own section below has every item.

| Module        | Waits for the owner                                                                                                                     | Why the bot cannot do it                                                                                                    |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| SUNAT lookups | nothing                                                                                                                                 | a setting; `sunat.port: mk_sunat` and a restart                                                                             |
| `catalog`     | the Google account and the Drive folder of the first load, and the senders whose mail may be read, set as `from:` terms in `mail_query` | the load reads real files and mail; until R-C29's sender list is built, that query is what limits whose prices are believed |
| `bank`        | the statements folder, the accounts' last four digits and each PDF password (a `bank_…` secret)                                         | a password is a secret only the bank's customer holds                                                                       |
| `expenses`    | the invoices folder, the book and its tab, the accountants' copy, both Google sign-ins                                                  | consent to a Google account is given by its owner, in a browser                                                             |
| `receipts`    | who may send receipts                                                                                                                   | a permission, given in "Permisos"                                                                                           |
| `sales`       | the proforma Google Sheet and the Drive folder                                                                                          | the letterhead and bank details are the company's own                                                                       |
| `results`     | nothing                                                                                                                                 |                                                                                                                             |
| `exports`     | the letterhead lines, the seller block and the three images                                                                             | company identity, not guessable (a neutral placeholder shows until then)                                                    |
| `purchases`   | each supplier's quotation e-mail in the catalog                                                                                         | an address the supplier gave                                                                                                |
| `inbox`       | nothing                                                                                                                                 |                                                                                                                             |
| `tax`         | the Drive folder for the accountants' guides and payment proofs, its link sent in "Datos"                                               | a folder is shared by its owner with the bot's Google account                                                               |

The discovery data of the earlier Drive and Gmail inspection (a catalog draft, a seed file, senders, mailbox choices)
lives outside this repository; this repository has no copy to use as defaults, and real RUCs, addresses and files stay
out of it (CLAUDE.md, Security). The owner or a server session loads them with `catalog-import` and the first-load
settings above.

## Every time a module is turned on

1. **[server]** Once per module, if it needs them: its secrets and `google.accounts` entries in `config.yaml`.
2. **[/admin]** "Módulos" → the module → "Datos": pick the Google accounts, paste the folder and sheet links. The bot
   checks each file before saving it. Settings not listed there still go in `erp.yaml` (**[server]**;
   `config/erp.example.yaml` shows the shape).
3. **[server]** Sign the Google accounts in ([§1](accounts.md#1-re-authorize-google-and-microsoft), copy the token into the container) when the module needs a new
   account or new permissions. The permissions asked cover the modules that are on or have saved "Datos", so choose the
   account first, sign in, then paste the links. The host sign-in reads "Datos" choices from the `DATABASE_URL` it is given, which is the dev database, not the live one: so a mail chosen in live `/admin` is not seen. Put `mail.account` in the live `erp.yaml` as well before signing in, or the token has no mail scopes.
4. **[/admin]** "Módulos" → the module → "Encender" → "Confirmar". It is refused with the reason while the module would
   not start. The bot restarts and publishes the Menú by itself.
5. **[/admin]** Open the card again. "encendido" means the settings are in; "con error" says which key or module is the problem.
   A missing password or sign-in usually shows only on first use, as K-001 "No pude completar eso…"; other server gaps
   show here as "con error" with AD-617 "Falta algo en el servidor…". Check it with the first use.

A wrong or missing value turns off **that module alone**. Only a bad `enabled` list, an unknown top-level key, a bad
`focus_timeout_minutes`, `held_file_minutes`, `held_file_check_minutes`, `idle_minutes` (2: warnings at 2 and 4 minutes of silence, the close at 6), `idle_more_minutes` (2: what the warning's "Necesito más tiempo" button holds the clock for; "Sigo aquí" restarts it; both are only the defaults: /admin → Ajustes → Horarios changes them with no restart) or `join_requests` value, or an unreadable `erp.yaml` turns every module off; capture keeps working. A hand-edited file can be checked first with
`uv run python scripts/check_erp_config.py <erp.yaml>` (**[server]**; it reads the file and, if there is one, the `config.yaml` beside it (its Google accounts). What was chosen in the
chat counts only where `DATABASE_URL` is set, as in the container: `podman exec "$APP" python scripts/check_erp_config.py
/app/runtime-config/erp.yaml`; without it the check says so).

What is chosen in "Módulos" or "Ajustes" wins over `erp.yaml`.

### What you enter and where it ends up, per module

All of it is typed or pasted in live `/admin` → "Módulos" → the module → "Datos" (the bot checks each file before it
saves it) unless the row says otherwise. A Drive or Sheets id is the part of the link after `/folders/` or `/d/`.

| Module      | You enter                                                              | Written to                                                                                                                          |
| ----------- | ---------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `catalog`   | nothing in "Datos"; first load: Drive folder id (server)               | the bot's database; reads old files and mail, writes no Drive                                                                       |
| `bank`      | Google account, statements folder, one "Nueva cuenta" each             | the statements folder in Drive (renamed copies of the PDFs); the database                                                           |
| `expenses`  | both Google accounts, invoices folder, book and tab, accountants' copy | the invoices folder in Drive; rows in the Gastos book; the whole copy tab; reads the mailbox                                        |
| `receipts`  | nothing                                                                | the database, and the expense it becomes                                                                                            |
| `sales`     | Google account, company mail, operations folder, proforma and its tab  | quotation PDFs in the operations folder; the proforma Sheet read; mail sent from the company mailbox; payments into the Gastos book |
| `results`   | nothing                                                                | nothing (read only)                                                                                                                 |
| `exports`   | nothing new; letterhead, seller, images in "Mensajes" and "Ajustes"    | shipment files in the operations folder; mail to the forwarder                                                                      |
| `purchases` | nothing new (reuses Ventas' mailbox and folder)                        | requests and orders by mail; supplier files in the operations folder; expenses on payment                                           |
| `inbox`     | nothing new                                                            | reads the mailbox; files a linked mail's attachments into an expense's folder                                                       |

### Google permissions: what each module asks for

The sign-in (server `auth-google`, or "Ajustes" → "Google") asks for these scopes, taken from `src/invoicebot/google_scopes.py`
and added to what the account already has. They are asked for the modules that are on or have saved "Datos", per account:

| When                                                 | Account                              | Permission asked                               |
| ---------------------------------------------------- | ------------------------------------ | ---------------------------------------------- |
| `expenses` on, its settings complete                 | the Gastos account                   | Drive (`drive`) and Sheets (`spreadsheets`)    |
| `expenses` on                                        | the Gastos mailbox account           | Gmail read (`gmail.readonly`)                  |
| the ERP has a Drive account (`bank`, `expenses`, …)  | that account                         | Drive                                          |
| the above and `sales` on                             | that account                         | Sheets (the proforma)                          |
| `mail` set in `erp.yaml` or chosen in "Datos" (R-Q9) | the company mailbox                  | Gmail read and Gmail compose (`gmail.compose`) |
| a module with saved "Datos" (on or not yet)          | its account, and its mailbox account | Drive and Sheets; Gmail read for the mailbox   |
| catalog first load (`auth-google --catalog-load`)    | the load account                     | Drive read-only and Gmail read; revoke after   |

**Single consent, only if a scope is missing.** An account already signed in with every scope in its row needs nothing.
After "Datos" changes (a new account, or the company mail chosen for the first time), run the sign-in once for that
account: Google shows one consent screen listing only the new permissions. A missing scope shows as "con error" on the card or
as K-001 on first use (step 5 above). Nothing is asked for a module that adds no scope: `results`,
`receipts`, `exports` and `inbox` reuse what `expenses`, `sales` and `mail` already hold.

### Switching a module off again

Every module can be switched off without losing data; it only stops answering, and the Menú drops its button.

- **[/admin]** "Módulos" → the module → "Apagar" → "Confirmar". It is refused with the reason while another module needs
  it (AD-619: "Gastos" while "Recibos" is on; turn the dependent one off first).
- **[server]** `invoicebot module off <name> --yes` stores the same switch but does not restart the bot; restart it for the change to apply (manual, [ERP modules](erp-modules.md#switching-a-module-from-the-server)).
- Saved "Datos", rows, files and the Drive and mailbox sign-ins stay. Turn it on later with "Encender".
- What was done already stays done: sent mail, a payment's book row (an expense with a payment cannot be cancelled),
  files in Drive. So make the first check with something you can undo, as each step says.

### Before any mail leaves: the recipient allowlist

Real customer, supplier and forwarder addresses never get mail while the bot is being tried. The ERP mail has its own
switch in `erp.yaml`, apart from `mail.send_enabled` of `config.yaml` (which stops the invoice mail only). With
`send_enabled` off, every "Enviar" of Ventas, Compras and Embarques saves a Gmail draft and says `no salió nada`.
To rehearse real sends, turn it on and list **three test addresses of yours** (a test customer, a test supplier, a test
forwarder; never real ones, and never in the repository):

```yaml
mail:
  account: owner
  send_enabled: true
  send_only_to: [cliente@example.com, proveedor@example.com, agente@example.com]
```

- With the list set, a mail with any other address among its To or CC is held whole as a draft (the copy the bot adds
  for the person who pressed "Enviar" goes only if the list names that person's Correo, else it is left off). Without the list, `send_enabled: true` sends to anyone, so never
  turn it on without the list.
- `scripts/check_erp_config.py` refuses an entry that is not a plain address, naming the key and not the value.
- The policy is read when the app starts: after changing either key, restart the app (a config reload restarts it
  too). Held mails leave their drafts in Gmail; send them by hand only if you mean to.
- To stop test mail: set `send_enabled: false` again and restart. The list is removed only when real customers are
  meant to get mail, on the owner's word.

Only the owner changes "Módulos" and "Datos" (modules on or off, which mailbox is read and which account sends, the
folders and sheets); others with "Admin" can look. Still give "Admin" only to trusted people: in "Ajustes" they can
change, over what "Datos" holds, the "Carpeta Facturas", the bank statements folder, the Gastos book and its first row, the
accountants' copy and an account's name, book code or on/off.

## 1. Real SUNAT lookups (a setting, not a module)

**Before:** nothing to buy. Lookups of a RUC come from the local SUNAT list and cost nothing.

**You provide:** nothing.

**[server]** Set `sunat.port: mk_sunat` in `config.yaml` and reload ([§22](sunat.md#22-sunat-port-r-s1-r-s4-r-s5)). No flow may list the `perunio`
fetcher without a stored `perunio_api_key`, or the whole app does not start. Check the free disk space, then run one
SUNAT list refresh with addresses ([§9](sunat.md#9-refresh-the-padrón-by-hand)).

**[/admin]** The owner's "SUNAT" row sits over `sunat.port`: "Encender" gives free RUC lookups only (downloads stay off
even with `mk_sunat` and a Perunio key), "Apagar" answers nothing, and "Original" removes the choice so `config.yaml`
decides again. With a Perunio key stored it also shows the credits left.

**Know before:** without a Perunio key nothing is paid: a document key (RUC, series and number) typed into capture is
answered with "send the photo or the PDF". Storing `perunio_api_key` ([§20](sunat.md#20-perunio-r-s6-r-s7-e-d018)) turns **paid** downloads on for typed
keys, even without the `perunio` fetcher (unless the owner set "SUNAT" in `/admin`, "Encender" or "Apagar", which keeps downloads off).

**By hand, always:** SUNAT never blocks the work. A document that cannot be downloaded is sent as a photo, PDF or XML
("Ya la tengo" in Compras). The guide and the export invoice are made in SOL and sent to the shipment in `exports`. A
supplier the SUNAT list does not give is saved "sin verificar", and a missing exchange rate is typed.

**First check:** in step 2, adding a supplier by RUC shows its legal name.

## 2. `catalog` (Catálogo)

**Before:** step 1. Before real data, the pre-prod gate ([§19](erp-modules.md#19-erp-modules-r-k17-r-k18-r-k24), "Before real data"), done on the live bot: a hand test on the phone of whoever will keep the catalog, one `--dry-run` load and one merge undone.

**You provide:**

- Who keeps the catalog.
- The company's own anexo codes and addresses.
- For the first load: the Google account, the Drive folder with the old invoices and sheets, what each one holds, and
  which senders' mail to read (set as `from:` terms in `mail_query`; R-C29's list is not built).

**[/admin]** "Encender"; every setting has a default. **[server]** The first load needs `modules.catalog.load`, then
`invoicebot catalog-load --drive <folder id>` (`--dry-run` first), with its own read-only Google sign-in, revoked
afterwards.

**[/admin]** "Permisos" → "Ver permisos" → the person → "Dar Catálogo". "Ajustes" → "Empresa" → anexos; "Horarios" →
"Hora revisión SUNAT".

**First check:** `/catalogo` shows the counts of suppliers, customers, products and doubts. First make one category
("Categorías" → "Nueva categoría"): with none, the bot says so and does not save a supplier. Then add one supplier by RUC.

## 3. `bank` (Estados de cuenta)

**Before:** nothing else switched on, but it uses the Gastos Google account.

**You provide:**

- The statements Drive folder.
- Per account: the bank, the currency, the last four digits and the first month wanted. The bot derives the code,
  name, book code, folders and password from them; the statement's format (by month or by date range) is read from
  each statement.
- A list of the old file names, so the bot recognises the months you already have.

**[server]** Before adding the account, store its PDF password as the `bank_…` secret made from the bank's name (`bank_bcp`,
`bank_banco_a`); an account uses it when that exact name is in the secrets. The old file names (`legacy_pattern`) go
in `erp.yaml`, on an account written there: an account added in the chat cannot have them.

**[/admin]** "Módulos" → "Estados de cuenta" → "Datos": the Google account, the statements folder and "Nueva cuenta" for
each account: it asks the bank, currency, last four digits and first month, derives the rest and shows the name, folder
and an example file name to confirm. Later: "Ajustes" → "Archivos" → "Carpeta de estados";
the statement file name is "Ajustes" → "Archivos" → "Nombre de estados", default `2026-08_BCP_SOL_1234.pdf` style;
"Horarios" → "Aviso estados"; "Cuentas" (name, book code, on or off). Changing a book code makes the check of past
months compare the new code with old rows (E-D254, still open). Give "Admin" only to people allowed to know the
statement passwords.

**First check:** `/admin` → "Estados de cuenta" lists the missing months. Send one PDF: it answers with the account, the
month and the saved name. A month whose statement is already in Drive still takes its PDF: the totals are recorded and
no second copy is made. Have the first real one checked on the server.
For many months at once, send their PDFs in a `.zip` while the bot waits for statements (limits in
[erp-modules.md](erp-modules.md)).

## 4. `expenses` (Gastos)

**Before:**

- The Gastos book is up to date. The previous month is checked once and saved; on or after the day set in "Ajustes" → "Horarios" → "Día revisión mensual" (3 by default) it runs at once.
- Dates in column B show `dd/mm/yyyy`; nothing below the last movement in columns A to K.
- A first run on **copies** of the book, the accountants' copy and the invoices folder (make them in Drive and put their ids in "Datos"), then change "Datos" to the real ones. A test expense on the real book writes real rows.
- `bank` on, with last month's statements filed.

**You provide:** the invoices folder, the book and its tab, the accountants' copy (a different file; the bot overwrites
that whole tab), and which mailbox receives invoices.

**[/admin]** "Módulos" → "Gastos" → "Datos": both Google accounts, the invoices folder, the book and the copy.
**[server]** Sign both accounts in.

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

**[/admin]** "Módulos" → "Recibos" → "Encender" → "Confirmar". It is refused while "Gastos" is off.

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

**Before:** `catalog`, `bank` and `expenses` on; the book up to date. The bot lets you turn `sales` on earlier, but
without Gastos there is nowhere to write a customer's money, so "Registrar pago" is not offered until it is on.

**You provide:**

- The proforma as a Google Sheet, with your letterhead and bank details drawn in it, and the named ranges listed in the
  the manual ("Quotations: the proforma template", [erp-modules](erp-modules.md#quotations-the-proforma-template-r-q30-p5-e-d270)), shared with the Gastos Google account. The name of the tab that becomes
  the PDF.
- The logo placed in that template (decided 2026-12-15, the bot draws nothing): open the template, "Insertar" →
  "Imagen" → "Sobre las celdas", pick the logo file, then drag it to the top-left of the letterhead and resize it to
  fit the header rows without covering a named range. Do it in the template itself, so every copy carries it.
- The company mailbox, and a Drive folder for quotations and purchases in the Gastos account's Drive.
- Customers with their e-mail in the catalog.

**[server]** Pin the mailbox's address under `google.accounts` in `config.yaml`.

**[/admin]** "Módulos" → "Ventas" → "Datos": the Google account, the company mail, the operations folder and the
proforma with its tab.

**[server]** Now sign the mailbox in; the mail permissions are asked only once the company mail is chosen, and that
sign-in lets the bot read and send mail.

**[/admin]** "Permisos" → "Ver permisos" → the person → "Dar Ventas"; on the same card, "Correo" holds their own address (the copy of each mail they send goes there). "Ajustes" → "Ventas" (number prefix,
validity days, margin, usual account). "Mensajes": payment terms (VE-303), the mail texts (VE-201 to VE-203) and the
signature (VE-204).

**First check:** this uses real data (a quotation number, a catalog customer). `/ventas` → "Nueva cotización" to a test
customer with a throwaway address of yours → "Ver PDF" → "Enviar" → reply to the mail → "Aceptó, sin pago". Also send
one with "Enviar" to an address that does not exist and see that the bounce is reported (a bounce of a mail sent from
Gmail itself is not seen). If the first "Enviar" answers "No pude preparar o enviar el correo ahora" and the quotation stays Borrador, look in the
server log: `SignInNeeded` means the company mailbox is not signed in (step 3 of "Every time a module is turned on").
Afterwards "Anular" the test quotations ("Anular" again to confirm a draft, "Solo anular" for one already sent) and
hide the test customer ("Ocultar cliente" in Catálogo, then "Ocultar") or remove the test address from its card:
otherwise later mail from it counts as that customer's.

A rehearsal on fakes (`tests/integration/test_turn_on_sales_purchases.py`) turns `sales` on from the chat as above and
walks this check: the quotation and its proforma, the mail, the customer's reply, a part payment into the Gastos book,
"Por cobrar", a bounce, "Anular" and "Ocultar cliente". What it cannot show is what only the server holds: the mailbox
sign-in, the real proforma sheet and Gmail itself.

**Checklist for the owner (plain words):**

1. Have the proforma sheet ready with the logo inserted over the cells, shared with the Gastos Google account, and know the name of its tab.
2. Choose the mailbox the quotations go from, and the Drive folder for quotations.
3. Make sure each customer has an e-mail in Catálogo, and keep one throwaway address of yours for the test.
4. A customer's reply is trusted only from a sender the mailbox verified, with an address on the customer card: E-D693, decided by default; say so if you want it changed.
5. Ask whoever looks after the server to pin the mailbox. Then in `/admin`: "Módulos" → "Ventas" → "Datos" (four
   items); then the server person signs the mailbox in; then "Encender", "Confirmar".
6. Give "Ventas" to each person who sells, from "Permisos".
7. Do the first check with the throwaway address, then clean up as above.

**Decided 2026-12-15:** money in favour applied to a send stays applied if that mail bounces. "Corregir correo"
replaces the address when it is the customer's only one and it bounced, and adds it otherwise. When only some
recipients bounce, the quotation stays "Enviada" (VE-108).

## 7. `results` (Resultados)

**Before:** `sales` on and working (the bot only checks that it is listed). "Encender" before that is refused, and the
card says "Antes tiene que funcionar: Ventas".

**You provide:** nothing.

**[/admin]** "Módulos" → "Resultados" → "Encender" → "Confirmar".

**[/admin]** "Ajustes" → "Gastos" → "Categorías embarque" (owner only): expenses in these categories ask for their
container. Transporte, Pallets, Fumigación and Agencia de carga come marked; tap a category to mark or unmark it.

**First check:** `/resultados`. With no accepted quotation it says so. With one, a quotation without an exchange rate
asks for it once (soles per 1 USD) and keeps it; then the newest container's result shows, "provisional" with what is
still missing. "Otros embarques" lists each container with its result, "Mes" the month. Only the owner sees it: another
admin is refused.

**Owner checklist:**

1. Ventas is on.
2. "Módulos" → "Resultados" → "Encender".
3. "Ajustes" → "Gastos" → "Categorías embarque": mark the categories that are a container's cost.
4. `/resultados`: type the exchange rate if it asks, then look at "Otros embarques" and "Mes".

## 8. `exports` (Embarques)

**Before:** `sales` on with an accepted quotation; `expenses` on (it provides the document reading); the company's
anexo in "Ajustes" → "Empresa" → "Anexos" → "Agregar" (the 4-digit code and the address, as in the Ficha RUC); each
loading place in the catalog as a supplier's branch that loads containers, marked with that anexo. Add the anexo first:
a branch added before it is saved without one and has to be edited. A place without it is warned about when it is
picked, and no guide can start there.

**You provide:** the letterhead lines, the seller block, and a logo, header and signature image (PNG or JPEG, up to 3
MB; send transparent ones as files). Until you send them the packing list shows a neutral placeholder logo, header and stamp; to swap in the real ones, "Ajustes" → "Diseño del packing" → the image → "Cambiar" and send the file.

**[/admin]** "Módulos" → "Embarques" → "Datos": the Google account and the operations folder already show "puesto" from
Ventas; nothing new to paste. Then "Encender" → "Confirmar". No new sign-in: what Ventas signed in covers it.

**[/admin]** "Mensajes": EM-301 (letterhead) and EM-304 (seller; without it no packing PDF). "Ajustes" → "Embarques"
(loading time, weight, Incoterm, port, notice hours, who sees amounts, "Forma de pago", "Correos de agencia"; the images are under "Diseño del packing"). "Permisos" → "Ver permisos" → the
person → "Dar Embarques" or "Dar Contenedor".

**First check:** accept a test quotation; within 5 minutes the admin is asked to confirm the container (on their usual
channel). "Confirmar", pick the loading place and its contact, then open it in `/embarques`. The card leads the way:
"Datos de carga", "Datos de unidad", then "Hacer guía", which asks what the guide still lacks one at a time (DAM,
carrier, driver, plates, seals, terminal, then the pallets) and shows the data to type in SOL; send it the guide's PDF.
Then "Subir ticket", "Ver packing list" with the net weight per unit, and "Correcto". Afterwards "Más" → "Anular
embarque" (the quotation then waits in `/embarques` again), then "Anular" the quotation in Ventas (files stay in Drive).
A quotation accepted in the last 7 days is asked about too.

**Know before:** issuing from the bot (R-E36, E6d) is off until the host file says otherwise, and today it can only be
tried against a fake issuer that signs and sends nothing to SUNAT: issue in SOL. Mail to the forwarder works once
"Correos de agencia" ("Ajustes" → "Embarques") is set and the mailbox is signed in. Check the first real DAM reading by eye, and a seal made only of digits (or a very short one) is marked different only when another number of that shape follows a seal label (Precinto, Seal); otherwise it shows "?".

**Decided (2026-12-15):** a typed number or invoice total waits for the admin, and results show the proforma amount,
marked "(proforma)", until it is confirmed.

**Turning a kind of document on (R-E40, E6d).** The guide, the invoice and the credit note are separate kinds. Nothing
here is built for the real SUNAT yet: no real issuer exists (E-D610), so a kind can only be tried in `test` against the
fake, and `production` stays off until the real one is built and its live check is done with you present.

1. In the ERP file add `issuing` under `modules.exports`, with `kinds: [invoice]` (any of `guide`, `invoice`,
   `credit_note`) and `environment: test`; see `config/erp.example.yaml`. Only this file turns issuing on: no chat or
   /admin screen can.
2. Put the secrets in the encrypted store, never in a chat: `sunat_certificate`, `sunat_certificate_password`,
   `sunat_sol_user`, `sunat_sol_password`. Without all four, issuing stays off, the other parts of the module run, and the
   admins get one notice naming what is missing with the words "Ajustes" → "Embarques" uses (never a value). For a rehearsal against the fake, put four
   made-up values (any text, such as `ensayo`) under those names with `scripts/secrets_edit.py`
   ([accounts](accounts.md), step 1 of its secrets procedure), then restart. Never a real certificate or SOL password
   until the real issuer exists. "Ajustes" → "Embarques" then shows each secret, and "Emisor real", as "puesto" or
   "falta" (never the value); "Emisor real" stays "falta" until the real issuer is built.
3. In /admin, "Ajustes", "Embarques", type the series of each kind: `T` and 3 digits for the guide, `F` and 3
   characters for the invoice and the credit note, each one different. Until they are typed "Emitir" is not offered.
4. Restart the bot. On a shipment with every value, the admin sees "Emitir" on the guide and invoice screens. If `config.yaml` has `env: production`, the fake issuer is refused: issuing stays off and the admins are told "Emisor real" is missing, so a rehearsal needs `env: development`. In `test`
   every document says it is a test and files nothing as real; the step stays open.
5. Live check, with the owner present: one document per kind in `test`, compared with the SOL sample; only then, on
   your word, change `environment` to `production` (this also needs `env: production` in `config.yaml`; without it the
   bot leaves issuing off and tells the admins) and issue one real document on a real shipment, checked in SOL.
6. To stop a kind, remove it from `kinds` and keep the `issuing` key: documents already sent are still asked about.
   Removing the key makes them unanswerable (the bot then says so and asks you to check in SOL).

**Owner checklist:**

1. Ventas and Gastos are on; a quotation was accepted.
2. "Ajustes" → "Empresa" → "Anexos": add the company's anexo. In Catálogo, the loading place carries it.
3. "Mensajes": write EM-301 (letterhead) and EM-304 (seller).
4. "Módulos" → "Embarques": check "Datos", then "Encender".
5. When the bot asks about the container: "Confirmar", the place, the contact.
6. In `/embarques`: load data, unit data, "Hacer guía" (answer it, issue the guide in SOL, send its PDF), the ticket,
   the packing list.
7. Clean up the test: "Anular embarque", then "Anular" the quotation in Ventas.

**Brand pictures (logo, header, signature), all at once (R-E50).** One by one still works: "Ajustes" → "Diseño del
packing" → the picture → "Cambiar". To load the three together:

1. Put the files in the `brand` folder inside the bot's data directory (`/data` in the container, the `appdata` volume; create
   it if it is not there). The names are exact: `logo.png`, `header.png`, `signature.png`. Each may hold a PNG or a
   JPEG, up to 3 MB and 4000 pixels a side. Never commit them.
2. "Ajustes" → "Diseño del packing" → "Imágenes de marca" → "Cargar ahora".
3. The bot lists each one: loaded (✓), missing (–, what it had stays, the placeholder too) or refused (✗, with the
   reason; nothing changes). Fix the refused ones and press the button again; a loaded one is written again.
4. Press "Ver PDF" on any picture to see a sample page. The packing lists made from now on use the pictures.

The proforma does not use these files: it is the Google Sheet made from your template, so its logo lives in that
template.

## 9. `purchases` (Compras)

**Before:** `catalog`, `bank` and `expenses` on; `sales` set up as in step 6; the book up to date.

**You provide:** suppliers with their quotation e-mail in the catalog.

**[/admin]** "Módulos" → "Compras" → "Datos", then "Encender". It uses the mailbox, folder and Gastos account already
set. **[server]** Sign in again.

**[/admin]** "Permisos" → "Ver permisos" → the person → "Dar Compras". "Ajustes" → "Compras" (usual account, hours
before a request counts as unanswered, assembly pairs, IGV).

**First check:** this uses real data. `/compras` → "Por producto", ask a test supplier whose address is a throwaway one
of yours → "Enviar" → reply with a price → "Confirmar pedido" → "Ver hilo". Paying opens a real Gastos expense and a
row in the book, so leave it out. Afterwards "Anular" the request and hide the test supplier ("Ocultar proveedor" in
Catálogo, then "Ocultar").

A rehearsal on fakes (`tests/integration/test_turn_on_sales_purchases.py`) turns `purchases` on from the chat and walks
the whole path: the request, its mail, the supplier's reply with a quotation PDF, "Escribir precios", "Confirmar
pedido" (a second mail in the thread), the payment that opens its Gastos expense, the supplier's invoice, and "Por
pagar" back to zero. It cannot show the real mailbox or what a real supplier's mail looks like.

**Checklist for the owner (plain words):**

1. Step 6 (`sales`) done first: Compras uses the same mailbox, folder and Google account.
2. Give each supplier you will ask a quotation e-mail in Catálogo, and keep one throwaway address of yours for the test.
3. In `/admin`: "Módulos" → "Compras" → "Datos" (already filled if Ventas is set up), "Encender", "Confirmar".
4. Ask whoever looks after the server to sign the mailbox in again, so it can read replies.
5. Give "Compras" to each person who buys, from "Permisos".
6. Do the first check with the throwaway address and no payment, then clean up as above.

## 10. `inbox` (Correo)

**Before:** the company mailbox. It is the same `mail` as for `sales`, so after step 6 the card's "Datos" already shows
"Correo de la empresa" as "puesto"; without Ventas, choose it there (**[server]**: pin the mailbox under `google.accounts`, choose it in "Datos", then sign it in, as in [§6](#6-sales-ventas)). Linking a mail to an expense also needs `expenses`.

**You provide:** nothing.

**[/admin]** "Módulos" → "Correo sin atender" → "Datos" (check the mailbox) → "Encender" → "Confirmar".

**First check:** send the company mailbox a mail with an invoice attached from an address that is no customer or
supplier, then `/correo`. Only an admin sees it. Mail from before the module was on is not listed. Open it → "Vincular a
un gasto" → the expense → "Es la factura": the files go into that expense's folder, and the invoice is filed when the bot
can read it.

**Know before:** only mail that no other module takes is listed; "Vincular a un gasto" files its attachments into an expense.

**Owner checklist:**

1. "Módulos" → "Correo sin atender" → "Datos": the company mail is "puesto". Without Ventas, first pin the mailbox, choose it in "Datos" and then sign it in, as in [§6](#6-sales-ventas) (**[server]**).
2. "Encender".
3. From another address, mail the company mailbox an invoice.
4. `/correo` → the mail → "Vincular a un gasto" → the expense → "Es la factura".

## 11. `tax` (Impuestos)

**Before:** `expenses` on and working: a month is marked paid with a row of its bank book.

**You provide:** a Drive folder for the accountants' guides and payment proofs.

**[/admin]** "Módulos" → "Impuestos" → "Datos": send the folder's link. Then "Encender" → "Confirmar". "Ajustes" →
"Fechas y horarios" → "Primer mes de impuestos" (default 2026-01); older months are not offered.

**First check:** `/impuestos`. Pick last month: attach the guide and type its amount, then "Marcar pago" and tap the
book row that paid it. While a month has an amount and no payment, the 08:00 summary says so. "Devoluciones" keeps the
export IGV refund requests until the bank inflow is marked. A mail with those files can be filed from `/correo` with
"Un mes de impuestos". The bot never declares, pays or works out a tax.

**The accountant's mail:** in "Ajustes" set the accountant's addresses ("Remitentes del correo de impuestos") and, if needed, the
subject words ("Palabras del asunto de impuestos", default "Impuesto"). The bot then files a verified tax mail's guide by itself, reads the amount, saves
the file you send back on that thread as the proof, and proposes the SUNAT bank line that matches a month (one tap
writes it). For a mail that came before the watch began, the month's card has "Buscar en el correo" (last 90 days);
the same search runs once by itself for a SUNAT line that fits no month.

**Owner checklist:**

1. Gastos is on.
2. "Módulos" → "Impuestos" → "Datos" → the folder, then "Encender".
3. `/impuestos`: open last month, attach the guide, type the amount, mark the payment.

## Optional: WhatsApp notices outside the 24-hour window

Leave `notices.whatsapp_template` (in `erp.yaml`) unset: each template message is paid. If ever wanted, it needs a template approved by
Meta (**[server]**) and "Ajustes" → "WhatsApp" → "Pago de WhatsApp" → "Pagar plantillas" (owner only).

## Optional and unused: the trial stack

**Not part of the turn-on (owner, 2026-12-15).** The live bot is used directly, with no test bot. `deploy/compose.trial.yml` and
`scripts/trial_secrets.py` stay in the repository, unused, until the owner says to delete them; nothing above needs them. What follows is kept only in case a second bot is wanted later.

A second instance on the same machine, for rehearsing a turn-on. It has its own Compose project (`invoicebot-trial`),
ports (8081, and 5433 for its database, both loopback only), database, volumes, config folder, secrets and test bot. Nothing of the live bot is mounted or published.

**What you still have to give:**

1. A **test bot** from BotFather (`/newbot`), and its token, typed by you in step 1 below. Never the real bot's: the
   trial would take over its webhook.
2. Your Telegram numeric id (step 4 shows it after you press Start in the test bot).
3. The ids of the Drive **ERP trial** folders and spreadsheets (the part of each link after `/folders/` or `/d/`). They
   go only into the trial's `erp.yaml` and `config.yaml`, never into the repository.
4. The Google OAuth client id and secret (the id goes in `config.yaml` under `google`, the secret in the store), and
   a sign-in for the trial (step 5).

**Set it up** (from the repository checkout):

```sh
export TRIAL_ROOT="$HOME/.local/share/invoicebot-trial"
C="podman compose -p invoicebot-trial -f deploy/docker-compose.yml -f deploy/compose.trial.yml"
```

1. `uv run python scripts/trial_secrets.py` asks for the test bot's token with hidden input and stores it, mode 600,
   encrypted with a new age identity. It also makes the webhook secret, the sender hash key and the database password (a mode 600 file in
   `$TRIAL_ROOT/db`, never a literal in the Compose files). It never shows them.
   A trial database made before this has the old password: `$C down -v` once (this also removes the trial's files and
   Google tokens), then start it again.
2. The first time only, copy the example config, then edit the copy:

   ```sh
   git archive HEAD config | tar -x --strip-components=1 -C "$TRIAL_ROOT/config"   # tracked files only
   cp -r <a clone of the ops repo>/stores <a clone of the ops repo>/portals "$TRIAL_ROOT/config/"   # the cards (D258)
   mv "$TRIAL_ROOT/config/example.yaml" "$TRIAL_ROOT/config/config.yaml"
   mv "$TRIAL_ROOT/config/erp.example.yaml" "$TRIAL_ROOT/config/erp.yaml"
   ```

   In `config.yaml`:
   - Keep `env: development` and `mail.send_enabled: false`. That stops the invoice (flow B) mail only.
   - Delete the `whatsapp_cloud` channel, set `enabled: true` on `telegram`, set `preferred_channel: telegram`, and put
     your id in your profile's `telegram_user_id`.
   - Set `google.accounts.owner` to the Gmail address you sign in with, and `invoices_a` too: the flow's
     `email_inbox` needs it.
   - Under `flows`, `personal_google`, `sinks`: set `root_folder_id` and `spreadsheet_id` to trial copies, or delete
     those two sinks. Do the same for the sheet sink of `personal_dni`.
   - Do not add `microsoft_*` or `sunat_*` secrets to the trial store: without them it cannot reach OneDrive (backups
     included), Outlook or SOL.

   In `erp.yaml`, turn on the module under test and use only the trial copies' ids. Never start from the live `erp.yaml`.
   The ERP mail has its own switch, apart from `mail.send_enabled` of `config.yaml` (which stops the invoice mail
   only). In `erp.yaml`, `mail.send_enabled` is off unless you set it: with it off, every "Enviar" of Ventas, Compras
   and Embarques saves the mail as a Gmail draft and says `no salió nada`. To rehearse real sends, turn it on and list
   the only addresses a mail may go to (your own test customer, supplier and forwarder; never real ones, and never in
   the repository):

   ```yaml
   mail:
     account: owner
     send_enabled: true
     send_only_to:
       [cliente@example.com, proveedor@example.com, agente@example.com]
   ```

   With the list set, a mail with any other address among its To or CC is held whole as a draft (the copy the bot
   adds for the person who pressed "Enviar" goes along only if the list names that person's Correo; otherwise the
   copy is left off and the rest of the mail is sent). Without the list, `send_enabled: true` sends to anyone.
   The live `erp.yaml` keeps `send_enabled` off until you turn ERP mail on for real. The check
   (`scripts/check_erp_config.py`) refuses a `send_only_to` entry that is not a plain address, naming the key and not
   the value.
   The policy is read when the app starts: after you change either key, `$C restart app` (a config reload restarts it
   too). Held mails leave their drafts in Gmail; send them by hand only if you mean to.

3. The example also needs `google_client_secret` and `github_app_private_key` to start. Add them to the master store,
   then publish it to the containers (Enter keeps the token). A made-up text such as `ensayo` is enough for GitHub:

   ```sh
   uv run python scripts/secrets_edit.py "$TRIAL_ROOT/secrets.age" --identity "$TRIAL_ROOT/age-identity.txt"
   uv run python scripts/trial_secrets.py
   ```

4. Start it, then check it:

   ```sh
   $C build app
   $C run --rm app alembic upgrade head
   $C up -d
   curl -s http://127.0.0.1:8081/health                 # {"status":"ok","db":"ok"}
   $C exec app invoicebot telegram ids                  # after you press Start in the test bot
   ```

5. Google sign-in, on the host. The token lands in a new temporary folder; copy it into the trial app:

   ```sh
   export DATA_DIR="$(mktemp -d)"
   DATABASE_URL="postgresql://invoicebot:$(cat "$TRIAL_ROOT/db/postgres-password")@localhost:5433/invoicebot" CONFIG_PATH="$TRIAL_ROOT/config/config.yaml" \
       SECRETS_PATH="$TRIAL_ROOT/secrets.age" AGE_IDENTITY_PATH="$TRIAL_ROOT/age-identity.txt" \
       uv run invoicebot auth-google --account owner
   $C cp "$DATA_DIR/tokens/." app:/data/tokens/
   $C exec -u 0 app sh -c 'chown bot /data/tokens/*.google.age && chmod 600 /data/tokens/*.google.age'
   $C restart app
   rm -rf "$DATA_DIR"; unset DATA_DIR
   ```

6. Give Telegram a public address with a second quick tunnel. Keep the `--metrics` port: the live tunnel's scripts read
   the default one, and could point the real bot at the trial.

   ```sh
   $C exec app invoicebot telegram webhook --info      # must show no URL yet
   cloudflared tunnel --url http://127.0.0.1:8081 --metrics 127.0.0.1:20299      # leave it open
   $C exec app invoicebot telegram webhook --url https://<the printed host>/webhook/telegram
   ```

   If `--info` already shows a URL on a new test bot, stop: it is probably the real bot's token. Run step 1 again with
   the test bot's.

**Stop it:** `$C down` keeps its data; `$C down -v` deletes the trial database and files only.

## Google sign-in from the chat

`/admin` → "Ajustes" → "Google" connects an account, also after a token expires. It needs a one-time server setup
([accounts](accounts.md#connect-google-from-the-chat-r-k42)); until then the server sign-in is the way. The catalog
first load's read permissions are only asked by the server sign-in (`--catalog-load`).

Keep on the server: secrets (bank passwords, API keys, tokens), first loads, deploys, backups and restores.

## Before real data: clearing the trial records

For the day testing on copies ends. **The owner approves before any run**, and says which of the three blocks go:
the ERP modules (always together), the invoices read by capture, and the catalog (**only together with ERP**). All commands are **[server]**, from
the repository checkout, in one terminal. It cannot be undone except by restoring the dump of step 3.

### What is cleared and what stays

| Block   | Cleared                                                                                                                                                                                                                                                              |
| ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| ERP     | bank statements and lines; expenses; receipts; quotations and payments (`sales_*`, `results_rates`); shipments (`exports_*` records, with the carriers, vehicles and drivers it remembered); purchases; inbox mail; quotation numbers, mail threads and held notices |
| Capture | invoices with their files, jobs, payments, batches, inbound messages and outbox                                                                                                                                                                                      |
| Catalog | products, suppliers, customers, prices and their history. **Only if what was loaded is not real**                                                                                                                                                                    |

Stays in every case: people, areas, sign-ins and invitations (`k_people`, `k_grants`, `whatsapp_user_ids`), settings
and texts (`k_settings`, `k_texts`, `exports_images`), catalog groups and categories, learned portals and links,
`padron`, `kv`, `ops_state`, `gaps`, `k_audit`, `api_tokens`, `event_subscribers`, the production invoice series, every
other table the SQL below does not name, and the list of mail already handled (`k_mail_cursor`, `k_mail_seen`,
`bank_mail_files`), so trial mails are not read again. A **real** mail or bank statement that arrived during the trial
is not read again either: forward it once more afterwards. Secrets and Google tokens are not in these tables. Never
run `compose down -v`: it deletes the database volume and the data volume, where the tokens are.

The ERP tables point at each other, partly without a foreign key, so clear that block whole, never one module.

### Outside the database

Nothing below is deleted by these steps. What you remove, remove by hand; what you keep, stops being read once the
settings point elsewhere (step 6).

| Module                 | Trial items                                                                                                                                            |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `bank`                 | renamed PDFs in the statements folder copy                                                                                                             |
| `expenses`             | folders in the invoices folder copy; rows in the Gastos book copy; the accountants' copy tab                                                           |
| `sales`                | quotation PDFs in the operations folder copy; the proforma Sheet copy; drafts and test mail in Gmail                                                   |
| `exports`, `purchases` | shipment and supplier files in the operations folder copy; drafts and test mail in Gmail                                                               |
| capture                | invoices already mailed to the accountant and files uploaded to OneDrive. Sent mail stays sent, and a cleared invoice sent in again is delivered again |

Files of the cleared records on the data volume are harmless; the nightly housekeeping removes the invoice folders.
Older backups still hold the trial records.

### Steps

1. **[/admin]** "Módulos" → "Apagar" for every module (`receipts` before `expenses`). Otherwise the Gastos sync copies
   the trial book's rows back into the empty tables. From here until step 6 send nothing to the bot.
2. Set the variables and check nothing is waiting. `outbox`, `jobs` and `mail` must be 0; if not, wait and look again.
   Work planned for later is not counted: the capture block drops it, otherwise it stays. `held` (notices waiting for
   someone to write on WhatsApp) and `held_files` (files waiting for an answer) must be 0 too, **unless both the ERP
   and the capture blocks are cleared**: clearing only one loses or misfiles the other's.

   ```sh
   set -o pipefail
   eval "$(./deploy/deploy-live.sh --print-env | sed 's/^/export /')"
   service() { podman ps -q --filter "label=com.docker.compose.project=$COMPOSE_PROJECT" \
       --filter "label=com.docker.compose.service=$1"; }
   PG=$(service postgres); TAG=$(cat "$STATE_DIR/current_tag"); APP=$(service app)
   live() { podman exec -i "$PG" psql -U invoicebot -d invoicebot -v ON_ERROR_STOP=1 "$@"; }
   live -c "SELECT (SELECT count(*) FROM outbox WHERE state = 'pending' AND run_after <= now()) AS outbox,
       (SELECT count(*) FROM jobs WHERE run_after <= now() OR lease_until > now()) AS jobs,
       (SELECT count(*) FROM k_mail_sends WHERE state = 'sending') AS mail,
       (SELECT count(*) FROM k_held_messages WHERE released_at IS NULL) AS held,
       (SELECT count(*) FROM held_files) AS held_files"
   ```

   Then stop the app:

   ```sh
   podman stop "$APP"
   ```

3. Back up, and prove the dump restores on the **dev** Postgres. The nightly dump is not enough: it leaves out `kv`
   and `padron` (D119). The file holds real names and settings; keep it private and `shred -u` it once the bot has
   run well on real data.

   ```sh
   (umask 077; podman exec "$PG" pg_dump -U invoicebot -Fc invoicebot > "$BACKUP_DIR/before-clear.dump")
   DEV=invoicebot-postgres-1
   podman exec "$DEV" createdb -U invoicebot clear_check \
       && podman exec -i "$DEV" pg_restore -U invoicebot --no-owner -d clear_check < "$BACKUP_DIR/before-clear.dump" \
       && echo restored
   podman exec "$DEV" dropdb -U invoicebot clear_check
   ```

   Go on only if it printed `restored`.

4. Count every table, and stop if the last query is not 0: a production number is taken even before SUNAT answers,
   and one SUNAT has is final, so ask first.

   ```sh
   counts() { live -At -F' ' -c "SELECT table_name, (xpath('/row/c/text()', query_to_xml(
       format('SELECT count(*) AS c FROM public.%I', table_name), false, true, '')))[1]
       FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1"; }
   counts > /tmp/before.txt
   live -c "SELECT count(*) FROM exports_issues WHERE environment = 'production'"
   ```

5. Save the SQL below as `/tmp/clear.sql`, **delete the blocks the owner did not approve**, and run it. It is one
   transaction: an error changes nothing. There is no `CASCADE` on purpose: Postgres refuses a list that misses a table
   pointing into it, so do not add `CASCADE` to get past that error (a later migration may have added a table: place it
   in a list first). Ids are not restarted, so an old chat button never lands on a new record.

   ```sql
   -- ERP block (always whole)
   TRUNCATE
       bank_statements, bank_lines, bank_closed_months,
       expenses_expenses, expenses_payments, expenses_documents, expenses_book_rows,
       expenses_containers, expenses_months, expenses_checks,
       receipts_claims,
       sales_quotes, sales_versions, sales_lines, sales_events, sales_receipts, sales_shares,
       sales_mail_requests, results_rates,
       exports_operations, exports_documents, exports_files, exports_issues, exports_mail,
       exports_reminders, exports_units, exports_weights, exports_asked, exports_remembered,
       purchases_requests, purchases_versions, purchases_lines, purchases_events,
       purchases_credit_notes, purchases_merma, purchases_payments, purchases_fetched,
       inbox_mail,
       k_numbers, k_mail_sends, k_mail_threads, k_mail_failures, k_notice_holds, k_notice_sent,
       k_held_messages, k_held_template, k_focus;
   DELETE FROM exports_series WHERE environment = 'test';

   -- Capture block
   TRUNCATE
       invoices, files, jobs, messages, outbox, events, batches, payments, payment_proposals,
       pending_actions, llm_usage, fetch_attempts, invoice_gaps, mail_jobs, upload_rejections,
       portal_candidates, portal_captchas, portal_probes, held_files;

   -- Catalog block (never without the ERP block above: it would clear expenses and leave the rest pointing at nothing)
   ALTER TABLE catalog_prices DISABLE TRIGGER catalog_prices_no_truncate;
   TRUNCATE
       catalog_products, catalog_aliases, catalog_prices, catalog_doubts,
       catalog_parties, catalog_branches, catalog_contacts, catalog_party_categories,
       catalog_customer_reps, exports_representatives, expenses_expenses, expenses_payments,
       expenses_documents, expenses_book_rows, expenses_containers, receipts_claims;
   ALTER TABLE catalog_prices ENABLE TRIGGER catalog_prices_no_truncate;
   DELETE FROM catalog_versions WHERE kind NOT IN ('category', 'group');
   ```

   ```sh
   live -1 -f - < /tmp/clear.sql && counts > /tmp/after.txt && diff /tmp/before.txt /tmp/after.txt
   ```

   In the `diff`, only cleared tables changed, each to 0 (`exports_series` and `catalog_versions` may keep rows).
   People, settings and texts must not appear in it.

6. Start the app, then point the bot at the real things **before** turning anything on:

   ```sh
   ./deploy/deploy-live.sh "$TAG" && rm /tmp/clear.sql /tmp/before.txt /tmp/after.txt
   ```

   - **[/admin]** "Datos" and "Ajustes": the statements folder, the invoices folder, the Gastos book, tab and first
     row, the accountants' copy, the operations folder, the proforma and its tab, the bank accounts, and the
     forwarder's addresses.
   - `erp.yaml`: the same items where set there, and `mail.send_only_to` / `send_enabled` (only on the owner's word).
   - Then "Encender" one module at a time. The first Gastos sync records the real book's rows as the owner's.

7. Check: "Gastos", "Ventas" and "Compras" list nothing (or only the real book's rows), and one test photo of an
   invoice is answered.

To undo, do it the same day: the nightly housekeeping deletes the files of cleared invoices, and the dump holds rows
only. Stop the app, load the dump into a new database, then continue [restore a backup](host.md#7-restore-a-backup)
step 4 from "Read before starting the app", skipping its `shred` of `/tmp/db.dump`.

```sh
set -o pipefail   # a new terminal is fine; step 6 replaced the app container, so look it up again
eval "$(./deploy/deploy-live.sh --print-env | sed 's/^/export /')"
service() { podman ps -q --filter "label=com.docker.compose.project=$COMPOSE_PROJECT" \
    --filter "label=com.docker.compose.service=$1"; }
PG=$(service postgres); TAG=$(cat "$STATE_DIR/current_tag")
podman stop "$(service app)" \
    && podman exec "$PG" createdb -U invoicebot invoicebot_new \
    && podman exec -i "$PG" pg_restore -U invoicebot --no-owner -d invoicebot_new < "$BACKUP_DIR/before-clear.dump" \
    && echo restored
```
