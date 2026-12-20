# Spec gaps

Product gaps found by checking a spec against code and tests. A bug goes to a fix with a test, not here.

## specs/erp/results (checked 2026-12-15)

Covered: all 19 requirements `R-W1` to `R-W19`, decisions `E-D460` to `E-D466` and `E-D473`, the 54 text ids
(`RS-*`, compared with `texts_es.py`) and the known limits of section 5, against `src/`, `migrations/` and `tests/`.

| Id    | Gap                                                                                                                                                                                                                                                                                                                                                                                |
| ----- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-W6  | Gastos made by Receipts or Compras never get the container question (the spec says "/gastos"). Confirm for receipts of Transporte or Pallets.                                                                                                                                                                                                                                      |
| R-W9  | The same credit note filed twice with no readable number counts twice in the sale until its number is typed (EM-065 asks); before this check two different unnumbered notes counted once. The spec does not say which reading holds while a number is missing; holding the sale as proforma until every counted note has a number would remove both errors. See owner question 51. |
| R-W16 | A provisional container's list line says "provisional" where the spec's "collected share" would go. Matches `docs/mockups-e8-results.md`.                                                                                                                                                                                                                                          |
| R-W17 | The month screen shows the total of gastos with no container; the split by category is on the "Gastos sin embarque" screen.                                                                                                                                                                                                                                                        |

R-W3 is proved only as "computed when asked".

Fixed in the same change: two credit notes still to be numbered counted as one in the sale (`net_of` keyed them
together), so the sale was too high; each unnumbered file now counts.

## specs/erp/mvp1 (checked 2026-12-14)

Covered: all 16 requirements `R-S1` to `R-S16`, the 12 texts of section 5 (`BR-K01` to `BR-K06`, `BR-F24` to
`BR-F28_none`, compared character for character with `rules/messages_es.py`), the 10 key parser cases of section 4
(all in `tests/unit/test_sunat_key_text.py`), and the 15 decisions `E-D015` to `E-D020`, `E-D055` to `E-D057`,
`E-D061`, `E-D075`, `E-D077`, `E-D110`, `E-D111` and `E-D660`, against `src/`, `migrations/` and `tests/`. The spec
has no acceptance section; its scope rows (E2a, E2b) and the runbook line (`docs/manual/sunat.md`) are in place.

No gaps left (2026-12-15): the spec was brought up to the code (fifth port error `SunatDownloadsOff`, `SunatInvalid` giving BR-K03, `mk-sunat-api` `v0.3.0`).

Fixed in the same change: with downloads switched off, or no Perunio key, a skip flag left by an earlier block no longer answers "Perunio: parado" instead of BR-K05's downloads-off line (E-D660).

## specs/erp/inbox (checked 2026-12-19)

Covered: all 13 requirements `R-I1` to `R-I13`, the `BZ-` texts of the table and the decisions `E-D640` to `E-D649`,
against `src/invoicebot/modules/inbox/`, the leftover hook in `kernel/mail_watch.py`, expenses' `file_mail`,
`migrations/versions/0051_inbox.py` and the inbox tests.

Re-checked 2026-12-19, adding the company mail adapter and migration 0059.

- R-I10, R-I7: a mail over the mailbox's size cap (`max_message_bytes`, 8 MiB of Gmail's encoded answer) or part cap
  arrives with headers only: its card says "Adjuntos: ninguno" and "(sin texto)" although it has both, and offers no
  "Vincular". A single attachment of about 4.4 MiB is enough, under the 10 MiB of E-D646. A fix needs the inbox to keep
  the port's `oversized` flag when the mail arrives and say so on the card.

Dropped from the spec's "Known gaps": an ignored address's cut-off filing is not listed again (0059).

Fixed in the same change: "Ignorar remitente" left on the list a mail whose filing never ended, including the mail the admin ignored from
(R-I9, E-D649). A test now checks R-I4 for arrival and ignoring (keeping and ignoring a mail sends, drafts and changes nothing).

