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

## specs/erp/mvp1 (checked 2026-12-09)

Covered: all 16 requirements `R-S1` to `R-S16`, the 12 texts of section 5 (`BR-K01` to `BR-K06`, `BR-F24` to
`BR-F28_none`, compared character for character with `rules/messages_es.py`), the 10 key parser cases of section 4
(all in `tests/unit/test_sunat_key_text.py`), and the 15 decisions `E-D015` to `E-D020`, `E-D055` to `E-D057`,
`E-D061`, `E-D075`, `E-D077`, `E-D110`, `E-D111` and `E-D660`, against `src/`, `migrations/` and `tests/`. The spec
has no acceptance section; its scope rows (E2a, E2b) and the runbook line (`docs/manual/sunat.md`) are in place.

No gap open. A field edit on a waiting key invoice now counts as a typed correction and answers BR-K07 without
downloads (E-D660).

Fixed in the same change: `fetch_key`'s warning for a paid PDF delivered despite an error now names a block's kind
(R-S2), and a test proves that a corrected key typed without downloads answers BR-K07 and leaves the invoice as it
was (E-D660).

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
`R-C12`, `R-C22` and part of the decisions were only sampled.

| Id     | Gap                                                                                                                                                                                                                                                                                                                                      |
| ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-C29  | Not built: no `mail_senders` setting, no match on suppliers' `quote_email`, mail is not closed by default and there is no "remitente no conocido" count. The load reads what `mail_query` returns that passes DMARC or DKIM (`catalog_load/mailbox.py`), so only a `from:` query limits senders. E-D692 still waits for the owner's yes. |
| E-D692 | The same id names another decision in `specs/erp/mvp2b/spec.md`. One needs a new id.                                                                                                                                                                                                                                                     |
| R-C23  | A bug left open: a Drive or Gmail listing error ends the whole load; what was already saved stays and no report is queued (`catalog_load/command.py`). Left because the bulk now comes from `catalog-import` and the loader is kept as it is (E-D691).                                                                                   |
| R-C6   | A RUC that belongs to a vendor answers CA-006 and then shows the home: the catalog has no vendor card, the home search leaves vendors out, and nothing turns a vendor into a supplier. Owner call.                                                                                                                                       |
| R-C7   | Search results show no "⚠ {condición}"; the lists and cards do.                                                                                                                                                                                                                                                                          |
| R-C28  | Only 15 of the seed's doubts are sent, and a long message is cut further (`seed.py`); a hidden category's name is printed to the terminal; duplicate and reference errors show only after the schema errors are fixed.                                                                                                                   |

Fixed in the same change: typing a vendor's name on the catalog home failed (R-C4), and restoring a supplier's or
vendor's version wrote back the legal name and address SUNAT had since filled (R-C27, E-D690).

## specs/erp/admin (checked 2026-12-14)

Covered: requirements `R-A1` to `R-A40`, the text ids of §4 (246, all equal to their in-code defaults) and the
decisions of §5 (`E-D164`, `E-D166`, `E-D210` and `E-D524` only lightly), against `src/`, `migrations/` and `tests/`.
A7 and A9 (§6, §7) are deferred by the spec.

| Where         | Gap                                                                                                                                                                                           |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| E-D528        | With SUNAT lookups off, a flow that lists `sunat_sol` and has SOL secrets still signs in to SUNAT: `app.py` does not read the switch there. Owner: does "nothing is asked of SUNAT" cover it? |
| R-A29, E-D520 | `scripts/check_erp_config.py` reads `erp.yaml` alone, not what /admin stored: a folder or account set in "Datos" shows as missing, and a module switched in /admin is judged on the file.     |

Fixed in the same change: "Por área" paged nothing, so WhatsApp refused the list with more than nine areas (R-A10);
Historial showed a removed permission or ended cover as added, and no value for a list change (R-A40); the export
start times took up to 23:59 while `AD-082` and R-A25 say 23:50. R-A40 now says Historial's pages fit one message, as built. Window ends may still be later, and Historial rows written before this change
keep their old form.

## specs/erp/mvp3 (checked 2026-12-14)

Covered: requirements `R-E1` to `R-E48`, the settings and tables of sections 3 and 4, the `EM-` texts of section 5 and
decisions `E-D400` to `E-D610`, against `src/invoicebot/modules/exports/`, `migrations/` and `tests/`, by reading the
code. E6d's real issuer is not built (it waits for an issuing `mk-sunat-api`), so it is not listed below.

