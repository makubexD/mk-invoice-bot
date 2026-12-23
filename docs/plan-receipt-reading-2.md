# Receipt reading, phase 2: safety

Closes the wrong-value and wrong-flow holes listed in `docs/plan-receipt-reading.md`. Each step leaves a test that
holds or flags its hole. No migration: readings and answers are JSON.

Decided by the owner, 2026-12-23:

- Only `owner.ruc` is our own company. `work.ruc` is the employer's, in whose name the owner never issues anything:
  BR-E12 does not cover it, and a reading that names it as issuer is handled as today. This narrows the roadmap's
  "one of our RUCs".
- Under `unmatched: reject` (receipt users), printed values are still refused without asking; inferred or doubtful ones are asked, as for everyone.
- "No proof" means a flag, or a source in `PRINTED_SOURCES` below full confidence. A field OCR and the QR agree on is
  proven, unlike in phase 1's export.
- A buyer with a RUC that is not ours is "another company", a person's RUC (10...) included. A DNI is not.

## Step 1: Specify the fixes `[inline: spec wording]`

Files: `specs/02-requirements.md`, `specs/06-business-rules.md`, `specs/05-open-questions.md`.

- D246: these decisions and the assumptions above; D199, D222 and D227 no longer swap a QR-read `owner.ruc` issuer; D143 and
  R-3.2 no longer offer the flow menu for another company's receipt; D244 no longer lets code 1 clear a number conflict (`serie` and `numero` are one disagreement pair, so both stay flagged).
