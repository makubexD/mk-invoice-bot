# Owner handover

One page for the owner: what is built, what is still off, and what needs you. Nothing here is new: it comes from
[turn-on.md](turn-on.md), [live-run.md](live-run.md), [the manual](README.md), [plan-erp.md](../plan-erp.md) and the merged
code (to 2026-12-09). "(unsure: ...)" marks what the repo cannot confirm.

## 1. What is built and merged

- **Capture** (invoice photos on WhatsApp and Telegram): on.
- **The chat admin** (`/admin`): people, permissions, invitations, requests to join, covering for someone, removing a
  person, "Ajustes", "Mensajes", "Módulos" with "Datos" (turn a module on and paste its folders and sheets), a "SUNAT"
  switch, a daily check that each Google sign-in still works, and "Ajustes" → "Google" to connect a Google account from the
  chat (off until the server keeper sets it up, [accounts](accounts.md#connect-google-from-the-chat-r-k42)).
- **Catálogo**: suppliers, customers, products, categories, doubts, first load from Drive, import from a reviewed file,
  history with "Restaurar versión".
- **Estados de cuenta** (bank statements), **Gastos** (the book and the accountants' copy, plus the first load and
  parallel run of "Libro de bancos") and **Recibos** (receipts and repayments).
- **Ventas**: quotations from your proforma sheet, mail, payments, "Anular"; our own invoice and guide can be filed on a
  sale that has no shipment. **Compras**: supplier requests, mail, orders. **Resultados**: result per container.
  **Embarques**: shipment, container data, packing list, forwarder mail. **Correo sin atender**: mail no other module
  takes.
- **WhatsApp**: the webhook follows the tunnel; free notices, and paid template notices only if you turn them on.

Not built: issuing the guide, export invoice and credit note from the bot (waits for `mk-sunat-api` to be able to issue;
issue in SOL meanwhile); the tax trail (mock-ups only); people on both channels (spec and mock-ups only); switching over
to "Libro de bancos". Known live bug: forwarding a WhatsApp contact card at the number question answers "Ese número no sirve." (the
people mock-up proposes the fix) (unsure: whether a fix is merged).

## 2. Which modules are still off

Last written state ([turn-on.md, "Where things stand"](turn-on.md#where-things-stand-2026-12-08), 2026-12-08): only
capture and `admin` are on, and the live image is behind the current code and has no "Módulos" screen yet (unsure: the
live host cannot be checked from the repo, so both are the last written state). The other nine are built and off, in
turn-on order:

| Module      | Still off because                                                                 |
| ----------- | --------------------------------------------------------------------------------- |
| `catalog`   | Needs real SUNAT lookups first, the test-bot gate and the data for the first load |
| `bank`      | Needs the statements folder, each account's details and PDF passwords             |
| `expenses`  | Needs the book up to date, `bank` on and a first run on copies                    |
| `receipts`  | Needs `expenses` on and a choice of who may send receipts                         |
| `sales`     | Needs the proforma sheet, the company mailbox signed in and four decisions        |
| `results`   | Read only; needs `sales` working                                                  |
| `exports`   | Needs `sales` with an accepted quotation, the company's anexo and two messages    |
| `purchases` | Needs the mailbox set up as for `sales` and supplier e-mails                      |
| `inbox`     | Needs the company mailbox                                                         |

Each module also needs settings that are still empty on the server (its own section, the mailbox, the operations
folder).

## 3. What needs you, in order

"You" is you in the chat; "server keeper" is whoever looks after the server (turn-on.md marks these `[/admin]` and
`[server]`). For every module that uses a Google account, the server keeper signs the account in after you pick it in
"Datos" (the permissions asked depend on the saved "Datos"; [§1](accounts.md#1-re-authorize-google-and-microsoft);
[turn-on.md, "Every time a module is turned on"](turn-on.md#every-time-a-module-is-turned-on), step 3).

1. **Deploy** (server keeper): the live image is behind the current code. See
   [deploy/README.md, "Local MVP host" → "2. Deploy"](../../deploy/README.md#2-deploy). Not during a padrón refresh
   ([§9](sunat.md#9-refresh-the-padrón-by-hand)).
2. **Real SUNAT lookups** (server keeper, then you):
   [turn-on.md, "1. Real SUNAT lookups"](turn-on.md#1-real-sunat-lookups-a-setting-not-a-module). The server keeper checks
   the free disk space and refreshes the SUNAT list ([§9](sunat.md#9-refresh-the-padrón-by-hand)); then you press `/admin` → "SUNAT" → "Encender" (your
   decision of 2026-12-08). Do not press it before those checks are done
   ([live-run.md, "/admin: Módulos y Datos, SUNAT"](live-run.md#admin-módulos-y-datos-sunat), last steps). turn-on.md [§1](turn-on.md#1-real-sunat-lookups-a-setting-not-a-module)
   has both: an `[/admin]` paragraph for you and a `[server]` paragraph for the server keeper.
3. **`catalog`** (you, and the server keeper for the first load):
   [turn-on.md, "2. `catalog` (Catálogo)"](turn-on.md#2-catalog-catálogo). Pass the test-bot gate ([§19](erp-modules.md#19-erp-modules-r-k17-r-k18-r-k24),
   "Before real data"), name who keeps the catalog, then the first load from your Drive folder (dry run first, with its
   own read-only sign-in, revoked afterwards).
4. **`bank`** (you; the server keeper stores the PDF passwords):
   [turn-on.md, "3. `bank` (Estados de cuenta)"](turn-on.md#3-bank-estados-de-cuenta). Give the folder, each account's
   details, the old file names and passwords; file last month's statements.
5. **`expenses`** (you; the server keeper signs both accounts in):
   [turn-on.md, "4. `expenses` (Gastos)"](turn-on.md#4-expenses-gastos). Bring the book up to date, do a first run on
   copies, then one real payment.
6. **`receipts`** (you): [turn-on.md, "5. `receipts` (Recibos)"](turn-on.md#5-receipts-recibos). Choose who may send. The
   SUNAT validity check is off, so check each receipt on SUNAT's site before approving it.
7. **`sales`** (you; the server keeper pins and signs in the mailbox):
   [turn-on.md, "6. `sales` (Ventas)"](turn-on.md#6-sales-ventas). Proforma sheet, mailbox, folder, a throwaway address
   of yours; answer the three questions in "Decide before turning on".
8. **`results`** (you): [turn-on.md, "7. `results` (Resultados)"](turn-on.md#7-results-resultados). Mark the categories
   that are a container's cost.
9. **`exports`** (you; no new sign-in, "Ventas" already covers it):
   [turn-on.md, "8. `exports` (Embarques)"](turn-on.md#8-exports-embarques). Add the company's anexo, write the letterhead
   and seller messages (EM-301, EM-304), send the logo, header and signature images, answer its "Decide" lines.
10. **`purchases`** (you; the server keeper signs the mailbox in again):
    [turn-on.md, "9. `purchases` (Compras)"](turn-on.md#9-purchases-compras). Supplier e-mails in the catalog.
11. **`inbox`** (you): [turn-on.md, "10. `inbox` (Correo)"](turn-on.md#10-inbox-correo).
12. **The live run** (you): walk each script in [live-run.md](live-run.md) on WhatsApp with its module on, in the order
    above. First the three admin sections
    (["personas, permisos, invitaciones, solicitudes"](live-run.md#admin-personas-permisos-invitaciones-solicitudes),
    ["Módulos y Datos, SUNAT"](live-run.md#admin-módulos-y-datos-sunat),
    ["Ajustes, Mensajes, Avisos, WhatsApp"](live-run.md#admin-ajustes-mensajes-avisos-whatsapp)), then
    ["Catálogo"](live-run.md#catálogo-catalog),
    ["Estados de cuenta"](live-run.md#estados-de-cuenta-bank-no-command-via-admin-r-g29r-g34-texts-ba-),
    ["Gastos"](live-run.md#gastos-gastos-area-gastos-r-g1r-g23-spec-mvp4a-texts-ga-),
    ["Recibos"](live-run.md#recibos-receipts), ["Ventas"](live-run.md#ventas-ventas),
    ["Resultados"](live-run.md#resultados-resultados),
    ["Embarques"](live-run.md#embarques-exports-shipment-container-data-forwarder-proforma-amounts),
    ["Compras"](live-run.md#compras-purchases-supplier-quotation-mail-order),
    ["Correo sin atender"](live-run.md#correo-sin-atender-correo-inbox-r-i1r-i13-texts-bz-) and
    ["Captura"](live-run.md#captura-invoice-photo-on-whatsapp). Nothing in it has been run yet: correct a step on the
    first pass.
13. **Optional** (you, with the server keeper): paid WhatsApp template notices:
    [turn-on.md, "Optional: WhatsApp notices outside the 24-hour window"](turn-on.md#optional-whatsapp-notices-outside-the-24-hour-window).
    Leave it off unless you want it.

## 4. Decisions waiting for you (no order)

- **Issuing from the bot (E6d):** six items you must provide (certificate, permission to issue next to SOL, series, a
  secondary SOL user, sample documents, being present at the first checks): `specs/erp/mvp3/spec.md`, "What the owner
  must provide" (O1 to O6), and Step 1 of `docs/plan-erp-exports-d.md`.
- **Tax trail (E10):** five open points, each with a recommended answer:
  [mockups-e10-tax-trail.md](../mockups-e10-tax-trail.md), "Open points".
- **People on both channels:** approve or change the mock-ups before any code:
  [mockups-people-channels.md](../mockups-people-channels.md).
- **Changing a bank account's book code** makes the check of past months compare the new code with old rows (E-D254,
  still open): [turn-on.md, "3. `bank` (Estados de cuenta)"](turn-on.md#3-bank-estados-de-cuenta).
- **Not blocking:** who records bank movements that are not expenses, and the wording of a few Gastos messages:
  [turn-on.md, "4. `expenses` (Gastos)"](turn-on.md#4-expenses-gastos), "Still to decide".
