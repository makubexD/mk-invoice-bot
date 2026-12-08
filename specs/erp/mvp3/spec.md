# Spec: ERP MVP 3 · Exports, one operation per container

Roadmap: `docs/plan-erp.md`, phase E6. Platform plan: §4 row "3 Exports + issuing", owner rounds 3, 11, 12 and 15.
Mock-ups: the private "E6 exports: chat mock-ups" (cited below as "screen EM-0nn of the mock-ups"), with the owner's
five answers of 2026-12-08, which override its screens (E-D400). Builds on `specs/erp/mvp2b/spec.md` (R-Q).

MVP 3 takes an accepted sale quotation through its shipment: the container is confirmed, the loading is planned, the
dispatch guide ("guía de remisión") is prepared on loading day and checked, the weighbridge ticket gives the packing
list, the export invoice is checked against the agreed proforma, the bill of lading (BL) draft is checked and
approved, and the regularised customs declaration (DAM) closes the operation. Every file can arrive by hand in the
chat; the company mailbox only saves the typing.

## 1. Scope

| Phase                     | In scope                                                                                                                                                                                                                            | Waits for                                                                        |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------- |
| E6a `erp-exports-a`       | Module `exports`: the container gate (admin or the customer's representative), the operation card and list, folders and files, booking and loading data typed, unit data, guide data and check, loading reminders, proforma changes | E5b and E5c merged. Turning it on also needs P2                                  |
| E6b `erp-exports-b`       | Weighbridge ticket, net weights, packing list, export invoice check and corrections, sending marked by hand, BL check and approval, seal change, sailing, regularised DAM, closing                                                  | E6a merged                                                                       |
| E6c `erp-exports-mail`    | The forwarder's threads: booking link, date changes, unit data, incoming documents, a customer's receipt; replies and the load notice sent by the bot                                                                               | E6b merged; the company mailbox and its watch built (R-Q9 to R-Q11, E5a)         |
| E6d `erp-exports-issuing` | Guide, invoice and credit note issued through `mk-sunat-api` after an explicit approval                                                                                                                                             | `mk-sunat-api` able to issue, which it cannot today (E-D414); no plan until then |

The phases run in the one lane `exports`, in order.

Preconditions:

| Id  | Precondition                                                                                                                                                                                          |
| --- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| P1  | The bot limits of mvp2b P1: at most 3 buttons, lists of at most 10 rows, labels of at most 20 characters, text with buttons of at most 1024 characters. A screen with more than 3 choices is a list.  |
| P2  | A quotation can reach "Aceptada" (R-Q38), which needs the mail parts of E5a and E5b. Nothing sets it today, so until then no operation can start.                                                     |
| P3  | `sales` and `catalog` are enabled. The loading branches have their loading service and, where the company registered them in its own RUC record, their anexo code (`modules.catalog.company_anexos`). |
| P4  | The owner's packing list template, a Google Sheet with the named ranges listed in the runbook, one letter-size page, with room for at least 15 lines, is shared with the bot's Google account (E6b).  |
| P5  | The customer's representative has a Telegram or WhatsApp account and is invited with the area `contenedor`. Without one, the admin confirms for the customer.                                         |
| P6  | The forwarder's e-mail addresses are typed in /admin (E6c).                                                                                                                                           |

Out of scope:

- Asking the forwarder for a booking or a warehouse for an appointment; the supplier's "pesos y medidas" form (owner,
  2026-12-08); certificates of origin and sanitary documents (attached as "Otro"); container tracking; the supplier's
  own guide and invoice (Compras); the result per operation and linking a forwarder's charge to an operation (E8).
- Sending the load notice by WhatsApp to the load contact, who is not a bot user: it needs a message template Meta
  approves. Until then it goes by mail (E6c), and the screen shows the text to copy (E-D409).
- More than one container per quotation: two containers are two quotations (R-E3).
- The customer's representative doing anything but confirming the container (round 11).

## 2. Requirements

### The operation (E6a)

