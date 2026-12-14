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
| R-E1           | The audit rows of "unit" and "remember" keep the driver's licence and DNI. No rule of this spec forbids it (R-C19 covers the catalog only). Owner call: drop the values from both, or leave them.                   |
| R-E28, §3      | No test runs the BL reminder outside `exports.bl_from`..`bl_until`, and no chat test sets a non-default `load_hour`, `guide_gross_kg`, `incoterm`, `loading_port`, `documents_at` or `payment_terms`.                |

Fixed in the same change: new seals undo the BL approval and remake the list from every path (E-D470); a new version
keeps an accepted invoice only when its total is the same (E-D469); unit facts are read from an HTML table (R-E34); a
loading date confirmed from a mail offers the confirmation (R-E32); what a document states and what is remembered are
audited (R-E1); an issue that R-E41 no longer offers is not sent (R-E43).

## specs/erp/receipts (checked 2026-12-14)

Covered: the requirements `R-U1` to `R-U20` (`R-U5` withdrawn), the decisions `E-D240` to `E-D242` and `E-D490` to
`E-D502`, `K-018`, `K-019` and the `RC-` texts (compared character for character), against
`src/invoicebot/modules/receipts/`, `wiring/receipts.py`, the kernel's receipt paths, `migrations/versions/0036` and
`0050` and the receipts tests. Beyond the spec's own "Known limits", one requirement is not met in one case (below).
`E-D499` holds because a claim records no document date; no test pins it.

| Id                  | Gap                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-U13, R-U14, R-U16 | "The sender is told": a sender who lost `recibos` after sending a claim is not. The outbox drops every `RC-` text for them (`kernel/readers.py`, E-D277), while the claim stays with the admin (R-U7) and can still be approved, rejected or repaid. `test_a_claim_sent_before_the_area_was_taken_stays_with_the_admin` sees it queued only. The same rule drops RC-003 (Known limits). Needs an owner call: should the outcome still reach them? |
