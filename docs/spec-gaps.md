# Spec gaps

Product gaps found by checking a spec against code and tests. A bug goes to a fix with a test, not here.

## specs/erp/results (checked 2026-12-09)

Covered: all 19 requirements `R-W1` to `R-W19` and decisions `E-D460` to `E-D473` against `src/`, `migrations/` and
`tests/`; the 49 text ids (`RS-*`) are proved as a catalog by `tests/unit/test_results_texts.py`, so they have no test
of their own by id.

| Id     | Gap                                                                                                                                                                                                                                                                        |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| E-D464 | The `[Resultado]` button on the embarque card was to come once E6b was merged. E6b is merged, and `modules/exports/screens_card.py` has no such button: `/resultados` is the only way in. Needs an owner call (a new button text is user-facing copy) and a mock-up first. |

Fixed in the same change: the results text tests cited `R-W3` (computed when asked, nothing stored or sent) for the RS
text catalog; they now cite spec section 3, and `tests/unit/test_results_module.py` proves R-W3 (no daily, periodic,
summary or mail task).

## specs/erp/mvp1 (checked 2026-12-14)

Covered: all 16 requirements `R-S1` to `R-S16`, the 12 texts of section 5 (`BR-K01` to `BR-K06`, `BR-F24` to
`BR-F28_none`, compared character for character with `rules/messages_es.py`), the 10 key parser cases of section 4
(all in `tests/unit/test_sunat_key_text.py`), and the 15 decisions `E-D015` to `E-D020`, `E-D055` to `E-D057`,
`E-D061`, `E-D075`, `E-D077`, `E-D110`, `E-D111` and `E-D660`, against `src/`, `migrations/` and `tests/`. The spec
has no acceptance section; its scope rows (E2a, E2b) and the runbook line (`docs/manual/sunat.md`) are in place.

| Id    | Gap                                                                                                                                                                                                                                                                        |
| ----- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-S12 | "Te envío el PDF" pins no invoice: with a second invoice open, a PDF sent without quoting gets BR-D14, which asks to reply to "la foto del comprobante" (a key invoice has none). Quoting the bot's question works. Owner call: pin it, or reword the clause and the text. |
| R-S14 | A date older than `max_invoice_age_days` still shows ⚠️ Revisa when the official PDF's text gave it (`pipeline/summary.py` `review_fields`, D80). Owner call: keep the age warning, or drop it as the clause says.                                                         |

Fixed in the same change: with downloads switched off, or no Perunio key, a skip flag left by an earlier block no longer answers "Perunio: parado" instead of BR-K05's downloads-off line (E-D660).

## specs/erp/inbox (checked 2026-12-14)

Covered: all 13 requirements `R-I1` to `R-I13`, the `BZ-` texts of the table and the decisions `E-D640` to `E-D649`,
against `src/invoicebot/modules/inbox/`, the leftover hook in `kernel/mail_watch.py`, expenses' `file_mail`,
`migrations/versions/0051_inbox.py` and the inbox tests.

No product gap beyond the spec's own "Known gaps".

Fixed in the same change: "Ignorar remitente" left on the list a mail whose filing never ended, including the mail the admin ignored from
(R-I9, E-D649). A test now checks R-I4 for arrival and ignoring (keeping and ignoring a mail sends, drafts and changes nothing).

## specs/erp/mvp2a (checked 2026-12-14)

Covered: requirements `R-C1` to `R-C24` and `R-C27` to `R-C29`, the tables of section 3, the decisions of section 5 and
the 165 `CA-` texts of section 4 (all equal to the code's, compared by script; the code holds further `CA-` texts from
the part plans, which were not checked), against `src/`, `migrations/` and `tests/`, by reading the code. `R-C9` to
`R-C12` and `R-C22` were checked clause by clause on 2026-12-14; part of the decisions were only sampled.

