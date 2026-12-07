# Spec: ERP MVP 4a · Expenses and bank statements

Roadmap: `docs/plan-erp.md`, phase E4. Platform plan: §4 row "4 Finance", owner rounds 2, 4, 5, 6, 13, 14 and 15, and
the open questions after the consistency review (Q2, Q3, Q4). Mock-ups: operations page, sections 2 "Numbering"
(expense rows), 7 "Bank statements" and 8 "Expenses and the bank sheet"; platform chat page, sections 4b
"Categories", 6 "A photo arrives in the middle of a quotation" and 10 "Paying the supplier" (the 4b hook). Discovery:
private notes 90, a2, a5, a6, a7, a8 §1.3 and §4, ac, 60.

MVP 4a gives the company one record per expense, numbered like the owner's own Facturas folders, keeps the bank
sheet ("Gastos") in step without breaking it, refreshes the accountants' copy, checks folders against the sheet each
month, files supplier invoices that arrive by mail, and collects the monthly bank statements. It then moves the bank
sheet to the database as its source.

## 1. Scope

| Phase | In scope | Waits for |
| --- | --- | --- |
| E4a `erp-expenses` | Module `expenses`: area `gastos`, expenses `G-YYYY-MM-NN` with their Facturas folders, payments, documents and statuses, expense-only vendors and the "Gastos operativos" group in the catalog, book rows (append, uniquely matched edit, never delete), the owner's rows read back, the accountants' copy, the monthly folder-vs-sheet check, supplier invoices filed from capture and the mailbox, the daily reminder of missing documents, `expenses.api`, the kernel's file question (R-K9) | E1b and E3a merged (catalog tables and `catalog.api`, module daily tasks from R-C21); see E-D044 |
| E4b `erp-bank-statements` | Module `bank`: configured accounts, the monthly request and the backlog, unlock, checks, rename, filing under `EECC`, the daily reminder until in sync, the bank line of the monthly check | E4a's migration step merged |
| E4c `erp-bank-sheet` | The bank sheet migration: first load of every existing row, reconciliation, the generated per-year and all-years tabs, one month-end in parallel, the switch | E4a merged; the switch step also waits for E-D041 |

Out of scope:

- A supplier payment registered in Compras creating its expense in the same step (round 13): E8, MVP 4b. It calls
  `expenses.api` (R-G24), which 4a's own screens already use.
- Linking an expense to an operation, the category rule "linked to an operation?", the result per operation and the
  summaries across sales, purchases and invoices: E8 (operations arrive in E6). The operation button on the first
  screen of mock-up section 8 arrives with them (E-D033).
- The Impuestos / Bancos split, ITF and bank fees added from the statement, refunds, detracciones and currency
  exchanges as transfers: E10 (round 14). Until then the single category "Impuestos y bancos" is used.
- Handing an invoice found in the mailbox to capture's own register ("Mi empresa"): E8, with the Compras thread flow
  of chat section 10 (E-D035).
- Admin notices and the 08:00 summary: E5. 4a sends its own daily messages until then (E-D043).
- Renaming, moving or deleting folders and files the bot did not create: never.

## 2. Requirements

### Expenses (E4a)

