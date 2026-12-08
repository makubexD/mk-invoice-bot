# Spec: ERP · /admin messages and settings

Roadmap: `docs/plan-erp.md`. Mock-ups: "/admin as the source of truth: messages and settings" (private), approved by the
owner on 2026-12-07. All examples here are made up.

/admin is the source of truth for every message and every setting that can be one. Code and host files hold only
defaults. Nobody enters the host except for secrets, infrastructure and deploys.

## 1. Scope

| Phase                   | In scope                                                                                                                                                                                                                                                                                                                                         | Before |
| ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------ |
| A1 `erp-admin-settings` | Admin → Mensajes for the ERP chat texts (`K-`, `AD-`, `BA-`, `CA-`, `GA-`): find, read, preview, change, restore                                                                                                                                                                                                                                 | A2     |
| A2                      | ERP button and row labels, fragments, value words and Menú descriptions get catalog ids and appear in Mensajes, with the text kinds E5 adds (row description, list title, summary line, value word, e-mail subject, body and signature, sheet row; mvp2b R-Q1)                                                                                   | E5a    |
| A3                      | Admin → Ajustes with its store and live view (E-D172), and Archivos first: the Gastos book's yearly tab and the folder links                                                                                                                                                                                                                     | E5a    |
| A4                      | Every value kind E5 needs: whole number, percent, short text, account choice, time, choice, a list setting (pairs of catalog products) and an e-mail per person. Ajustes → Horarios starts here with the time kind, so E5a's `notices.summary_at` is editable from its first day. Avisos stays E5a's own screen (mvp2b R-Q6) over the same store | E5a    |
| A5                      | The host-file schedules move to Ajustes → Horarios, and the ERP limits                                                                                                                                                                                                                                                                           | E5b    |
| A6                      | Ajustes → Empresa, Correos and Cuentas; Mensajes → Correos and Hojas                                                                                                                                                                                                                                                                             | E5b    |
| A7                      | Capture's own texts and settings (§6): a change to capture, approved on its own                                                                                                                                                                                                                                                                  |        |
| A8                      | Capture profiles merged into Personas, and Avisos for them: its own spec                                                                                                                                                                                                                                                                         |        |
| A9                      | One small admin web page (§7), only if the chat proves awkward                                                                                                                                                                                                                                                                                   |        |

Stays on the host, and is never edited from /admin: the sheet column maps, path and file-name patterns; the
reimbursement Excel template, its hash and cell map; WhatsApp template names; accounts, sign-in and secrets; module
on/off switches and anything that goes with a deploy or a migration; store, portal, parsing, routing and matching
definitions; backups, retention, size and rate limits and other operations settings (business limits, such as amounts and days, are settings); the catalog first load.

## 2. Requirements

### Messages (A1)

