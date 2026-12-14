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

## specs/erp/receipts (checked 2026-12-14)

Covered: the requirements `R-U1` to `R-U20` (`R-U5` withdrawn), the decisions `E-D240` to `E-D242` and `E-D490` to
`E-D503`, `K-018`, `K-019` and the `RC-` texts (compared character for character), against
`src/invoicebot/modules/receipts/`, `wiring/receipts.py`, the kernel's receipt paths, `migrations/versions/0036` and
`0050` and the receipts tests. No product gap beyond the spec's own "Known limits".
`E-D499` holds because a claim records no document date; no test pins it.

Fixed after the check (`E-D503`): a sender who lost `recibos` after sending a claim was never told the outcome, because
the outbox dropped every `RC-` text for them. The four outcome texts now reach anyone still with the bot.

| Id                  | Gap                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-U13, R-U14, R-U16 | "The sender is told": a sender who lost `recibos` after sending a claim is not. The outbox drops every `RC-` text for them (`kernel/readers.py`, E-D277), while the claim stays with the admin (R-U7) and can still be approved, rejected or repaid. `test_a_claim_sent_before_the_area_was_taken_stays_with_the_admin` sees it queued only. The same rule drops RC-003 (Known limits). Needs an owner call: should the outcome still reach them? |

## specs/erp/mvp2b (checked 2026-12-14)

Covered: the requirements `R-Q1` to `R-Q79`, the decisions `E-D130` to `E-D694` of section 6, the scope, settings and data
sections, and the 532 texts of section 5 (compared character for character with the catalogs: all equal), against
`src/`, `migrations/` and `tests/`.

| Id     | Gap                                                                                                                                                                                                                                                                                                          |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| R-Q15  | The spec asks for SUNAT's USD selling rate for a day. `sunat/mk_adapter.py` `exchange_rate` always raises `SunatUnavailable` (marked `shortcut:`, the library reads none yet), so no price is suggested in production, a USD supplier price gives no cost, and CP-038 marks no "la menor" across currencies. |
| R-Q37  | "Nueva versión" of a lapsed quotation "with today's prices": `modules/sales/versions.py` copies the old version's prices, costs, margins and rate; VE-050 asks to check them. Needs an owner call.                                                                                                           |
| R-Q31  | A line added by hand in the file is matched only against the version's earlier line texts (`modules/sales/proforma.py`), not the catalog, so a known product typed there has no product and no cost until settled through "Editar".                                                                          |
| R-Q23  | "Es este" writes the folder and file but no Gmail draft (`screens_new.py` calls `drive.write_file`); the draft appears with the next write, and "Enviar" makes one anyway (E-D358 ties it to the first write).                                                                                               |
| R-Q4   | `merma` goes to "the admin"; `kernel/notices.py` skips the person who acted, so an admin who registers a merma gets no CP-088. The spec excludes the actor only for other notice types.                                                                                                                      |
| R-Q48  | The row description omits VE-521 for a sent quotation that has any payment (`screens_card.py`).                                                                                                                                                                                                              |
| R-Q57  | CP-020 offers "Escribir precios" on an open request only; after an order it is left out (`purchases/mail_events.py`), though E-D385 takes later prices there. Spec and code need to agree.                                                                                                                   |
| R-Q19  | The "Enviar" press, customer replies, mail requests and bounces are tested on Telegram only, not on both channels.                                                                                                                                                                                           |
| R-Q33  | No test asserts the sale mail's body (VE-202, VE-203) or the signature with the sender's name (VE-204).                                                                                                                                                                                                      |

Fixed in the same change: the request card offers "Confirmar pedido" (R-Q74), so a request whose rival never answered
can be ordered; the quotation card offers "Enviar" and "Ver hilo" (R-Q48); "Otra cosa", a lapsed reply's "Nueva
versión" and "No es una solicitud" write an audit row (R-Q20); and tests were added for E-D272 (VE-093), E-D278,
E-D355, E-D363, E-D370 and E-D382.