| Id    | Gap                                                                                                                                                                                                                                                                                                                                      |
| ----- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-C29 | Not built: no `mail_senders` setting, no match on suppliers' `quote_email`, mail is not closed by default and there is no "remitente no conocido" count. The load reads what `mail_query` returns that passes DMARC or DKIM (`catalog_load/mailbox.py`), so only a `from:` query limits senders. E-D697 still waits for the owner's yes. |
| R-C23 | A bug left open: a Drive or Gmail listing error ends the whole load; what was already saved stays and no report is queued (`catalog_load/command.py`). Left because the bulk now comes from `catalog-import` and the loader is kept as it is (E-D691).                                                                                   |
| R-C6  | A RUC that belongs to a vendor answers CA-006 and then shows the home: the catalog has no vendor card, the home search leaves vendors out, and nothing turns a vendor into a supplier. Owner call.                                                                                                                                       |
| R-C10 | A customer email cannot be removed or corrected: "Correos" only adds (`screens_customers.py`, `parties.add_email`). "Historial" restore is the only way, needs `catalogo` or `admin` and takes other fields back too. Owner call; a button is new copy.                                                                                  |
| R-C11 | The rename and move pickers show the bare category name, so the same name in two groups gives two identical rows, and CA-171 and CA-191 do not say which was picked. New copy.                                                                                                                                                           |
| R-C11 | "Unique within the group" is case and accent sensitive: "aceites" is created next to "Aceites". Owner call.                                                                                                                                                                                                                              |
| R-C9  | A contact's role cannot be left empty: the question offers Ventas, Despacho and Otro, and "no" after "Otro" is saved as the role "no". The "saved" text names the role, so a fix needs new copy.                                                                                                                                         |

Fixed in the same change: typing a vendor's name on the catalog home failed (R-C4), and restoring a supplier's or
vendor's version wrote back the legal name and address SUNAT had since filled (R-C27, E-D690).

## specs/erp/admin (checked 2026-12-14)

Covered: requirements `R-A1` to `R-A40`, the text ids of §4 (246, all equal to their in-code defaults) and the
decisions of §5 (`E-D164`, `E-D166`, `E-D210` and `E-D524` only lightly), against `src/`, `migrations/` and `tests/`.
A7 and A9 (§6, §7) are deferred by the spec.

No gap open.

Fixed in the same change: "Por área" paged nothing, so WhatsApp refused the list with more than nine areas (R-A10);
Historial showed a removed permission or ended cover as added, and no value for a list change (R-A40); the export
start times took up to 23:59 while `AD-082` and R-A25 say 23:50. R-A40 now says Historial's pages fit one message, as built. Window ends may still be later, and Historial rows written before this change
keep their old form.

## specs/erp/mvp3 (checked 2026-12-14)

Covered: requirements `R-E1` to `R-E48`, the settings and tables of sections 3 and 4, the `EM-` texts of section 5 and
decisions `E-D400` to `E-D610`, against `src/invoicebot/modules/exports/`, `migrations/` and `tests/`, by reading the
code. E6d's real issuer is not built (it waits for an issuing `mk-sunat-api`), so it is not listed below.

| Id           | Gap                                                                                                                                                                                               |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-E26, R-E28 | EM-059 and EM-054 go to the owner only (`reminders.py`), not to every configured admin as R-E4 asks for the confirmation. Owner call.                                                             |
| E-D610       | /admin lists four secret names (certificate, its password, SOL user and password); the API credentials have no name until `mk-sunat-api` defines them.                                            |
| R-E1         | The audit rows of "unit" and "remember" keep the driver's licence and DNI. No rule of this spec forbids it (R-C19 covers the catalog only). Owner call: drop the values from both, or leave them. |

Fixed in the same change: new seals undo the BL approval and remake the list from every path (E-D470); a new version
keeps an accepted invoice only when its total is the same (E-D469); unit facts are read from an HTML table (R-E34); a
loading date confirmed from a mail offers the confirmation (R-E32); what a document states and what is remembered are
audited (R-E1); an issue that R-E41 no longer offers is not sent (R-E43).

## specs/erp/receipts (checked 2026-12-14)

Covered: the requirements `R-U1` to `R-U20` (`R-U5` withdrawn), the decisions `E-D240` to `E-D242` and `E-D490` to
`E-D503`, `K-018`, `K-019` and the `RC-` texts (compared character for character), against
`src/invoicebot/modules/receipts/`, `wiring/receipts.py`, the kernel's receipt paths, `migrations/versions/0036` and
`0050` and the receipts tests. No product gap beyond the spec's own "Known limits".

