# ERP modules: day-to-day settings and procedures

Module settings, Mensajes, Ajustes, Catálogo, Gastos, Estados de cuenta, Recibos, quotations, Compras, Embarques.

Shared shell variables (`LIVE_ROOT`, `APP`) and what **reload** means are defined in [the manual index](README.md#conventions).

## 19. ERP modules (R-K17, R-K18, R-K24)

The order to turn the modules on, and what each one needs, is in [turn-on.md](turn-on.md).

The ERP modules sit in front of capture; capture works the same with every module off.

1. **Turn a module on.** `/admin` → **Módulos** → the module → **Datos** if it needs values, then **Encender**
   ([turn-on.md](turn-on.md)). The bot restarts by itself. The first time, copy `config/erp.example.yaml` to
   `$LIVE_ROOT/config/erp.yaml`, beside `config.yaml`, with `enabled: [admin]`. A hand edit of that file is read only
   at startup: check it, then restart:

   ```sh
   uv run python scripts/check_erp_config.py "$LIVE_ROOT/config/erp.yaml"
   podman restart -t 100 "$APP"
   ```

   The check reads the file and, if there is one, the `config.yaml` beside it (its Google accounts), and what was chosen in the chat only where `DATABASE_URL` is set, as in the container; it prints `ok` or every module's problem. A missing file means no module is on; a bad value turns off its
   module alone, and only a file wrong as a whole turns every module off.

   What was chosen in the chat is a row of `k_settings` (`switch/<module>`, `setup/<path>`) and wins over the file.
   To go back to the file, the owner uses **Original** on the module's card or in its **Datos**. If the chat cannot be
   used, delete the row and restart (`PG` as in step 4):

   ```sh
   podman exec "$PG" psql -U invoicebot -d invoicebot -c "DELETE FROM k_settings WHERE key = 'switch/<module>'"
   ```

2. **Publish the Menú.** The bot does it at each start. By hand, each person with a Telegram id gets the commands
   of the areas they hold:

   ```sh
   podman exec "$APP" invoicebot telegram commands
   ```

   A grant, a removal, a cover or a used invite republishes the affected person's Menú by itself (R-K24); run the
   command when a Menú looks wrong, after a deploy, or after a cover ends on its date (below). It republishes
   every Menú, the database people's included.

3. **Give someone an area.** As the owner or an admin, send `/admin`, tap **Permisos**, **Ver permisos**, pick the
   person, then **Dar <área>** or **Quitar <área>**. The owner and config admins always hold every area; taking one from them
   answers AD-007 and changes nothing.
4. **Read the audit.** Every change is one row in `k_audit`:

   ```sh
   PG=$(podman ps -q --filter label=com.docker.compose.project=invoicebot-live \
       --filter label=com.docker.compose.service=postgres)
   podman exec "$PG" psql -U invoicebot invoicebot \
       -c "SELECT at, actor_profile_id, module, action, subject, detail FROM k_audit ORDER BY at DESC LIMIT 20"
   ```

5. **Set the bot's username for invite links.** Telegram invites are `https://t.me/<bot>?start=inv-<code>` links,
   so `erp.yaml` needs the bot's username, without the `@` (E-D012):

   ```yaml
   telegram_bot_username: EjemploBot
   ```

   Check and restart as in step 1. Without it, an invite offers only WhatsApp.

6. **Invite someone.** Send `/admin`, tap **Personas**, then **Invitar**. Type the person's name, tick their areas,
   tap **Listo**, then pick the channel:
   - **Telegram:** the bot answers with a link. Send it to the person yourself; it works once, for 24 hours. When
     they open it the bot greets them, tells you, and publishes their Menú.
   - **WhatsApp:** share their contact card, or type their number with the country code (`51987654321`; a `+` and
     spaces are fine). A 9-digit mobile without the code is shown back as `+51…` and added only when you confirm
     it. From the confirmation, or their card under **Permisos**, **Vincular Telegram** adds that channel too. The
     person exists at once, but the bot does not write to them first: outside WhatsApp's 24-hour window it holds what it
     has to say (E-D220). Tell them to send the bot any message; from then on it answers them.
     Or tap **No tengo el número**: with `whatsapp_bot_number: '51999999999'` (the bot's own number) in
     `erp.yaml` you get a `wa.me` link to forward, and they only press send; without it you get a code they type.
     "Vincular WhatsApp" on a person answers the same way (R-K27).
   - **Nobody invited:** when a stranger writes to the bot they get one short answer and you get **Aprobar** /
     **Rechazar**. Aprobar asks their areas. Rechazar is final: you are not asked about that sender again. At most
     10 requests wait at once, 20 arrive per day, and one expires after 7 days (`join_requests` in `erp.yaml`).
     On WhatsApp, while paying is off, approve within 24 hours of their message; after that the welcome waits
     until they write again.
   - Codes open during the deploy of this version stop working: give a new one (E-D222).

**Late WhatsApp notices cost nothing (E-D220).** Keep no payment card on the WhatsApp account. A notice outside the
24-hour window goes to the person's Telegram, or waits until they write on WhatsApp. If you ever add a card and
approve the templates, switch them on with `/admin` → **Ajustes** → **WhatsApp** → **Pago de WhatsApp**.

7. **Leave someone in charge.** Send `/admin`, tap **Permisos**, then **Dejar a cargo**. Pick whose work it is
   (yours or a person's), then who takes it, then the last day as `dd/mm`. The bot lists the areas that pass over;
   tap **Confirmar**. You, the holder and the person whose work it is each get a notice. The cover ends at 00:00 of
   the day after the chosen date, in the owner's time zone (E-D013).
   - **End it early:** **Permisos**, **Ver permisos**, the holder, then **Terminar encargo**.
   - **When it ends on its date** no Menú is republished: the holder keeps the area's entry, and tapping it answers
     that they no longer have access (K-002). Run `invoicebot telegram commands` (step 2) to tidy the Menús.

### Mensajes (admin spec R-A1 to R-A15)

The texts the ERP modules send are changed in the chat: `/admin` → Mensajes. Only a person with the `admin` area
sees it. A change applies from the next message, with no restart; "Original" goes back to the text in the code. Only
changed texts are stored, in `k_texts`, and each change has an audit row.

After a deploy that changes a default's placeholders, the stored text is no longer used (the row stays) and the log
line `stored_texts_unused` names its id. Open the message in Mensajes and change it again.

Buttons, list rows, the words the messages are filled with and the descriptions in Telegram's Menú are changed
there too. A changed Menú description is published
again at once.

### How-to cards (R-K41)

A person with a module's area can open a short how-to card for their role. Each card is a command of that module's
Menú, so it is on only while the module is on, and a person without the area is refused as for any command.

| Command           | Who gets it                                                    | Card text | Menú line |
| ----------------- | -------------------------------------------------------------- | --------- | --------- |
| `/guia_admin`     | a person with the Admin area                                   | K-021     | K-024     |
| `/guia_compras`   | a person with the Compras area (the card also covers Catálogo) | K-022     | K-025     |
| `/guia_embarques` | a person with the Embarques area                               | K-023     | K-026     |
| `/guia_recibos`   | a person with the Recibos area                                 | K-027     | K-030     |
| `/guia_gastos`    | a person with the Gastos area                                  | K-028     | K-031     |
| `/guia_ventas`    | a person with the Ventas area                                  | K-029     | K-032     |

The owner rewords a card in `/admin` → Mensajes → the id (K-021 to K-023 and K-027 to K-029); K-024 to K-026 and K-030 to K-032 are the Menú descriptions,
changed there too. The commands and ids are in `src/invoicebot/kernel/guides.py`; a command added there needs its
row here (`tests/unit/test_docs_manual.py`).

### Ajustes (admin spec R-A16 to R-A21)

The Gastos book, its first row, the accountants' copy, the `Facturas` folder and the statements folder are changed in
`/admin` → Ajustes → Archivos: send the file's or folder's address, and for a spreadsheet pick the tab. The change is
refused unless the file belongs to the Google account in `erp.yaml` (`modules.expenses.account`, the owner's), so a file
shared by someone else or kept in a shared drive is not taken, and the bot can write in it. The accountants' copy also
needs an empty tab, or the one the bot wrote last: it replaces that whole tab. Checking only reads. It applies from the
next message or run, with no restart; "Original" goes back to the value in `erp.yaml`, which is not checked.

Before changing the `Facturas` folder, move its year folders into the new one: older expenses are looked for under the
folder in use, so the monthly check would report them as missing.

A change is stored in `k_settings` and wins over `erp.yaml`, so editing the file does not move a changed setting. After
a deploy that tightens a check, a stored value that no longer passes is not used and the log names its key.

Ajustes also edits percentages, short texts, times, choices (an account among them) and lists of pairs, in the groups
Horarios, Ventas, Compras, Gastos and Embarques. A group with no setting of an enabled module stays hidden. A time changed after
today's run applies from tomorrow. A list of pairs is added to and removed from one pair at a time.

Horarios holds the time of the daily expense tasks, of the statements reminder and of the SUNAT recheck, and the days of
the month of the reminder and of the month check. Gastos holds how many days before an expense its invoice is looked
for. The values in `erp.yaml` are only the defaults (admin spec R-A25).

Empresa holds the company's own anexos, added and removed one at a time (admin spec R-A26). Cuentas, shown with `bank`
on, changes an account's name, book code and whether it is on (R-A27); rows already in the book keep their old code, so
the check of a past month compares the new code with them. A new account is added in
**Módulos** → Estados de cuenta → Datos → Nueva cuenta (R-A34), which asks only the bank, currency, last four digits and
first month and derives the code, name, book code, folders and password, or in `erp.yaml`; its other fields are changed
where it was added (one added in the chat is redone by removing it with "Original" and adding it again). A changed account is stored as `bank.accounts.<code>` and Gastos reads it even with `bank` off.

### A person's e-mail (admin spec R-A22)

`/admin` → Permisos → Ver permisos → the person → Correo: send one address, or `-` to remove it. It is stored in
`k_people.email`; the audit row says the field changed and never holds the address. When you change someone else's, the bot tells them
who did it and the address (`AD-033`, `AD-034`). Quotation mail copies it (R-Q14).

### Cotizaciones: host settings (mvp2b spec R-Q2)

Optional keys of `erp.yaml`, shown in `config/erp.example.yaml`. Add them only once the image that knows them
is running: an older image refuses an unknown key and starts with **every** ERP module off. For the same reason,
remove them before rolling back to such an image.

- `mail.account`: the Google account of the company mailbox. Pin its address in `config.yaml`'s `google.accounts`,
  add the key, then sign the account in again ([§1](accounts.md#1-re-authorize-google-and-microsoft)) so the stored token gets the scopes to read, draft and send.
  `mail.poll_minutes` defaults to 5. If it is also the account of Gastos or the statements, that one stored token
  can read and send the company's mail as well as use Drive and Sheets. Add the key only when a module that uses
  mail is turned on.
- `mail.send_enabled` (default `false`) and `mail.send_only_to`: while `send_enabled` is off, Ventas, Compras and
  Embarques only save a Gmail draft; see [turn-on.md](turn-on.md).
- `operations_folder_id`: the Drive folder that holds one folder per quotation and purchase.
- `notices.whatsapp_template` (`name`, `language`): the template Meta approved for pending notices.

To register that template in Meta (P7): category utility, a body with **no variables**, and exactly one quick-reply
button, for example "Ver avisos". The bot sends the button's payload itself, so a template without the button is
refused. `language` must be the code Meta approved. The template is paid, so it is sent only while "Pago de
WhatsApp" is on (E-D220): then an ERP message to someone who has not written for 24 hours is held, the template is
sent once, and everything held goes out when they write or press the button. While it is off, or without the key,
nothing is announced: the message goes to their Telegram, or waits until they write.

Migration `0033` adds columns to the Gastos tables. An older image reads those rows whole and fails on the new
columns, so before rolling back to one, take `expenses` out of `enabled`. Capture and the other modules are not
affected.

### Catálogo (R-C1, R-C21, E-D025, E-D026)

Suppliers, customers, categories, products and prices, under **Admin → Catálogo** or the Menú command
`/catalogo`. Both need the area **Catálogo** (R-C1).

- **Historial and Restaurar versión (R-C27).** A card's and the home's **Historial** list a record's versions; open one and
  press **Restaurar versión** to put the record back as it was (it asks first, and the restore is a new version).
  A removed or hidden record comes back the same way. [§7b](host.md#7b-get-one-table-or-one-record-back-from-a-dump-r-c27) gets a record back from a nightly dump.

- **Turn it on.** In `$LIVE_ROOT/config/erp.yaml`, set `enabled: [admin, catalog]`, then check and restart as in
  step 1. The check also reads `modules.catalog` and its dictionary. Every setting has a default;
  `config/erp.example.yaml` shows them.
- **RUC lookups use the fake** until `sunat.port: mk_sunat` is set ([§20](sunat.md#20-perunio-r-s6-r-s7-e-d018), [§22](sunat.md#22-sunat-port-r-s1-r-s4-r-s5)) or the owner turns on "SUNAT" in `/admin`. With
  `port: fake` and no `fake_data` (production allows none), the fake knows no taxpayer: every new valid RUC answers
  CA-005 ("SUNAT no tiene el RUC"), so no supplier can be added by RUC yet. A development config can list test
  taxpayers in `sunat.fake_data`.
- **An outage doesn't block a supplier.** When SUNAT doesn't answer, the bot asks for a name and saves the supplier
  as "sin verificar" (CA-007). Every day at `recheck_at` (default `07:00`, the owner's time zone) it asks again for
  each one, and tells the owner about each one it verifies (CA-009). If SUNAT is still down or blocked, it stops and
  retries the next day. For a RUC that SUNAT doesn't know, the log says `supplier recheck: not in the padrón yet` with a count.
- **Matcher settings (E-D025)** are under `modules.catalog` in `erp.yaml`: `alias_threshold` (0.9),
  `doubt_threshold` (0.7), `word_threshold` (0.9: two words at least this close, as a character ratio from 0 to 1,
  count as the same word), `dictionary` and `company_anexos`. `dictionary: null` uses the built-in
  `src/invoicebot/modules/catalog/dictionary.yaml`. For your own copy, put it beside `erp.yaml` and give the path
  the app sees, `/app/runtime-config/<file>`. That path exists only in the container, so check with
  `podman exec "$APP" python scripts/check_erp_config.py /app/runtime-config/erp.yaml`. Restart after a change: the
  file is read at startup. The next match applies it to old aliases too, because it rebuilds each key from the
  stored text.
- **`company_anexos` (R-C9)** lists the company's own anexos: each entry has a 4-digit `code` and an `address` of 1 to
  120 characters, at most 8 entries and no repeated code. Take the real values from the company's Ficha RUC (SUNAT
  SOL) and put them only in the live `erp.yaml`. An empty or missing list means branches are saved without an anexo.
  `erp.yaml` is read only at startup: after an edit, run `scripts/check_erp_config.py` on the file, then restart. A
  bad list makes `CatalogSettings.from_erp` raise `ValidationError`, and the catalog stays off.
- **Prices are append-only (E-D026):** a correction is a new row. Today the `catalog_prices` triggers enforce this,
  because the bot connects as the Postgres superuser `invoicebot`, and grants don't bind a superuser. Once the bot
  runs as a non-superuser role, the revoked grant refuses changes too. This lists the table's grants (`PG` as in
  step 4); `UPDATE`, `DELETE` and `TRUNCATE` must be absent:

  ```sh
  podman exec "$PG" psql -U invoicebot invoicebot \
      -c "SELECT a.grantee::regrole, a.privilege_type FROM pg_class c, aclexplode(c.relacl) a
          WHERE c.oid = 'catalog_prices'::regclass ORDER BY 1, 2"
  ```

- **First load.** Importing the existing catalog from the company Drive and mailbox: see "Catálogo: primera carga" below.

#### Give or take away "Catálogo" (R-C1, R-C18)

As the owner or an admin: `/admin`, **Permisos**, **Ver permisos**, the person, then **Dar Catálogo** or **Quitar
Catálogo** (step 3). An invite never offers it, because the link works for whoever opens it; give it after the
person exists. A cover ("Dejar a cargo") passes it on like any other business area, a cover of the owner's work
included.

- It allows every catalog action except editing a supplier's bank account, which stays with `admin`.
- It does not open `/admin`. Their catalog home ends in **Salir**.
- The owner and every profile with `admin: true` hold it already. An admin granted from **Permisos** needs
  **Catálogo** granted too.
- Someone who also sends invoices stays a config profile **without** `admin: true`, which would give them every
  area.
- After **Quitar Catálogo**, a catalog button still on their screen answers that they have no access (K-002).

#### Cleanup tools

- **Contacts and branches.** On a supplier's **Contactos** or **Sedes**, **Editar o quitar** picks one. Editing
  asks its questions again and keeps the same row; a branch keeps its anexo when SUNAT's list can't be read.
  Removing asks first and only hides the row; the supplier's **Historial** → **Restaurar versión** brings it back (R-C27): pick the
  version just before the removal, because later changes to the supplier are undone too. The
  new audit rows name the changed fields, never a contact's email or phone.
- **Ocultas.** Hiding a category asks first and says how many products and suppliers use it; they keep it. The
  name stays taken in its group. **Categorías → Ocultas** lists the hidden ones; tapping one shows it again.
- **Separar** (a product's **Otros nombres**, on a product marked "unido"). The other product comes back with its
  own names and its own price rows, the name copies the merge added are removed, and the pair is never asked about
  again. Prices added and doubts moved after the merge stay with the product you separated it from. A merge made
  inside another is undone from the outside first.
- **Hacer producto** (a name in **Otros nombres**). The name becomes its own product with the same category, units
  and factor, marked as distinct from the one it came from, so the matcher doesn't join it again. Prices already
  recorded under that name stay with the first product: price rows are never moved.
- **Quitar** (the same screen). The name goes; the matcher can still join a similar text to the product later. Use
  **Hacer producto** to prevent that.

#### What one person changed (R-C19)

Replace `p-1` with the person's profile id (`PG` as in step 4). The transaction is read-only:

```sh
podman exec "$PG" psql -U invoicebot invoicebot \
    -c "BEGIN READ ONLY" \
    -c "SELECT at, action, subject, detail FROM k_audit WHERE actor_profile_id = 'p-1' ORDER BY at, id" \
    -c "COMMIT"
```

#### Before real data (pre-prod gate)

All must hold before the first load (E3b) or any real information:

1. The catalog's cleanup tools (E3a part 3) and part 4 are merged, and the SUNAT adapter is in place; without it no
   supplier is saved.
2. Done on the live bot (decided 2026-12-15, [turn-on](turn-on.md)). Real data is handled inline only and never sent
   to the `mk-exec` worker.
3. The clerk's profile has no `admin: true`; the owner gives "Catálogo" from **Permisos**.
4. On the clerk's own phone, by hand: `/catalogo` opens the home ending in **Salir** and `/admin` stays closed; a
   supplier card offers no bank account; merge, separate, make a name a product, hide and show a product and a
   category, answer a doubt, edit and remove a contact. Then a `--dry-run` of the load, the load, and one real merge
   undone.
5. The owner reads that person's `k_audit` rows with the query above.

#### Catálogo: primera carga (R-C23, R-C24)

Do not load before the pre-prod gate above holds ([its origin](../plan-erp-catalog-3.md)).

Before the first run, on the server:

1. `sunat.port: mk_sunat` ([§22](sunat.md#22-sunat-port-r-s1-r-s4-r-s5)), and one padrón refresh with addresses ([§9](sunat.md#9-refresh-the-padrón-by-hand)). Never
   load before the port works: suppliers would be saved unverified (E-D072). Keep the load out of the padrón refresh
   window.
2. The `modules.catalog.load` section in `$LIVE_ROOT/config/erp.yaml`: the account, the sources and the mail query
   (see `config/erp.example.yaml`). Real folder names, queries and RUCs stay out of the repo.
   Limit `mail_query` to known senders (`from:`), so mail from anyone else is never loaded.
   `from:` matches the header the sender wrote, which can be forged, so the load also reads Gmail's
   `Authentication-Results` (as `company_mail._verified` does) and skips a message without a DMARC pass, or a DKIM pass
   for the sender's own domain. Each skipped message shows in the dry run and the real run as
   `mensaje del correo: remitente sin DMARC ni DKIM` (counted in "archivos omitidos", no sender text). Review that
   list before a mail load: a legitimate supplier on a domain without DMARC or DKIM is skipped too. The free SUNAT
   invoice-validity lookup tying each invoice to its RUC is not built (it checks the invoice total, not each line's
   price) (see [security.md](security.md)).
   List under `service_rucs` the suppliers that bill services (saved, no products) and under `ignored_rucs` those
   whose bills are not company purchases (nothing saved) (E-D076). Check the dry run's counts against the lists.
3. Consent to read Drive and Gmail. Follow the Google recipe of [§1](accounts.md#1-re-authorize-google-and-microsoft) with the command below; `podman unshare` is needed
   because the age identity belongs to the container's user.

   ```sh
   podman unshare "$(command -v uv)" run invoicebot auth-google --account owner --catalog-load
   ```

   Tick every box. A later `auth-google` without `--catalog-load` drops the read scopes.

Then, with the id of the Drive root folder (the end of its URL):

1. Dry run: `podman exec "$APP" invoicebot catalog-load --drive <root id> --dry-run`. It writes nothing.
2. Load: the same command without `--dry-run`. Its counts equal the dry run's, and the owner gets CA-030 in the chat.
3. Run it once more: every "nuevos" and "nuevas" count must be 0.
4. Read the skipped files in the terminal. PDFs and images are only counted: add what matters from the chat.
   `formato no leído` is another type the load does not read. For any other reason, fix the file and run again; a
   repeat adds nothing twice.
5. When the load is done, remove the app's access in the Google account's security page, then sign in again without
   `--catalog-load` ([§1](accounts.md#1-re-authorize-google-and-microsoft)) for every account name of that address. Otherwise the old token with read access stays valid.

#### Load from a seed file (R-C28)

When the owner has a reviewed `seed.json` (schema v1, in the spec), the catalog loads from it with no Google sign-in.
It reads only that file and the SUNAT port; an owner profile must be set, since it is the author of every row.

1. Copy it in, run, and remove it. Whatever the result, remove the file at the end:

   ```sh
   podman cp seed.json "$APP":/tmp/seed.json
   podman exec "$APP" invoicebot catalog-import --file /tmp/seed.json --dry-run
   podman exec "$APP" invoicebot catalog-import --file /tmp/seed.json
   podman exec "$APP" rm /tmp/seed.json
   ```

2. A refused file lists every problem by place (`products.3.currency: literal_error`), never by value. Fix and rerun.
3. The dry run's counts equal the real run's; a second real run shows every "nuevos" and "nuevas" at 0.
4. The owner gets the load report (CA-030) and then the file's doubts as one list in the chat.
5. **Undo.** Nothing is deleted by hand. Each record has a history: open it in the chat (**Historial** on a card, or the
   home's), pick the version before the import and **Restaurar versión** (R-C27). A supplier the import added is
   hidden the same way. Prices and aliases are not in a version (E-D690).

### Gastos (R-G1–R-G28)

One record per expense (`G-YYYY-MM-NN`) with its Facturas folder, its rows in the bank book, the accountants' copy
and the monthly check, under the Menú command `/gastos`. It needs the area **Gastos**: the owner and every
`admin: true` profile hold it, anyone else gets it from **Permisos** (step 3) or an invite.

- **What it writes in your files.** New folders and files under `Facturas`; rows in the book tab (columns A to G),
  and later the concept (column C) of its own rows; the whole accountants' copy tab, which receives the book's columns A to M. It never deletes or
  renames anything it did not create.
- **Where a book row goes (R-G15).** By its date: the bot inserts the row under the last row dated on or before it
  (and under any undated rows right below that one), and the rows under it move one down. A row that no dated row
  comes after is written at the end, with no insert; so is a row with no date or dated before the whole book.
- **A captured receipt paid by the bank, registered at once (R-G76).** While a receipt waits for a statement, its
  texts carry "Pagada por el banco" before "Fue en efectivo": the person says the debit or credit card or a transfer
  paid it, names the account when several of its currency exist, and the expense opens now with one payment from that
  account and no bank line. The statement links its line later, by itself; if the statements of the payment's months
  are all in and none shows it, the person is told once (GA-723) and changes the payment from the expense's card.
- **The payment proof of a captured receipt (R-G69).** Every expense folder is made with `Comprobantes/`. An expense
  the bot opens from a captured receipt that was paid from a bank account expects its payment proof (the voucher or
  the screenshot of the transfer); one paid in cash expects none. After the closing message the person gets "Si
  tienes la constancia de pago del gasto ..." with the button "Enviar constancia": a tap, then the file, saves it as
  `Comprobantes/Pago_<pp>.<ext>`, and the bot answers "Archivo guardado: Comprobantes/Pago_<pp>.<ext>" in one
  message with a button back to the card (a guide, a quotation and any other document that is not the invoice get the same answer, with their own
  place). The proof is never required, and the expense is complete without it.
  - **To send it later:** open the expense's card, tap "Adjuntar", then "Constancia de pago", and send the file. Do
    not use "Registrar pago" for this: it adds a second payment with its own book row and leaves the proof missing.
  - **The reminder.** While the proof is missing the card says "Falta: constancia de pago", the expense is in
    "Pendientes", and it counts in the notice "Gastos pendientes". How that notice arrives is the chat setting in
    `/admin` → "Avisos": "En el resumen" (the default) is one count in the daily summary; "Al momento" is a daily
    message of its own that names each expense and what it lacks (the ten oldest, then "y {n} más"). The setting
    is the same for a missing invoice or guía.
  - **To end the reminder without a proof:** on the card, tap "Ya no falta", then "Constancia de pago". No reminder
    ends by itself.
- **Config** is `modules.expenses` in `$LIVE_ROOT/config/erp.yaml`; `config/erp.example.yaml` shows the shape.

  | Key                          | Value                                                                                                                                                                                                 |
  | ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
  | `facturas_folder_id`         | The Drive id of the `Facturas` folder (the end of its URL)                                                                                                                                            |
  | `book`                       | `spreadsheet_id` (between `/d/` and `/edit` in its URL), `tab`, `first_row` (7)                                                                                                                       |
  | `accountants_copy`           | `spreadsheet_id` and `tab`; another file than the book. The bot overwrites that tab                                                                                                                   |
  | `account`                    | The Google account (its name in `config.yaml`) whose Drive and Sheets the bot uses                                                                                                                    |
  | `mailbox_account`            | The Google account whose mail is searched for supplier invoices                                                                                                                                       |
  | `daily_at`                   | Time of the daily tasks, owner's time zone (default `08:00`)                                                                                                                                          |
  | `month_check_day`            | 1 to 28, default 3: the day the month before is checked                                                                                                                                               |
  | `invoice_days_before`        | 0 to 90, default 15: how far before an expense its invoice is looked for                                                                                                                              |
  | `copy_delay_minutes`         | 1 to 1440, default 5: how often pending work and the copy are written                                                                                                                                 |
  | `itf_start`                  | empty (default) = off; the 1st of a month, `DD/MM/YYYY`: ITF is calculated from that day. Set it in /admin (which takes no month before the current one), and stop typing ITF rows from then          |
  | `tip_limit_percent`          | 0 to 100, default 15: how far above a receipt's total a payment on its date may be and count as total plus tip                                                                                        |
  | `auto_receipt_limit_percent` | 0 to 100, default 20: a receipt from abroad in a listed address's mail registers by itself only when its amount is within this percent of the last one a person confirmed; a larger step asks (R-G81) |
  | `folder_labels`              | category id to label, none by default, as `{3: "Comida"}`: the word that category's folders carry before the short name (`13_Comida_<name>`), 20 characters at most. Old folders keep theirs          |

- **Bank accounts** come from `modules.bank.accounts` (E-D047). Gastos reads `code`, `name`, `currency`,
  `sheet_code` (what column A of the book holds for that account) and `active`. Write at least one active account,
  with only those five keys if `bank` is off (`bank` itself needs the full account, see "Estados de cuenta"). The
  monthly check compares banks only once `bank` is on (E-D190).

- **ITF start and rollback.** A start date in the past also writes ITF rows for past days, so remove the ITF rows
  typed by hand for those days or pick the next month. Rolling back to a release before this one, once ITF rows
  exist, needs `alembic downgrade 0066` first; it deletes the ITF rows from the database. Once a statement has been
  matched, empty the ITF start date before rolling back: the release before matching charges ITF on the fee rows and
  writes `ITF -- calculado` over the confirmed rows.

- **Check the book first.** The bot reads the book as it is:
  - **Up to date.** Type the missing movements before turning on. On the first day the bot checks the month before,
    once, and lists as unpaid every folder that has no row; that report is saved and never runs again. To add rows
    later, insert them: pasting over a row the bot wrote makes it report that row as gone (GA-021).
  - **Dates** in column B read `dd/mm/yyyy` on screen (File → Settings → Locale: Peru). A date shown another way is
    read as no date, or with day and month swapped. The bot places its own rows by these dates: a row far down
    whose date is wrongly early draws the bot's earlier rows down under it.
  - **Nothing below the last movement** in columns A to K: no formula that shows a value and no checkbox. The bot
    writes under the last filled cell of those columns.

- **First run, on copies.** Do this before the real book, with a separate test bot, database and `erp.yaml`: the
  database remembers every row it has seen, so it must not be moved from a copy to the real book. Turn it on there
  with the steps below.
  1. Copy the book and the accountants' copy in Drive, and make a test `Facturas` folder with this month's
     `<YYYY>/<MM>/Compras - Pagos` and one folder made by hand. Put those three ids in the test `erp.yaml`.
  2. Create an expense with a payment proof. Check the folder number follows the hand-made one, the proof is in
     `Comprobantes/`, and one row was added where its date belongs: under the last movement dated on or before the
     payment, or at the end of the book when no dated row comes after that.
  3. Attach its invoice. The row's concept changes to the invoice number; no other row changes.
  4. Type a row by hand, wait `copy_delay_minutes`, and compare the accountants' copy with the book (row 4 hidden).
     Real date cells and checkboxes arrive as text (E-D094).
  5. Delete a row the bot wrote. The bot says so once (GA-021) and writes nothing.
  6. Only then delete the test database and set the real ids on the live bot.

- **Turn it on.** Run these from the checkout of the deployed version, in one shell, with `LIVE_ROOT` and `APP` set
  as at the top of this file.
  1. In `config.yaml`, list both account names under `google.accounts` with their address. The Drive, Sheets and
     Gmail APIs must be enabled in the Google Cloud project of that client.
  2. In `erp.yaml`, add `expenses` to `enabled`, fill `modules.expenses` and the accounts under `modules.bank`.
     Check it; go on only when it prints `ok`:

     ```sh
     uv run python scripts/check_erp_config.py "$LIVE_ROOT/config/erp.yaml"
     ```

  3. Sign in **both** accounts before restarting; do not restart in between. The command reads `erp.yaml` to know
     what to ask for (E-D049): full Drive and Sheets for `account`, mail reading for `mailbox_account`, together with
     what capture already needs of them. Tick every box. The development database must be up ([§1](accounts.md#1-re-authorize-google-and-microsoft)):

     ```sh
     GAUTH=$(mktemp -d)
     export CONFIG_PATH="$LIVE_ROOT/config/config.yaml" SECRETS_PATH="$LIVE_ROOT/config/secrets.age" \
         AGE_IDENTITY_PATH="$LIVE_ROOT/config/age-identity.txt" DATA_DIR="$GAUTH" \
         DATABASE_URL=postgresql://invoicebot:invoicebot@127.0.0.1:5432/invoicebot
     podman unshare "$(command -v uv)" run invoicebot auth-google --account <account>
     podman unshare "$(command -v uv)" run invoicebot auth-google --account <mailbox_account>   # skip if the same name
     ```

  4. Copy the tokens in, restart once and publish the Menú:

     ```sh
     podman cp "$GAUTH"/tokens/. "$APP":/data/tokens/
     podman exec -u 0 "$APP" sh -c 'chown bot /data/tokens/*.google.age && chmod 600 /data/tokens/*.google.age'
     podman restart -t 100 "$APP"
     podman exec "$APP" invoicebot telegram commands
     rm -rf "$GAUTH"
     ```

  5. Confirm it started. This prints nothing when all is well; a line here means a module stayed off (for
     `ERP modules rejected` and `erp.yaml rejected`, every module; capture keeps working):

     ```sh
     podman logs --since 5m "$APP" 2>&1 | grep -E "ERP modules? (rejected|.* stays off)|erp\.yaml (rejected|has a bad value)|cannot start"
     ```

     Then `/gastos` answers with the Gastos home. After `copy_delay_minutes`, the accountants' copy is written and the
     log has no `expenses sync:` or `expenses daily:` line; one that says `refused` or `could not be read` means a
     wrong id or tab name, or a sign-in that did not take.

- **The first day.** Started after `daily_at`, the daily tasks run at once: the bot records the book's rows, reminds
  of missing invoices and, from `month_check_day`, sends the check of the month before (GA-023). After
  `copy_delay_minutes` it overwrites the whole accountants' copy tab.
- **Retire the macro (R-G18).** Once the live accountants' copy matches the book, stop running the macro that copied
  it by hand and hide its button, so nobody overwrites the bot's copy with a stale one.
- **New year's tab (E-D092).** Make the new tab, then change the book and the accountants' copy in `/admin` → Ajustes
  (see "Ajustes" above). Rows of the old tab are kept and not reported as gone. Never rename or delete an old tab: a
  late invoice still rewrites its row there. Rows typed in the old tab after the switch are not read, and old rows
  copied into the new tab count twice in the monthly check. A copy in the book's own file is refused. If `book` moves to another file, a copy left on an
  old book tab is not written (`accountants_copy names a tab of the book` in the log).
- **While it runs:**
  - A month is checked only on a day the book could be read. `expenses daily: the book could not be read` (down or
    refused) or `an append is unfinished` in the log means it waits for the next day; a month still waiting when the
    next one starts is not checked.
  - When Drive or the sheet is down, a pending folder, proof or row is retried every
    `copy_delay_minutes` (`expenses sync: Drive or the sheet is unavailable` in the log). An "Adjuntar" or an invoice picked from a list is not retried: the person sends or taps it again.
  - At most two messages at a time may read a file or call Drive; a third is told to try again (K-001).
  - A supplier invoice is filed alone only when capture delivered it, it is the one candidate, its total equals what
    was paid and no other expense of that supplier waits for an invoice. An emailed one is only offered (E-D093); if it changes before the pick, the bot asks again. Anyone can mail a PDF that names a supplier's RUC: the list shows each mail's sender and subject (E-D191), so pick only an invoice you expected from a sender you know, then open the filed PDF and check that it is the supplier's.
    Capture deletes a PDF once delivered, so most finds come from the mailbox and are offered.
- **Turn it off.** Remove `expenses` from `enabled`, then check, restart and publish the Menú ([§19](#19-erp-modules-r-k17-r-k18-r-k24) steps 1 and 2),
  so `/gastos` leaves it. Folders, files, rows and the database stay; nothing more is written, so the accountants'
  copy goes stale: run the macro again meanwhile. A file or row still pending is written if you turn it on again.
  To drop the full Drive access too, remove the app in the Google account's security page, then sign in again ([§1](accounts.md#1-re-authorize-google-and-microsoft))
  for what capture needs.

#### Libro de bancos: first load and parallel run (R-G36–R-G38)

The bot builds "Libro de bancos" from its database, one tab per year and `Todos`, while the old book goes on as
before. Switching over is not built yet (R-G39, E-D041). Gastos must already be on.

1. In the book's Drive folder, signed in as the account of `modules.expenses.account`, create an empty spreadsheet
   named "Libro de bancos". Leave its tabs to the bot: it never overwrites a tab that already holds data.
2. In `erp.yaml`, set `modules.expenses.generated_book` to its id. Optionally set `book_totals`: for each bank and
   currency, the two cells in rows 1 to 6 of the book that total money in and out (`config/erp.example.yaml`). Check
   the file and restart ([§19](#19-erp-modules-r-k17-r-k18-r-k24) step 1).
3. Dry run, which saves nothing:

   ```bash
   podman exec "$APP" invoicebot expenses-book-load --dry-run
   ```

   It prints the rows read and new, the unreadable row numbers, the sums per bank and currency and, with
   `book_totals`, where they differ from the book's own. Fix an unreadable date or amount in the sheet, and look into
   each difference (a total formula with a fixed row range may leave rows out), then run it again.

4. Run it without `--dry-run`. Then load each older year's tab, dry run first:
   `invoicebot expenses-book-load --tab 2025`. Every tab is read from the configured first row. Running a load again
   adds nothing twice. "a bot row is still being appended" means wait a few minutes.
5. After `copy_delay_minutes`, check that the new file has the year tabs and `Todos`, and that their totals match
   the load's sums. A log line `holds data the bot did not write` names a tab to empty or delete.

From then on each monthly check ends with "Libro antiguo y libro nuevo". The bot keeps reading only the configured
tab: after a change typed in an older one, load that tab again.

#### Joining two expenses of one order (R-G74, R-G75)

An order paid in two transfers and entered twice with "Nuevo gasto" is joined from the card.

1. In `/gastos`, open the expense (for example from "Pendientes"; on a complete one tap "Más opciones" first) and tap "Unir con otro gasto". It is offered to
   whoever may "Anular" that expense.
2. The bot lists the same vendor's other open expenses. Tap the one that belongs to the same order. If there is none
   it says so.
3. It names both numbers and which one stays (the one that has the invoice; if neither has one, the one you opened),
   and asks "¿Los uno?". Tap "Unir".
4. The payments, documents and book rows of the other expense pass to the one that stays, and the other is closed as
   "anulado". Its card now says "Unido con G-…". Its bank-book rows are renamed to the kept folder's name a moment
   later; files already in Drive stay where they are.

The bot refuses, saying why, when the two are of different vendors or currencies, both already have an invoice, one is
cancelled, one came from a row you typed by hand, one has a confirmed tip, or one is tied to a shipment, a purchase
request or an unfinished receipt. Pressing "Unir" twice changes nothing.

To avoid the mistake: when you send a payment proof in "Nuevo gasto" and that vendor already has an expense waiting
for its invoice (or paid short of it), the bot first asks "¿Es otro pago de un gasto que ya existe?". Tap that
expense's number to add the payment to it, or "No, es otro gasto" to open a new one. Never a block, asked once.

#### A receipt from abroad (R-G78)

For a seller outside Peru (an API or a subscription paid by card) whose receipt has no RUC and no `F001-123` number.
The receipt is the expense's document, so the expense does not wait for an invoice.

1. In `/gastos` tap "Nuevo gasto" and send the receipt as the payment proof (photo or PDF).
2. If the bot asks who was paid, type the seller's name. A new one is added to the catalog with no RUC question.
3. The bot asks "¿Es un recibo del exterior?" with the seller, the number, the amount and the date. If the bank shows
   another amount or date, type it and the bot asks again. The bank line is linked on its own only when its date is
   within 3 days of this one.
4. Tap "Sí", then choose the account and the category. The file is saved once in the expense's folder as
   `Recibo_<number>`, and the book row reads `(NN_Name) -- <number>`.

"No es del exterior" goes on as a normal expense, which waits for its invoice. If that seller's receipt number is
already on another expense, the bot says so and saves nothing. It works only in "Nuevo gasto": a receipt cannot be
filed this way on an expense that already exists or on a row typed by hand.

#### A receipt from abroad that came by mail (R-G80, R-G81)

When the receipt is already in the company mail, do not download it. Open `/correo`, open the mail of a sender the
mailbox vouches for (a PDF, Gastos on, and you hold the admin area) and tap "Registrar como gasto".

1. The bot reads the mail's PDFs after the tap and takes the paid receipt (its "Amount paid" above zero, a number and
   a date paid). An unpaid "Invoice" is answered, not registered; a mail with no readable receipt says so and stays
   on the list.
2. It goes on as in the section above: the seller, number, amount and date, then the account and the category. Nothing
   is saved before the category tap. "No es del exterior" ends it and leaves the mail listed.
3. On that first "Sí" the mail leaves the list, linked to the expense, and its sender's address is listed on the
   seller when it has no RUC (up to 9 addresses; "Quitar correo" on the seller's Catálogo card removes one).
4. From then on a new mail from that listed address registers by itself, with no tap, only when everything agrees:
   verified sender, sent to the company mailbox's own address (in To or Cc; a mail kept before this check asks),
   paid receipt read in full, the date near the mail's day, the seller named in the text, a new
   number, the same currency and an amount within `auto_receipt_limit_percent` of the last amount a person confirmed.
   Anything else stays on the list for the button above.

#### Fila pendiente (R-G70 to R-G73)

For a row you typed in the book that says "FACTURA PENDIENTE". In `/gastos` tap "Fila pendiente" and pick the row
(anyone with the expenses area can). The bot finds the folder `NN_Name` in `Compras - Pagos` (it keeps its name), or makes it and says so. If the vendor is
not in the catalog the bot asks who it is: type its name or RUC, as in "Nuevo gasto".

1. The invoice is already in the folder: tap "Facturas carpeta", then the file; type the total if asked. The row's
   label becomes `(NN_Name) -- <document>`.
2. The invoice is not there yet: send the PDF, or tap "Sin factura" (the row ends `-- SIN FACTURA`).
3. The label cites a wrong number: tap "Otra fila", type the vendor's name, pick the row, then as in 1; the label is
   corrected from the file.
4. Only the payment proof: pick the row, "Adjuntar", "Constancia de pago", send the file; it goes to the folder's
   `Comprobantes` and the invoice stays open.

One invoice paid by two rows: "Dos filas". The invoice total must match the row to the cent (a row above it by up to
the tip limit asks "Es propina"); otherwise the bot answers and files nothing. "Cancelar" frees the rows while nothing
is filed.

### Estados de cuenta (R-G29–R-G35)

Monthly bank statements, under **Admin → Estados de cuenta**, for holders of `admin`. It is off until you follow
"Turn it on" below.

- **What it does.** The screen says which months are missing. Every day at `reminder_at` (default 09:00, the owner's time zone), from
  `reminder_day` on, the owner is reminded while something is missing. While the bot waits for statements, send each
  one as a PDF, in any order. It is filed in Drive as `YYYY-MM_<BANCO>_<SOL|DOL>_<last4>.pdf` (the default of "Nombre de estados") under
  `EECC/<bank>/<currency>/<YYYY>/`, without its password. A month counts as filed when the database has it, or its
  year folder holds a file that reads as that account and month. When Gastos is on, the bot reads the movements of each
  BCP and Interbank statement and tells the admin when they do not add up to its totals. It then matches the lines to
  the book (same account, direction and amount within 3 days, nearest first; an ITF line takes the calculated ITF row
  of its day or the day before), confirms matched ITF rows so their concept reads `ITF`, and adds unmatched bank fee
  lines to the book as rows of concept `Comisión bancaria`; fee rows pay no ITF. The admin gets one summary per
  statement: lines and matches, ITF days confirmed, fees added, and lines left for the later questions ("Por
  preguntar"). A matched month is not rewritten by the ITF pass. Statements filed earlier are read by themselves
  from their Drive copy once Gastos is on, and are then matched like any other; if a copy cannot be read, the admins
  are told and you send that PDF again. When an ITF amount differs, or one line and one row of a day and direction
  have different amounts, whoever holds both Admin and Gastos gets a question: "Está bien" keeps the book and "Corregir" writes the bank's amount in
  that cell only. The expense or payment keeps its own amount, so a later change of the receipt in Ventas writes the
  receipt's amount again. The summary also lists up to 10 rows of the month that the statement does not have; the bot
  leaves them as they are.
- **Several statements in one `.zip` (R-G55).** Only while the bot waits for statements; at any other time a `.zip` is
  refused as before. The bot opens it in memory and files each PDF as if you had sent it alone. Folders inside are
  fine; dotfiles and `__MACOSX/` are ignored,
  though they and the folders still count as entries (a `.zip` made on a Mac holds about two entries per PDF). What it leaves out it names by file name: not a PDF or not a statement
  (BA-050), no stored password opens it (BA-051), a PDF over the size limit (BA-056), or filing failed, so send that
  one again (BA-055; the other files still go on). The whole `.zip` is refused when it cannot be opened, has its own
  password or is over the size limit (BA-052), has no files (BA-053), or has too many entries or is compressed too
  much (BA-054). The limits are `limits.media` in the config: `max_bytes.zip` and `max_bytes.pdf`, `zip_max_entries`
  and `zip_max_ratio` (20 MiB, 10 MiB, 20 and 50 in `config/example.yaml`). The chat app's own file limit also
  applies.
- **Statements by mail (R-G49–R-G53).** With a sender address set, a mail to the company mailbox is taken only when
  its sender is exactly that address, the mailbox verified it, the bot did not send it, it is not in spam or trash,
  and an attachment name ends in `.pdf` (any case). Its subject and body are neither read nor stored, and no mail
  text or attachment name reaches a message or a log. Each taken mail waits in the database until answered (a
  restart loses nothing) and is filed by the same path as a sent PDF, with `filed_by` `mail`, one PDF at a time
  under the same reading slot as uploaded PDFs and within the media size cap. The owner hears each outcome:
  filed (BA-032, BA-033), already filed with no second copy (BA-034), locked (BA-035), not a statement or another
  currency (BA-036), not a whole month (BA-037), or given up after 5 failed attempts (BA-038). A PDF over the
  size cap answers BA-038 without being opened, beside any other PDF of the same mail. A mail with no PDF left
  (none, gone or over the message cap) answers BA-038. A sign-in or a transient `StorageUnavailable` (not
  `StorageRefused`) counts no failure and ends the run degraded; any other failure counts one. Mail the bot had
  already read before the sender was set is not taken (one that arrived in the last few minutes and was not read
  yet can be; question 81). Sending the PDF to the bot still works for every account.
- **Unknown lines.** For a line that matches nothing, whoever holds both Admin and Gastos is asked what it is, one
  line at a time: "Cambio de moneda" (then "¿Entre tus cuentas?"), "Préstamo de socio" (then the partner's name) and
  "Otro" (then a short name) add a row to the book; "Es un gasto" and "Cobro de cliente" add nothing, and the bot
  matches the line once you register the expense in /gastos or the payment on the sale; "Después" leaves it pending.
  A description you answered before offers that answer first. "Pendientes ({n})" in Estados de cuenta lists what is
  left and asks again. Statements matched before this release are asked too. Rolling back to a release before this
  one needs `alembic downgrade 0071` first; it deletes the rows these answers added from the database (remove them
  from the sheet by hand).
- **Config** is `modules.bank` in `$LIVE_ROOT/config/erp.yaml`; `config/erp.example.yaml` shows the shape:
  - `statements_folder_id`: the Drive id of the `EECC` folder.
  - `reminder_day`: 1 to 28, default 1.
  - `reminder_at`: the time of the reminder, default `09:00`.
  - `mail_sender`: the address the statements arrive from; empty (default) turns mail off; one bare address,
    stored lower-cased (BA-039, BA-042). While it is set, a missing last-month line says
    `label: pídelo en la app del banco` (BA-517) when the account is `by_mail` and
    `label: descárgalo y envíamelo` (BA-518) otherwise; older-month lines get `·` and the same text, and BA-519
    follows the list when a missing account is `by_mail`.
  - `accounts`, one entry per account. Gastos reads `code`, `name`, `currency`, `sheet_code` and `active` from this
    same list (E-D047).

  | Key               | Value                                                                                                                   |
  | ----------------- | ----------------------------------------------------------------------------------------------------------------------- |
  | `code`            | 1 to 12 of `A-Z`, `0-9` and `-`; used in the file name; never repeated                                                  |
  | `name`            | The bank's name as the chat shows it, up to 40 characters                                                               |
  | `currency`        | `PEN` or `USD`                                                                                                          |
  | `last4`           | The account's last four digits, as the statement prints them                                                            |
  | `bank_folder`     | The bank's folder inside `EECC`; matched ignoring case                                                                  |
  | `currency_folder` | The currency's folder inside the bank's; matched ignoring case                                                          |
  | `format`          | `range` when the header gives two dates, `month` when it names the month; optional, read from the statement when absent |
  | `first_month`     | `"YYYY-MM"`, the first month that must have a statement                                                                 |
  | `legacy_pattern`  | A regular expression for the older file names, with the groups `year` and `month`                                       |
  | `sheet_code`      | The account's code in the book                                                                                          |
  | `password_secret` | The name of the secret that opens its PDFs, or `null`; it starts with `bank_`                                           |
  | `active`          | `false` stops asking for the account; two active ones cannot share `last4` or sheet in one currency                     |
  | `by_mail`         | `true` when its statement is asked for by mail; default `false`                                                         |

  Folder names match ignoring case: an existing `BANCO A/SOLES` folder is used by an account whose folders say
  `Banco A` and `Soles`. Write each `legacy_pattern` from a listing of the existing `EECC` folders, or `null` when
  there are no older files.
  A month whose old name does not match is asked for again. Two accounts that share a folder need patterns that
  cannot match each other's files. Check the file with
  `uv run python scripts/check_erp_config.py "$LIVE_ROOT/config/erp.yaml"`.

- **Passwords.** Add each `password_secret` name and its value to the secrets file with `scripts/secrets_edit.py`
  (the command is in [§5](accounts.md#5-rotate-secrets-and-the-github-app-key)); the app reads them under the scope `bank`. A missing one is logged by name at startup
  (`bank password secret missing`), and that account's locked PDFs answer BA-005.
- **Accepted limits** (E-D126). Each one needs `admin`, so give it only to a person who may know the statement
  passwords and file statements.
  - Every configured password is tried on every PDF sent to this step, so a person can learn, one message per guess,
    whether a guess is one of them. No answer says which password worked. A script could try many, so what limits this
    is who holds `admin`.
  - The unlock helper's sandbox is the image's: live runs the image, which turns it on. Enabling `bank` without
    `HELPER_SANDBOX` keeps the `bank` module off, and the log says why (E-D127). Under it `/tmp` and the app's home
    stay writable: the helper cannot grow a file, but one taken over by a bad PDF could delete, empty or change
    temporary files. It has no network and does not see the data, config or secrets folders.
  - The copy without security of some PDFs keeps a leftover `/Encrypt` entry. Poppler (`pdfinfo`) reads such a copy as
    not encrypted and the helper reopens it with no password.
  - A PDF with no password is accepted for an account that has one, because that is the way out of BA-005. So a
    hand-made statement can be filed; the audit records who filed it and whether it was locked.
  - A statement is filed with whatever its PDF holds, scripts and attachments included: one that was never encrypted
    exactly as sent, a locked one as a copy that only drops the security. The bot only reads its text. Cleaning it would
    change the bank's document and could not be relied on to remove every script.
  - When the month's file is already in Drive, only the row is added, with the totals of the PDF just sent, which had to
    read as that account and month. Two copies of one statement differ byte for byte once their password is removed, so
    the bot cannot compare them. If the monthly check disagrees with the book, open the file in Drive.
  - Nothing limits how many PDFs wait, so a whole backlog can be sent at once. They are read one at a time, each fetched
    only on its turn, so invoices being read take turns with them. A restart drops the ones not yet answered (E-D121):
    send those again.
  - Taking `admin` from a person stops what they send from then on, not what they already sent.
- **Turn it on.**
  1. In `erp.yaml`, `modules.expenses.account` names the Google account whose Drive holds `EECC`, also when
     `expenses` is off (E-D120). Without it, `bank` stays off (and so does any other module that uses that Drive account).
  2. Add `bank` to `enabled`, check the file, then sign in for that account ([§1](accounts.md#1-re-authorize-google-and-microsoft), `auth-google --account <name>`): it
     asks for the full Drive (E-D049).
  3. Restart the app and publish the Menú.
  4. **Statements by mail (optional).** Off until a sender is set. In `erp.yaml`, add the `mail` section:
     `mail.account`: the Google account of the company mailbox. Pin its address in `config.yaml`'s `google.accounts`,
     add the key, then sign the account in again ([§1](accounts.md#1-re-authorize-google-and-microsoft)) so the stored token gets the scopes to read, draft and send.
     `mail.poll_minutes` defaults to 5. Without `mail` the bank module has no mail handler and no `bank_mail` task.
     The bank's periodic task `bank_mail` then runs every `mail.poll_minutes` and shares one reading lock with
     uploaded PDFs. In `/admin`, "Ajustes" → "Archivos" → "Correo de estados" sets the sender address
     (BA-039, BA-042); the account card shows "¿Llega por correo? Sí/No" and its button turns `by_mail` on or off
     ("Llega por correo" / "No llega por correo"). Mail the bot had already read before the sender was set is not
     taken; one that arrived in the last few minutes and was not read yet can be. The
     account PDF passwords stay `password_secret` names stored as `bank_…` secrets, as in **Passwords** above.
- **A slow or missing answer.** Statements are read one at a time and wait for the same slot as OCR, so an answer can
  take a while. A PDF with no answer after a few minutes (for example after a restart) has to be sent again by the
  person; the month is never filed twice.
- **First run.** Months older than the last closed one are listed together (BA-003). The owner's first real statement
  is checked in a Claude session on the server, never by the `mk-exec` worker; a header it does not read becomes a
  fixes plan.
- **What the answers mean:**

  | Id     | Meaning                                                | What to do                                                      |
  | ------ | ------------------------------------------------------ | --------------------------------------------------------------- |
  | BA-005 | No saved password opens the PDF                        | Send it without a password, or fix the secret                   |
  | BA-006 | Not a readable PDF statement of a configured account   | Check `last4` (and `format` if set). An invoice: tap its button |
  | BA-007 | The account's statement, but not for one whole month   | Send the month's statement                                      |
  | BA-008 | That month was already filed; the file is not replaced | Nothing                                                         |
  | BA-009 | The PDF's currency is not the account's                | Check `currency` for that account, or the file sent             |

- **Monthly check (R-G34).** It gets one line per active account: the book's money in and out equals the statement's,
  or it differs and by how much, or the statement is missing, or its totals could not be read.

### Recibos (receipts spec R-U1 to R-U19)

People added in the bot send the company's receipts. A person with the area `recibos` sends a photo or PDF of a
factura or boleta to the company's RUC, says whether they paid it and what for, and it becomes a claim. An admin
approves it into an expense; one the sender paid is repaid from that expense, and the sender is told. Another buyer is
refused. It is off until you turn it on.

- **Turn it on.** Turn `expenses` on first. Then "Módulos" → "Recibos" → "Encender". It has no settings of its own.
- **Who may send.** Give "Recibos" in "Permisos", in an invite, or when you approve a request to join.
- **Check a receipt before you approve it:** the card warns about data typed by hand or not confirmed by SUNAT, and
  approval is not blocked.
- **Follow them** with `/reembolsos`.
- **What the person can do.** `/guia_recibos` (their how-to card), then `/estado`, `/cancelar`, `/reprocesar` and `/pendientes`, on their own receipts only. That is the order of their Menú, after `/reembolsos`.

### Quotations: the proforma template (R-Q30, P5, E-D270)

The template is the owner's own Google Sheet, shared with the bot's Google account. It needs these named ranges
(Data, Named ranges). The bot writes plain values into them; it never writes a cost, a margin or an exchange rate.

| Named range    | Size        | Holds                                                                                                              |
| -------------- | ----------- | ------------------------------------------------------------------------------------------------------------------ |
| `quote_number` | 1 cell      | the number, such as `COT-2027-007`                                                                                 |
| `quote_date`   | 1 cell      | the day it was written, in the date format of /admin → Ajustes → Empresa → Formato de fecha (default `dd/mm/yyyy`) |
| `customer`     | 1 cell      | the customer's name                                                                                                |
| `lines`        | 30 rows × 5 | quantity, unit, product, price, amount; unused rows empty                                                          |
| `total`        | 1 cell      | the total                                                                                                          |
| `terms`        | 1 cell      | the payment terms                                                                                                  |
| `valid_until`  | 1 cell      | the last day it is valid, in that same date format                                                                 |

`modules.sales.proforma_tab` names the one tab the PDF is made from. Do not put formulas inside these ranges: the bot
overwrites them. A person may edit `lines`, `total` and `terms` by hand; the bot then takes what the file says.

### Compras (`purchases`)

Off until the owner turns it on: [turn-on.md](turn-on.md), step 9. The code requires `operations_folder_id`, `mail` and the Drive account; the turn-on order also
expects `expenses` and `bank` working first (turn-on.md, step 9) (P1 to P8 of `specs/erp/mvp2b/spec.md`).

Every question in Purchases carries "Volver", which asks the question before again, or opens the request's card (or the Purchases menu) on the first question; nothing saved is undone (R-K46).

### Embarques (`exports`)

E6 covers the container from the confirmation to the DAM that closes it. For a booking with a mail thread the bot
offers "Enviar"; without one it gives the text to copy and "Ya los envié" records it.

**The forwarder's mail** needs the company mailbox (the same one Ventas sends from) and, in /admin, "Ajustes",
"Embarques", "Correos de agencia". A mail from one of those addresses is linked by its thread or its booking number;
otherwise the bot asks which operation it is. What a mail says (date, unit, files) changes nothing until someone taps.
Before the first "Enviar", read the recipients on the screen: ⚠ marks an address the thread did not have before.
The load notice has "Enviar" only when the supplier's contact has an email on its card.

- **Enable** it by adding `exports` under `enabled`, with `sales` also on and `operations_folder_id` set. Without
  either, `exports` stays off and the other modules start. Check the file, restart and publish the Menú (steps 1
  and 2 above). Its settings are changed in /admin.
- **Area `contenedor`** is for a customer's representative: they may only confirm that customer's container. Add the
  person in /admin with that area, then link them with "Quién confirma" on the question about the container. Staff
  who run the operation hold `embarques`.
- **Anexo codes:** a loading branch needs one of the company's `company_anexos` (see Catalog) to be the origin of a
  guide. Without it the guide step stays blocked until the code is saved on the branch.

Rollback: before going back to an image without this module, remove the area `contenedor` from whoever has it
("Permisos"); the older image has no title for it and fails on that person's screens.

A digits-only or very short seal is marked different only when another number of the same shape follows a seal label
(Precinto, Seal); otherwise it shows "?": read it yourself on the PDF.

Before the first packing list (P4), once:

1. In /admin, "Mensajes", fill EM-301 (letterhead, at most 4 lines) and EM-304 (seller, at most 6). Until
   EM-304 is filled the bot makes the Sheet and answers EM-083 for the seller's cell, with no PDF.
2. In /admin, "Ajustes", "Diseño del packing", send the logo, header art and signature: PNG or JPEG, at most 3 MB and
   4000 pixels a side. Send one with a transparent background as a file, not as a photo.
3. The Carlito and Liberation fonts must be installed where the bot runs; the container image has them.

The list's Sheet and PDF are in the quotation's `4_Documentos`. A change typed in the Sheet is printed by
"Nuevo PDF". "Corregir" and a new ticket rewrite only the lines and the gross total.

After "Ya los envié" the proforma takes no new version. A closed operation only takes files.

**Issuing through SUNAT (E6d), when a kind is on.** "Emitir" is admin only and shows exactly what will be sent; the
tap spends a number and cannot be undone. A task sends it within 30 seconds and tells the admin who tapped: accepted
(the XML, the receipt and the PDF are filed like an upload), rejected (the code and text, then issue it in SOL), or not
sent (the reason). While a document is waiting for an answer, the guide, the invoice and the actions that would change
them answer "sigue sin respuesta" and change nothing; a booking upload still works.

An attempt that stays unclear ("No sé si … salió", EM-095) is asked about every 5 minutes. Do not issue it in SOL yet.
If SUNAT confirms, it is filed. If SUNAT says 15 minutes after the send that it has no such document, or cannot be
asked for 30 minutes, the admin gets EM-096 once, with two buttons:

- "Reintentar" sends the very same signed document again, with the same number. It cannot register a second one, and
  it is refused if the environment was changed meanwhile.
- "La haré en SOL": first check in SOL that the number is not there. The bot then looks one last time: an accepted
  one is filed, a rejected one is reported, otherwise the attempt is given up and the upload works again. If SUNAT
  shows it later (within 24 hours) the bot files it and warns that it exists; if you also issued one in SOL, cancel one.

"… ya existe en SUNAT y no puedo saber si es la que envié. No guardé nada: revisa en SOL." (EM-555) means SUNAT has that number but not the document
sent from here: nothing was filed, check in SOL. After a restart that removed the `issuing` key, an unclear attempt
cannot be asked about; the bot says so (EM-096) and the same two buttons apply.

### Correo: facturas que llegan por correo (`inbox`, R-I14 to R-I23)

Off by default. To turn it on, add to `erp.yaml` under `modules:` and restart the app (a change is applied at the next
start):

```yaml
modules:
  inbox:
    mail_invoices: true # the switch
    max_pdfs_per_mail: 3 # PDFs read per mail
    max_reads_per_day: 40 # PDFs read in 24 hours
    max_reads_per_sender_per_day: 8 # read attempts per sender in 24 hours
    max_registered_per_day: 10 # invoices registered in 24 hours
    max_pdf_bytes: 5242880 # never above capture's own PDF cap
```

It needs the company mailbox, an `apiperu` SUNAT check that is on, and capture. A bad section keeps `/correo` working with the
scan off; the log names the bad key. What the admin sees:

- A mail the mailbox vouches for, from an address a Gastos vendor lists (the admin sets it from the catalog) whose RUC is
  the invoice's issuer, with a PDF that reads as a factura or boleta to the company, is checked with SUNAT and
  registered in capture. The admin gets one message with the sender and subject; capture's usual flow follows (R-I22).
- Mail from an address no Gastos vendor lists is not read at all; "Buscar facturas" only says how many it left unread.
  A listed sender the mailbox could not verify, with nothing against it, is asked about once (R-I23).
- A PDF with another buyer, or that is not an invoice, stays on the `/correo` list, with no message.
- An invoice capture already holds is not registered again; the mail leaves the list, with no message.
- SUNAT does not confirm: nothing is saved, the card says "SUNAT no la confirma", no message. If SUNAT cannot be asked
  three times, the card says "No pude consultar a SUNAT".
- A registered mail leaves the list; its old card says "Registrada como #NNN".
- At a daily limit nothing more is read or registered and the mail stays listed until the next day.
- "Buscar facturas" (on the list, admin only) looks back 30 days through the same code, once per press. It reads
  mail the watcher never saw; it does not run other modules' claimers on old mail.

The content of a PDF is checked only by SUNAT's existence check: SUNAT proves the invoice exists, not that the attached
file is the real one. Mail the mailbox does not vouch for (no DMARC or DKIM) is never scanned. To turn it off, set
`mail_invoices: false` and restart. Live proof: turn it on, restart, press "Buscar facturas" once.

### Switching a module from the server

The Módulos screen of `/admin` is owner only. The host does the same with one command, run as the app's user. It is
a dry run until you add `--yes`:

```bash
podman exec "$APP" invoicebot module on catalog             # says what would happen, stores nothing
podman exec "$APP" invoicebot module on catalog --yes       # stores switch/catalog = on
podman exec "$APP" invoicebot module off catalog --yes
podman exec "$APP" invoicebot module original catalog --yes # removes the choice: erp.yaml decides again
```

Before the first one, take a restore point (§7 restores the nightly backup: check the latest dump is there). Turn one module on at a time, in the order
of `docs/manual/turn-on.md`.

It builds the modules as startup does and refuses what the screen refuses: a module that would not start (it says
why, by setting name, never a value) or one that a running module needs. "Would go on" is a check of the settings
the bot holds, not of the outside: a Google sign-in, a password or a folder that does not exist only show when the
bot restarts, so the module's own "first check" in the turn-on guide still decides.

It writes the same `switch/<name>` row and the audit rows `module_switched` and `module_choice_removed`, with
`before`, `after` and `via: cli` (secrets masked), authored by the owner's profile, so Ajustes → Historial lists
them. Unlike the chat's switch, it does not restart the bot: nothing applies until you run `podman restart -t 100 "$APP"`.
After the restart, run the module's first check with fake entries only (never a real third party), and if it fails
run `module original <name> --yes` or `module off <name> --yes` and restart again. The admin module cannot be switched.