| ID    | Requirement                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ----- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-A1  | Only a person who holds the `admin` area sees or changes messages and settings. A cover never gives `admin` (R-K20), so a person left in charge never can. A press on an old button by someone without the area gets `K-002` and changes nothing.                                                                                                                                                                                                                                                                                                                                                                                             |
| R-A2  | `/admin` shows its entries as a list: "Personas", "Permisos", "Mensajes", "Ajustes" (from A3), "Catálogo" and "Estados de cuenta" when those modules are on, "Avisos" (from E5a), "Salir" (amends R-K18).                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| R-A3  | The effective text of an id is the stored text when there is one, else the in-code default. Every ERP message uses the effective text, whatever builds it: replies, notices, daily tasks, the invite welcome and refusal, and the catalog load report sent from the command line. A change applies from the next message, with no restart.                                                                                                                                                                                                                                                                                                    |
| R-A4  | Only changed texts are stored. Saving a text equal to its default, or "Original", removes the row.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| R-A5  | A new text uses exactly the placeholders of its default, no more and no fewer, each written `{name}` and none more often than in the default. A format spec, a conversion, `.` or `[ ]` access, a numbered or empty field and doubled braces are refused. Placeholder names stay as they are in code (not translated).                                                                                                                                                                                                                                                                                                                        |
| R-A6  | A new text is trimmed and not empty. Each text has a kind with its limits: a message up to 600 characters; a label or list title up to 20, one line; a row or Menú description up to 72, one line; a value word up to 40, one line; a summary line up to 200, a mail subject and a sheet row up to 120, each one line; a mail body up to 2,000 and a signature up to 300. WhatsApp refuses two equal buttons on a screen, so a label may not equal, ignoring case, another label of its catalog, when saved or restored. Later kinds add their own limits. A refusal says what is wrong, saves nothing and keeps the person on the same step. |
| R-A7  | A stored text that no longer passes R-A5 or R-A6 against today's default (a deploy changed it), or whose id no longer exists, is not used: the default is, and the id is logged. The row stays.                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| R-A8  | No edited text can stop a module message from being sent: a body over 1,024 characters with buttons, or 4,096 without, is cut with "…" (R-K16). A list screen with a fixed room for its lines may lose its last lines to this cut when its text is made much longer.                                                                                                                                                                                                                                                                                                                                                                          |
| R-A9  | Mensajes asks for a word or a code, with "Cambiados", "Por área" and "Volver". The search ignores case and accents and looks in the effective texts and the ids of the enabled modules; an exact id opens its card. Results come 8 to a page with "Más" and "Volver". Row titles are the id and the start of the text, cut to 20 characters. The typed word is shown back cut to 40.                                                                                                                                                                                                                                                          |
| R-A10 | "Por área" lists the enabled catalogs by their area name (General, Admin, Estados de cuenta, Catálogo, Gastos) and then their texts; "Cambiados" lists only the ids with a stored text that is in use. Both page as R-A9.                                                                                                                                                                                                                                                                                                                                                                                                                     |
| R-A11 | A card shows the id and its area, the effective text, whether it is the original or who changed it and when (`dd/mm`), and what the bot fills in for each placeholder. The text with example values ("Así se ve") comes as its own message before the card. Buttons: "Cambiar", "Original" (changed texts only), "Volver".                                                                                                                                                                                                                                                                                                                    |
| R-A12 | "Cambiar" asks for the new text, naming the placeholders to keep. A valid answer is previewed with example values, with "Guardar", "Cambiar" and "Cancelar"; nothing is stored before "Guardar". "Original" shows the default and asks "Sí, volver" or "Cancelar".                                                                                                                                                                                                                                                                                                                                                                            |
| R-A13 | Every saved change and restore writes one audit row in the same transaction (R-K13): the id, the text before and the text after.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| R-A14 | Each placeholder of each ERP catalog has a short Spanish meaning and a made-up example value, held with its catalog. A test fails when one is missing.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| R-A15 | The screens work the same on Telegram and WhatsApp within R-K16.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| R-A23 | While the editor waits for typed text (a search, a new text), a message without a leading `/` goes to it even when its first word is a command ("gastos", "pendientes de pago"). With `/` it is the command as today (amends R-K6 and R-K8, only for steps a module names as taking free text).                                                                                                                                                                                                                                                                                                                                               |
| R-A24 | Two buttons of one screen never leave with the same title: titles are cut to 20 once filled, and a repeated one, ignoring case, gets a number. R-A6 refuses what it can see; this covers fixed buttons of other catalogs and names.                                                                                                                                                                                                                                                                                                                                                                                                           |

### Settings (A3 to A6)

