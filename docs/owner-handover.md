# Owner handover

One page for the owner: what is built, what is still off, and what only you can do. Nothing here is new: it is taken
from [turn-on.md](turn-on.md), [live-run.md](live-run.md), [the runbook](runbook.md), [plan-erp.md](plan-erp.md) and the
merged pull requests (to #225, 2026-12-09). "(unsure: ...)" marks what the repo cannot confirm.

## 1. What is built and merged

- **Capture** (invoice photos on WhatsApp and Telegram): on and working.
- **The chat admin** (`/admin`): people, permissions, invitations, requests to join, covering for someone, removing a
  person, "Ajustes", "Mensajes", "Módulos" with "Datos" (turn a module on and paste its folders and sheets), the
  "SUNAT" switch, a daily Google sign-in check.
- **Catálogo**: suppliers, customers, products, categories, doubts, first load from Drive, seed-file import, history
  and "Restaurar versión".
- **Estados de cuenta** (bank statements), **Gastos** (the book and the accountants' copy) and **Recibos** (receipts and
  repayments).
- **Ventas**: quotations from your proforma sheet, mail, payments, "Anular". **Compras**: supplier requests, mail,
  orders. **Resultados**: result per container. **Embarques**: shipment, container data, packing list, forwarder
  mail. **Correo sin atender**: mail no other module takes.
- **WhatsApp**: the webhook follows the tunnel; free notices, and paid template notices only if the owner turns them on.

Not built: issuing the guide, the export invoice and credit note from the bot (E6d: the plan waits for `mk-sunat-api`
to be able to issue; issue in SOL meanwhile); the tax trail (E10: mock-ups only); people on both channels
(spec and mock-ups only, "no code until you approve") (unsure: whether you approved them); the "Libro de bancos"
switch (not built).

## 2. Which modules are still off

From [turn-on.md, "Where things stand"](turn-on.md#where-things-stand-2026-12-08) (dated 2026-12-08): only capture and
`admin` are on. (unsure: the live host cannot be checked from the repo, so this is the last written state.) The other
nine are built and off, in turn-on order:

| Module      | Still off because                                                                      |
| ----------- | -------------------------------------------------------------------------------------- |
| `catalog`   | Needs real SUNAT lookups first, then the test-bot gate and the data for the first load |
| `bank`      | Needs the statements folder, each account's details and PDF passwords                  |
| `expenses`  | Needs the book up to date, `bank` on and a first run on copies                         |
| `receipts`  | Needs `expenses` on and a choice of who may send receipts                              |
| `sales`     | Needs the proforma sheet, the company mailbox signed in and four decisions             |
| `results`   | Read only; needs `sales` working                                                       |
| `exports`   | Needs `sales` with an accepted quotation, the company anexo and two messages           |
| `purchases` | Needs the mailbox set up as for `sales` and supplier e-mails                           |
| `inbox`     | Needs the company mailbox                                                              |

Also unset on the server: every `modules.*` section, `mail`, `operations_folder_id`, `notices.whatsapp_template`. The
live image is behind `main`: it has no "Módulos" screen yet.

## 3. What only you can do, in order

1. **Deploy** the current `main` before anything else
   ([turn-on.md, "Where things stand"](turn-on.md#where-things-stand-2026-12-08), last bullet). Commands:
   [deploy/README.md](../deploy/README.md), "What the deploy does", and the runbook's "Reload". Not during a padrón
   refresh (runbook §9).
2. **Google sign-ins**, once per account and again for each module that needs new permissions:
   [turn-on.md, "Every time a module is turned on"](turn-on.md#every-time-a-module-is-turned-on), step 3, and runbook
   §1. Choose the account first, sign in, then paste the links.
3. **Real SUNAT lookups**: [turn-on.md, "1. Real SUNAT lookups"](turn-on.md#1-real-sunat-lookups-a-setting-not-a-module).
   Nothing to buy; store no Perunio key unless you want paid downloads.
4. **`catalog`**, then its real data: [turn-on.md, "2. `catalog` (Catálogo)"](turn-on.md#2-catalog-catálogo). Pass the
   test-bot gate (runbook §19, "Before real data"), name who keeps the catalog, then the first load from your Drive
   folder, with a dry run first.
5. **`bank`**: [turn-on.md, "3. `bank` (Estados de cuenta)"](turn-on.md#3-bank-estados-de-cuenta). Give the folder,
   accounts, old file names and passwords; file last month's statements.
6. **`expenses`**: [turn-on.md, "4. `expenses` (Gastos)"](turn-on.md#4-expenses-gastos). Bring the book up to date, first
   run on copies, then one real payment.
7. **`receipts`**: [turn-on.md, "5. `receipts` (Recibos)"](turn-on.md#5-receipts-recibos). Choose who may send; test
   with a second account.
8. **`sales`**: [turn-on.md, "6. `sales` (Ventas)"](turn-on.md#6-sales-ventas). Proforma sheet, mailbox, folder, a
   throwaway address, and answer "Decide before turning on" (four questions).
9. **`results`**: [turn-on.md, "7. `results` (Resultados)"](turn-on.md#7-results-resultados). Mark the container-cost
   categories.
10. **`exports`**: [turn-on.md, "8. `exports` (Embarques)"](turn-on.md#8-exports-embarques). Add the anexo, write the
    two messages, the letterhead and images; answer its "Decide" lines.
11. **`purchases`**: [turn-on.md, "9. `purchases` (Compras)"](turn-on.md#9-purchases-compras). Supplier e-mails; sign the
    mailbox in again.
12. **`inbox`**: [turn-on.md, "10. `inbox` (Correo)"](turn-on.md#10-inbox-correo).
13. **The live run**: walk the scripts on WhatsApp with each module on, admin first, then the modules. Sections in
    [live-run.md](live-run.md): ["/admin: personas, permisos, invitaciones, solicitudes"](live-run.md#admin-personas-permisos-invitaciones-solicitudes),
    ["/admin: Módulos y Datos, SUNAT"](live-run.md#admin-módulos-y-datos-sunat),
    ["/admin: Ajustes, Mensajes, Avisos, WhatsApp"](live-run.md#admin-ajustes-mensajes-avisos-whatsapp),
    ["Recibos (receipts)"](live-run.md#recibos-receipts), ["Catálogo (catalog)"](live-run.md#catálogo-catalog),
    ["Gastos"](live-run.md#gastos-gastos-area-gastos-r-g1r-g23-spec-mvp4a-texts-ga-),
    ["Estados de cuenta"](live-run.md#estados-de-cuenta-bank-no-command-via-admin-r-g29r-g34-texts-ba-),
    ["Correo sin atender"](live-run.md#correo-sin-atender-correo-inbox-r-i1r-i13-texts-bz-),
    ["Ventas"](live-run.md#ventas-ventas), ["Resultados"](live-run.md#resultados-resultados),
    ["Compras"](live-run.md#compras-purchases-supplier-quotation-mail-order),
    ["Embarques"](live-run.md#embarques-exports-shipment-container-data-forwarder-proforma-amounts),
    ["Captura"](live-run.md#captura-invoice-photo-on-whatsapp). Nothing in it was run yet: correct a step on the first
    pass.
14. **Optional**: paid WhatsApp template notices:
    [turn-on.md, "Optional: WhatsApp notices outside the 24-hour window"](turn-on.md#optional-whatsapp-notices-outside-the-24-hour-window).
    Leave it off unless you want it.

Server-only steps (secrets, sign-ins, `erp.yaml`, first loads) go to whoever looks after the server; the rest is done
in `/admin`.

## 4. Where the docs disagree

- turn-on.md "1. Real SUNAT lookups" and runbook §22 say to set `sunat.port: mk_sunat` in `config.yaml`. Merged PR
  #211 (R-A37) added a "SUNAT" switch in `/admin` for the owner, and live-run.md describes it. turn-on.md does not
  mention it (unsure: which route you should use first).
- live-run.md says its order follows turn-on.md, but its sections run Recibos, Catálogo, Gastos, Estados de cuenta,
  Correo, Ventas, Resultados, Compras, Embarques.
- turn-on.md "Where things stand" is dated 2026-12-08. Later merges (`catalog-import` #222, the sender copied on
  company mail #216) are in the runbook or the code, not in turn-on.md.
- live-run.md ends with its own list of spec-versus-code differences (for example R-G3 and R-G4); the script follows
  the code.