| ID    | Requirement                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| ----- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-E1  | Module `exports`, area `embarques`, command `/embarques`, button prefix `emb_`, texts `EM-`, tables `exports_`. Its texts and settings follow R-Q1 and R-Q2, with the same id groups. It imports `kernel`, `channels.base`, `sunat.port`, `catalog.api` and `sales.api`; nothing imports it but the composition root. Every change writes an audit row with the operation number, the action and the fields changed.                                                                                                                                                                                                                                                                                       |
| R-E2  | Who may do what: a holder of `embarques` sees every operation and does every step except these, which are the admin's: confirming a container, accepting a document whose check failed (R-E24), approving a BL (R-E27) and "Anular embarque". Only the admin sees the amount collected. The representative (R-E4) may only confirm.                                                                                                                                                                                                                                                                                                                                                                        |
| R-E3  | One container is one operation is one agreed proforma. The operation takes the quotation's number and records its accepted version. A quotation has at most one operation that is not cancelled.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| R-E4  | The container gate: within `exports.ask_minutes` of a quotation becoming "Aceptada" the admin gets EM-002 and, when the customer has a representative, that person gets EM-003 with "Confirmar" and "Aún no"; each is asked once. EM-003 shows only the number, the version, the number of cases and the total: no cost, margin or other record. The first confirmation wins and the other gets EM-004. "Aún no" answers EM-005 and changes nothing; the quotation stays listed as "contenedor sin confirmar".                                                                                                                                                                                             |
| R-E5  | The representative: a person holding the new area `contenedor`, linked to one customer by the admin with "Quién confirma" on EM-002 (EM-006). The area is given and removed like `recibos` (R-U1), is never passed by a cover, opens no command and no list, and lets its holder receive EM-003, EM-004, EM-005 and EM-007 and press only their buttons, for that customer's quotations. Anything else is answered as for a person with no area.                                                                                                                                                                                                                                                           |
| R-E6  | Confirming creates the operation (EM-007 to the representative), holds the quotation (R-E20) and asks the admin where the container is loaded (EM-008): the branches with the loading service, the one last used first, and "Va al puerto" (the supplier takes the goods to the port). A branch with no anexo code, or whose code is not one of the company's, cannot be the origin of a guide: EM-009 with "Elegir otra" and "La registraré" (which keeps the branch and leaves the guide step blocked until the code is in the catalog). Then the load contact, from that supplier's contacts (EM-010).                                                                                                  |
| R-E7  | `/embarques` shows EM-001: open operations, then accepted quotations with no operation, each row `<number> · <customer>` described by its next step, then "Cerradas". The card (EM-011) lists the steps with ✓, → (the one next step) and ·, and the amount collected for the admin only; its buttons are the next step, "Archivos" and "Más". "Más" is a list: "Cambiar proforma", "Cambiar carga", "Encargado de carga", "Corregir factura", "Cambió precinto", "Zarpó", "Anular embarque", "Volver", each shown only when it applies. Payment never blocks a step.                                                                                                                                      |
| R-E8  | A sale cancelled in Ventas (R-Q47) shows its operation as "Venta anulada": reminders stop and no step is offered but "Anular embarque". "Anular embarque" asks once (EM-012), keeps every file, stops reminders and releases the quotation, which may be confirmed again.                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| R-E9  | Folders: the operation uses the quotation's folder (`<number>_<customer>`) and adds `3_Carga`, `4_Documentos` and `5_Correos` when first needed; `1_Cotizacion` and `2_Pagos` are sales'. Every file the module saves is named `<number>_<kind>[_<document>].<ext>`; a taken name gets `_2`, `_3`. Nothing is overwritten except a packing list that was never sent, and nothing the bot did not create is renamed or moved (R-G10).                                                                                                                                                                                                                                                                       |
| R-E10 | Files by hand: the next-step button and "Archivos → Subir" open a file step for one kind (Booking, Guía, Ticket, Factura, Nota de crédito, BL borrador, BL final, DAM, Otro); a photo or PDF sent while it is open belongs to that operation and kind. A file sent with no step open is capture's, as always. "Archivos" lists what is filed, with its link.                                                                                                                                                                                                                                                                                                                                               |
| R-E11 | Booking and loading data, typed: booking number, loading date, hour (button with `exports.load_hour`, or typed), destination port, and optionally the booking PDF (kind Booking). "Cambiar carga" edits any of them and the branch; a new date or hour offers the load notice again (R-E12) and restarts the reminders (R-E18).                                                                                                                                                                                                                                                                                                                                                                            |
| R-E12 | Load notice: once date, hour and place are set and there is a load contact, EM-018 shows the text (EM-201) to copy, with "Ya avisé" and "No avisar". Not shown for "Va al puerto". From E6c it has "Enviar" (R-E33).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| R-E13 | Unit data (the truck and container of the day): DAM, container, tare, carrier and its RUC, driver, DNI, licence, tractor and trailer plates, seals, and the port terminal with its RUC and address. "Datos de unidad" takes one message with `Label: value` lines (a pasted block works); unknown lines are ignored; EM-019 shows what was read, with "Correcto" and "Corregir". Container, RUC, DAM and plate formats are checked; a value that fails is shown as missing. Values still missing are asked one at a time when the guide is made.                                                                                                                                                           |
| R-E14 | What is typed once is remembered: a carrier's MTC registration by its RUC, a vehicle's TUC by its plate, a driver's DNI by their licence.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| R-E15 | "Hacer guía" asks what is still missing (seals: customs and line; pallets) and shows EM-024: origin (branch and anexo), destination (terminal and RUC), reason export with the whole DAM, container, seals, gross weight (`exports.guide_gross_kg`, changed per guide with "Cambiar peso"), pallets and cases, carrier with MTC, plates with TUC, driver. The guide lists no products. The person issues it in SOL and sends the PDF with "Subir guía".                                                                                                                                                                                                                                                    |
| R-E16 | Checks (all documents): the file is read through the kernel's `FileReader`. Each expected value is `✓` when found in the text, `✗` when a different value of the same shape is found instead, and `?` when neither is. Codes are compared without spaces or hyphens and in capitals; numbers with or without thousand separators. A check never changes a value by itself.                                                                                                                                                                                                                                                                                                                                 |
| R-E17 | Guide check: DAM, container, plates, licence and seals. All `✓` or `?`: the file is saved, the step is done (EM-025, naming what could not be read). Any `✗`: EM-026 per value with "Haré otra" (the step stays open) and "Vale la guía" (the operation takes the guide's value, audited, and the step is done). "Ya la hice en SOL" marks the step done with no file. The guide's number is read, else typed.                                                                                                                                                                                                                                                                                             |
| R-E18 | Loading reminder: from the loading date and hour, every hour until the guide step is done, to the load owner: EM-027, or EM-028 while the unit data is not confirmed. "Hacer guía" (or "Datos de unidad"), "Ya la hice en SOL", "Posponer 2 h". None is sent outside `exports.guide_from` to `exports.guide_until`; the next one is at `guide_from`. A stopped bot sends one on its return, never a backlog. No reminder for "Va al puerto" or a cancelled operation.                                                                                                                                                                                                                                      |
| R-E19 | The load owner is the owner of the company; "Encargado de carga" gives one operation to any holder of `embarques` (owner, 2026-12-08).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| R-E20 | Proforma changes: while a quotation is held by an operation, "Nueva versión" (Ventas, or "Cambiar proforma", EM-030, which opens it) makes the draft version as in R-Q36 but the quotation stays "Aceptada", is not offered to lapse and is edited with the Ventas screens. It is allowed, on loading day and after too, until the packing list is sent (owner, 2026-12-08); then Ventas answers VE-098. When Ventas holds a newer version with its PDF, the card shows "Usar v{n}": EM-031 lists the lines that changed and both totals. Adopting it records the version, remakes an unsent packing list, runs the invoice check again and gives the text for the forwarder (EM-202) with the PDF's link. |

### Documents and closing (E6b)

| ID    | Requirement                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ----- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-E21 | Weighbridge ticket: the cargo weight (the ticket's "Peso Neto") is read, else asked (EM-040); container, tare and seals are checked (R-E16). EM-041 shows them with "Ver packing list" and "Corregir". A seal that differs from the noted one asks EM-042: "El del ticket" or "El anotado". A third seal is stored only. The ticket's weight is used for the packing list only, never for the guide (owner, 2026-12-08).                                                                                                                                                                      |
| R-E22 | Net weight per export unit is a catalog field of the product. A line with no weight, no product, or a unit other than the product's export unit asks EM-043. The answer is saved in the catalog when the line has a product sold in its export unit, else on the operation only. A weight is above 0 and under 1,000 kg; the lines' total net may not exceed the ticket's weight (EM-044).                                                                                                                                                                                                    |
| R-E23 | Packing list: for each line of the agreed version, net = quantity × net weight, and gross = net × (ticket weight ÷ total net), rounded to 2 decimals, the last line taking the difference so the gross total is the ticket weight. It is a copy of the owner's template filled through named ranges and exported as PDF: date of the day made, remarks empty, container, the customs and line seals, pallets. It is saved in `4_Documentos` and shown as EM-045 with "Correcto" and "Corregir". More lines than the template holds: EM-046, and the person uploads their own.                 |
| R-E24 | Export invoice: EM-047 shows what to issue in SOL: customer, tax id, address, currency, the lines exactly as the agreed proforma (one per proforma line), total, IGV 0.00, the observation `{cases} CAJAS -- {incoterm} {port}` and the payment terms (`exports.payment_terms`). "Subir factura" takes the PDF or XML. Checked: customer tax id, currency, total, and each line's quantity and amount on one row (from XML, the line count too). All `✓`: EM-048. Any `✗` or `?`: EM-049 with "Nota de crédito" (R-E25), "Subir otro" and, for the admin only, "Está bien", which is audited. |
| R-E25 | Correcting an invoice is done in SOL: "Corregir factura" (EM-050) asks for the credit note's PDF, then "¿Hay factura nueva?" (EM-051). The bot reads each document's number and total, else asks, and says whether invoices less notes equal the proforma total (EM-052). From E6d the bot can issue them (R-E36).                                                                                                                                                                                                                                                                            |
| R-E26 | Sending packing list and invoice: EM-053 shows the text for the forwarder (EM-203) and the files' links, with "Ya los envié". That closes the quotation's versions (R-E20). While a ticket is filed and they are not sent, the load owner and the admin get EM-054 at `exports.documents_at` that day and at `notices.summary_at` each following day. From E6c "Enviar" sends them (R-E32).                                                                                                                                                                                                   |
| R-E27 | BL draft: "Subir BL" takes it. Checked: consignee (the customer's name), loading and destination ports, container, seals, pallets, total cases, each line's cases next to its description, cargo weight and tare. EM-055 (nothing `✗`) offers "Conforme", "Ver BL", "Pedir corrección"; EM-056 (something `✗`) offers "Pedir corrección", "Aprobar igual" (asks once more, EM-057, and is audited), "Ver BL". Only the admin approves; others see the comparison. A new draft is compared again and clears an earlier approval.                                                               |
| R-E28 | Approval answers EM-058 with the reply to copy (EM-204; EM-205 when packing list and invoice were not sent yet, with "Ya los envié"). "Pedir corrección" shows the text built from the `✗` values (EM-206), which the person may edit, with "Ya la pedí". While a draft waits for approval or a correction, the admin gets EM-059 every 4 hours inside `exports.bl_from` to `exports.bl_until`.                                                                                                                                                                                               |
| R-E29 | Seal change (port inspection): "Cambió precinto" takes the new seal, remakes the packing list, marks it to be sent again, and clears a BL approval. The quotation's versions stay closed.                                                                                                                                                                                                                                                                                                                                                                                                     |
| R-E30 | Sailing and closing: "Zarpó" takes the date, vessel and arrival date (EM-060) and the final BL may be filed. Filing the DAM (not compared, E-D410) closes the operation: EM-061 with the amount collected for the admin. A closed operation takes files only; reminders stop.                                                                                                                                                                                                                                                                                                                 |

### Mail (E6c)

| ID    | Requirement                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| ----- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-E31 | Which mail is the module's: a message in a thread registered to an operation; else one from an address in `exports.forwarder_emails` that no customer card holds. For the latter, an operation whose booking number appears in the subject, body or attachment names takes it and its thread; otherwise EM-070 asks "¿De qué operación es?", listing the operations waiting for a booking and "Ninguna". With none waiting but a quotation accepted, EM-071 offers to confirm the container and link it (admin). Nothing is linked by guess, and subjects are never edited.                          |
| R-E32 | Replies in a thread go to everyone: the sender and recipients of the thread's last message from outside, less the company address. The screen lists every address before "Enviar", marking one not seen earlier in the thread. Sending follows R-Q9 (a mail never leaves twice) and "Editar texto" replaces the body. The mails: booking confirmation with the proforma PDF (EM-207), packing list and invoice (EM-203), BL approval (EM-204, EM-205), BL correction (EM-206), a new proforma version (EM-202), credit note and new invoice (EM-208). Each keeps its by-hand button ("Ya lo envié"). |
| R-E33 | The load notice (R-E12) is sent by mail to the load contact when the card has an address, as a new thread, on "Enviar" only.                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| R-E34 | Reading the forwarder's mail: a loading date written with its day and month, and an hour if given, is offered (EM-072, "Confirmar" or "Otra fecha"); a different date or hour later shows EM-073 ("Actualizar", "Ignorar"). A body holding unit data (R-E13's labels, also as the rows of a table) opens EM-019. A body announcing an inspection shows EM-074 ("Cambió precinto", "Sin cambios"). Attachments recognised by their words as booking, ticket, BL draft, BL or DAM go through the same flow as an upload, with "No es eso"; any other is saved in `5_Correos` and announced (EM-075).   |
| R-E35 | A message from the operation's customer with an attachment saves it in `5_Correos` and asks EM-076: "Registrar pago" (the Ventas payment flow, R-Q40) or "No es un pago".                                                                                                                                                                                                                                                                                                                                                                                                                            |

### Issuing (E6d)

| ID    | Requirement                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| ----- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-E36 | When `mk-sunat-api` can issue, EM-024, EM-047 and EM-050 gain "Emitir", admin only, behind one more confirmation that shows the data. Nothing is sent to SUNAT without that tap. A refusal or an outage falls back to SOL by hand. After an answer that does not say whether the document was issued, the bot asks SUNAT before any new attempt and never issues the same document twice. Texts and the port methods are written with that phase's plan. |

### Changes to built modules

| Module       | Change                                                                                                                                                                                                                                                                                                                                 | Phase |
| ------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----- |
| kernel       | Area `contenedor` (R-E5), also in the database checks; its reader rules; `EM-` and `emb_` in `kernel/readers.py`; a settings group "Embarques"                                                                                                                                                                                         | E6a   |
| sales        | New `sales.api`: the accepted quotations, one quotation's number, customer, state, folder, versions and amount collected, a version's lines without cost, its PDF, `hold`, `release`, `close_versions`, and the buttons that open its card, "Nueva versión" and the payment flow. R-Q36 and R-Q37 for a held quotation (R-E20), VE-098 | E6a   |
| catalog      | `embarques` may view customers, suppliers, contacts, branches and products (not prices or bank accounts)                                                                                                                                                                                                                               | E6a   |
| catalog      | Product net weight per export unit, read and set through `catalog.api` (R-E22)                                                                                                                                                                                                                                                         | E6b   |
| kernel mail  | A read message gives its recipients, its text (size-capped) and its attachments' bytes (size-capped); a module may claim senders for the watch (R-E31, after customer cards); `Folders.read_file`, size-capped, if no earlier phase added it                                                                                           | E6c   |
| import rules | `exports` may import `sales.api`, `catalog.api`; no other module imports `exports`; `sales` and `catalog` private contracts allow only their `api` to `exports`                                                                                                                                                                        | E6a   |

## 3. Settings

Business settings, edited from /admin, group "Embarques":

| Key                        | Default        | Used by      |
| -------------------------- | -------------- | ------------ |
| `exports.ask_minutes`      | 5              | R-E4         |
| `exports.load_hour`        | 19:00          | R-E11        |
| `exports.guide_gross_kg`   | 24000          | R-E15        |
| `exports.guide_from`       | 07:00          | R-E18        |
| `exports.guide_until`      | 23:00          | R-E18        |
| `exports.payment_terms`    | Contado        | R-E24        |
| `exports.incoterm`         | FOB            | R-E24        |
| `exports.loading_port`     | CALLAO         | R-E24, R-E27 |
| `exports.documents_at`     | 18:00          | R-E26        |
| `exports.bl_from`          | 08:00          | R-E28        |
| `exports.bl_until`         | 20:00          | R-E28        |
| `exports.forwarder_emails` | none           | R-E31        |
| every text id of §5        | its text in §5 | R-E1         |

Host config `config/erp.yaml`:

| Key                                                         | Reason                                                                        |
| ----------------------------------------------------------- | ----------------------------------------------------------------------------- |
| `modules.exports.packing_list_template`, `packing_list_tab` | A Drive file id and the tab name, which must match the file's structure (P4). |

## 4. Data (expand-only; one migration per phase that needs one)

Each migration takes the next free number when it is built.

| Table                     | Columns                                                                                                                                                                                                                                                                                                                                          | Phase |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----- |
| `exports_operations`      | `id`, `quote_id`, `number`, `customer_id`, `version`, `state` (`open`, `closed`, `cancelled`), `confirmed_by`, `confirmed_at`, `load_mode` (`branch`, `port`), `branch_id`, `contact_id`, `booking`, `load_date`, `load_time`, `destination_port`, `load_owner`, `noticed_at`; unique `quote_id` where not cancelled                             | E6a   |
| `exports_units`           | `operation_id` (primary key), `dam`, `container`, `tare_kg`, `carrier_name`, `carrier_ruc`, `driver_name`, `driver_dni`, `driver_licence`, `plate_tractor`, `plate_trailer`, `seal_customs`, `seal_line`, `seal_extra`, `terminal_name`, `terminal_ruc`, `terminal_address`, `confirmed_at`, `pallets`, `gross_kg`, `guide_doc`, `guide_done_at` | E6a   |
| `exports_files`           | `id`, `operation_id`, `kind`, `doc`, `total` (numeric 12,2), `file_id`, `name`, `added_by`, `added_at`, `source_message_id`                                                                                                                                                                                                                      | E6a   |
| `exports_remembered`      | `kind` (`carrier`, `vehicle`, `driver`), `key`, `value`; primary key (`kind`, `key`): R-E14                                                                                                                                                                                                                                                      | E6a   |
| `exports_representatives` | `customer_id` (primary key), `profile_id`                                                                                                                                                                                                                                                                                                        | E6a   |
| `exports_asked`           | `quote_id` (primary key), `asked_at`: R-E4                                                                                                                                                                                                                                                                                                       | E6a   |
| `exports_reminders`       | `operation_id`, `kind` (`guide`, `documents`, `bl`), `due_at`; primary key (`operation_id`, `kind`)                                                                                                                                                                                                                                              | E6a   |
| `exports_documents`       | `operation_id` (primary key), `ticket_kg`, `ticket_at`, `packing_list_at`, `invoice_ok_at`, `invoice_ok_by`, `sent_at`, `sent_by`, `bl_checks` jsonb, `bl_approved_at`, `bl_approved_by`, `bl_asked_at`, `sailed_on`, `vessel`, `arrives_on`, `closed_at`                                                                                        | E6b   |
| `exports_weights`         | `operation_id`, `position`, `net_kg` (numeric 10,3); primary key (`operation_id`, `position`): only for a line whose weight is not in the catalog                                                                                                                                                                                                | E6b   |
| `exports_mail`            | `message_id` (primary key), `operation_id` (nullable), `thread_id`, `kind`, `answered_by`, `answered_at`                                                                                                                                                                                                                                         | E6c   |

- `sales_quotes` gains `held_at` and `versions_closed_at` (E6a).
- The products table gains `net_weight_kg` (numeric 10,3, nullable) (E6b).
- Reminder times are computed and compared with the database clock, in the owner's time zone. The sweep takes due rows
  with `FOR UPDATE SKIP LOCKED` and moves `due_at` in the transaction that queues the message.

## 5. Texts

Examples use invented parties as in mvp2b: customer "Cliente Uno SL", supplier "Bebidas Alfa", forwarder "Agencia
Delta", number `COT-2027-007`, container `ABCU1234567`, booking `90000002`. Headings (R-K10): `Embarques` and
`Embarques · {number}`; EM- chat texts below are the body under the heading. `{checks}` and `{lines}` show at most 9
entries, then ` y {n} más`.

### Chat

| Id     | Text                                                                                            |
| ------ | ----------------------------------------------------------------------------------------------- |
| EM-001 | Embarques abiertos:                                                                             |
| EM-002 | Cotización aceptada: {cases} cajas, {total}.\n¿Confirmas el contenedor?                         |
| EM-003 | Proforma v{version} aceptada: {cases} cajas, {total}.\n¿Confirmas el contenedor?                |
| EM-004 | El contenedor ya fue confirmado por {person} el {date}.                                         |
| EM-005 | De acuerdo. Queda sin confirmar.                                                                |
| EM-006 | ¿Quién confirma por {customer}?                                                                 |
| EM-007 | Contenedor confirmado. Gracias.                                                                 |
| EM-008 | {person} confirmó el contenedor. Proforma v{version} congelada.\n¿Dónde se carga?               |
| EM-009 | ⚠ {branch} no figura como anexo de la empresa: no puede ser el punto de partida de la guía.     |
| EM-010 | ¿Quién es el contacto de carga en {supplier}?                                                   |
| EM-011 | {customer} · booking {booking}\n{steps}\n{paid}                                                 |
| EM-012 | ¿Anular este embarque? Los archivos se conservan.                                               |
| EM-013 | Número de booking:                                                                              |
| EM-014 | Fecha de carga (dd/mm):                                                                         |
| EM-015 | ¿Hora de carga?                                                                                 |
| EM-016 | Puerto de destino:                                                                              |
| EM-017 | Envíame el {kind} (foto o PDF).                                                                 |
| EM-018 | Aviso de carga para {contact} ({supplier}):\n{text}                                             |
| EM-019 | Unidad asignada:\n{unit}                                                                        |
| EM-020 | Pégame los datos de la unidad, uno por línea (Contenedor: …, Placa: …).                         |
| EM-021 | Falta: {field}.                                                                                 |
| EM-022 | Precintos (aduana y línea):                                                                     |
| EM-023 | ¿Cuántos pallets?                                                                               |
| EM-024 | Datos de la guía\n{guide}\nEmítela en SOL y envíame el PDF.                                     |
| EM-025 | Guía {doc} guardada.\n{checks}                                                                  |
| EM-026 | ⚠ La guía dice {field} {found}; anotado: {expected}.                                            |
| EM-027 | Hoy se carga. Falta la guía de remisión.                                                        |
| EM-028 | Hoy se carga. Aún no llegan los datos de la unidad.                                             |
| EM-029 | ¿Quién se encarga de esta carga?                                                                |
| EM-030 | La agencia ya tiene la proforma v{version}. Un cambio crea la v{next}.                          |
| EM-031 | v{version}: {cases} cajas, {total} (antes {old_total})\n{changes}                               |
| EM-032 | Proforma v{version} en uso.\n{text}                                                             |
| EM-033 | Venta anulada en Ventas.                                                                        |
| EM-040 | No pude leer el peso. Escríbelo en kg:                                                          |
| EM-041 | Ticket de balanza\nPeso de la carga: {weight} kg\n{checks}                                      |
| EM-042 | ⚠ Precinto distinto: ticket {found}, anotado {expected}.                                        |
| EM-043 | Peso neto por {unit} de "{product}" (kg):                                                       |
| EM-044 | El peso neto total ({net} kg) supera el del ticket ({gross} kg). Revisa los pesos.              |
| EM-045 | Packing list ({pallets} pallets)\n{lines}\nTotal: {cases} cajas · neto {net} · bruto {gross} kg |
| EM-046 | La plantilla admite {max} líneas y hay {n}. Hazlo a mano y súbelo.                              |
| EM-047 | Factura de exportación\n{invoice}\nEmítela en SOL y envíame el PDF.                             |
| EM-048 | {doc} leída. ✓ Igual a la proforma v{version}.                                                  |
| EM-049 | ⚠ {doc} no coincide:\n{checks}                                                                  |
| EM-050 | Corrígela en SOL y envíame la nota de crédito.                                                  |
| EM-051 | ¿Hay factura nueva?                                                                             |
| EM-052 | Facturas menos notas: {sum}. Proforma: {total}. {verdict}                                       |
| EM-053 | Respuesta para la agencia:\n{text}\n{files}                                                     |
| EM-054 | La agencia aún no tiene packing list ni factura.                                                |
| EM-055 | Borrador del BL\n{checks}                                                                       |
| EM-056 | Borrador del BL. No coincide:\n{checks}                                                         |
| EM-057 | ¿Aprobar el BL aunque no coincida?                                                              |
| EM-058 | BL aprobado. Responde en el hilo:\n{text}                                                       |
| EM-059 | El BL sigue sin aprobar. Corregirlo después del zarpe tiene costo.                              |
| EM-060 | Zarpe: fecha, nave y llegada, uno por línea:                                                    |
| EM-061 | Llegó la DAM regularizada. Operación cerrada.\n{paid}                                           |
| EM-062 | Nuevo precinto:                                                                                 |
| EM-063 | Precinto cambiado. El packing list se rehízo: envíalo otra vez y revisa el BL.                  |
| EM-064 | No pude leer o guardar el archivo. Envíalo otra vez.                                            |
| EM-065 | Número del documento:                                                                           |
| EM-066 | No entendí el dato. {hint}                                                                      |
| EM-067 | Importe total del documento:                                                                    |
| EM-070 | Llegó el booking {booking} ({sender}). ¿De qué operación es?                                    |
| EM-071 | Llegó el booking {booking} y ninguna operación espera booking. {number} está aceptada.          |
| EM-072 | La agencia indica carga el {date}{hour}.                                                        |
| EM-073 | La agencia cambió la carga: de {old} a {new}.                                                   |
| EM-074 | La agencia avisa inspección en puerto.                                                          |
| EM-075 | Llegó un archivo en el hilo: {file}. Guardado en Correos.                                       |
| EM-076 | {sender} envió un archivo en el hilo. ¿Es un comprobante de pago?                               |
| EM-077 | Respondo a todos:\n{recipients}\n"{text}"\n{files}                                              |
| EM-078 | Enviado.                                                                                        |
| EM-079 | No pude enviar el correo. Reintenta o envíalo desde Gmail.                                      |
| EM-080 | Escribe el nuevo texto:                                                                         |

### Labels (at most 20 characters)

| Id     | Text               | Id     | Text             |
| ------ | ------------------ | ------ | ---------------- |
| EM-101 | Confirmar          | EM-128 | Posponer 2 h     |
| EM-102 | Aún no             | EM-129 | Usar v{version}  |
| EM-103 | Quién confirma     | EM-130 | Ver packing list |
| EM-104 | Va al puerto       | EM-131 | El del ticket    |
| EM-105 | Elegir otra        | EM-132 | El anotado       |
| EM-106 | La registraré      | EM-133 | Subir factura    |
| EM-107 | Cerradas           | EM-134 | Nota de crédito  |
| EM-108 | Archivos           | EM-135 | Subir otro       |
| EM-109 | Más                | EM-136 | Está bien        |
| EM-110 | Cambiar proforma   | EM-137 | Ya los envié     |
| EM-111 | Cambiar carga      | EM-138 | Subir BL         |
| EM-112 | Encargado de carga | EM-139 | Conforme         |
| EM-113 | Corregir factura   | EM-140 | Ver BL           |
| EM-114 | Cambió precinto    | EM-141 | Pedir corrección |
| EM-115 | Zarpó              | EM-142 | Aprobar igual    |
| EM-116 | Anular embarque    | EM-143 | Ya la pedí       |
| EM-117 | Volver             | EM-144 | Subir DAM        |
| EM-118 | Subir              | EM-145 | Enviar           |
| EM-119 | Datos de carga     | EM-146 | Editar texto     |
| EM-120 | Datos de unidad    | EM-147 | Ya lo envié      |
| EM-121 | Ya avisé           | EM-148 | Ninguna          |
| EM-122 | No avisar          | EM-149 | Actualizar       |
| EM-123 | Correcto           | EM-150 | Ignorar          |
| EM-124 | Corregir           | EM-151 | Otra fecha       |
| EM-125 | Hacer guía         | EM-152 | Registrar pago   |
| EM-126 | Cambiar peso       | EM-153 | No es un pago    |
| EM-127 | Ya la hice en SOL  | EM-154 | No es eso        |
| EM-155 | Subir guía         | EM-156 | Sin cambios      |
| EM-157 | Haré otra          | EM-158 | Vale la guía     |
| EM-159 | Subir ticket       | EM-160 | Confirmar y unir |

### E-mail

| Id     | Text                                                                                 |
| ------ | ------------------------------------------------------------------------------------ |
| EM-201 | {contact}, la carga es el {date} a las {time} en {place}. Booking {booking}.         |
| EM-202 | Estimados, adjuntamos la proforma v{version} actualizada. Por favor corregir la DAM. |
| EM-203 | Estimados, adjuntamos packing list y factura {doc}.                                  |
| EM-204 | Estimados, conforme con el borrador del BL.                                          |
| EM-205 | Estimados, conforme con el borrador del BL. Adjuntamos packing list y factura {doc}. |
| EM-206 | Estimados, por favor corregir en el BL: {changes}.                                   |
| EM-207 | Confirmamos carga el {date} a las {time} en {place}. Adjuntamos la proforma.         |
| EM-208 | Estimados, adjuntamos la nota de crédito {note} y la factura {doc}.                  |
| EM-209 | Carga {number} · booking {booking}                                                   |
| EM-210 | Saludos,\n{sender}                                                                   |

EM-209 is the subject of the load notice; a reply keeps its thread's subject. Every mail ends with EM-210 (R-Q12).

### Value words and step lines

| Id     | Text                     | Id     | Text                         |
| ------ | ------------------------ | ------ | ---------------------------- |
| EM-501 | contenedor sin confirmar | EM-509 | espera DAM regularizada      |
| EM-502 | faltan datos de carga    | EM-510 | cerrada                      |
| EM-503 | falta la unidad          | EM-511 | venta anulada                |
| EM-504 | falta la guía            | EM-512 | Proforma v{version}          |
| EM-505 | falta el ticket          | EM-513 | Carga                        |
| EM-506 | falta el packing list    | EM-514 | Unidad                       |
| EM-507 | falta la factura         | EM-515 | Guía de remisión             |
| EM-508 | BL por aprobar           | EM-516 | Ticket de balanza            |
| EM-517 | Packing list y factura   | EM-518 | BL                           |
| EM-519 | Zarpe y DAM regularizada | EM-520 | Cobrado: {paid} de {total}   |
| EM-521 | Coincide                 | EM-522 | No coincide                  |
| EM-523 | no lo pude leer          | EM-524 | faltan documentos por enviar |

The kind words of R-E10 are labels of the file list: EM-161 Booking, EM-162 Guía, EM-163 Ticket, EM-164 Factura,
EM-165 Nota de crédito, EM-166 BL borrador, EM-167 BL final, EM-168 DAM, EM-169 Otro. VE-098 (Ventas): "El packing list
ya se envió: la proforma no cambia."

## 6. Decisions

| Id     | Decision                                                                                                                                                                                                                                                                                                                                                                |
| ------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| E-D400 | 2026-12-08 (owner). Five answers on the mock-ups: a new proforma version is allowed until the packing list is sent; "Contado" on every export invoice, as a setting; the guide goes first with a default gross weight and the ticket is for the packing list only; loading evening is the owner's, who may give an operation to someone else; "pesos y medidas" is out. |
| E-D401 | 2026-12-08. Decisions of this spec are numbered from E-D400, leaving room for the lanes still running on E5.                                                                                                                                                                                                                                                            |
| E-D402 | 2026-12-08. `exports` reads `sales` through a new `sales.api`; `sales` never imports `exports`. The operation needs the lines, the folder and the amount collected as they are now, so pulling them is simpler than `sales` pushing copies, unlike `purchases` (R-Q20). What `sales` must know (held, versions closed) are two columns the api sets.                    |
| E-D403 | 2026-12-08. The agreed version is not copied: a sent version never changes (R-Q36), so the operation records its number.                                                                                                                                                                                                                                                |
| E-D404 | 2026-12-08. The representative is an area (`contenedor`) plus a link to a customer, following `recibos` (E-D241), so invite, approval and "Permisos" work unchanged.                                                                                                                                                                                                    |
| E-D405 | 2026-12-08. Documents are checked by looking for the expected values in their text, not by parsing each terminal's, line's or SOL's layout. It cannot say which field a value sits in, so every check shows what was found and a person decides.                                                                                                                        |
| E-D406 | 2026-12-08. By hand comes first (as the platform plan says for the guide): E6a and E6b need no mail, and each mailed step keeps its by-hand button.                                                                                                                                                                                                                     |
| E-D407 | 2026-12-08. The operation reuses the quotation's folder instead of the mock-ups' `…_<customer>_<product>` name, since the folder exists since the quotation and the bot does not rename it for this.                                                                                                                                                                    |
| E-D408 | 2026-12-08. The packing list is the owner's sheet template, as the proforma is (E-D135); its line block sets how many lines it holds, so no spike is needed.                                                                                                                                                                                                            |
| E-D409 | 2026-12-08. The load notice to a person outside the bot is mail only until Meta approves a template for it; building that send is not part of E6.                                                                                                                                                                                                                       |
| E-D410 | 2026-12-08. The booking PDF and the regularised DAM have not been verified readable as text, so the bot files them without comparing; booking data is typed or comes from the mail body.                                                                                                                                                                                |
| E-D411 | 2026-12-08. The guide reminder is hourly, as the owner approved, and quiet from 23:00 to 07:00 (two settings), so a missed evening does not message all night.                                                                                                                                                                                                          |
| E-D412 | 2026-12-08. No new notice types (R-Q3) and no summary lines: every message of this module asks for an action and is sent at once.                                                                                                                                                                                                                                       |
| E-D413 | 2026-12-08. Screens of the mock-ups with more than three buttons are lists or lose a button (P1): "Copiar para SOL" is not a button, the message itself is copyable.                                                                                                                                                                                                    |
| E-D414 | 2026-12-08. `mk-sunat-api` has no issuing and its roadmap step S1 does not include it, so E6d is specified (R-E36) and not planned.                                                                                                                                                                                                                                     |
| E-D415 | 2026-12-08. A reply-all's recipients come from untrusted mail, so they are listed before every send and a new address is marked (R-E32).                                                                                                                                                                                                                                |
