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

| Id     | Gap                                                                                                                                                                                                                   |
| ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-C29  | Not built: no `mail_senders` setting, no match on suppliers' `quote_email`, mail is not closed by default and there is no "remitente no conocido" count. The load reads what `mail_query` returns that passes DMARC or DKIM (`catalog_load/mailbox.py`), so only a `from:` query limits senders. E-D692 still waits for the owner's yes. |
| E-D692 | The same id names another decision in `specs/erp/mvp2b/spec.md`. One needs a new id.                                                                                                                                  |
| R-C23  | A bug left open: a Drive or Gmail listing error ends the whole load; what was already saved stays and no report is queued (`catalog_load/command.py`). Left because the bulk now comes from `catalog-import` and the loader is kept as it is (E-D691). |
| R-C6   | A RUC that belongs to a vendor answers CA-006 and then shows the home: the catalog has no vendor card, the home search leaves vendors out, and nothing turns a vendor into a supplier. Owner call.                    |
| R-C7   | Search results show no "⚠ {condición}"; the lists and cards do.                                                                                                                                                      |
| R-C28  | Only 15 of the seed's doubts are sent, and a long message is cut further (`seed.py`); a hidden category's name is printed to the terminal; duplicate and reference errors show only after the schema errors are fixed. |

Fixed in the same change: typing a vendor's name on the catalog home failed (R-C4), and restoring a supplier's or
vendor's version wrote back the legal name and address SUNAT had since filled (R-C27, E-D690).

## specs/erp/receipts (checked 2026-12-14)

Covered: the requirements `R-U1` to `R-U20` (`R-U5` withdrawn), the decisions `E-D240` to `E-D242` and `E-D490` to
`E-D502`, `K-018`, `K-019` and the `RC-` texts (compared character for character), against
`src/invoicebot/modules/receipts/`, `wiring/receipts.py`, the kernel's receipt paths, `migrations/versions/0036` and
`0050` and the receipts tests. Beyond the spec's own "Known limits", one requirement is not met in one case (below).
`E-D499` holds because a claim records no document date; no test pins it.

| Id                  | Gap                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-U13, R-U14, R-U16 | "The sender is told": a sender who lost `recibos` after sending a claim is not. The outbox drops every `RC-` text for them (`kernel/readers.py`, E-D277), while the claim stays with the admin (R-U7) and can still be approved, rejected or repaid. `test_a_claim_sent_before_the_area_was_taken_stays_with_the_admin` sees it queued only. The same rule drops RC-003 (Known limits). Needs an owner call: should the outcome still reach them? |

