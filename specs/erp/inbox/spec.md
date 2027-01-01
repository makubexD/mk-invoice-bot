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
- **R-I4** The bot never sends, moves, labels or deletes mail, and sends no instant message about one, except the
  one message of R-I18 and the question of R-I23.
- **R-I5** Sender, subject, text and file names are untrusted: one line each, cut, no links, no chat formatting.
- **R-I6** The list shows pending mails of the last 30 days, newest first, five to a page. Mail older than the day
  the watcher first ran is never listed, also when the look-back of R-I20 reads it.
- **R-I7** A mail's card shows sender, subject, time, the start of its text and its file names, and says when the
  mailbox does not vouch for the sender; a mail over the mailbox's size or part cap says so instead of its text and
  files.
- **R-I8** "Ya está visto" takes the mail off the list.
- **R-I9** "Ignorar remitente" asks to confirm, then takes every listed mail of that address off the list. The
  ignored addresses are listed under `/correo`, where one can be removed.
- **R-I10** "Vincular" files the mail's files into an expense the admin picks. A file is downloaded only after that
  tap, except by R-I14; one that is not a type expenses files, or is over its size limit, is left out and the reply says so.
  A mail whose files were not filed goes back on the list, unless its address was ignored meanwhile (BZ-038). A mail with no file to save (BZ-036) says so and
  makes no claim about the list: if its address was ignored meanwhile it stays off it.
- **R-I11** Nothing is linked by guess. A mail in a thread, or from an address, linked before offers that expense
  as its first button.
- **R-I12** The first file is filed as the invoice only when the admin says so and the number, total and currency
  can be read from the files; otherwise every file is filed as another document and the reply says the invoice is
  still to be attached.
- **R-I13** The 08:00 summary has one line for the admin when mails listed in the last day are still pending.

- **R-I14** With `modules.inbox.mail_invoices` on (off by default), a kept mail that the mailbox vouches for, has a
  PDF and is not oversized is scanned after it is kept. The keep itself does no I/O: it marks the mail, and a periodic
  task of the module reads it.