Fixed after the check (`E-D503`): a sender who lost `recibos` after sending a claim was never told the outcome, because
the outbox dropped every `RC-` text for them. The four outcome texts now reach anyone still with the bot.

## specs/erp/mvp2b (checked 2026-12-14)

Covered: the requirements `R-Q1` to `R-Q79`, the decisions `E-D130` to `E-D694` of section 6, the scope, settings and data
sections, and the 532 texts of section 5 (compared character for character with the catalogs: all equal), against
`src/`, `migrations/` and `tests/`.

| Id    | Gap                                                                                                                                                                                                                                                                                                          |
| ----- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| R-Q15 | The spec asks for SUNAT's USD selling rate for a day. `sunat/mk_adapter.py` `exchange_rate` always raises `SunatUnavailable` (marked `shortcut:`, the library reads none yet), so no price is suggested in production, a USD supplier price gives no cost, and CP-038 marks no "la menor" across currencies. |
| R-Q37 | "Nueva versión" of a lapsed quotation "with today's prices": `modules/sales/versions.py` copies the old version's prices, costs, margins and rate; VE-050 asks to check them. Needs an owner call.                                                                                                           |

Fixed in the same change: the request card offers "Confirmar pedido" (R-Q74), so a request whose rival never answered
can be ordered; the quotation card offers "Enviar" and "Ver hilo" (R-Q48); "Otra cosa", a lapsed reply's "Nueva
versión" and "No es una solicitud" write an audit row (R-Q20); and tests were added for E-D272 (VE-093), E-D278,
E-D355, E-D363, E-D370 and E-D382.

## specs/erp/mvp0 (checked 2026-12-14)

Covered: all 40 requirements (`R-K1` to `R-K41`, `R-K9` being reserved), the 33 decisions `E-D001` to `E-D014`,
`E-D214`, `E-D215`, `E-D221` to `E-D225`, `E-D440` to `E-D443` and `E-D680` to `E-D687`, and the 81 texts in the
tables of the spec, against `src/`, `migrations/` and `tests/`. No code bug found. `R-K36` to `R-K40` are not built.

| Id    | Gap                                                                                                                                                                                                          |
| ----- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| R-K36 | No "Vincular Telegram": the person card offers only the WhatsApp link and a link code has no channel (`E-D683`, `E-D684`, `E-D687`). The design is a draft for the owner, `docs/mockups-people-channels.md`. |
| R-K37 | No "Desvincular Telegram".                                                                                                                                                                                   |
| R-K38 | Contact cards are not read on either channel (`E-D680` to `E-D682`): a card sent at the number question still answers `AD-014`.                                                                              |
| R-K39 | The person card has no "Canales:" line, and the new `AD-004` and `AD-013` wording is not applied.                                                                                                            |
| R-K40 | The `AD-016` reply has no "Vincular Telegram" button (`E-D685`).                                                                                                                                             |
| R-K36 | The proposed texts `AD-700` to `AD-713` are taken by the Historial texts (`R-A40`): they need other ids before this is built.                                                                                |

Fixed in the same change: tests that cited `R-K9` (reserved), and two store tests that cited `R-K2`, for other behavior
now cite `R-K12`, `R-K6` and spec section 3.

## specs/erp/mvp4a (checked 2026-12-14)

Covered: requirements `R-G1` to `R-G40` and the `GA-`, `RC-` and `BA-` texts against `src/`, `migrations/` and `tests/`,
by reading the code; decisions only where a finding touched them. `R-G39` (the switch) is left unbuilt by `E-D266`.

| Where         | Gap                                                                                                                                                            |
| ------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-G11, E-D063 | Deferred, still open: no screen adds a guía or another expected document: `changes.expect_document` has no caller.                                             |
| R-G5, E-D046  | A RUC the catalog refuses shows GA-006 again with no reason (`screens_new.py` `_add_vendor`). Owner: should Gastos say why, as Catálogo does (CA-003, CA-005)? |

