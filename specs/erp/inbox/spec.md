# E7 `inbox`: company mail that nobody is looking after

Source: `docs/mockups-e7-inbox.md` (every recommended answer accepted) and the E7 row of `docs/plan-erp.md`. The
module ships off. Every name, number and address here and in the tests is invented.

## Requirements

- **R-I1** The module `inbox`, command `/correo`, answers only people of the `admin` area. It needs the company
  mailbox; without it the module does not start.
- **R-I2** It lists a mail only when no other part of the system took it: not the company's own mail, a draft,
  spam, trash, a delivery report, a mail of a registered thread of a module that is on, or a mail another module
  claimed. The order of `modules.enabled` never changes who takes a mail.
- **R-I3** A mail from an ignored address is never listed.
- **R-I4** The bot never sends, moves, labels or deletes mail, and sends no instant message about one.
- **R-I5** Sender, subject, text and file names are untrusted: one line each, cut, no links, no chat formatting.
- **R-I6** The list shows pending mails of the last 30 days, newest first, five to a page. Mail older than the day
  the watcher first ran is never listed.
- **R-I7** A mail's card shows sender, subject, time, the start of its text and its file names, and says when the
  mailbox does not vouch for the sender; a mail over the mailbox's size or part cap says so instead of its text and
  files.
- **R-I8** "Ya está visto" takes the mail off the list.
- **R-I9** "Ignorar remitente" asks to confirm, then takes every listed mail of that address off the list. The
  ignored addresses are listed under `/correo`, where one can be removed.
- **R-I10** "Vincular" files the mail's files into an expense the admin picks. A file is downloaded only after that
  tap; one that is not a type expenses files, or is over its size limit, is left out and the reply says so.
  A mail whose files were not filed goes back on the list, unless its address was ignored meanwhile (BZ-038). A mail with no file to save (BZ-036) says so and
  makes no claim about the list: if its address was ignored meanwhile it stays off it.
- **R-I11** Nothing is linked by guess. A mail in a thread, or from an address, linked before offers that expense
  as its first button.
- **R-I12** The first file is filed as the invoice only when the admin says so and the number, total and currency
  can be read from the files; otherwise every file is filed as another document and the reply says the invoice is
  still to be attached.
- **R-I13** The 08:00 summary has one line for the admin when mails listed in the last day are still pending.

## Texts

| Id     | Spanish                                                                                              |
| ------ | ---------------------------------------------------------------------------------------------------- |
| BZ-001 | Correo sin atender: {count}                                                                          |
| BZ-010 | Correo sin atender ({count}), then one line per mail: sender · "subject" · day                       |
| BZ-011 | No hay correo sin atender.                                                                           |
| BZ-020 | The card                                                                                             |
| BZ-021 | The card of a mail too big to read here: El correo es muy grande y no lo pude leer. Ábrelo en Gmail. |
| BZ-022 | ⚠ No pude verificar que venga de esa dirección. Revísalo en Gmail antes de pagar o guardar.          |
| BZ-030 | ¿A qué gasto lo vinculo?                                                                             |
| BZ-031 | No hay gastos sin factura. Regístralo en /gastos y vuelve aquí.                                      |
| BZ-032 | ¿{file} es la factura de {number}? (BZ-022 if unsure)                                                |
| BZ-033 | Guardé {files} en {number} · factura archivada.                                                      |
| BZ-034 | Guardé {files} en {number}. La factura sigue pendiente: adjúntala desde el gasto.                    |
| BZ-035 | No pude guardarlo ahora. El correo sigue en la lista: inténtalo en un rato.                          |
| BZ-036 | Ese correo no tiene archivos que pueda guardar.                                                      |
| BZ-037 | Guardé {files} en {number}.                                                                          |
| BZ-038 | No pude guardarlo ahora. Ese remitente está ignorado: el correo ya no está en la lista.              |
| BZ-040 | ¿Dejo de mostrar los correos de {sender}?                                                            |
| BZ-041 | Remitentes ignorados                                                                                 |
| BZ-042 | Ese correo ya no está en la lista.                                                                   |
| BZ-043 | No hay remitentes ignorados.                                                                         |
| BZ-044 | Volveré a mostrar los correos nuevos de {sender}.                                                    |
| BZ-045 | Guardando los archivos…                                                                              |
| BZ-046 | Ese gasto ya no admite archivos.                                                                     |
| BZ-048 | Todavía no hay ningún mes de impuestos cerrado. El correo sigue en la lista.                         |
| BZ-510 | Correo                                                                                              |

## Decisions

- **E-D640** The inbox takes mail through a last-in-line hook of the mail watcher, not by reading `k_mail_seen`:
  the watcher already drops own mail, drafts, spam, trash and reports. The hook runs after every claimer.
  For a registered thread of a module that is off, the hook runs without the claimers, because the thread still
  belongs to that module.
- **E-D641** What the card shows is kept when the mail arrives, cleaned and cut. Gmail is read again only to
  download files.
- **E-D642** The card shows the address, not a display name: the mailbox port gives no name.
- **E-D643** v1 links to an expense only. Embarques has no door for other modules and Compras is being rebuilt in
  another lane. "Un embarque", "Una compra" and "Registrar gasto" wait.
- **E-D644** The ignored addresses live under `/correo`, not `/admin`: they belong to this module.
- **E-D645** The mock-ups' answer 7 (build after Ventas and Compras have run) is replaced by the brief of
  2026-12-08: build now, ship off.
- **E-D646** A mailed PDF is the invoice only when an XML beside it gives number, total and currency, that XML's issuer
  is the vendor (when the vendor's RUC is known) and the number is on none of their expenses. Expenses takes a file
  by what its bytes show, up to 10 MiB.
- **E-D647** The card's suggested expense (R-I11) may already hold its invoice: the files then go to it as other
  documents with no question (BZ-037). The list under "Vincular" shows only expenses without invoice.
- **E-D648** Anyone can write another's address. An expense is suggested (R-I11) only between mails the mailbox
  vouches for, the invoice question repeats the warning, and "Ignorar remitente" on an unverified mail hides only
  unverified mail from that address.
- **E-D649** A filing holds its mail for 10 minutes. After that the mail is listed again, and a filing that lost
  its hold files nothing more.

## Known gaps

- Mail that arrives while the inbox is off is never listed, not even after turning it on.
- The invoice question names the first file called ".pdf"; the file filed is the first one whose bytes are PDF.
- The card names five files; "Vincular" files up to twenty.
- A mail the watcher gave up on after five tries is not listed.
- An invoice the daily search (R-G20) files does not take its mail off this list; "Ya está visto" does.
- Mails still on file after 30 days are kept in the database; they are only not shown.
- A filing that lost its hold (E-D649) ends with no message.
- An address ignored from an unverified mail looks like any other in the ignored list.
- Any file named XML that starts with `<` is filed as XML.

## Not in E7

Classifying mail with AI, replying from the list, marking anything inside Gmail, personal mailboxes, tax
deadlines.
