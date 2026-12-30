# E10 `tax`, phase A: tax months and export IGV refunds

Source: `docs/mockups-e10-tax-trail.md` sections 1 to 3 (approved 2026-12-20 with every recommended answer) and the
E10 row of `docs/plan-erp.md`. The module ships off. Every name and number here and in the tests is invented. The
texts are the `IM-` catalog in `src/invoicebot/modules/tax/texts_es.py`, their one home.

## Requirements

- **R-TX1** The module `tax`, command `/impuestos`, answers only people of the `admin` area. It needs `expenses`
  (the bank book) and Drive; without them it does not start.
- **R-TX2** The bot never pays, declares or files anything with SUNAT and never works out a tax amount: the amount is
  the one a guide prints (R-TX14) or the admin types. Amended by the owner, 2026-12-28 (E-D874): a payment, credit or
  file may be proposed from what the bot already holds (R-TX13 to R-TX19), but nothing reaches the book, a tax month's
  payment or a bank answer without the admin's one tap on the proposal. Nothing is matched silently.
- **R-TX3** A tax month is a year and month from the first month setting up to the current one. IM-001 lists this
  year's months that have data, newest first, with the refunds in progress, and offers the two latest closed months,
  "Otro mes" and "Devoluciones". "Otro mes" pages the closed months eight at a time; once the list is longer than
  twelve months (a month name repeats) each button says its year ("Enero 2026").
- **R-TX4** A month's state comes only from what is attached and marked: a guide with an amount and no payment is
  "por pagar"; paid without a proof is "falta la constancia"; guide, payment and proof is "completo"; paid without a
  guide is "falta la guía". No sum is compared with the guide. An amount
  typed with no guide file is "por pagar" and says the guide is missing.
- **R-TX5** "Marcar pago" lists the bank book's soles outflows dated from the month's first day on, newest first,
  that are not yet marked. A month can have more than one payment. A book row is marked once, as a payment or a
  refund credit.
- **R-TX6** "Adjuntar archivo" takes a PDF, JPG or PNG within the media size limit, as the guide or the proof, and
  saves it in the Drive folder set in /admin. A file that is not one of those types is refused.
- **R-TX7** "Devoluciones" lists the refund requests. A request is the month, the amount in soles and the day filed
  (today unless typed). One live request per month.
- **R-TX8** A filed request can be approved, rejected or marked paid; an approved one can be rejected or marked
  paid. "Marcar abono" lists the book's soles inflows from the request's month on. A refund is income and is never
  subtracted from the tax paid. A request marked paid shows the day of the book row that was marked, not the
  day of the tap, and keeps the day an earlier approval set. "Aprobada" waits for the day the
  resolution came out (`dd/mm`, or "Hoy"): a past day, not before the filing; it is the approval day shown.
- **R-TX9** The 08:00 summary has a line for each month with a guide amount and no payment, for the admin.
- **R-TX10** `/correo`'s card offers "Un mes de impuestos" while the module is on: the mail's files are saved as the
  month's guide or proof. A mail whose files were not saved goes back on the list, and filing it
  again reuses the files already in Drive.
- **R-TX11** The folder and the first month are set in /admin, and every text is editable there.
- **R-TX12** The expense categories "Impuestos" and "Bancos" replace "Impuestos y bancos" (mock-ups section 5). The
  old category is no longer offered. Expenses already in it keep it and show its name, and no book row is changed.