- R-2.3, R-2.4, R-2.6: a repaired serie is `inferred`; amounts are confirmed only when they add up to the cent.
- New rules, with their message texts (`tests/unit/test_rules_parity.py` matches them): BR-E12 (issued by us),
  BR-R11 (another company's receipt), BR-R12 (confirm an inferred `tipo`), BR-F30 (XML names another buyer).
- BR-V01 gains an `Admin:` text for a receipt still not found after the last re-check. BR-R05, R07, R08: an inferred
  or doubtful buyer, or an inferred `tipo`, is asked before any refusal.
- `config/example.yaml` uses `BR-R11` in a commented example: renumber it there.
- Texts also for the buyer-only question of step 7 (no `{flow}`), and BR-F30's buttons.
- R-4.4, D244: a lost SUNAT proof after an edit is low confidence, not `conflict`.
- Parity needs a catalog entry and a text for each new row, so this step also adds them to
  `src/invoicebot/rules/catalog.py` and `messages_es.py`; later steps only use them.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: Count correct receipts that are a few cents off `[inline: private data]`

Over every XML at hand and every stored reading whose base, IGV and total all came from `xml` (other mixes measure OCR error, not rounding), count the residuals
of `total - (base + igv + charges - discounts)` and of `igv - base * rate`, in three buckets: 0, 0.01 to 0.05, above.
Read only; print counts only. Add them to `specs/spikes/accuracy.md`. If a correct receipt has a sum residual of 0.01
to 0.05, stop and tell the owner before step 3.

Test: the counts add up to the number of cases; the section holds no value, RUC or file name.

## Step 3: Amounts to the cent `[worker]`

Files: `src/invoicebot/extract/corroborate.py`, `src/invoicebot/extract/validate.py`, `tests/unit/test_extract_corroborate.py`,
`tests/unit/test_extract_validate.py`.

`TOLERANCE` (0.05) stays for the failure check and for the IGV rate. Corroboration (`_confirmed_amounts`, and so
`_with_sub_total_as_base`) requires the sum to the cent. `_failed_checks` also marks a trio with an OCR member whose
sum is off by more than 0 and at most 0.05, naming only the members below full confidence. A total a card line or the
QR confirmed stays confirmed.

Cases: exact sum, confirmed; 0.01 and 0.05 off with OCR, doubtful; the same all from XML, not doubtful; 0.06, fails
as today; QR total with an OCR base 0.02 off, only the base doubtful; card line matching the total, total stays.

Test: `uv run pytest -q tests/unit/test_extract_corroborate.py tests/unit/test_extract_validate.py`

## Step 4: A repaired serie is flagged `[worker]`

Files: `src/invoicebot/extract/ocr_parse.py`, `src/invoicebot/extract/fields.py`,
`src/invoicebot/extract/validate.py`, `tests/unit/test_extract_ocr_parse.py`, `tests/unit/test_extract_merge.py`,
`tests/unit/test_extract_validate.py`.

`_read_serie_numero` flags the serie `inferred` when the fixed form differs from the read one, and keeps the read form
in a new `Field.alternative: str | None`. The JSON key is written only when set (as `url_strip` is), so a previous
image still loads other readings; `_field_from_json` accepts it. It is not a second entry in `Reading.fields`, and is
never logged. `doubtful_fields` counts an `inferred` serie (the serie only: buyers and `tipo` have their own
questions).

Cases: `FOO1-123` gives `F001`, `inferred`, alternative `FOO1`, and `doubtful_fields` names `serie` even at high
confidence; `F001-123`, no flag, and its JSON is exactly today's; the round trip keeps the alternative; an agreeing QR
clears the flag; an unrepaired second pass outranks the repaired one (D212).

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py tests/unit/test_extract_merge.py tests/unit/test_extract_validate.py`

## Step 5: SUNAT code 1 keeps a number conflict `[worker]`

Files: `src/invoicebot/extract/confirm.py`, `tests/unit/test_extract_confirm.py`,
`tests/integration/test_pipeline_validate.py`.

`confirmed_by_sunat` keeps the flag `conflict` on `serie` and `numero`; the source stays `sunat`, so
`_confirmed_before` still reuses the answer. This also holds a flow B mail for review, which is intended.

`without_sunat` must change with it, or an edit leaves a conflict SUNAT can never clear: a lost proof becomes source
`ocr` at confidence 0.0 with no new flag, and only a `conflict` that was already there stays. An edit of `serie` or
`numero` drops the pair's `conflict`. The existing tests of `without_sunat` change with this.

Cases: conflicting `numero` or `serie` stays flagged after code 1; a conflicting date or total is cleared; edit the
total, then code 1, no flag on the pair; edit `numero`, then code 1, pair clean; after a later edit of an unasked
field, no second SUNAT call.

Test: `uv run pytest -q tests/unit/test_extract_confirm.py tests/integration/test_pipeline_validate.py`

## Step 6: Refuse a document we issued `[inline: the merge hides which source read the issuer]`

Files: `src/invoicebot/app.py`, `src/invoicebot/extract/fields.py`, `src/invoicebot/extract/merge.py`, `src/invoicebot/pipeline/extract.py`,
`src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`, `tests/unit/test_extract_merge.py`,
`tests/integration/test_pipeline_extract.py`.

The merge runs in the helper process, and only the merged reading reaches `_classify`. `merge` adds a hint field with
the QR's issuer (in `HINTS`, so it is dropped like the others). `_classify` reads it before the hints go: an issuer equal to `owner.ruc` (passed in beside `own_rucs`, so `src/invoicebot/app.py` changes too), from a QR that is
not `inferred`, returns BR-E12. Add BR-E12 to the `RuleId` literal and to
`FAILURE_STATE` as `CANCELLED`. An OCR-only own issuer is swapped as today (D199).

Cases: QR own issuer with another buyer, cancelled, not swapped; QR and OCR agree on it, cancelled; QR own issuer and
no buyer, cancelled; inferred QR, not refused; OCR only, swapped as today; QR store issuer with our buyer, unchanged; QR `work.ruc` issuer, not refused, as today;
the hint is not stored.

Test: `uv run pytest -q tests/unit/test_extract_merge.py tests/integration/test_pipeline_extract.py tests/unit/test_rules_parity.py`

## Step 7: Ask before refusing on an inferred value `[inline: new question and its copy]`

Files: `src/invoicebot/pipeline/route.py`, `src/invoicebot/pipeline/actions.py`,
`src/invoicebot/pipeline/questions.py`, `src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`,
`tests/integration/test_pipeline_route.py`, `tests/integration/test_receipts_flow.py`.

- A doubtful buyer (`_doubtful_buyer`) with no flow matched, or about to be refused, gets a buyer-only question
  (BR-R04, its own text without a flow): confirm or correct, no flow buttons. This holds for `ask` and `reject`, so
  one tap can never pick a flow past a refusal. [Sí] makes the buyer `user` and routing runs again. [Cambiar]
  (`buyer_ok: False`) opens the buyer field ask, and is not asked BR-R04 again.
- An `inferred` `tipo` that decides a refusal (BR-R08, or the BR-R07 cancel when no flow accepts the `tipo`, which is
  outside the `REFUSALS` branch) is asked with BR-R12, `¿Es {tipo_desc}?` and [Sí] [Cambiar] [Cancelar]. [Sí] stores
  it as `user`; [Cambiar] opens the BR-E09 ask for `tipo`. `_yes` and `_change` branch by the asking rule.

Cases: doubtful buyer with a refused `tipo`, asked; the same under `reject`, asked, then BR-R07 after [Sí]; doubtful
unmatched buyer under `ask`, buyer question and no flow buttons; [Cambiar] does not loop; inferred `tipo` on each of
the two paths, asked; a stale press from an older menu is refused; printed values, refused as before.

Test: `uv run pytest -q tests/integration/test_pipeline_route.py tests/integration/test_receipts_flow.py tests/unit/test_rules_parity.py`

## Step 8: A boleta with no buyer is always asked `[worker]`

Files: `tests/integration/test_pipeline_route.py`.

Already true with the default rules; this pins it. Case: tipo `03`, no buyer, from an issuer with earlier filed invoices: BR-R03 with the personal flows as buttons and no flow set. Do not assert on preselection: phase 9 may add it.

Test: `uv run pytest -q tests/integration/test_pipeline_route.py -k boleta`

## Step 9: Refuse another company's receipt `[inline: new question and its copy]`

Files: `src/invoicebot/pipeline/questions.py`, `src/invoicebot/pipeline/route.py`, `src/invoicebot/pipeline/actions.py`, `src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`,
`tests/integration/test_pipeline_route.py`,
`tests/integration/test_live_run_capture.py`.

When `tipo_doc_adq` is `6`, the number is not ours, no rule matches and `unmatched` is `ask`: BR-R11, parked in
`CONFIRMING` with [Corregir cliente] and [Cancelar], and no flow buttons. The text names the buyer read
(`buyer_desc`). A doubtful buyer gets step 7's question first. The sighting still counts for BR-R06.

[Corregir cliente] is a new action with no choice, valid in `CONFIRMING`, asked by BR-R11, that sends the `num_doc_adq`
field prompt. The BR-E09 ask press cannot be reused: its state, asking rules and choice check all reject it. Add
BR-R12 to `ASKED_RULES` for its buttons too.

Cases: another RUC, BR-R11 with exactly two buttons; a press on each of BR-R11 and BR-R12 while parked works;
corrected to our RUC, routed; a DNI or no buyer, BR-R03 as today; doubtful buyer, asked, not refused;
`unmatched: reject`, BR-R07 as today; `test_live_run_capture.py` expects BR-R11 for an unknown RUC.

Test: `uv run pytest -q tests/integration/test_pipeline_route.py tests/integration/test_live_run_capture.py tests/unit/test_rules_parity.py`

## Step 10: Park a delivery whose XML names another buyer `[inline: state machine]`

Files: `src/invoicebot/pipeline/deliver.py`, `src/invoicebot/pipeline/deliver_google.py`,
`src/invoicebot/pipeline/fetch.py`, `src/invoicebot/pipeline/questions.py`, `src/invoicebot/rules/catalog.py`,
`src/invoicebot/rules/messages_es.py`, `tests/integration/test_pipeline_deliver.py`,
`tests/integration/test_pipeline_deliver_google.py`, `tests/integration/test_pipeline_fetch.py`.

One check at delivery covers fetch, upload (in any order) and the portal probe: a helper beside `_asked_cap`, which
already parks `DELIVERING` to `CONFIRMING` before anything is claimed, used by both delivery handlers. It compares
`invoice_buyer(data)` of the stored XML with the invoice's buyer, or with our own identities when it has none. On a
mismatch: BR-F30, nothing filed or mailed, `⚠️ El XML está a nombre de {buyer_desc}, no del cliente registrado. No
archivo nada. ¿Lo registro igual?` with [Sí] [Cancelar]. A PDF has no structured buyer.

PDF-only flows drop the XML in `_without_unneeded_xml` before delivery: keep it stored when its buyer differs. A
fetched XML naming another buyer does not confirm the reading (`_found_lines`); the summary still goes out.

Cases: other buyer, parked, nothing filed; same buyer, delivered; no XML buyer or a placeholder on a boleta,
delivered; XML uploaded first and PDF in a second job, parked; PDF-only flow whose fetch returns both, parked;
a probe-filed XML, parked.

Test: `uv run pytest -q tests/integration/test_pipeline_deliver.py tests/integration/test_pipeline_deliver_google.py tests/integration/test_pipeline_fetch.py tests/unit/test_rules_parity.py`

## Step 11: Answer BR-F30, and forget it after an edit `[inline: state machine]`

Files: `src/invoicebot/pipeline/actions.py`, `src/invoicebot/pipeline/edits.py`,
`src/invoicebot/pipeline/uploads.py`, `src/invoicebot/store/invoices.py`,
`tests/integration/test_pipeline_actions.py`, `tests/integration/test_pipeline_uploads.py`.

[Sí] stores the accepted XML buyer as the answer (compared like `CAP_TOTAL_KEY`, so a different XML later is asked
again) and returns to `DELIVERING`: no second fetch. A park while the PDF is still missing must go back to waiting for
the file, not to delivery. Do not reuse `invalid_ok`. [Cancelar] cancels. Add BR-F30 to `ASKED_RULES`.

`CONFIRMING` is editable: an edit of a key field or of the buyer re-routes and fetches again, so it drops the fetched
files (a new store function) and the answer, and no old document satisfies the flow.

Cases: [Sí] delivers once, a second tap does nothing; [Sí] with no PDF yet waits for it; [Cancelar], cancelled; after
`numero` is edited, the old files are gone; a second fetch adds no duplicate.

Test: `uv run pytest -q tests/integration/test_pipeline_actions.py tests/integration/test_pipeline_uploads.py`

## Step 12: Flag a receipt SUNAT still cannot find `[worker]`

Files: `src/invoicebot/pipeline/sunat_recheck.py`, `src/invoicebot/rules/messages_es.py`, `tests/integration/test_pipeline_sunat_recheck.py`.

In `_record`, when `count >= MAX_RECHECKS` and the answer is code 0, or there is no answer and the stored code is 0
(the validez path calls that BR-V04): flag `conflict` every required field with no proof (already flagged, or a
`PRINTED_SOURCES` source below full confidence), and queue the admin alert
`⚠️ SUNAT sigue sin registrar el comprobante #{id} ({serie}-{numero}). Sin prueba: {fields_desc}. Revísalo.` The state
does not change. `recheck.reading` was loaded before the network call: after the row lock, reload it, stop if an asked
value changed, and flag and save the reloaded one.

Cases: third code 0 with weak OCR fields, flagged, one alert, no new job, same state; no answer with stored 0, the
same; no answer with no stored code, nothing; OCR and QR agreeing, not flagged; second code 0, nothing; all proven,
alert with `ninguno`; an edit during the call, nothing overwritten; cancelled invoice, nothing.

Test: `uv run pytest -q tests/integration/test_pipeline_sunat_recheck.py tests/unit/test_rules_parity.py`

## Step 13: Update the maps `[inline: docs]`

Files: `docs/platform-map.md`, `docs/architecture.md` (only where a flow or state diagram changes): BR-E12, R11, R12,
F30 and the third-code-0 alert.

Test: none; read the diff.
