# Spike: Telegram live run (T2)

Date 2026-11-23, image `localhost/invoicebot-app:0f99a5b17b37`, from the owner's Telegram (step 13 of
`docs/archive/plan-telegram-live.md`). The owner had one new invoice to hand, so only part of the checklist ran.

## What ran

| Item                                               | Result                                                                                                                                                                                                                                            |
| -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 0. `invoicebot telegram commands` and the `/` menu | `menu set: default`, `menu set: <admin profile>`; the menu and autocomplete show on the phone, admin entries included (D187)                                                                                                                      |
| 1. Photo of a factura (sent as a photo)            | Read in about 4 s, every field from the QR (confidence 1.0); `razon_social` from the padrón. It was a copy of an invoice already filed, so BR-E04 answered and cancelled it, as specified. `moneda` and `base` stay empty: the QR carries neither |
| 5. Commands                                        | `/estado <id>` answered; `/estado` with no id answered "Falta el número…"; `/pendientes` and `/gaps` answered                                                                                                                                     |
| 7. Admin alert                                     | A test alert arrived on Telegram                                                                                                                                                                                                                  |

## Not run (no invoice to hand)

Flow B photo sent as a file, a `personal_dni` boleta, a button press (D177), `/reprocesar` and `/cancelar`, the
`/cmd@<bot>` form, the XML mime question, a gap notice. They move to the T3 row of `docs/plan-telegram.md`.

## Surprises

- `/pendientes` lists the console rehearsal invoices as "emisor sin leer", and answering it re-sent their BR-E01 ask
  on the console channel, not the channel the command came from.
- BR-E01 does not say which fields were read and which are missing; the owner wants that, with a re-send or
  type-it choice. Planned as `smart-replies`.

## T3 (2026-11-30)

The T2 leftovers ran as scenarios through the 9t24 runner (D231) from the owner's Telegram session, after
`--reset`. Scenarios and the owner's photos stay outside the repo. Reports are in
`~/.local/state/invoicebot-e2e/regress/` (file names below).

| Case                                 | Result                         | Evidence                                                                                                                                                                                                                                                                                                                                                                                                            |
| ------------------------------------ | ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| TC1 flow B photo as a file           | pass                           | `20261130T195226139278Z.md`; F014-15160 filed and mailed                                                                                                                                                                                                                                                                                                                                                            |
| TC2 button press                     | pass for Telegram, mail failed | The press removed the keyboard and the bot answered "📤 Enviando el correo…". The SMTP send then failed with 554, twice (also on a retry with `/reprocesar` and [Enviar], `20261130T200800019809Z.md`), while TC1's mail to the same recipient went out 20 min earlier. Bug 1                                                                                                                                       |
| TC3 stale button                     | pass                           | The runner found no `Enviar` button: the bot removed the keyboard. OneDrive shows no `_Sent` folder for F008-26727, so no second mail went out                                                                                                                                                                                                                                                                      |
| TC4 `/reprocesar` waiting for files  | fail                           | REPROCESS_STARTED passes. The fetch round runs again (QR, portal registry, mailbox), but BR-F13 is not sent again, even after 20 min (`20261130T200606383207Z.md`). Bug 2                                                                                                                                                                                                                                           |
| TC5 `/reprocesar` on a filed invoice | pass                           | REPROCESS_NOT_ALLOWED; the invoice number was captured from the BR-E04 duplicate reply                                                                                                                                                                                                                                                                                                                              |
| TC6 `/cancelar` in progress          | pass                           | CANCELLED_BY_USER; `/estado` says `cancelado`                                                                                                                                                                                                                                                                                                                                                                       |
| TC7 `/cancelar` on a filed invoice   | pass                           | CANCEL_LATE                                                                                                                                                                                                                                                                                                                                                                                                         |
| TC8 `/cmd@<bot>`                     | pass                           | `/estado@<bot> {id}` gives the same answer as `/estado {id}`; `/ayuda@<bot>` gives the help                                                                                                                                                                                                                                                                                                                         |
| TC9 XML from Telethon                | fail                           | The document reached intake as `xml` (`application/xml`), but an XML sent alone while the only invoice is FETCHING_DOCS gets BR-E07 "el tipo de archivo no es compatible" (D121: only MANUAL_REQUIRED takes an upload). The type is supported, so the text misleads. Bug 3. No log line carries the inbound mime; the stored message does                                                                           |
| TC10 `personal_dni` boleta           | partial                        | A boleta with no QR, made out to the owner's DNI. The OCR text parser reads only a buyer RUC, so the DNI is missed and the bot asks for the flow instead of routing it (BR-R10). Bug 4. Picked by hand, it files through `personal_dni` ("Registrado", Sheet row). A bare `fecha=` reply went to the newest invoice, not to the one that asked                                                                      |
| TC11 XML from the phone app          | pass                           | The Telegram phone app sends an XML as `text/xml` (read from the owner's message with Telethon); stored as `xml`. The D227 octet-stream fallback is not needed for this app. The reply was BR-E07, for the same reason as TC9                                                                                                                                                                                       |
| TC12 gap notice                      | deferred                       | The invoice from a new issuer told the sender "Portal del comercio: no lo conozco". The PORTAL_MISSING gap and its admin alert are raised only at BR-F07 exhaustion, when the mailbox watch ends (2026-12-01 22:33, Lima), so they could not be seen in this run. Earlier issuers' PORTAL_MISSING gaps (issues #2 and #3 in the ops repo) show the path works. To check after that time: `/gaps` and the admin chat |

### Bugs for the backlog

1. **SMTP 554 is opaque.** `mailer_smtp` logs only `smtp error 554`, not the server's text, so the cause of a
   refused mail can't be told apart (spam filter, content, rate). Log the server's reply text (it holds no secret).
2. **BR-F13 is not repeated after `/reprocesar`.** An invoice reprocessed in FETCHING_DOCS runs the round again, but
   the sender hears nothing after "Vuelvo a intentar…" unless the round finds a document.
3. **A lone XML gets "tipo de archivo no es compatible".** The refusal for an XML with no invoice that takes an
   upload (D58, D121) reuses BR-E07's unsupported-type text. It should say that an XML needs its invoice first, or
   take the XML as the upload for the one invoice that waits for its files.
4. **The OCR text never reads a buyer DNI.** A boleta with no QR, made out to the owner's DNI, is not routed to
   `personal_dni`. Also, `/gaps` labels an unrouted DNI buyer `RUC 99999999`.