Fixed in the same change: an append that never landed moved to the new year's tab once the book setting changed (E-D092);
an invoice declined with "Ninguno" was filed by itself later, once it was the only candidate that fit (E-D088).
Also fixed: an account switched on in /admin gets its statement password (R-A27, E-D302). R-G33 now says the month
must have ended, as the code does; the BA-007 text stays.

## specs/03-design.md (checked 2026-12-14)

Covered: sections 1 to 16 against `src/`, `migrations/`, `deploy/` and `.github/`; no test or deploy script of the live
host was run. Checked by name only: the table and column list. Sampled only: the Drive, Sheets, Excel and OneDrive sink
behavior, OCR crop details and regexes, per-adapter secret scoping, the gap and GitHub flows, the golden set and memory
profile, and the laptop agent's checks. Stale statements were corrected in the design.

| Id     | Gap                                                                                                                                                                                                                                                                                                                                                       |
| ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| §15    | A live deploy ships no `stores/`, `portals/` or `sunat_sol.yaml`: the bot reads them beside the live `config.yaml` and nothing copies them there, so a merged change never reaches it. The live `portals/pebsa.yaml` already lacks D228's `captcha.life_s`. Owner call: copy them on each deploy (overwrites edits made on the host), or keep it by hand. |
| §4     | [Corregir] and the field buttons answer BR-S02 while a captcha is pending, though the summary with those buttons is already sent (`states.EDITABLE`, D97, leaves `WAITING_CAPTCHA` out; D209 came later). The design says any state before `DELIVERING`. Owner call.                                                                                      |
| §8     | BR-S01 counts every job not parked, retries due hours later included, so a person with 10 invoices each holding two scheduled retries is told "Estoy procesando 20 comprobantes" while the worker is idle. Owner call: what to count.                                                                                                                     |
| §5     | `llm_fallback.flows.<flow>: true` and `adapter: python:...` are accepted by the config and do nothing.                                                                                                                                                                                                                                                    |
| §4     | An invoice that failed to read is not closed when the person sends a better photo, so it stays in `/pendientes`.                                                                                                                                                                                                                                          |
| §9     | No 10 s spacing between requests to one portal and no User-Agent setting; queued fetches run back to back. Owner call: build it or drop the sentence.                                                                                                                                                                                                     |
| R-7.9  | Microsoft sign-in has the device code only, not the auth-code + PKCE fallback; the work tenant is out of scope (D91). Owner call: amend the requirement.                                                                                                                                                                                                  |
| R-10.2 | A learned portal is used before the owner approves it (D219, R-11.13); R-10.2 still says only after approval. Owner call: amend R-10.2.                                                                                                                                                                                                                   |

## Observability (checked 2026-12-14)

Covered: worker, jobs, outbox, sweeps, self-check, daily tasks, supervisor, `/health`, config reload, webhook watch and
every ERP periodic and after-commit task. Fetchers, sinks, `net`, SUNAT and reset had only a log-call grep.

| Where          | Gap                                                                          |
| -------------- | ---------------------------------------------------------------------------- |
| BR-O01         | A dead outbox row alerts nobody; it is a log line only.                      |
| BR-O07         | A job has no timeout of its own; a hung one shows only as overdue jobs.      |
| Google sign-in | Days of inconclusive token checks alert nobody.                              |
| Microsoft      | No daily token check, unlike Google's.                                       |
| After commit   | A lost after-commit job alerts nobody.                                       |
| Modules        | A module that failed to start is shown in /admin but not sent to the admins. |
| Webhook watch  | Its script sends no notice from its `EXIT` trap when it dies.                |
| Laptop sweep   | A receipt that fails on every sweep is a log line only.                      |

## Copy review (2026-12-14): spec and code disagree

| Id                     | Gap                                                                                                                                          |
| ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| VE-202, VE-203, VE-205 | The greeting always uses the customer's short name; the spec says the contact who wrote, else the short name.                                |
| VE-083, VE-048         | The sentences are filled with button titles; VE-514 to VE-518, which the spec gives for them, are not used.                                  |
| VE-513, CP-520         | A bounced mail always gives "el servidor … lo rechazó" (VE-512 and CP-519 go unused) as the reason, also for an address that does not exist. |