- **R-I15** Each PDF, up to `max_pdfs_per_mail` and `max_pdf_bytes` (never above capture's PDF cap), is read with
  capture's own PDF reader, with no network. Only a document that reads as an invoice whose buyer is the company's RUC
  goes on. Anything else stays on the list, in silence. A PDF and its XML are one invoice; the XML is never asked for.
- **R-I16** SUNAT is asked before capture is entered, because capture saves first and may message the sender. Only a
  confirmation goes on. Otherwise nothing is saved, no message is sent, and the mail's card shows "SUNAT no la
  confirma" (BZ-052). No answer is asked again ten minutes later, three questions in all, then the card says so (BZ-053).
- **R-I17** An invoice whose number capture already holds (any state but failed or cancelled), or that an earlier mail
  already registered, is not registered again, with no message and no count against R-I21; its mail leaves the list.
- **R-I18** A registered invoice enters capture through `CaptureRegistrar` (R-W19) as the admin's document. The admin
  gets one message that says where it came from, with sender and subject (BZ-050); it takes the place of capture's
  own acknowledgement.
- **R-I19** The registered mail leaves the pending list. Its card says "Registrada como #NNN" (BZ-051). R-G20 does not
  offer a mailed document whose number capture holds and has not delivered.
- **R-I20** The admin button "Buscar facturas" (BZ-115) looks back 30 days through the same code: messages the watcher
  never saw, and kept mails not scanned before. Those never join the list. It never runs by itself. It does not run
  other modules' claimers on old mail.
- **R-I21** Limits, next to the module's other settings: PDFs read per mail, PDFs read per day, registrations per
  day, and the byte cap before reading. Counted on the database clock over the last 24 hours. Past a limit nothing
  more is read or registered and the mail stays listed. Every read attempt counts, also one that got no answer or
  rolled back (E-D656). A sender over its own daily share of reads (`max_reads_per_sender_per_day`, 8) is skipped
  until tomorrow, so one sender's junk cannot use up the day's reads.
- **R-I22** A mailed PDF registers by itself only when the sender's address belongs to a Gastos vendor (kind vendor, not
  hidden) whose RUC is the invoice's issuer, among the invoice addresses the admin set (E-D888, E-D890, E-D891). A
  quote email (Compras' `sup_email`), a customer's address or an address on any other kind of party never counts. Any other mail, a stranger's real invoice included, stays on the list for a
  person, in silence (E-D656). Mail from an address no Gastos vendor lists is not read at all. The mailbox vouches for
  the sender's domain (DMARC or DKIM), not for one mailbox, so the rule is as strong as that vouching. A Gastos vendor's
  address is listed by the admin from the catalog (E-D888). "Buscar facturas" says how many mails with a PDF it left
  unread because their sender is not listed (BZ-059), a count only: no sender, no subject (R-I5).
- **R-I23** A mail from a listed sender (R-I22) that the mailbox could not verify but holds nothing against (no DMARC or
  SPF fail, no failed signature of the sender's own domain: the "unproven" verdict of R-TX13) is asked about once, only
  when it has a PDF, is not oversized and its sender is not ignored (BZ-060, buttons BZ-116 and BZ-117). At most 3
  questions wait at once; a question expires after 7 days. "Buscar facturas" also asks about such mail it finds,
  and judges again the headers of kept mail from before the verdict was stored (20 mails a run). A yes marks that
  one mail for the scan, nothing more: the sender stays unverified, the card keeps its warning (BZ-022), and R-I22
  and SUNAT still decide whether it registers. A no, an expired or a repeated tap changes nothing (BZ-063). An
  unlisted sender, a failed verdict and the rest are never asked about (E-D889). It all needs `mail_invoices` on. The scan task
  asks again each minute about such mail of the last 30 days not yet asked, newest first, as room under the cap frees
  (a question whose mail was linked or ignored gives its room back; the others hold it until answered or 7 days). The question goes to the owner; it says to
  open the mail in Gmail first. Known risk, accepted in E-D889: the yes rests on the admin's own look at the mail, not on
  the PDF's bytes.
- **R-I24** A receipt from abroad in the mail (E-D893). A pending mail whose sender the mailbox vouches for, with a
  PDF, while Gastos is on, shows "Registrar como gasto" on its card (R-G80). The button is shown before any file is
  downloaded (R-I10: the file is read only after the tap). It files nothing by itself; R-G80 says what it opens. When
  the expense is saved the mail leaves the list and is linked to it as "Vincular" links one (R-I11). A mail whose
  receipt is not read, is not paid, or whose number is registered stays on the list.
- **R-I25** An automatic receipt from abroad (E-D894, R-G81). The scan task offers to expenses, through the expenses
  api, a new pending mail with a PDF whose sender the mailbox vouches for, listed on one Gastos vendor and received
  after that address was listed (a vendor with no RUC, listed by R-G81; an address with no moment of listing is never
  automatic). Expenses decides and saves; the mail leaves the list linked to the expense, as R-I24 does, and a mail
  whose expense was annulled stays linked and is never offered again. A mail that is asked about (any doubt) stays
  pending with its card button (R-I24); a sender not vouched for keeps its warning (BZ-022) and is never automatic.
  The pass that lists the address of a mail R-I24 linked earlier is an inbox task (every 10 minutes, idempotent, no
  setting turns it off: it reads no mail); it marks the mails it has dealt with, so an address the admin removes is not listed
  again, and it lists nothing for a mail linked by hand (R-I11). It needs `mail_invoices` on for the automatic part
  only.

## Texts

| Id     | Spanish                                                                                                                                                                                         |
| ------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| BZ-001 | Correo sin atender: {count}                                                                                                                                                                     |
| BZ-010 | Correo sin atender ({count}), then one line per mail: sender · "subject" · day                                                                                                                  |
| BZ-011 | No hay correo sin atender.                                                                                                                                                                      |
| BZ-020 | The card                                                                                                                                                                                        |
| BZ-021 | The card of a mail too big to read here: El correo es muy grande y no lo pude leer. Ábrelo en Gmail.                                                                                            |
| BZ-022 | ⚠ No pude verificar que venga de esa dirección. Revísalo en Gmail antes de pagar o guardar.                                                                                                     |
| BZ-030 | ¿A qué gasto lo vinculo?                                                                                                                                                                        |
| BZ-031 | No hay gastos sin factura. Regístralo en /gastos y vuelve aquí.                                                                                                                                 |
| BZ-032 | ¿{file} es la factura de {number}? (BZ-022 if unsure)                                                                                                                                           |
| BZ-033 | Guardé {files} en {number} · factura archivada.                                                                                                                                                 |
| BZ-034 | Guardé {files} en {number}. La factura sigue pendiente: adjúntala desde el gasto.                                                                                                               |
| BZ-035 | No pude guardarlo ahora. El correo sigue en la lista: inténtalo en un rato.                                                                                                                     |
| BZ-036 | Ese correo no tiene archivos que pueda guardar.                                                                                                                                                 |
| BZ-037 | Guardé {files} en {number}.                                                                                                                                                                     |
| BZ-038 | No pude guardarlo ahora. Ese remitente está ignorado: el correo ya no está en la lista.                                                                                                         |
| BZ-040 | ¿Dejo de mostrar los correos de {sender}?                                                                                                                                                       |
| BZ-041 | Remitentes ignorados                                                                                                                                                                            |
| BZ-042 | Ese correo ya no está en la lista.                                                                                                                                                              |
| BZ-043 | No hay remitentes ignorados.                                                                                                                                                                    |
| BZ-044 | Volveré a mostrar los correos nuevos de {sender}.                                                                                                                                               |
| BZ-045 | Guardando los archivos…                                                                                                                                                                         |
| BZ-046 | Ese gasto ya no admite archivos.                                                                                                                                                                |
| BZ-048 | Todavía no hay ningún mes de impuestos cerrado. El correo sigue en la lista.                                                                                                                    |
| BZ-050 | 📥 Llegó una factura por correo de {sender}: "{subject}". La estoy leyendo (#{id}).                                                                                                             |
| BZ-051 | ✅ Registrada como #{id}.                                                                                                                                                                       |
| BZ-052 | ⚠ SUNAT no la confirma.                                                                                                                                                                         |
| BZ-053 | ℹ No pude consultar a SUNAT; no la registré.                                                                                                                                                    |
| BZ-054 | Buscando facturas en el correo de los últimos {days} días…                                                                                                                                      |
| BZ-055 | Revisé el correo de los últimos {days} días. Facturas registradas: {registered}. PDF revisados: {read}.                                                                                         |
| BZ-056 | La búsqueda de facturas en el correo está apagada.                                                                                                                                              |
| BZ-057 | No pude leer el correo ahora. Inténtalo en un rato.                                                                                                                                             |
| BZ-058 | Llegué al límite de hoy; sigo cuando se libere.                                                                                                                                                 |
| BZ-059 | No leí {count} correos con PDF porque su remitente no está anotado en ningún proveedor. Si alguno es de un proveedor de gastos, anota su correo en Catálogo → Correos de facturas.              |
| BZ-060 | No pude verificar de quién es un correo de {sender} del {date}: "{subject}" con {file}. Ábrelo en Gmail antes de responder. ¿Es suyo? Si dices que sí, leo ese PDF; solo vale para este correo. |
| BZ-061 | Listo, voy a leer ese PDF.                                                                                                                                                                      |
| BZ-062 | Listo, no lo leo.                                                                                                                                                                               |
| BZ-063 | Esa pregunta ya no está abierta.                                                                                                                                                                |
| BZ-115 | Buscar facturas (button label)                                                                                                                                                                  |
| BZ-116 | Sí, es suyo (button label)                                                                                                                                                                      |
| BZ-117 | No es suyo (button label)                                                                                                                                                                       |
| BZ-118 | Registrar como gasto (button label)                                                                             |
| BZ-510 | Correo                                                                                                                                                                                          |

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

- **E-D650** Owner brief 2026-12-30: an invoice PDF in the company mail goes into capture by itself, behind a switch
  that is off by default. Capture's own checks and SUNAT stand for the sender's word (amends E-D093 and E-D035).
- **E-D651** The scan runs after the keep, in a periodic task, never inside the watcher's transaction.
- **E-D652** The scan reads with capture's own PDF reader, so its invoice number, date and total are what capture will
  store; dedupe and the SUNAT check then agree with capture.
- **E-D653** SUNAT is asked by the scan first. Capture saves before it validates, so entering it first would save an
  unconfirmed invoice and message the sender.
- **E-D654** Only mail the mailbox vouches for is scanned, and only a vouched sender that is a Gastos vendor whose
  RUC matches the invoice's issuer registers (R-I22). An unvouched mail stays listed with its warning.
- **E-D656** Owner decision (coordinator, 2026-12-30): register automatically only for the issuer's own catalog
  address; the "ask the admin" option is not built. A read attempt is written before the read, in its own commit.
- **E-D889** Owner priority (coordinator, 2026-12-31, brief 1231-0732): narrows E-D656. The owner's live proof (a Gastos
  vendor listed by the admin, its invoice mailed inside the look-back) failed because the mailbox's verdict for that
  sender was "unproven", not a pass. For a listed sender only, the admin is asked once, per mail, yes or no (R-I23).
  Unlisted senders and any evidence against the sender stay out. A yes is for that mail only.
- **E-D655** The look-back reads the mailbox for messages the watcher never saw; it does not replay other modules'
  claimers on old mail.

## Known gaps

- Mail that arrives while the inbox is off is never listed, not even after turning it on.
- The invoice question names the first file called ".pdf"; the file filed is the first one whose bytes are PDF.
- The card names five files; "Vincular" files up to twenty.
- A mail the watcher gave up on after five tries is not listed.
- An invoice the daily search (R-G20) files does not take its mail off this list; "Ya está visto" does.
- A scanned PDF is read by capture's reader; unvouched mail (no DMARC or DKIM) is never scanned, and a manual register button is not built.
- The look-back does not run the claimers and leaves out mail of the last hour (the watcher routes it); a mail waiting on a limit has no expiry.
- A mail with two invoices leaves the list once the first is registered; if the second is then not confirmed or SUNAT stays silent, only its unlisted card says so, and the three SUNAT tries are counted per mail.
- The scan's gate checks the file name `.pdf`; picking a PDF also accepts its MIME.
- Mails still on file after 30 days are kept in the database; they are only not shown.
- A filing that lost its hold (E-D649) ends with no message.
- An address ignored from an unverified mail looks like any other in the ignored list.
- Any file named XML that starts with `<` is filed as XML.

## Not in E7

Classifying mail with AI, replying from the list, marking anything inside Gmail, personal mailboxes, tax
deadlines.