- **R-TX13** The accountant's tax mail is found by itself while the module is on. A mail counts only when its sender
  is one of the addresses (or `@domain`s) set in /admin, it is not spam, trash or sent by the company, it has at
  least one PDF and its subject has one of the subject words (default "Impuesto"), and `mail.verified` is true (the
  inbox's check, R-E31). A mail that fits all but the check, and whose verdict holds nothing against its sender
  (the mailbox's own verdict is there, no DMARC result or only `dmarc=none` about the sender's domain (a fail, temperror or permerror is never proposed),
  no failed or doubtful signature of the sender's own domain, no SPF fail, one From; at most three such mails
  wait for the admin at once, counted over the last 30 days; one more goes on to the inbox and the next search
  asks about it), is not filed by itself: the admin is shown its sender, date, subject and file once (IM-141)
  and "Sí, es suyo" stands in for the check for that mail only, "No es suyo" drops it and it is never asked again
  (E-D881). Any other unverified mail is not taken. Sender, subject, names and the PDF are untrusted (R-I5): no link is followed and the size is capped
  before a file is read. A mail that does not fit goes on to the inbox as today. A taken mail waits in a table until
  it is filed, so a restart loses nothing (as R-G51).
- **R-TX14** The month and year are taken from each mail's own subject (a Spanish month name and a four-digit year),
  never from its thread. They are checked against the guide's own text or file name when it can be read; if they
  disagree or none is found, the admin is asked for the month (IM-120). The guide's PDF is saved as the month's guide
  (R-TX6, R-TX10). Its amount is read from the PDF's text under one strict pattern, never a sum: the one distinct
  value after a total label, with two decimals, or in whole soles only when it carries the currency sign (SUNAT's
  payment slip prints "Total S/ 557"). A label followed by several amounts in a row, one per pay day, names an amount
  only when every column is read and they agree; a zero does not count. With a clean read
  and no amount typed, the bot says in one message the month, the amount and the file saved, with a button to
  correct the amount (IM-121). With no readable amount the file is saved and "Escribir importe" is offered (IM-122).
  When an amount was already typed and differs, the admin chooses "Usar el de la guía" or "Dejar el escrito" (IM-126).
  A month already holding a guide keeps it and the mail is offered as a replacement (IM-125, "Reemplazar" and "Dejar
  la actual"), never saved over it. The mail's date and message id are stored with the file.
- **R-TX15** The thread of a taken guide is registered with the module. A mail the company sent on it, with a PDF,
  JPG or PNG, is saved as the proof of the month of the thread's latest guide mail received before it (the month that
  guide was filed into, or its subject's month when it was kept as it was, R-TX14). The month is worked out when the
  proof is filed, and the proof waits while a guide before it is still waiting for its month or an answer. With no
  month at all the admin is told to look at the mail (IM-136). A received mail on a registered thread from a sender of R-TX13 is taken again by
  R-TX14; any other received mail goes on to the inbox (the kernel passes it on when the module does not take it).
- **R-TX16** A bank line that is open, names SUNAT (the word, not inside another word, or BCP's "SUNA" and a 12-digit
  number at the start of the text), is in soles and goes out, whose amount equals to the cent the
  amount of exactly one tax month with no payment, and is dated on or after that month's guide mail, is proposed
  instead of asked: "Es el pago del impuesto de <month> (guía S/ <amount>)" with "Sí, registrar" and "No es eso"
  (IM-123). "Sí" in one transaction writes the book row, named by the setting `tax.payment_name` (default "Pago
  impuestos SUNAT"), marks it as the month's payment (R-TX5) and answers the line. "No es eso" gives the line the
  plain question and the line is never proposed again. When two months fit or the amount differs, nothing is
  proposed and the plain question is asked as today. An open proposal takes the line's place in the one-question
  slot (E-D737): the line is not asked, not picked by another question, and not a receipt's payment candidate
  (R-G58) while it is open. A line already asked and unanswered counts: the proposal replaces its question, whose old
  buttons answer as stale and which leaves the pending list (amends R-G45 and E-D737).
- **R-TX17** Either order: when a guide is saved with an amount, and when the search of R-TX18 finds one, every open
  line that fits R-TX16 (asked or not) is proposed then. A guide that arrives before the line is proposed when the
  line is loaded. Book rows are not matched: only open bank lines.
- **R-TX18** The month card has "Buscar en el correo": one search of the mailbox with the R-TX13 rule for that month
  (a mail before the watch began is found this way, up to 90 days back). The same search runs by itself, once for each
  line, when a SUNAT line fits no month and the module has a sender set. It runs outside any transaction. When it
  finds a guide mail, R-TX14 and R-TX17 follow, and the later messages of its thread are read too: a company-sent file
  there is saved as the proof (R-TX15). A search that finds nothing says so (IM-124); a mail it proposes (R-TX13) counts as found. The watch and the
  search apply the one rule of R-TX13.
- **R-TX19** The settings of /admin, owner only: `tax.mail_senders` (a comma-separated text of addresses and
  `@domain`s), `tax.mail_subject_words` (a comma-separated text) and `tax.payment_name` (R-TX11). With no sender set
  R-TX13 finds nothing and the module behaves as before. Every text is editable there.
- **R-TX20** A soles inflow the bank has not answered, whose amount equals that of exactly one open request
  (`filed` or `approved`), is proposed as its credit: "Es el abono de la devolución de <mes> (S/ <monto>). ¿Lo
  registro?" with "Sí, registrar" and "No es eso". Sí answers the line, marks the book row and sets the request paid
  on the line's day; No asks the line plainly and the line is never proposed again. While open, the line is held.
- **R-TX21** "Marcar abono" of a request that exactly one offered inflow matches by amount, dated on or after the
  day filed, shows that row alone with "Sí, es ese"; "Otro" lists the rest as before. When no offered inflow matches
  so, no numbered row is shown: the answer names the amount and the day filed, says that a credit not in the book yet
  is proposed when its statement is loaded (R-TX20) and that one with another amount or day is under "Ver otros
  ingresos" (the list of R-TX8; when the book has no inflow at all it says so), with "Volver". Several matches show
  the list.
- **R-TX22** A resolution sent as a photo or PDF at "Nueva solicitud" is read with the receipt reader (local OCR for
  a photo, the text layer for a PDF; no paid service). Only a page with exactly one soles amount, one period (a
  closed month from the first one on) and two days (the earlier is the filing, the later the resolution, not after
  today, the filing not before the period) is proposed: "Leí la resolución: ... ¿La registro como aprobada?" with
  "Sí, registrar" and "No es eso". Sí files the request approved on the resolution day and records the page; when
  that month already has a `filed` request of the same amount, Sí approves that one and attaches the page. The
  buttons carry the proposal's page, so a button of an older proposal answers IM-030. No, or a page not read in
  full, goes back to the month question and the typed request; a No also puts the page the bot filed in the Drive
  bin (E-D884). A page or text sent while a proposal waits for its Sí or No is answered IM-155 with the same two
  buttons, and a second page read meanwhile is binned. The period is read from the words after its "Periodo" label
  up to the first year there, so a date in words after it is not read. The page's text is untrusted: nothing is
  computed, and an ambiguous field refuses the whole read.

## Decisions

- **E-D770** The payments and credits are the bank book rows (`expenses_book_rows`), as the mock-ups say, not the
  statement lines: a statement arrives after its month ends, and a book row marked here raises no bank question.
- **E-D771** The book is read through the `expenses` door; `tax` stores only the row ids it marked. A row that later
  leaves the book (`gone`) no longer counts as a payment or credit.
- **E-D772** Detracciones (section 4) and exchanges are not built (owner, 2026-12-20). The category split is R-TX12.
- **E-D773** The first month defaults to 2026-01. Older months are not offered.
- **E-D774** One summary line for each unpaid month; there is normally one.
- **E-D775** The guide's amount is typed with "Escribir importe", also offered right after a guide is attached
  in the chat. A guide from the mail waits for that button.
- **E-D776** A mail filed into a tax month is marked seen: the inbox's "linked" state is for expenses.
- **E-D777** Refund files are not offered from `/correo`.
- **E-D782** The split hides "Impuestos y bancos" instead of renaming it: old expenses belong to either side, and
  only a person can tell which. An expense is moved with "Cambiar categoría". The change is made by a migration,
  because the chat does not manage expense categories.
- **E-D874** The owner (2026-12-28, about the accountant's monthly tax mail) wants the tax mail, the guide, the proof and the bank
  payment tied by the bot, with one confirming tap. This amends R-TX2 and E-D775 (the amount is read when it is
  clean) and extends R-TX10: the mail path in `/correo` stays for mail the rule does not take. The bot still never
  works out a tax amount and writes nothing without the tap.
- **E-D875** Tax stays behind its module switch: with `tax` off, the mail rule, the proposal and the search do not
  run and the bank question is unchanged. A proposal holds its bank line in the kernel's
  `k_line_holds` (a hold lapses after one day, so a proposal left open when `tax` is turned off frees the line); the
  expenses question skips held lines and counts an open proposal as the open question, and expenses never imports
  `tax`. `tax` looks at the open SUNAT lines every minute, so a proposal comes within a minute of the guide or the
  line (R-TX16, R-TX17). "Sí" checks again, in its own turn, that the month is still unpaid and its amount still
  equals the line's; if not, it is refused as stale and the plain question is asked.
- **E-D881** The owner (2026-12-29): the accountant's mail was skipped in silence because its domain publishes no DMARC
  or SPF record and Google signs it as `gappssmtp.com`, so R-E31 could not verify it. R-E31 stays as it is for
  everyone. Tax proposes such a mail to the admin instead (R-TX13): the admin's tap vouches for that one mail, then
  the normal flow runs (R-TX14 to R-TX17) and nothing reaches the book without the later tap of R-TX16. A verdict
  against the sender (DMARC fail, temperror or permerror) is never proposed. Texts IM-141 to IM-144. The log says why a mail was not
  verified with a short reason code and a hash of the sender, never the address. A weaker "gappssmtp pass" was not
  built: the proposal already covers it.
- **E-D884** Decided by the agent, no owner question (the owner's brief 1229-2153 allowed it): the page filed for a
  refused refund resolution is moved to the Drive bin after the No commits, with the existing `trash_file`, not
  into a "Descartados" folder (the book has none) and not hard-deleted: the bin keeps it for a while. A page some
  `tax_files` row holds is never binned, and a Drive failure only logs: the page stays and a resend reuses it
  (`find_same`). A page whose proposal is never answered stays until the next send of the same page.