| Id             | Gap                                                                                                                                                                                                                  |
| -------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-E9           | Saved files are named `<number>_<kind>`; the `_<document>` part is never added (`kernel/sale_folder.py`): the number is read only after the save. Needs a rename after reading, or the spec drops it.                |
| R-E10          | "Archivos" lists only the newest 6 files (`screens_files.py`, marked `shortcut:`); older ones cannot be reached from the chat.                                                                                       |
| R-E16          | A digits-only or short seal is never `✗` (`checks.py`, marked `shortcut:`): a guide with a wrong numeric seal reads `?` and the step closes.                                                                         |
| R-E26, R-E28   | EM-059 and EM-054 go to the owner only (`reminders.py`), not to every configured admin as R-E4 asks for the confirmation. Owner call.                                                                                |
| R-E32          | EM-147 ("Ya lo envié" on EM-207, EM-202 and EM-032) is in neither the catalog nor the code; other mails use EM-137, EM-143 or EM-170. Add the button, or drop the id from the spec.                                  |
| R-E34          | Attachments past the fifth of one mail are dropped with no notice (`mail_files.py`).                                                                                                                                 |
| R-E41, R-E45   | An attempt marked unclear (duplicate) and then given up with "La haré en SOL" ends with EM-094 but keeps blocking "Emitir" for that kind for good, with no EM-555. It errs on the safe side; the spec should say so. |
| EM-160, EM-076 | EM-160 "Confirmar y unir" is not used (EM-071's buttons are quotation numbers); EM-076 carries a `{link}` line the spec table lacks (R-E35 asks for the link). Spec drift only.                                      |
| E-D610         | /admin lists four secret names (certificate, its password, SOL user and password); the API credentials have no name until `mk-sunat-api` defines them.                                                               |
| R-E1           | The audit rows of "unit" and "remember" keep the driver's licence and DNI. No rule of this spec forbids it (R-C19 covers the catalog only). Owner call: drop the values from both, or leave them.                    |
| R-E28, §3      | No test runs the BL reminder outside `exports.bl_from`..`bl_until`, and no chat test sets a non-default `load_hour`, `guide_gross_kg`, `incoterm`, `loading_port`, `documents_at` or `payment_terms`.                |

Fixed in the same change: new seals undo the BL approval and remake the list from every path (E-D470); a new version
keeps an accepted invoice only when its total is the same (E-D469); unit facts are read from an HTML table (R-E34); a
loading date confirmed from a mail offers the confirmation (R-E32); what a document states and what is remembered are
audited (R-E1); an issue that R-E41 no longer offers is not sent (R-E43).

## specs/erp/receipts (checked 2026-12-14)

Covered: the requirements `R-U1` to `R-U20` (`R-U5` withdrawn), the decisions `E-D240` to `E-D242` and `E-D490` to
`E-D503`, `K-018`, `K-019` and the `RC-` texts (compared character for character), against
`src/invoicebot/modules/receipts/`, `wiring/receipts.py`, the kernel's receipt paths, `migrations/versions/0036` and
`0050` and the receipts tests. No product gap beyond the spec's own "Known limits".
`E-D499` holds because a claim records no document date; no test pins it.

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
| R-Q31 | A line added by hand in the file is matched only against the version's earlier line texts (`modules/sales/proforma.py`), not the catalog, so a known product typed there has no product and no cost until settled through "Editar".                                                                          |
| R-Q23 | "Es este" writes the folder and file but no Gmail draft (`screens_new.py` calls `drive.write_file`); the draft appears with the next write, and "Enviar" makes one anyway (E-D358 ties it to the first write).                                                                                               |
| R-Q4  | `merma` goes to "the admin"; `kernel/notices.py` skips the person who acted, so an admin who registers a merma gets no CP-088. The spec excludes the actor only for other notice types.                                                                                                                      |
| R-Q48 | The row description omits VE-521 for a sent quotation that has any payment (`screens_card.py`).                                                                                                                                                                                                              |
| R-Q57 | CP-020 offers "Escribir precios" on an open request only; after an order it is left out (`purchases/mail_events.py`), though E-D385 takes later prices there. Spec and code need to agree.                                                                                                                   |
| R-Q19 | The "Enviar" press, customer replies, mail requests and bounces are tested on Telegram only, not on both channels.                                                                                                                                                                                           |
| R-Q33 | No test asserts the sale mail's body (VE-202, VE-203) or the signature with the sender's name (VE-204).                                                                                                                                                                                                      |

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
| R-K32 | "At most 20 new in 24 hours" counts the requests still stored, and an approval deletes its request, so approved ones leave the count. Only an admin's approval can raise it.                                 |
| R-K3  | `catalog_load`, `erp_seams`, `expenses_load` and `module_switch` import modules. They are composition code, but the spec names only `app` and `cli`, and the import contract does not list them.             |

Fixed in the same change: tests that cited `R-K9` (reserved), and two store tests that cited `R-K2`, for other behavior
now cite `R-K12`, `R-K6` and spec section 3.

## specs/erp/mvp4a (checked 2026-12-14)

Covered: requirements `R-G1` to `R-G34` and the `GA-`, `RC-` and `BA-` texts against `src/`, `migrations/` and `tests/`,
by reading the code; decisions only where a finding touched them. `R-G35` to `R-G40` were not checked.

| Where         | Gap                                                                                                                                                                                                                                                                           |
| ------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-G11, E-D063 | Deferred, still open: no screen adds a guía or another expected document: `changes.expect_document` has no caller.                                                                                                                                                            |
| R-G5, E-D046  | A RUC the catalog refuses shows GA-006 again with no reason (`screens_new.py` `_add_vendor`). Owner: should Gastos say why, as Catálogo does (CA-003, CA-005)?                                                                                                                |
| R-A27, E-D037 | A bank account off in `erp.yaml` and turned on with "Activar" gets no statement password, also after a restart: `erp_seams.with_bank` builds the unlocker once, from the file. Owner: read every account's password (changes E-D037), or rebuild it from the stored settings? |
| R-G33         | The spec accepts any single calendar month; `bank/intake.py` also refuses a month that has not ended, with BA-007, whose text does not say so.                                                                                                                                |

Fixed in the same change: an append that never landed moved to the new year's tab once the book setting changed (E-D092);
an invoice declined with "Ninguno" was filed by itself later, once it was the only candidate that fit (E-D088).