| ID    | Requirement                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| ----- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-A16 | The effective value of a setting is the stored value, else the host file's, else the code default. Only changes are stored; "Original" removes the stored one.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| R-A17 | A change is checked by the owning module's own settings model, so chat, host file and any later web page pass the same check. A refused value says what is expected and saves nothing.                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| R-A18 | Each confirmation says when the change applies ("desde ahora" or "desde mañana"), and writes an audit row. No restart is needed.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| R-A19 | Ajustes groups settings by what they are about (Archivos, Horarios, Facturas, Empresa, Correos, Cuentas, WhatsApp, and Ventas, Compras and Gastos for those modules' own). Each row shows the current value.                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| R-A20 | A setting that points to a file is checked before it is saved: the admin pastes a Drive link, the bot takes only the file id from a Drive address (it never fetches the pasted URL), confirms it can open it and that the tab exists. It refuses a folder or sheet that the owner's account does not own or that the bot cannot write to, and an accountants' copy tab that holds data, unless it is the one the bot wrote last; checking never writes to the file (E-D211). A3 covers the Gastos book (sheet, yearly tab, first row), the accountants' copy, and the Facturas and bank statement folders.                                              |
| R-A21 | A list setting (A4; first use: `purchases.assembly` of mvp2b R-Q69, pairs of catalog products, service and assembled product) shows its rows, paged, with "Agregar" and "Quitar". Each side of a pair is picked by searching the catalog, never typed as an id. The owning module checks each row and refuses a repeated or unknown one. Adding and removing lock the setting's row and are audited one row at a time.                                                                                                                                                                                                                                  |
| R-A22 | Personas holds an optional e-mail per person (A4), used only as the copy address of the company mail (mvp2b R-Q9, R-Q14). A person's screen gains the row "Correo" (`AD-103`), which asks `AD-036`. An answer not of the form `x@y.z`, in plain ASCII, gets `AD-037`; a valid one is saved (`AD-038`); "-" removes it (`AD-060`). The audit row names the field, never the address. When someone else saves a different address or removes it, that person gets one message naming who did it, with the address saved (`AD-033`) or removed (`AD-034`); only they are sent it. Your own change, or one that changes nothing, sends no message (E-D212). |

Other value kinds (day of month, amount, e-mail list, account record) get their screen with the first setting of that
kind.

## 3. Data

All expand-only. Migration numbers are the next free ones when each phase is built.

| Table        | Columns                                                                                                         | Phase |
| ------------ | --------------------------------------------------------------------------------------------------------------- | ----- |
| `k_texts`    | `text_id` text primary key, `body` text NOT NULL, `changed_by` text NOT NULL, `changed_at` timestamptz NOT NULL | A1    |
| `k_settings` | `key` text primary key, `value` jsonb NOT NULL, `changed_by` text NOT NULL, `changed_at` timestamptz NOT NULL   | A3    |
| `k_people`   | gains `email` text, nullable                                                                                    | A4    |

## 4. Texts

Texts of A1 and of A4's e-mail screen. Texts of later phases are added here when each phase is planned. This spec uses `AD-039` to `AD-099` for
chat texts, `AD-105` to `AD-199` for labels and `AD-501` up for value words. "Volver" is `AD-104`, defined once, in
mvp2b §5; A1 builds it first. `AD-036` to `AD-038` and `AD-103` were first drafted for E5 and are defined here.

| Id     | Text                                                                                  |
| ------ | ------------------------------------------------------------------------------------- |
| AD-039 | Escribe una palabra del mensaje o su código. Ejemplo: enlace, o AD-012.               |
| AD-040 | Encontré {count} con «{query}».                                                       |
| AD-041 | Así se ve:\n{preview}                                                                 |
| AD-042 | No encontré nada con «{query}». Prueba otra palabra.                                  |
| AD-043 | No hay mensajes cambiados.                                                            |
| AD-044 | Mensajes cambiados: {count}.                                                          |
| AD-045 | ¿De qué área?                                                                         |
| AD-046 | Mensajes de {area}: {count}.                                                          |
| AD-047 | {code} · {area}\nTexto ({state}):\n{text}\n{notes}                                    |
| AD-048 | Escribe el texto nuevo. Deja {placeholders} tal cual.                                 |
| AD-049 | Escribe el texto nuevo.                                                               |
| AD-050 | Así quedará:\n{preview}                                                               |
| AD-051 | Listo: {code} cambiado. Se usa desde ahora.                                           |
| AD-052 | ¿Vuelvo al texto original?\n{text}                                                    |
| AD-053 | Listo: {code} vuelve al original.                                                     |
| AD-054 | No conozco {unknown}. En este mensaje puedes usar {placeholders}. Escríbelo otra vez. |
| AD-055 | No conozco {unknown}. Este mensaje no lleva partes entre llaves. Escríbelo otra vez.  |
| AD-056 | Falta {missing}. Escríbelo otra vez con {placeholders}.                               |
| AD-057 | Revisa las llaves: cada parte va escrita como en el original. Escríbelo otra vez.     |
| AD-058 | Máximo {max} letras y el tuyo tiene {length}. Escríbelo otra vez.                     |
| AD-059 | Este texto va en un botón: una sola línea. Escríbelo otra vez.                        |
| AD-061 | No repitas {repeated}: va como en el original. Escríbelo otra vez.                    |
| AD-062 | Ya hay otro botón que dice «{text}». Cambia ese primero o usa otras palabras.         |
| AD-063 | Este texto va en una sola línea. Escríbelo otra vez.                                  |
| AD-105 | Mensajes                                                                              |
| AD-106 | Cambiados                                                                             |
| AD-107 | Por área                                                                              |
| AD-109 | Más                                                                                   |
| AD-110 | Cambiar                                                                               |
| AD-111 | Original                                                                              |
| AD-112 | Guardar                                                                               |
| AD-113 | Cancelar                                                                              |
| AD-114 | Sí, volver                                                                            |
| AD-115 | Personas                                                                              |
| AD-116 | Permisos                                                                              |
| AD-117 | Salir                                                                                 |
| AD-118 | Invitar                                                                               |
| AD-119 | Dar {area}                                                                            |
| AD-120 | Quitar {area}                                                                         |
| AD-121 | ✓ {area}                                                                              |
| AD-122 | Listo                                                                                 |
| AD-123 | Ver permisos                                                                          |
| AD-124 | Dejar a cargo                                                                         |
| AD-125 | Confirmar                                                                             |
| AD-126 | Terminar encargo                                                                      |
| AD-501 | original                                                                              |
| AD-502 | cambiado el {date} por {name}                                                         |
| AD-503 | El bot llena: {list}.                                                                 |
| AD-504 | Personas y permisos                                                                   |
| AD-505 | A cargo de {name} hasta el {date}.                                                    |
| AD-506 | …y {count} más.                                                                       |

Texts of A3, Ajustes (R-A16 to R-A20):

| Id     | Text                                                                                   |
| ------ | -------------------------------------------------------------------------------------- |
| AD-064 | ¿Qué ajustes quieres ver?                                                              |
| AD-065 | {group}. Toca uno para verlo o cambiarlo.                                              |
| AD-066 | {setting} ({state}):\n{value}                                                          |
| AD-067 | Pega el enlace de la carpeta de Drive.                                                 |
| AD-068 | Pega el enlace de la hoja de cálculo, o escribe - para seguir con la misma.            |
| AD-069 | Escribe el número.                                                                     |
| AD-070 | Eso no es un enlace de carpeta de Drive. Cópialo desde Drive y pégalo aquí.            |
| AD-071 | Eso no es un enlace de hoja de cálculo. Cópialo desde Drive y pégalo aquí.             |
| AD-072 | No puedo abrirlo. Revisa que la cuenta del bot tenga acceso y pega el enlace otra vez. |
| AD-073 | Ahora no pude revisarlo. Intenta otra vez en un momento.                               |
| AD-074 | ¿Qué pestaña? Tócala o escribe su nombre.                                              |
| AD-075 | Esa hoja no tiene la pestaña «{tab}». Escribe otra.                                    |
| AD-076 | {setting} quedará así:\n{value}                                                        |
| AD-077 | Listo: cambié {setting}. Se usa desde ahora.                                           |
| AD-078 | ¿Vuelvo al original de {setting}?                                                      |
| AD-079 | Listo: {setting} vuelve al original. Se usa desde ahora.                               |
| AD-127 | Ajustes                                                                                |
| AD-128 | Archivos                                                                               |
| AD-507 | Pestaña «{tab}»                                                                        |
| AD-508 | Carpeta …{end}                                                                         |

Texts of A4, the value kinds (R-A19, R-A21):

| Id     | Text                                                                                                         |
| ------ | ------------------------------------------------------------------------------------------------------------ |
| AD-080 | Escribe el porcentaje. Ejemplo: 10 o 12.5.                                                                   |
| AD-081 | Escribe el texto en una sola línea, de hasta {max} letras.                                                   |
| AD-082 | Escribe la hora, de 00:00 a 23:59. Ejemplo: 08:00.                                                           |
| AD-083 | Toca una opción o escribe su nombre.                                                                         |
| AD-084 | Listo: cambié {setting}. Si hoy ya se cumplió, vale desde mañana.                                            |
| AD-085 | Listo: {setting} vuelve al original. Si hoy ya se cumplió, vale desde mañana.                                |
| AD-086 | Busca {side}: escribe parte de su nombre o código.                                                           |
| AD-087 | Toca {side}, o escribe otra palabra.                                                                         |
| AD-088 | No puedo agregarlo: ya está en la lista o no es válido.                                                      |
| AD-089 | ¿Cuál quito?                                                                                                 |
| AD-090 | ¿Quito este?\n{row}                                                                                          |
| AD-091 | Listo: agregué {row}. Se usa desde ahora.                                                                    |
| AD-092 | Listo: quité {row}. Se usa desde ahora.                                                                      |
| AD-093 | «{name}» no es de la cuenta Google del dueño. Usa una carpeta u hoja creada con esa cuenta y pega su enlace. |
| AD-094 | No puedo escribir en «{name}». Quita su bloqueo en Drive y pega el enlace otra vez.                          |
| AD-129 | Horarios                                                                                                     |
| AD-130 | Ventas                                                                                                       |
| AD-131 | Compras                                                                                                      |
| AD-132 | Gastos                                                                                                       |
| AD-133 | Agregar                                                                                                      |
| AD-134 | Quitar                                                                                                       |
| AD-135 | Sí, quitar                                                                                                   |
| AD-150 | WhatsApp                                                                                                     |
| AD-151 | Pago de WhatsApp                                                                                             |
| AD-152 | No pagar                                                                                                     |
| AD-153 | Pagar plantillas                                                                                             |
| AD-509 | ninguno                                                                                                      |

Texts of A4, e-mail per person (R-A22):

| Id     | Text                                                                             |
| ------ | -------------------------------------------------------------------------------- |
| AD-033 | {who} guardó tu correo para las copias: {email}.                                 |
| AD-034 | {who} quitó tu correo para las copias ({email}).                                 |
| AD-036 | ¿Correo de {name}? Lo uso solo para ponerle en copia. Escribe "-" para quitarlo. |
| AD-037 | "{text}" no parece un correo. Escríbelo de nuevo.                                |
| AD-038 | Listo: guardé el correo de {name}.                                               |
| AD-060 | Listo: quité el correo de {name}.                                                |
| AD-103 | Correo                                                                           |

## 5. Decisions

| Id     | Decision                                                                                                                                                                                                                                                                                                                                                                                                                      |
| ------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| E-D162 | 2026-12-07 (owner). /admin is the source of truth for messages and settings; code and host files hold defaults. Only the admin edits (R-A1).                                                                                                                                                                                                                                                                                  |
| E-D163 | 2026-12-07 (owner). Placeholders stay as `{name}`; the preview shows the result, so they are not translated.                                                                                                                                                                                                                                                                                                                  |
| E-D164 | 2026-12-07 (owner). The sheet columns and the Excel template stay on the host: they must match files the bot does not own.                                                                                                                                                                                                                                                                                                    |
| E-D165 | 2026-12-07 (owner). Among settings, the yearly book tab and the folder links go first (A3). The book tab needs E-D092 settled and its row-keeps-its-tab change merged.                                                                                                                                                                                                                                                        |
| E-D166 | 2026-12-07 (owner). One small web page comes later, only if the chat proves awkward (§7).                                                                                                                                                                                                                                                                                                                                     |
| E-D167 | 2026-12-07. The seam is the merged catalog: one live mapping of defaults plus stored texts, shared by every reader, loaded at startup and updated after the commit. This holds because the bot runs one worker (E-D009). The command line, a separate process, reads the table itself.                                                                                                                                        |
| E-D168 | 2026-12-07. A message is capped at 600 characters, not the mock-up's 4,000: WhatsApp refuses a message with buttons over 1,024, and the heading and filled values need the rest. 600 is twice today's longest default. R-A8 covers what a cap cannot (long filled values).                                                                                                                                                    |
| E-D169 | 2026-12-07. A catalog names its labels explicitly. Id ranges cannot tell them apart: `CA-` chat texts already run past `CA-200`.                                                                                                                                                                                                                                                                                              |
| E-D170 | 2026-12-07. The spec tables stay the record of the defaults: the parity tests compare defaults, never stored texts.                                                                                                                                                                                                                                                                                                           |
| E-D171 | 2026-12-07 (coordinator). The editor builds the list setting and the e-mail per person that E5 needs (R-A21, R-A22), before E5a.                                                                                                                                                                                                                                                                                              |
| E-D172 | 2026-12-07. Settings use the same seam as texts: a module declares its settings (key, kind and the model that checks them), and reads them through one live view loaded at startup and updated right after the commit, so admin imports no module's model.                                                                                                                                                                    |
| E-D173 | 2026-12-07 (coordinator). The e-mail per person is built once, in A4. The E5 spec uses it and defines no column, screen or text for it.                                                                                                                                                                                                                                                                                       |
| E-D201 | 2026-12-07. Not texts, so never edited: folder and file-name patterns, parsing words, area and channel names, and values that are stored as data or typed by the person (countries, units, roles).                                                                                                                                                                                                                            |
| E-D202 | 2026-12-07. The bank module's labels and fragments get their ids after the work another lane is doing there is merged.                                                                                                                                                                                                                                                                                                        |
| E-D203 | 2026-12-07. A setting key is `<module>.<path>` under `modules`. A sheet setting is the file and the tab together, picked from the file's own tabs, so a new file and its new tab change in one step. A stored value that no longer passes the model is not used and its key is logged (as R-A7).                                                                                                                              |
| E-D204 | 2026-12-07. A3's settings apply from now. A message or task keeps the values it started with.                                                                                                                                                                                                                                                                                                                                 |
| E-D205 | 2026-12-07. Only the file id is taken from an https Drive or Docs address; the file is checked after the message commits.                                                                                                                                                                                                                                                                                                     |
| E-D206 | 2026-12-07. An account choice is the choice kind, its options given by the declaring module. A choice with no value shows "ninguno".                                                                                                                                                                                                                                                                                          |
| E-D207 | 2026-12-07. A percent takes up to two decimals, with `.` or `,` and an optional `%`; the module's model sets the range.                                                                                                                                                                                                                                                                                                       |
| E-D208 | 2026-12-07. A time's confirmation says it applies from tomorrow when today's run already happened; every other A4 kind applies from now.                                                                                                                                                                                                                                                                                      |
| E-D209 | 2026-12-07. A list of pairs is stored whole, as `[[first id, second id], ...]`, in the setting's one row.                                                                                                                                                                                                                                                                                                                     |
| E-D210 | 2026-12-07. A format with no Spanish word, a month name and a date phrase built from month names are not texts.                                                                                                                                                                                                                                                                                                               |
| E-D211 | 2026-12-07. Coordinator. A new folder or sheet is checked before "Guardar" is offered, by reading only. "The owner's" means owned by the signed-in account (`modules.expenses.account`), so a shared-drive file, which has no owner, is refused. A copy tab with data is taken only when it is the one the bot wrote last. Not checked: "Original", the values in `erp.yaml`, and a file or tab that changes after the check. |
| E-D212 | 2026-12-07 (coordinator). A person is told when someone else sets, changes or removes their copy e-mail (R-A22): any admin may do it, so the person must know.                                                                                                                                                                                                                                                                |
| E-D220 | 2026-12-07 (owner: no budget, no card on the WhatsApp account). A late WhatsApp notice costs nothing and is not lost: R-1.10 and BR-S04 change. Ajustes → WhatsApp → "Pago de WhatsApp" switches paid templates on; the default is "No pagar" (`modules.admin.whatsapp_paid_templates`). A held row is listed in `k_held_messages` (E-D214, migration 0033) and copied to the outbox when the person writes; retention keeps the row and its files meanwhile. Bounds are `limits.held_notices` (20 per person; 5 at once, then 5 every 10 minutes). The window counts as closed 5 minutes early, because delivery status webhooks are not read. A moved message the other channel refuses for good goes back to wait on WhatsApp. |

## 6. Capture (A7)

Capture's texts (`BR-` and their fragments) and capture's settings in `config.yaml` (reimbursement cap, confirm mode,
age and spend limits, recipients, company data) are read by `rules/` and `pipeline/`, which ERP work never edits. A7 is
therefore a capture change with its own approval and plan. Spec 06 and its parity test keep describing the defaults.

## 7. Admin web page (A9)

Same store, same checks, same audit as the chat; only the view changes. Sign-in is a one-time link from the chat,
valid 10 minutes, its code stored hashed, to a session cookie (HttpOnly, Secure, SameSite=Strict) that ends after 30
idle minutes; only an `admin` holder gets one. It needs CSRF tokens, escaped output, a rate limit on the sign-in route
and no secret ever shown. It gets its own spec and security audit if it is ever built.
