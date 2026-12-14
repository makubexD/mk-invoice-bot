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

## specs/erp/admin (checked 2026-12-14)

Covered: requirements `R-A1` to `R-A40`, the text ids of §4 (246, all equal to their in-code defaults) and the
decisions of §5 (`E-D164`, `E-D166`, `E-D210` and `E-D524` only lightly), against `src/`, `migrations/` and `tests/`.
A7 and A9 (§6, §7) are deferred by the spec.

| Where | Gap |
| ----- | --- |
| E-D528 | With SUNAT lookups off, a flow that lists `sunat_sol` and has SOL secrets still signs in to SUNAT: `app.py` does not read the switch there. Owner: does "nothing is asked of SUNAT" cover it? |
| R-A29, E-D520 | `scripts/check_erp_config.py` reads `erp.yaml` alone, not what /admin stored: a folder or account set in "Datos" shows as missing, and a module switched in /admin is judged on the file. |

Fixed in the same change: "Por área" paged nothing, so WhatsApp refused the list with more than nine areas (R-A10);
Historial showed a removed permission or ended cover as added, and no value for a list change (R-A40); the export
start times took up to 23:59 while `AD-082` and R-A25 say 23:50. R-A40 now says Historial's pages fit one message, as built. Window ends may still be later, and Historial rows written before this change
keep their old form.