## specs/02-requirements (checked 2026-12-14)

Covered: `R-1` to `R-12` against `src/`, `migrations/`, `deploy/` and `tests/`, by reading the code; no live or deploy
run. Lighter, by citation or spot read: `R-1.7` to `R-1.10`, `R-2.2`, `R-2.8`, `R-2.10`, `R-2.14`, `R-3.4`, `R-3.5`,
`R-5.4`, `R-5.7`, `R-7.14`, `R-7.16`, `R-8.1`, `R-9.4`, `R-9.10`, `R-9.14` to `R-9.16`, `R-11.1`, `R-11.6`,
`R-11.13` and the `/pagado`, `/gaps` and `/gap` commands. `R-12.1` to `R-12.6` and `R-12.8` are v1.1.

| Where         | Gap                                                                                                                                                                                                                   |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-1.11, R-8.2 | An upload whose media is unusable (expired, ill-formed ref) is logged and skipped, with no reply. A refused one (BR-E07) is now answered. Owner: what should the sender read?                                         |
| R-2.7         | XML and photo differences are reported only for a portal or QR fetch (D202); a mailbox or uploaded XML files its base and IGV with no notice.                                                                         |
| R-3.1         | A routing rule cannot match on the sender profile (`RoutingField` has no such field).                                                                                                                                 |
| R-5.8         | A portal URL template such as `{ruc_emisor}` is refused by the config check (marked `shortcut:` there).                                                                                                               |
| R-6.6         | The ERP's Sheets writes send RAW without the `'` escape the flow A sink adds. Nothing is evaluated on write; owner: does the escape cover them too?                                                                   |
| R-7.1         | Stale sentence: an issuer with no store file raises `PORTAL_MISSING` only through BR-F07, not at delivery.                                                                                                            |
| R-7.2, R-7.7  | `forward_to_self` and `eml_draft` cannot be configured; no caller yet. Spec 03 still lists them.                                                                                                                      |
| R-7.13        | The cap question (BR-D06) uses the total read before the fetch; a higher XML total raises no warning.                                                                                                                 |
| R-8.2, BR-S03 | The sender's text does not say which step failed (the admin alert does). It matches spec 06, so the two specs disagree.                                                                                               |
| R-9.1         | The 350 MB steady-state limit is never measured; `scripts/memprofile.py` checks only the peak.                                                                                                                        |
| R-9.2         | No latency measured on the 1-vCPU live host is recorded (D160).                                                                                                                                                       |
| R-9.5         | `/estado` shows no step timings, and a step that raised logs no duration.                                                                                                                                             |
| R-9.7         | Flow B keeps a chat-sent PDF and the XML after the send (only photos go). Deleting them would break a resend (R-7.8), which attaches the local files. Owner: keep them, or fetch them back from the folder to resend? |
| R-9.17        | Owner: fork runs need approval only for first-time contributors (repository setting). The spec says `pip-audit` and bandit run on every push and PR; they are path-gated, so a docs-only PR skips them.               |
| R-10.2        | Any admin can approve a taught link; the spec says the owner.                                                                                                                                                         |

Fixed in the same change: a refused manual upload got no reply (R-1.11); an unreadable Telegram message was not logged
(R-1.2); an edit kept the earlier "Confirmar" (D126); BR-D10 after a laptop receipt or "Ya llegó" had no folder link
(R-7.18); a late `motivo=` wrote a second mail job while the laptop held one (R-7.7); `/pagado` matched the read total,
not the one claimed (R-7.12; deliveries from now on); an unknown backup target passed the reload check (R-9.6); a GitHub close counted as one
write (R-11.10).

## specs/06-business-rules (checked 2026-12-14)

Covered: routing `BR-R01` to `BR-R10`, `BR-E`, `BR-V`, `BR-F`, `BR-K`, `BR-D`, `BR-P`, `BR-S`, `BR-O` and section 3,
against `src/` and `tests/`, by reading the code. `BR-S02`, `BR-S04` and `BR-O06` were only spot-checked; `BR-F10` is
post-MVP (D57).

| Rule             | Gap                                                                                                                                                                                                                                                           |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| §3 privacy, D219 | A portal URL reaches GitHub in the probe report while its taught link is only `proposed`; the spec says only once the owner approved it. `test_pipeline_portal_probe.py` asserts today's behaviour. Owner: post the report only after [Aprobar], or amend §3? |
| BR-F20, D209(4)  | After the captcha tries run out the last reason stays `captcha_wrong`, so BR-F07/F13 says the comprobante was not found, with no captcha bullet, portal link or BR-F21 line.                                                                                  |
| BR-F03, D219     | A learned portal with an open broken gap still gets the D167 retry and not the BR-F03 line: only directory portals are checked.                                                                                                                               |
| BR-F18, D208(4)  | A RUC unknown to the store directory shows the portal key (`learned-<ruc>`) instead of a comercio name. Owner: which name?                                                                                                                                    |
| BR-F19           | A captcha answer typed after the timeout is answered only while BR-F05 is the newest question; a later BR-F07 or BR-F16 hides it.                                                                                                                             |
| BR-F07, D208     | After a captcha timeout the bullet says the portal had no comprobante, and no portal link is offered. No bullet is specified for this case.                                                                                                                   |
| BR-F01, D153     | Flow A no longer lists `sunat_sol`, so the owner's own company invoice reads "SUNAT: no aplica (solo para facturas de tu empresa)". Owner.                                                                                                                    |
| BR-F09           | A mailbox XML over 2 MB is skipped with no reason, so the bullet says nothing was found.                                                                                                                                                                      |
| BR-E02           | A bad issuer RUC is not rechecked when the sender edits another field (`fecha=`, `total=`): the invoice routes on.                                                                                                                                            |
| BR-E07           | An unsupported file type is dropped by the channel parsers, so the sender gets nothing.                                                                                                                                                                       |
| BR-E08           | The LLM fallback is not built: `llm_fallback` flags and `monthly_cap_usd` are accepted and do nothing.                                                                                                                                                        |
| BR-R03, BR-R07   | The text shows the RUC without the razón social. Mock-up first.                                                                                                                                                                                               |
| BR-R06           | The unknown-buyer count goes up per routing run, so one invoice edited twice can raise `UNROUTED_BUYER`.                                                                                                                                                      |
| BR-D01           | A token that expires during a resend (DONE or BATCHED) sends nothing to the sender or the admins; the same for an invalid Excel template.                                                                                                                     |
| BR-D03           | A folder or Excel failure before the mail exists ends in BR-S03 with no batch. Owner: does "prepared" cover filing?                                                                                                                                           |
| BR-D17           | The text promises "lo agrego cuando llegue"; nothing adds a PDF after `DONE` (R-5.9 is a MAY). Owner: build it or change the text.                                                                                                                            |
| BR-D22           | `/revisar` also accepts a `review` batch, to post a lost BR-D19 again; the row names only `prepared`.                                                                                                                                                         |
| BR-S01           | The cap counts jobs, not comprobantes (progress notes and 24 h rechecks count), so `{n}` overstates and a burst of about 7 can hit a cap of 20. Owner.                                                                                                        |
| BR-S03           | A resend that fails for good on a `BATCHED` invoice moves it to `FAILED`, though it is already filed (read from code, not reproduced).                                                                                                                        |
| BR-O05           | The alert is limited to one an hour, so a second bad reload with another reason is silent.                                                                                                                                                                    |
| BR-D04, BR-S05   | Only the message exists: `/enviar` and the write tools are post-MVP.                                                                                                                                                                                          |
| BR-F17, D206     | After [Sí] on BR-V02/V06 no progress note is queued, so a slow first fetch is silent until it ends.                                                                                                                                                           |

Fixed in the same change: GitHub gets an issuer name only from the padrón (R-11.12); an edit after [Confirmar] asks
again (BR-E03, D126; also found by the requirements check); `/revisar` on an `if_doubtful` flow holds the mail (BR-D22); a comprobante accepted after
BR-V02/V06 gets its summary; a typed `cliente` sets the document type (BR-R10); `45.5` confirms `45.50` (BR-E09).