## specs/erp/mvp2a (checked 2026-12-14)

Re-checked 2026-12-15 for the catalog changes since: ids of the spec found in `src/` and `tests/` (`R-C29` is
"Not built" by the owner's decision). No bug. R-C18 lagged the code (cards drop the buttons a role may not press, #547);
now brought up to the code.

Covered: requirements `R-C1` to `R-C24` and `R-C27` to `R-C29`, the tables of section 3, the decisions of section 5 and
the 165 `CA-` texts of section 4 (all equal to the code's, compared by script; the code holds further `CA-` texts from
the part plans, which were not checked), against `src/`, `migrations/` and `tests/`, by reading the code. `R-C9` to
`R-C12` and `R-C22` were checked clause by clause on 2026-12-14; part of the decisions were only sampled.

Fixed in the same change: typing a vendor's name on the catalog home failed (R-C4), and restoring a supplier's or
vendor's version wrote back the legal name and address SUNAT had since filled (R-C27, E-D690).

## specs/erp/admin (checked 2026-12-15)

Re-checked 2026-12-15 against `src/`, `migrations/` and `tests/`: requirements `R-A1` to `R-A41`, the 261 text rows of §4
(a script compared each with the in-code catalog: wording and placeholders equal, none orphaned) and the 45 decisions of §5.
No bug. The spec lagged the code in R-A2 (Módulos, SUNAT, join list), R-A10 (areas), R-A19 (groups), R-A40 (text ids), E-D525
(owner-only Ajustes settings) and §3 (`switch/`, `setup/`, `capture/docs/` rows); now brought up to the code.

Two product gaps, low, left open:

- R-A23 covers the editor steps only. The invite name, the invite number, the cover date and the person's e-mail steps still
  take a first word that is a command as the command, so an invite name such as "Ventas" opens that command.
- R-A26 and R-A17: the one-line address rule lives in the chat taker (`settings_records._take_address`), not in the
  `CompanyAnexo` model, so a multi-line address in the host file passes the model. Low: the host file is the owner's.

Not proved by a test citing the id: `R-A1` and `R-A2` only in broad screen tests, `R-A13` mid-docstring, `E-D204`, `E-D524` (loosely).

### Earlier check (2026-12-14)

Covered: requirements `R-A1` to `R-A40`, the text ids of §4 (246, all equal to their in-code defaults) and the
decisions of §5 (`E-D164`, `E-D166`, `E-D210` and `E-D524` only lightly), against `src/`, `migrations/` and `tests/`.
A7 and A9 (§6, §7) are deferred by the spec.

No gap open.

Fixed in the same change: "Por área" paged nothing, so WhatsApp refused the list with more than nine areas (R-A10);
Historial showed a removed permission or ended cover as added, and no value for a list change (R-A40); the export
start times took up to 23:59 while `AD-082` and R-A25 say 23:50. R-A40 now says Historial's pages fit one message, as built. Window ends may still be later, and Historial rows written before this change
keep their old form.

## specs/erp/mvp3 (checked 2026-12-15)

Covered: requirements `R-E1` to `R-E48`, the settings and tables of sections 3 and 4, the `EM-` texts of section 5 and
decisions `E-D400` to `E-D610`, against `src/invoicebot/modules/exports/`, `migrations/` and `tests/`, by reading the
code. E6d's real issuer is not built (it waits for an issuing `mk-sunat-api`), so it is not listed below.

| Id     | Gap                                                                                                                                                    |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| E-D610 | /admin lists four secret names (certificate, its password, SOL user and password); the API credentials have no name until `mk-sunat-api` defines them. |

Fixed in the same change: new seals undo the BL approval and remake the list from every path (E-D470); a new version
keeps an accepted invoice only when its total is the same (E-D469); unit facts are read from an HTML table (R-E34); a
loading date confirmed from a mail offers the confirmation (R-E32); what a document states and what is remembered are
audited (R-E1); an issue that R-E41 no longer offers is not sent (R-E43).

Re-checked 2026-12-15 after the edge-review fixes (R-E1 to R-E51, the `EM-` texts, three read-only passes): no code
contradicts the spec. The spec text that lagged the code was edited the same day, except:

- R-E13: fixed 2026-12-15: entry now leaves out an all-digit plate, as the guide check wants a letter in the first three.

## specs/erp/receipts (checked 2026-12-14)

Covered: the requirements `R-U1` to `R-U20` (`R-U5` withdrawn), the decisions `E-D240` to `E-D242` and `E-D490` to
`E-D503`, `K-018`, `K-019` and the `RC-` texts (compared character for character), against
`src/invoicebot/modules/receipts/`, `wiring/receipts.py`, the kernel's receipt paths, `migrations/versions/0036` and
`0050` and the receipts tests. No product gap beyond the spec's own "Known limits".

Fixed after the check (`E-D503`): a sender who lost `recibos` after sending a claim was never told the outcome, because
the outbox dropped every `RC-` text for them. The four outcome texts now reach anyone still with the bot.

Re-checked 2026-12-15: all 40 `RC-` texts and K-018, K-019 equal the spec character for character. Fixed: E-D504 did not
count the K-007 welcome (a receipt user with another module's commands) as that day's help, so "hola" after the welcome
was answered again; the spec now says K-007 counts. Spec brought up to the code: R-U11 (links removed from vendor and
reason, #478), R-U13 and R-U14 (any approval press ends the rejection question). Unproved and left: the K-005 variant
and a reason typed after the focus timeout under E-D504; E-D241, E-D490, E-D492, E-D497 have no test that cites them
(the behaviour is covered). Known and accepted: a K-007 welcome (or a K-005 answer to `/ayuda`) sent before a person was granted `recibos` still counts as that day's help, and `queued_today` counts a row whatever its delivery state or channel; the E-D504 test inserts a K-007 row by hand, not through a real welcome. Not traced: the card's person name and the series and number are not link-stripped.

## specs/erp/mvp2b (checked 2026-12-15)

Covered: the requirements `R-Q1` to `R-Q79`, the decisions `E-D130` to `E-D694` of section 6, the scope, settings and data
sections, and the 532 texts of section 5 (compared character for character with the catalogs: all equal), against
`src/`, `migrations/` and `tests/`.

| Id           | Gap                                                                                                                                                                                                                                                                                                                        |
| ------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-Q15, R-Q26 | SUNAT's free file holds today's rate only, so a USD supplier price dated before today gives no cost. When the file rolls over to the next day, and what it lists on a weekend or a holiday, is not measured: today's quotation can show no rate then (VE-020, E-D725). CP-038 still marks no "la menor" across currencies. |

Fixed in the same change: the request card offers "Confirmar pedido" (R-Q74), so a request whose rival never answered
can be ordered; the quotation card offers "Enviar" and "Ver hilo" (R-Q48); "Otra cosa", a lapsed reply's "Nueva
versión" and "No es una solicitud" write an audit row (R-Q20); and tests were added for E-D272 (VE-093), E-D278,
E-D355, E-D363, E-D370 and E-D382.

Re-checked 2026-12-15 (R-Q1 to R-Q79, three read-only passes per half). Fixed in the same change: the usual account
for paying a supplier is the first active PEN account when `purchases.default_account` is unset or off (§3, R-Q64),
and a single number typed after VE-020 is the T.C., not the margin (R-Q27). The spec text that lagged the code was edited the same day (R-Q3, R-Q18, R-Q31, R-Q50, R-Q57, R-Q58, R-Q68, R-Q78). Not fixed:

- Checked 2026-12-15 and not bugs: "Es la factura" is offered only on a `.pdf` or `.xml` file of a reply
  (`mail_events.py`), so a file of another kind never reaches CP-178; "Registrar merma" after the difference was
  settled answers with the card (CP-093, tested); a stale button on a sale gone back to draft is #539.

## specs/erp/mvp0 (checked 2026-12-14)

Re-checked 2026-12-15: spec ids found in `src/` and `tests/`, the R-K3 composition list against `.importlinter`, and the
tables of all migrations against R-K4. No bug. R-K4 lagged the code: capture's own tables have no prefix (29 of them,
including `whatsapp_user_ids`); now said in the spec.

Covered: all 40 requirements (`R-K1` to `R-K41`, `R-K9` being reserved), the 33 decisions `E-D001` to `E-D014`,
`E-D214`, `E-D215`, `E-D221` to `E-D225`, `E-D440` to `E-D443` and `E-D680` to `E-D687`, and the 81 texts in the
tables of the spec, against `src/`, `migrations/` and `tests/`. No code bug found.

| Id  | Gap |
| --- | --- |

Fixed in the same change: tests that cited `R-K9` (reserved), and two store tests that cited `R-K2`, for other behavior
now cite `R-K12`, `R-K6` and spec section 3.

## specs/erp/mvp4a (checked 2026-12-14)

Covered: requirements `R-G1` to `R-G40` and the `GA-`, `RC-` and `BA-` texts against `src/`, `migrations/` and `tests/`,
by reading the code; decisions only where a finding touched them. `R-G39` (the switch) is left unbuilt by `E-D266`.

Fixed in the same change: an append that never landed moved to the new year's tab once the book setting changed (E-D092);
an invoice declined with "Ninguno" was filed by itself later, once it was the only candidate that fit (E-D088).
Also fixed: an account switched on in /admin gets its statement password (R-A27, E-D302). R-G33 now says the month
must have ended, as the code does; the BA-007 text stays.

Re-checked 2026-12-15: decisions `E-D027` to `E-D094`, `E-D120` to `E-D127`, `E-D190`, `E-D191`, `E-D200`, `E-D260` to
`E-D266`, `E-D302`, `E-D498`, `E-D670`, `E-D671` and `E-D699` against `src/` and `tests/`. No bug. Fixed in the same change:
the manuals said `podman restart -t 90`, under the 100 s shutdown (E-D124); a stale docstring in `bank/coverage.py`
(E-D670); `E-D043` and `E-D063` trailed the code. Open, low: `E-D085` (lock order) is pinned for `after_message` only (`tests/unit/test_expenses_lock_order.py`); `pick_row`, `sync` and the other `env.lock` entries are not; `E-D040` (new file in the
book's folder) is owner setup, not enforced.

## specs/03-design.md (checked 2026-12-14)

Covered: sections 1 to 16 against `src/`, `migrations/`, `deploy/` and `.github/`; no test or deploy script of the live
host was run. Checked by name only: the table and column list. Sampled only: the Drive, Sheets, Excel and OneDrive sink
behavior, OCR crop details and regexes, per-adapter secret scoping, the gap and GitHub flows, the golden set and memory
profile, and the laptop agent's checks. Stale statements were corrected in the design.

| Id  | Gap                                                                                         |
| --- | ------------------------------------------------------------------------------------------- |
| §4  | A better photo closes the invoice that failed to read only when it quotes it (question 21). |

## Observability (checked 2026-12-14)

Covered: worker, jobs, outbox, sweeps, self-check, daily tasks, supervisor, `/health`, config reload, webhook watch and
every ERP periodic and after-commit task. Fetchers, sinks, `net`, SUNAT and reset had only a log-call grep.

No gap open.

## specs/02-requirements (checked 2026-12-14)

Covered: `R-1` to `R-12` against `src/`, `migrations/`, `deploy/` and `tests/`, by reading the code; no live or deploy
run. Lighter, by citation or spot read: `R-1.7` to `R-1.10`, `R-2.2`, `R-2.8`, `R-2.10`, `R-2.14`, `R-3.4`, `R-3.5`,
`R-5.4`, `R-5.7`, `R-7.14`, `R-7.16`, `R-8.1`, `R-9.4`, `R-9.10`, `R-9.14` to `R-9.16`, `R-11.1`, `R-11.6`,
`R-11.13` and the `/pagado`, `/gaps` and `/gap` commands. `R-12.1` to `R-12.6` and `R-12.8` are v1.1.

| Where | Gap                                                                                                                                                                                                                                                                                                                                                                                                           |
| ----- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-9.1 | Measured over synthetic invoices (`scripts/memprofile.py`), dev machine, 10 invoices: 2026-12-14 capture pipeline only, steady 117.8 MB, peak 234.2 MB; 2026-12-15 with the whole app and all 10 ERP modules imported (not started: their factories need their own settings and seams), steady 160.0 MB (limit 350), peak 311.6 MB (limit 800). Module runtime state and a live-host number are not measured. |
| R-9.2 | No latency measured on the 1-vCPU live host is recorded (D160).                                                                                                                                                                                                                                                                                                                                               |
| R-9.5 | `/estado` shows no step timings: the text waits for the owner ([mock-up](mockups-estado-step-timings.md), copy question 29) and durations are only logged.                                                                                                                                                                                                                                                    |

Fixed in the same change: a refused manual upload got no reply (R-1.11); an unreadable Telegram message was not logged
(R-1.2); an edit kept the earlier "Confirmar" (D126); BR-D10 after a laptop receipt or "Ya llegó" had no folder link
(R-7.18); a late `motivo=` wrote a second mail job while the laptop held one (R-7.7); `/pagado` matched the read total,
not the one claimed (R-7.12; deliveries from now on); an unknown backup target passed the reload check (R-9.6); a GitHub close counted as one
write (R-11.10).

## specs/06-business-rules (checked 2026-12-14)

Covered: routing `BR-R01` to `BR-R10`, `BR-E`, `BR-V`, `BR-F`, `BR-K`, `BR-D`, `BR-P`, `BR-S`, `BR-O` and section 3,
against `src/` and `tests/`, by reading the code. `BR-S02`, `BR-S04` and `BR-O06` were only spot-checked; `BR-F10` is
post-MVP (D57).

| Rule           | Gap                                                                                                                                                                                                                                                                                               |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| BR-F03, D157   | A changed learned entry fixes its `PORTAL_BROKEN` gap only at the next start or reload. An approved link cannot be taught again (BR-S06), so for a broken one the gap and its waiting invoices stay until handled by hand; a directory portal serves only new invoices. Owner call (question 23). |
| BR-E07         | Closed: audio, video and stickers are refused with BR-E07 (an open ERP screen answers it itself; a database person without one gets their usual answer); WhatsApp reactions and system events are dropped.                                                                                        |
| BR-D03         | A folder or Excel failure before the mail exists ends in BR-S03 with no batch. Owner: does "prepared" cover filing? (question 27)                                                                                                                                                                 |
| BR-F07, BR-F23 | Closed: after the captcha tries run out (BR-F23) the attempt reads as `captcha_unsolvable` (D209 (4)), so BR-F07 shows its own BR-F04 bullet and the portal link (D208 (2)), as the timeout does since BR-F29. No change needed.                                                                  |
| BR-D04, BR-S05 | Only the message exists: `/enviar` and the write tools are post-MVP.                                                                                                                                                                                                                              |

Fixed in the same change: GitHub gets an issuer name only from the padrón (R-11.12); an edit after [Confirmar] asks
again (BR-E03, D126; also found by the requirements check); `/revisar` on an `if_doubtful` flow holds the mail (BR-D22); a comprobante accepted after
BR-V02/V06 gets its summary; a typed `cliente` sets the document type (BR-R10); `45.5` confirms `45.50` (BR-E09).