| ID | Requirement |
| --- | --- |
| R-G1 | Module `invoicebot.modules.expenses`, area `gastos` (heading "Gastos"), Menú command `gastos` ("/gastos · Gastos y libro de bancos"), button prefix `gas_`, texts `GA-`, tables `expenses_`. `gastos` joins R-K11's areas as a business area: granted from "Permisos" and offered in invites (R-K22); the owner and every `admin: true` profile always hold it. |
| R-G2 | Import contract: R-C2's list, plus the storage and mailbox protocols the module is given (Drive folders and files, sheet rows, mailbox search). Their implementations (Google Drive, Sheets, Gmail) are built by the wiring and passed in; the module never imports them. `expenses` and `bank` reach each other only through `api`. |
| R-G3 | `/gastos` opens GA-001 with the list "Nuevo gasto", "Pendientes ({n})", "Buscar gasto", "Salir" (E4c adds "Libro de bancos"). "Pendientes" lists the expenses with a missing document, oldest first, at most 9 rows plus "Más"; a row's title is the expense number (`G-2026-11-14`) and its description the vendor's short name. R-K16's list row gains this optional description, added to the kernel by E4a: WhatsApp shows it under the title (at most 72 characters); Telegram, whose buttons have none, gets one `{title} · {description}` line per row in the message text. |
| R-G4 | "Nuevo gasto" asks for the payment proof (GA-002). From a photo or PDF the bot reads the amount, currency, date and payee with capture's OCR in the helper process (R-9.2); a field it cannot read is asked (GA-004), and nothing is saved before the person confirms. Typing a name instead of sending a proof opens an expense with no payment yet: no payment, no book row and no `Pago_` proof are written for it (R-G8, R-G9). |
| R-G5 | The payee is searched among catalog suppliers and vendors (short name, legal name, RUC; accent- and case-insensitive). None found → GA-006: the person sends a RUC or taps "Sin RUC" and types a short name; the party is created with kind `vendor` (E-D021) by `catalog.api.create_vendor(...)`, which checks and looks up a given RUC as R-C5 and R-C6 (E-D046). |
| R-G6 | Category (GA-003 or GA-007): the payee's last used category is the first button, then "Otra categoría", which lists the groups and their categories, from both `catalog` and `expenses` purposes (R-C11, read with `catalog.api.categories(purpose)`, E-D046), at most 9 rows plus "Más", names cut to 20 characters. |
| R-G7 | The account the payment left from: taken without asking when exactly one active account (R-G30) has the payment's currency; otherwise GA-005 lists them. |
| R-G8 | Number (round 4): on confirmation the expense gets `G-YYYY-MM-NN`, where the month is the month it is opened (`msg.received_at` in `cfg.owner.timezone`, E-D007), not the payment date. NN is one more than the highest of the numbers the database holds for that month and the `NN_` prefixes found among the children of that month's `Compras - Pagos` folder, read just before; two digits, three only past 99. A per-month row lock makes NN unique; the expense, its audit row and, only when a payment was given, its first payment and that payment's book row (pending sync) are written in one transaction. A number is never reused: a cancelled expense keeps it. |
| R-G9 | Folder (rows 96, 97): after commit the bot creates `Facturas/<YYYY>/<MM>/Compras - Pagos/<NN>_<short name>` (creating any missing year, month or `Compras - Pagos` folder) and, when a payment was given, saves its proof as `Comprobantes/Pago_<pp>.<ext>`, `pp` counting the expense's payments from 01. A Drive failure is retried and never undoes the expense. The person gets GA-008, or GA-025 for an expense with no payment. |
| R-G10 | Folder levels (row 97): the invoice sits at the expense folder's own level as `Factura_<serie-número>.pdf` (`Boleta_` for a boleta); payment proofs in `Comprobantes/`, quotations in `Cotizaciones/`, guías in `Guias/`. A subfolder is created the first time the bot saves into it. The bot names only the files it saves; a file it did not save is never moved, renamed or deleted. |
| R-G11 | Documents and statuses (row 98): every expense expects its invoice, unless the person marks it "Sin factura"; the person may add a guía or another named document as expected. Each expected document not yet saved by the bot is a "falta" status of the expense. The invoice status clears only when the bot has saved the invoice PDF in the folder; a number typed in a row is not enough. Statuses live in the database and never in a folder name. |
| R-G12 | Expense card (GA-009): number, vendor, category, payments, invoice and what is missing, with the list "Registrar pago", "Adjuntar", "Cambiar categoría", "Marcar sin factura", "Anular", "Volver". "Anular" is offered only while the expense has no payment; it asks GA-016, keeps the number and the folder, and ends its reminders. |
| R-G13 | "Adjuntar" asks GA-010 with the list "Factura", "Guía", "Cotización", "Constancia de pago", "Otro documento", then asks for the file (GA-011). For an invoice the series and number come from an attached XML, the file name or the PDF's text layer, else GA-012; the total from the XML, else GA-013. The file is saved by R-G10 and, for an invoice, R-G16 runs and the person gets GA-014. "Marcar sin factura" sets the invoice to not applicable, rewrites the rows to `-- SIN FACTURA` by R-G16 and answers GA-024. |
| R-G14 | "Registrar pago" adds a payment (proof, amount, currency, date, account) with its own book row (R-G15) and GA-015. Payment state: with no invoice yet, "pagado {sum}"; with the invoice total known, "pago parcial", "pagado" or "pagado de más" against it. |
| R-G15 | Book rows (row 99): one row per payment, appended after the last non-empty row of columns A to K of the book tab: A the account's sheet code, B the date as text `dd/mm/yyyy`, C the concept, D and E soles in and out, F and G dollars in and out (numbers, never text), H to J left empty and never written, K empty. The concept is `(<NN>_<short name>) -- <serie-número>`, or `-- FACTURA PENDIENTE` while the invoice is missing, or `-- SIN FACTURA`. The bot never inserts a row, deletes a row, writes rows 1 to 6, writes column L onward or touches another tab. It re-reads the tail before writing and reads the row back after; a row is written once, by an idempotency key held in the database (identical rows stay allowed, because repeated equal transactions are real). |
| R-G16 | Clearing (rows 98, 99): when the invoice PDF is saved, each book row of the expense is rewritten to `(<NN>_<short name>) -- <serie-número>`, only when uniquely matched: the row at its last known number still holds the stored values; else exactly one row in the tab holds them (its number is then updated). None → nothing is written, the row is marked `gone` and the admin gets GA-021. Several → GA-022 asks which one: inside a person's own flow, that person; when the daily mailbox job (R-G20) filed the invoice, every profile holding `gastos`. Every rewrite writes an audit row with the old and new value. |
| R-G17 | The owner's rows: after each bot write and once a day the bot reads the book tab and records the rows it does not hold (origin `owner`), numbering identical rows by occurrence. A row it held that is no longer there is marked `gone`, reported once (GA-021) and never deleted from the database. An owner row whose `(NN_name)` prefix names a bot expense (the row's month or one of the two before it, same NN and name) is linked to that expense for the monthly check; it does not count as a bot payment. |
| R-G18 | Accountants' copy (row 100): after any change to the book (a bot write or an owner change seen by R-G17), and at most once every `expenses.copy_delay_minutes` (default 5), the bot overwrites the copy's tab with the values of the book tab's columns A to M from row 1, clears rows beyond them and keeps row 4 hidden. It never reads the copy back. The hand-run macro is retired by the runbook. |
| R-G19 | Monthly check (row 102), on day `expenses.month_check_day` (default 3) for the month before: the children of `Facturas/<YYYY>/<MM>/Compras - Pagos`, the book rows whose `(NN_` prefix belongs to that month (row month or the two before it, private note a6) and the bot's expenses of that month are compared. GA-023, sent to every profile holding `gastos`, reports: expenses with their row; expenses or folders with no payment row; rows with no folder; invoices still missing, by vendor; one NN used by two names; folders whose name still says PENDIENTE but hold an invoice PDF; expenses paid above their invoice total; and E4b's bank lines (R-G34). "Ver los {n}" lists the items, 9 rows plus "Más". It only reports: it never renames, moves or writes. |
| R-G20 | Supplier invoices from the mailbox (row 103): once a day, for each open expense whose invoice is missing and whose vendor has a RUC, the bot looks for that RUC's invoices dated from 15 days before the expense was opened, first among capture's delivered invoices (a read-only kernel lookup over capture's invoices and files, no foreign key), then in the invoices mailbox (`expenses.mailbox_account`, one of capture's Google accounts) for messages carrying a PDF or XML of that RUC. One candidate whose total equals the expense's payments, and no other candidate for that vendor → saved by R-G10, cleared by R-G16, GA-019 to the expense's creator and the admin. Several candidates, or a total that differs → GA-020 to the person who entered the expense (else, when that person no longer holds `gastos`, the owner), with the candidates as a list: at most 8 rows, then "Más" and "Ninguno" (10 rows, R-K16). A message sent by a daily job (here, R-G16's GA-022, R-G19 and R-G21) carries its own buttons, whose id holds the record, so it is answered without a focus. |
| R-G21 | Daily reminder: once a day, each person who created an expense with a missing document, and the admin, gets GA-018 with those expenses (at most 10 lines, then "y {n} más") and "Ver pendientes". Nothing is sent when nothing is missing. |
| R-G22 | Search: typing `G-2026-11-14`, `2026-11-14`, `11-14` (current year) or `14` (current month) opens that expense; other text searches vendor names; results at most 9 rows plus "Más"; nothing found → GA-017. |
| R-G23 | Rights: whoever holds `gastos` creates expenses, payments, documents and vendors (`catalog.api.create_vendor` grants this right for kind `vendor` only, E-D046). The admin sees and changes every expense; anyone else sees the expenses they created and those of a person they cover for `gastos` (R-K20: a cover grants only the areas it names, so a cover of another area shows none). "Anular" and "Cambiar categoría" are for the creator and the admin. |
| R-G24 | `expenses.api`, only what 4a's own screens also use: `create_expense`, `add_payment`, `file_document`, `get_expense`, `open_expenses`. Each takes the caller's areas for R-G23. E8 calls `create_expense` and `add_payment` when Compras registers a supplier payment (round 13). |
| R-G25 | Every change writes an audit row (R-K13): the expense number, the action and the fields changed. Book row rewrites carry the old and new concept. |
| R-G26 | The file question (R-K9, reserved by MVP 0): during a module focus, a file sent at a step that asked for one is taken without a question. A file at any other step: a capture person gets K-010 with "Adjuntar aquí" and "Es una factura" (the file then goes to capture exactly as an unclaimed message and the focus stays open); a database person gets K-011 with "Adjuntar" and "Descartar". At a step with no record (GA-001, the search step) there is nothing to attach to: the question is K-010 with only "Es una factura" and "Descartar". This replaces R-K8's E1a rule (a file ends the focus) for modules that declare file steps. |
| R-G27 | Config in `config/erp.yaml`, section `expenses`: `facturas_folder_id`, `book` (spreadsheet id, tab, first data row 7), `accountants_copy` (spreadsheet id, tab), `mailbox_account`, `account` (the Google account whose Drive and Sheets the bot uses, E-D049), `daily_at`, `month_check_day`, `copy_delay_minutes`; E4c adds `generated_book` (spreadsheet id of "Libro de bancos", R-G37). `scripts/check_erp_config.py` validates it. |
| R-G28 | Channel parity (R-K16): every flow above runs in tests on Telegram and WhatsApp payloads; titles at most 20 characters, lists at most 10 rows. A daily message to a WhatsApp person outside the 24-hour window fails like any message without a template (R-K25); the expense is unchanged. |

### Bank statements (E4b)

| ID | Requirement |
| --- | --- |
| R-G29 | Module `invoicebot.modules.bank`, area `admin`, button prefix `ban_`, texts `BA-`, tables `bank_`. No Menú command: Admin's list gains "Estados de cuenta" after "Catálogo", which shows BA-001, BA-003 or BA-004 with "Ver carpeta". |
| R-G30 | Accounts (rows 105, 106), section `bank` of `config/erp.yaml`: `statements_folder_id` (the `EECC` folder), `reminder_day` (default 1), and per account: `code`, display name, currency (`PEN`, `USD`), last four digits, bank folder and currency folder names, statement `format` (`range`: period as two dates; `month`: period as a month name), first month, legacy file-name pattern, sheet code for the book, password secret name, `active`. Passwords are secrets declared by the `bank` scope; they never reach logs, audit or the outbox. |
| R-G31 | Coverage: an account is in sync when, for every month from its first month to the last closed month, its year folder `EECC/<bank>/<currency>/<YYYY>/` holds a file whose name parses to that account and month, by the standard name or the account's legacy pattern, or `bank_statements` holds it. |
| R-G32 | Reminder: on `reminder_day` and every later day while an active account is out of sync, the admin gets BA-001 for the last closed month, or BA-003 when older months are also missing (the backlog). When the admin has no flow open, the admin's focus moves to `bank`, step "esperando estados" (R-K8 rules apply); otherwise the message offers "Enviar estados", which opens that step. "Recordarme mañana" ends the focus; the next day's run asks again. Nothing is sent when every account is in sync. |
| R-G33 | Intake: a PDF in that step is opened in the helper process; when encrypted, with each active account's password. The original encrypted file is never stored. The header must give an account (last four digits and currency), a period of exactly one calendar month, and the currency. Passed → renamed `YYYY-MM_<CODE>_<CUR>_<last4>.pdf`, saved in the account's year folder (created when missing), recorded with its month totals and closing balance when they can be read, and BA-002 says what is still missing. Failed → BA-005 (no password opens it), BA-006 (not a statement of a configured account; a capture person also gets R-G26's "Es una factura"), BA-007 (period not one month), BA-008 (already filed, nothing changed) or BA-009 (currency differs from the account). |
| R-G34 | Bank line of the monthly check (`bank.api.month_lines`): per active account, the statement's month in and out totals are compared with the book rows of its sheet code and currency dated in that month: equal → "coincide"; else the difference; no statement → "falta el estado de cuenta"; totals unreadable → "no pude leer los totales". |
| R-G35 | Parsing is tested on synthetic PDFs of both formats, with and without a password; tests never use real statements. |

### Bank sheet migration (E4c)

| ID | Requirement |
| --- | --- |
| R-G36 | First load (row 101): `invoicebot expenses-book-load [--dry-run]` reads every row of the book from row 7 into the database (origin `backfill`): the text date, amounts, sheet code, concept, column K, and from the concept the `NN`, name and normalised document (spaces removed, upper case). `--dry-run` writes nothing and prints the counts. An unparseable row is counted and named by row number, never fatal. A second run adds nothing. It ends by comparing, per sheet code and currency, the database's in and out sums with the book's own per-bank totals, and prints any difference. |
| R-G37 | Generated book (round 13): from the database the bot builds one tab per calendar year (`2024`, `2025`, …) and one all-years tab (`Todos`), with the book's columns A to K, header totals per bank and currency computed by the bot (no formula with a fixed row range), and rows in date then entry order. It is rebuilt after each change, at most once every `expenses.copy_delay_minutes`. They live in a new file, "Libro de bancos" (E-D040), created by the runbook in the book's folder; its spreadsheet id is config, like the book's (R-G27): key `generated_book` of section `expenses`. The bot writes only its tabs. |
| R-G38 | Parallel run: until the switch, the old book keeps receiving the bot's rows and the owner's (R-G15 to R-G17), and each monthly check adds GA-030: whether the old and the generated totals match per bank and currency. |
| R-G39 | Switch: Gastos → "Libro de bancos" shows GA-026 with "Usar libro nuevo" (only to the admin) and "Volver". "Usar libro nuevo" asks GA-031 with "Sí, cambiar" and "Volver", and is refused with GA-032 unless the last monthly check matched. After the switch the bot stops writing to the old book and renames it with the suffix " (archivo)"; the accountants' copy is generated from the database in the same file, tab and columns A to M. This step ships only when E-D041 is settled. |

## 3. Data (migration `0028_expenses`, after E2a's `0027_padron_address`, which follows E3a's `0026_catalog_area`; expand-only)

| Table | Columns |
| --- | --- |
| `expenses_months` | `year`, `month` (primary key both), `last_nn` (the per-month lock row of R-G8) |
| `expenses_expenses` | `id`, `number` (unique), `year`, `month`, `nn` (unique `year`, `month`, `nn`), `party_id`, `category_id`, `folder_name`, `folder_id` (nullable until created), `invoice_state` (`missing`, `filed`, `not_applicable`), `invoice_kind` (`factura`, `boleta`), `invoice_doc`, `invoice_total` (numeric 12,2), `invoice_currency`, `invoice_file_id`, `state` (`open`, `cancelled`), `cancelled_at`, `created_by`, `created_at` |
| `expenses_documents` | `id`, `expense_id`, `kind` (`invoice`, `guia`, `quote`, `payment_proof`, `other`), `label`, `expected` (bool), `file_id` (nullable: null and expected = missing), `file_name`, `created_by`, `created_at` |
| `expenses_payments` | `id`, `expense_id`, `account_code`, `paid_on`, `amount` (numeric 12,2), `currency`, `proof_document_id`, `created_by`, `created_at` |
| `expenses_book_rows` | `id`, `origin` (`bot`, `owner`, `backfill`), `idem_key` (unique), `sheet_code`, `row_date` (date), `date_text`, `concept`, `in_pen`, `out_pen`, `in_usd`, `out_usd`, `tag`, `occurrence`, `sheet_row` (last known), `state` (`pending`, `present`, `gone`), `payment_id` (nullable), `expense_id` (nullable), `parsed_nn`, `parsed_name`, `parsed_doc`, `synced_at` |
| `expenses_checks` | `id`, `year`, `month`, `ran_at`, `result` jsonb |
| `bank_statements` | `id`, `account_code`, `year`, `month`, `file_id`, `file_name`, `total_in`, `total_out`, `closing_balance` (all three nullable: totals unreadable, R-G33, R-G34), `filed_by`, `filed_at`; unique (`account_code`, `year`, `month`) |

- `k_grants.area` CHECK widens to the six areas (`gastos` added to the five `0026_catalog_area` allows); `k_invites.areas` CHECK widens the same way (`gastos` added; it never holds `catalogo`).
- `catalog_parties.kind` CHECK widens with `vendor`. The migration seeds the group "Gastos operativos" (purpose
  `expenses`) with the categories Combustible, Peajes y estacionamiento, Alimentación, Salud, Impuestos y bancos and
  Otros (chat section 4b, round 13). R-C11 (MVP 2a) names this group "Gastos operativos" too; this spec amended its
  wording, which said "Gastos".
- Row changes of the book and every expense change go to `k_audit` (R-K13); there is no separate history table.
- Accounts are config, not rows; `account_code` and `sheet_code` refer to config values.
- No foreign key points to capture tables; the capture lookup of R-G20 is read-only.

## 4. Texts

Amounts are written as the mock-ups do: `S/ 1,200.00`, `USD 1,200.00`. Months in BA texts are Spanish month names.

| Id | Text |
| --- | --- |
| K-010 | Estás en {area}. ¿Qué hago con {file}? |
| K-011 | ¿Adjunto {file} a {record}? |
| GA-001 | ¿Qué hacemos? |
| GA-002 | Envíame la constancia de pago (foto o PDF). Si aún no pagas, escribe el nombre del proveedor. |
| GA-003 | Transferencia de {amount} a {payee}. ¿Qué es? |
| GA-004 | No pude leer {field} en la constancia. Escríbelo. |
| GA-005 | ¿De qué cuenta salió el pago? |
| GA-006 | No tengo a "{text}". Envíame su RUC para registrarlo, o toca "Sin RUC". |
| GA-007 | ¿En qué categoría? |
| GA-008 | Guardado en {path}. Falta su factura. Fila agregada al libro de bancos:\n{concept} |
| GA-009 | {vendor} · {category}\nPagos: {payments}\nFactura: {invoice}{missing} |
| GA-010 | ¿Qué adjuntas? |
| GA-011 | Envíame el archivo. |
| GA-012 | ¿Serie y número de la factura? (por ejemplo F001-123) |
| GA-013 | ¿Total de la factura? |
| GA-014 | Factura {doc} guardada. La fila del libro de bancos ahora dice:\n{concept} |
| GA-015 | Pago de {amount} registrado ({account}, {date}). Fila agregada al libro de bancos. |
| GA-016 | {number} queda anulado: conserva su número y su carpeta, y no pediré más documentos. ¿Anulo? |
| GA-017 | No encontré gastos con "{text}". |
| GA-018 | Faltan documentos en {n} gastos:\n{lines} |
| GA-019 | Llegó la factura {doc} de {vendor} por {total}. La guardé en {number} y la fila del libro de bancos ahora dice:\n{concept} |
| GA-020 | Encontré facturas de {vendor} que pueden ser de {number} (pagado {paid}). ¿Cuál es? |
| GA-021 | Ya no encuentro en el libro de bancos la fila {date} · {concept} · {amount}. No escribí nada. Si la borraste a mano, no hace falta hacer más. |
| GA-022 | Hay {n} filas iguales a {date} · {concept}. ¿Cuál cambio? |
| GA-023 | Carpeta y libro de bancos:\n✓ {ok}{count_lines}{other_lines}{bank_lines} |
| GA-024 | Marcado sin factura. La fila del libro de bancos dice:\n{concept} |
| GA-025 | Guardado en {path}, sin pago; no se agregó fila al libro de bancos. Falta su factura. |
| GA-028 | ¿Con qué nombre corto lo guardo? |
| GA-029 | Encontré estos con "{text}". ¿Cuál es? Si ninguno, escribe otro nombre. |
| GA-033 | Escribe el número del gasto o el nombre del proveedor. |
| GA-034 | ¿Cuál gasto? |
| GA-035 | No hay gastos pendientes. |
| GA-036 | No hay una cuenta activa en {currency}. Revisa el monto o sal con /gastos. |
| GA-026 | Libro de bancos nuevo, en paralelo con el antiguo.\nÚltimo cierre comparado: {last} |
| GA-030 | Libro antiguo y libro nuevo: {state} |
| GA-031 | Desde ahora el libro nuevo es el que vale: dejo de escribir en el antiguo y lo renombro "(archivo)". La copia de los contadores sale del libro nuevo, en el mismo enlace. ¿Cambio? |
| GA-032 | Aún no: el cierre de {month} no coincidió entre los dos libros. |
| BA-001 | Faltan {n}:\n{lines}\nEnvíamelos como PDF, en cualquier orden. |
| BA-002 | {account} · {month} {year}. {action} {name}.\nFaltan {n}. |
| BA-003 | Faltan {n} estados de cuenta anteriores además de {month}:\n{lines} |
| BA-004 | Están todos los estados de cuenta hasta {month}. |
| BA-005 | No pude abrirlo con las claves guardadas. Envíamelo sin clave. |
| BA-006 | Este PDF no parece un estado de cuenta de tus cuentas. |
| BA-007 | Es de {account}, pero su periodo ({period}) no es un mes completo. Envíame el del mes. |
| BA-008 | Ya tenía {name}. No cambié nada. |
| BA-009 | La moneda del PDF ({currency}) no es la de {account}. |
| BA-010 | Carpeta de los estados de cuenta: {link} |
| BA-011 | {account} · {month} {year}. {action} {name}.\nYa están todos los estados de cuenta hasta {last}. |

BA-010 and BA-011: E4b, decided while planning. BA-010 answers "Ver carpeta"; `{link}` is
`https://drive.google.com/drive/folders/<statements_folder_id>`. BA-011 replaces BA-002 when the statement just filed
was the last one missing.

Values. `{file}` is "la foto" or "el archivo"; `{record}` is the record's name ("el gasto G-2026-11-14"). `{field}` is
"el monto", "la fecha" or "a quién se pagó". `{action}` is "Quité la clave y lo guardé como" or "Lo guardé como".
`{lines}` in BA-001 are `Banco A · soles`; in BA-003 `Banco A · soles: ago, set, oct`.

Lists inside a text show at most 9 entries, then ` y {n} más` (or a last line `y {n} más`); names in them are cut to
20 characters. In GA-009, `{payments}` is `S/ 1,200.00 · 14/11/2026` entries joined by `, `, then ` ({state})` with R-G14's payment state, or `ninguno`;
`{invoice}` is `F001-123 · S/ 1,200.00`, `falta` or `sin factura`; `{missing}` is `\nFalta: ` and the other missing
documents (`guía`, a document's label), or empty, so a missing invoice shows once. In GA-018 each line of `{lines}` is
`G-2026-11-14 · {vendor} · falta {documents}`, for example `G-2026-11-14 · Grifo Sur · falta factura, guía`.

In GA-023, `{ok}` is `1 gasto con su fila` or `{n} gastos con su fila`. `{count_lines}` holds, in this order and only
when the count is above 0, a singular or plural line:

- `\n✗ 1 gasto sin pago registrado` or `\n✗ {n} gastos sin pago registrado`;
- `\n✗ 1 pago sin carpeta` or `\n✗ {n} pagos sin carpeta`;
- `\n✗ 1 factura pendiente` or `\n✗ {n} facturas pendientes`, followed by ` ({vendors})`.

`{other_lines}` holds one `\n✗ ` line per other finding of R-G19, each cut to 60 characters. `{bank_lines}` holds one
line per active account (R-G34), with the month's in and out totals, not a balance (E-D038):

- `\nBanco A · PEN: entradas S/ 1,200.00 y salidas S/ 800.00, igual que el estado de cuenta.`
- `\n✗ Banco A · PEN: el libro difiere del estado de cuenta en salidas S/ 12.50.`
- `\n✗ Banco A · PEN: falta el estado de cuenta.`
- `\n✗ Banco A · PEN: no pude leer los totales.`

When GA-023 would pass 1024 characters (R-K16), entries leave `{other_lines}` from its end into its `y {n} más` line;
"Ver los {n}" still lists every item.

GA-030's `{state}` is `coinciden en todos los bancos y monedas`, or `difieren en ` and the differing pairs, for example
`Banco A · PEN (S/ 12.50)`. GA-026's `{last}` is `{month}: ` and a GA-030 `{state}`, or `ninguno aún`. After the switch
the "Libro de bancos" entry leaves the Gastos list.

Headings (R-K10): `Gastos`, `Gastos · G-2026-11-14`, `Gastos · cierre de octubre`, `Admin · Estados de cuenta`,
`Admin · Estados de cuenta · noviembre`.

Button and row titles: "Nuevo gasto", "Pendientes ({n})", "Buscar gasto", "Libro de bancos", "Salir", "Otra
categoría", "Sin RUC", "Registrar pago", "Adjuntar", "Cambiar categoría", "Marcar sin factura", "Anular", "Volver",
"Factura", "Guía", "Cotización", "Constancia de pago", "Otro documento", "Ninguno", "Más", "Ver los {n}", "Ver
pendientes", "Usar libro nuevo", "Sí, cambiar", "Recordarme mañana", "Enviar estados", "Ver carpeta", "Adjuntar
aquí", "Es una factura", "Descartar"; account rows `<bank> · <moneda>`: the account's display name cut to 14
characters, ` · ` and the currency code (`PEN`, `USD`), so at most 20 (`Banco A · PEN`); categories and vendor names
cut to 20 characters.

## 5. Decisions

| Id | Decision |
| --- | --- |
| E-D027 | Two modules, because a module has one area (R-K2): bank statements are an Admin module (platform plan, "new admin module"; mock-up section 7 heads them "Admin · Estados de cuenta"), expenses are headed "Gastos" (mock-up section 8). |
| E-D028 | Expenses are entered from their own area `gastos`. Open question Q2 asked it and round 13 answered only its first half (one supplier payment creates both records); the mock-ups head every expense screen "Gastos" (section 8), and a business area is how the kernel grants work to someone other than the admin (R-K11), so the area follows the mock-ups. The owner and every `admin: true` profile always hold it (R-G1); anyone else gets it by a grant. |
| E-D029 | NN is the database's counter checked against the month folder's existing `NN_` names, so a folder made by hand in the same month is never repeated. The bot does not fill gaps left by hand numbering; from the bot's own numbers on there are none. |
| E-D030 | Status lives in the bot (round 5). The sheet's `-- FACTURA PENDIENTE` is written and removed by the bot only on its own rows. Old folders whose name still says PENDIENTE are reported by the monthly check and left for the owner: round 5 allows renaming, row 102 says the check never acts, and the bot's own folders never carry a status. |
| E-D031 | One marker for an expense that will have no invoice: `-- SIN FACTURA`, chosen from the owner's own variants (`NO FACTURA`, `SIN FACTURA`, `SOLO_BOLETA`). |
| E-D032 | The bot writes no ITF or bank-fee rows in 4a: round 13 places them as rows added from the statement, which is E10. The owner keeps typing them; R-G17 records them. |
| E-D033 | No operation link in 4a: operations arrive in E6 and the repo forbids a hook without a caller. The operation button of mock-up section 8 and its "Sin operación" choice arrive with E8. |
| E-D034 | The 4b entry point is `expenses.api.create_expense` and `add_payment`, which 4a's own "Nuevo gasto" and "Registrar pago" already call, so E8 adds a caller, not a rule. |
| E-D035 | A mailbox invoice is filed in the expense folder only. Putting it into capture's own register is the Compras thread flow of chat section 10 (E8); capture is not edited in 4a. |
| E-D036 | The statement reminder opens the admin's focus when no flow is open (else its "Enviar estados" does, R-G32), so a PDF sent next goes to `bank`, not to capture. Inside the statement step a PDF that is not a statement is answered with BA-006, which offers a capture person "Es una factura" (R-G33), so an invoice sent by mistake still reaches capture; only outside a step that asks for a file does the file question (R-G26) apply. |
| E-D037 | Decryption and header reading use `pypdfium2`, already a dependency, inside the helper process. The plan's first step is a spike that confirms a password-free copy can be saved; if it cannot, the coordinator adds one PDF library in its own pull request. |
| E-D038 | The bank line compares the month's in and out with the statement's month totals, not a running balance: the book starts with no opening balance, so a cumulative balance would never match. |
| E-D039 | The accountants' copy is overwritten, values only, after each change and at most every few minutes: it is read-only for the accountants (round 4), so overwriting loses nothing. |
| E-D040 | The per-year and all-years tabs live in a new file, "Libro de bancos", in the same Drive folder as the book. Private note a2 offered both; round 13 approved "database as source, per-year tabs, all-years tab, light copy" without placing them. A new file keeps generated tabs apart from the rows the owner still types during the parallel month (R-G38), and the switch (R-G39) then only archives the old book instead of removing tabs from it. |
| E-D041 | **Open (owner).** Who enters the bank movements that are not expenses once the database is the source: customer wires (E5 records customer payments, but no row is specified), currency exchange legs and partner loans (no record decides them), ITF and fees (E10). Today the owner types them into the book. Until answered, E4c stops before the switch (R-G39) and the owner keeps typing them. |
| E-D042 | Payments that never have an invoice and that the owner keeps today only as rows (tax payments, bank fees) get no forced `G-` number or folder: such a payment gets one only if someone enters it as an expense in "Impuestos y bancos" (round 14 keeps one category and moves the tax trail to a late roadmap row, which decides their records). |
| E-D043 | Daily messages (missing documents, statements, mailbox finds) go straight to the people concerned, because admin notices and the 08:00 summary are E5. E5 moves them into the summary and "Avisos". |
| E-D044 | E4 needs E3a, not only E1b: the expense category is a catalog category (R-C11 "E4 adds" its group), vendors are catalog parties (E-D021), and the daily tasks come from R-C21. The migration therefore follows `0025_catalog`. |
| E-D045 | Reading a payment proof is a help, never a gate: every field is confirmed by the person, and a field the OCR cannot read is asked. |
| E-D046 | 4a amends R-C20's closed list of `catalog.api` with two functions: `catalog.api.create_vendor(...)` (a party of kind `vendor`, its RUC checked and looked up as R-C5 and R-C6; the only party `gastos` may create) and `catalog.api.categories(purpose)` (groups and categories of one purpose). E4 adds them in the catalog module, as steps of E4a's plan, so `expenses` keeps reaching the catalog only through its `api`. |
| E-D047 | R-G7 and R-G15 need the bank accounts that R-G30 defines in E4b. E4a reads only `code`, `name`, `currency`, `sheet_code` and `active` from `modules.bank.accounts`, so E4a runs before E4b and E4b adds the rest of R-G30 without a change to E4a. |
| E-D048 | Finding and naming a vendor (R-G3, R-G5) widens the existing `catalog.api.search` and `catalog.api.get_supplier` to parties of kind `vendor`, instead of a third new function; with E-D046 that is the whole 4a change to R-C20. A holder of only `gastos` gets the reduced view of a supplier: no bank account, e-mails, quote e-mail, terms, address or tax id (least privilege, coordinator decision 2026-12-01). |
| E-D049 | R-G8 and R-G19 read and file into month and expense folders the owner made by hand, which the `drive.file` scope cannot see, so the bot's Google account (R-G27 `account`) needs the full `drive` scope. The owner grants it once, by hand, when E4a's last part ships; until then the bot reports such folders instead of filing into them. |
| E-D050 | Retries of book writes (R-G9) and the delayed accountants' copy (R-G18) need a job that runs every few minutes; the kernel has only daily tasks (R-C21), so E4a adds a periodic module task to the kernel, its first caller. |
| E-D062 | The file question (R-G26) uses K-010 and K-011, since K-008 and K-009 are MVP 0's. A database person at a step with no record gets K-010 with only "Descartar", because capture is not theirs (R-K21). "Descartar", and a press with nothing pending, send nothing. "Es una factura" hands capture a copy of the stored original whose `external_id` is the original's plus `#k`, so a second press is a duplicate and does nothing. |
| E-D063 | Readings taken while planning part 2. Confirmations (GA-008, GA-014, GA-015, GA-024, GA-025) are queued in the message's transaction; Drive, the book append, the owner-row read and the rewrite run after the commit, and GA-021 and GA-022 come from that work. "Nuevo gasto" asks proof, unread fields, payee, account (only when R-G7 cannot pick it), category, and the category press creates the expense. A proof without a currency lists every active account and takes the chosen one's. "Registrar pago" asks for the proof. GA-009's `{payments}` ends with the payment state. "Otro documento" is labelled by the file's name, cut to 20; marking a document as expected has no screen in this part. An invoice XML is read and the PDF is still asked for. GA-022's candidates are buttons titled `Fila {n}`. "Buscar gasto" asks GA-033, the Pendientes and search lists are headed GA-034, and an empty Pendientes says GA-035. A cancelled expense's card ends with the line `Anulado`. Two calls to Drive stay inside the message: "Adjuntar" saves its file before it confirms (R-G10, R-G11), and the month's folders are read just before an expense is numbered (R-G8). A currency no active account has gets GA-036 and the amount is asked again. "Adjuntar" on a file sent at another record does nothing. |
| E-D064 | R-G5 gives no text for two of its screens: GA-029 asks which payee when the search is not one exact hit, and GA-028 asks the short name after "Sin RUC" (or when the read name cannot be a folder name). |
| E-D078 | 2026-12-07 (review): when the bank stops waiting (R-G32, D7, D9) while a file still waits for "Es una factura", its focus moves to a kernel parked step: no text or new file goes to the module, and only that button still answers. |
