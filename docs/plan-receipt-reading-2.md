# Receipt reading, phase 2: safety

Closes the wrong-value and wrong-flow holes listed in `docs/plan-receipt-reading.md`. Each step leaves a test that
holds or flags its hole. No migration: readings and answers are JSON.

Assumed here, change before `/next` if wrong:

- "Our own company" as issuer means either own RUC (`owner.ruc`, `work.ruc`), as the roadmap says.
- Under `unmatched: reject` (receipt users), printed values are still refused without asking; inferred or doubtful ones are asked, as for everyone.
- "No proof" means what phase 1's export means: a source in `PRINTED_SOURCES`, or any flag.
- A buyer with a RUC that is not ours is "another company", a person's RUC (10...) included. A DNI is not.

## Step 1: Specify the fixes `[inline: spec wording]`

Files: `specs/02-requirements.md`, `specs/06-business-rules.md`, `specs/05-open-questions.md`.

- D246: these decisions and the assumptions above; D199, D222 and D227 no longer swap a QR-read own issuer; D143 and
  R-3.2 no longer offer the flow menu for another company's receipt; D244 no longer lets code 1 clear a number conflict (`serie` and `numero` are one disagreement pair, so both stay flagged).
- R-2.3, R-2.4, R-2.6: a repaired serie is `inferred`; amounts are confirmed only when they add up to the cent.
- New rules, with their message texts (`tests/unit/test_rules_parity.py` matches them): BR-E12 (issued by us),
  BR-R11 (another company's receipt), BR-R12 (confirm an inferred `tipo`), BR-F30 (XML names another buyer).
- BR-V01 gains an `Admin:` text for a receipt still not found after the last re-check. BR-R05, R07, R08: an inferred
  or doubtful buyer, or an inferred `tipo`, is asked before any refusal.
- `config/example.yaml` uses `BR-R11` in a commented example: renumber it there.

Test: none; read the diff.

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

Files: `src/invoicebot/extract/ocr_parse.py`, `src/invoicebot/extract/fields.py`, `tests/unit/test_extract_ocr_parse.py`,
`tests/unit/test_extract_merge.py`.

`_read_serie_numero` flags the serie `inferred` when the fixed form differs from the read one, and keeps the read form
in a new `Field.alternative: str | None`, carried through the reading JSON. It is not a second entry in
`Reading.fields`, and it is never logged.

Cases: `FOO1-123` gives `F001`, `inferred`, alternative `FOO1`; `F001-123`, no flag, no alternative; the JSON round
trip keeps the alternative and old JSON without it loads; an agreeing QR clears the flag; an unrepaired second pass
outranks the repaired one (D212).

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py tests/unit/test_extract_merge.py`

## Step 5: SUNAT code 1 keeps a number conflict `[worker]`

Files: `src/invoicebot/extract/confirm.py`, `tests/unit/test_extract_confirm.py`, `tests/integration/test_pipeline_validate.py`.

`confirmed_by_sunat` keeps the flag `conflict` on `serie` and `numero`; the source stays `sunat`, so
`_confirmed_before` still reuses the answer. This also holds a flow B mail for review (`src/invoicebot/pipeline/deliver.py`), which
is intended.

Cases: conflicting `numero` or `serie` stays flagged with source `sunat`; a conflicting date or total is cleared; no
conflict, unchanged; after a later edit of another field, no second SUNAT call.

Test: `uv run pytest -q tests/unit/test_extract_confirm.py tests/integration/test_pipeline_validate.py`

## Step 6: Refuse a document we issued `[inline: the merge hides which source read the issuer]`

Files: `src/invoicebot/pipeline/extract.py`, `src/invoicebot/extract/merge.py` or `src/invoicebot/extract/parties.py`, `src/invoicebot/rules/catalog.py`,
`src/invoicebot/rules/messages_es.py`, `tests/integration/test_pipeline_extract.py`.

When the QR's issuer is one of `own_rucs` and the QR is not `inferred`, `_classify` returns BR-E12, which cancels.
The merged field keeps source `ocr` when OCR agrees, so the QR's issuer must reach `_classify` separately: do not test
`source == "qr"`. An OCR-only own issuer is swapped as today (D199). An uploaded XML of ours already fails BR-F06.

Cases: QR own issuer with another buyer, cancelled, not swapped; QR and OCR agree on it, cancelled; QR own issuer and
no buyer, cancelled; OCR only, swapped as today; QR store issuer with our buyer, unchanged.

Test: `uv run pytest -q tests/integration/test_pipeline_extract.py tests/unit/test_rules_parity.py`

## Step 7: Ask before refusing on an inferred value `[inline: new question and its copy]`

Files: `src/invoicebot/pipeline/questions.py`, `src/invoicebot/pipeline/route.py`, `src/invoicebot/pipeline/actions.py`, `src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`,
`tests/integration/test_pipeline_route.py`.

In `_resolve_flow`, before a `REFUSALS` result cancels: a doubtful buyer (`_doubtful_buyer`) is asked (BR-R04, or the
BR-R03 menu when there is no flow); an `inferred` `tipo` is asked with BR-R12, `¿Es {tipo_desc}?` and [Sí] [Cambiar]
[Cancelar]. [Sí] stores the tipo as `user`, so it is not asked again.

Cases: inferred buyer with a tipo the flow refuses, asked; inferred buyer under `unmatched: reject`, asked; inferred
tipo, asked; after [Sí], refused as before; printed values, refused as before.

Test: `uv run pytest -q tests/integration/test_pipeline_route.py tests/unit/test_rules_parity.py`

## Step 8: A boleta with no buyer is always asked `[worker]`

Files: `tests/integration/test_pipeline_route.py`.

Already true with the default rules; this pins it. Case: tipo `03`, no buyer, from an issuer with earlier filed invoices: BR-R03 with the personal flows as buttons and no flow set. Do not assert on preselection: phase 9 may add it.

Test: `uv run pytest -q tests/integration/test_pipeline_route.py -k boleta`

## Step 9: Refuse another company's receipt `[inline: new question and its copy]`

Files: `src/invoicebot/pipeline/questions.py`, `src/invoicebot/pipeline/route.py`, `src/invoicebot/pipeline/actions.py`, `src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`,
`tests/integration/test_pipeline_route.py`.

When `tipo_doc_adq` is `6`, the number is not ours, no rule matches and `unmatched` is `ask`: BR-R11, parked in
`CONFIRMING` with [Corregir cliente] (the BR-E09 field ask for `num_doc_adq`) and [Cancelar], and no flow buttons. The
text names the buyer read (`buyer_desc`). A doubtful buyer is asked first (step 7). The sighting still counts for
BR-R06.

Cases: another RUC, BR-R11 with exactly two buttons; corrected to our RUC, routed; a DNI or no buyer, BR-R03 as today;
doubtful buyer, asked, not refused; `unmatched: reject`, BR-R07 as today.

Test: `uv run pytest -q tests/integration/test_pipeline_route.py tests/unit/test_rules_parity.py`

## Step 10: Park an XML that names another buyer `[inline: state machine]`

Files: `src/invoicebot/pipeline/questions.py`, `src/invoicebot/pipeline/edits.py`, `src/invoicebot/pipeline/fetch.py`, `src/invoicebot/pipeline/uploads.py`, `src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`,
`tests/integration/test_pipeline_uploads.py`,
`tests/integration/test_pipeline_fetch.py`.

Compare `invoice_buyer(data)` (`src/invoicebot/extract/ubl.py`) with the invoice's buyer, or with our own identities when it has
none, in `_record_found` (every fetcher, the mailbox included) and `_xml_rejection`. On a mismatch park in
`CONFIRMING` with BR-F30: nothing is filed or mailed, the fetched files are kept, and the text is
`⚠️ El XML está a nombre de {buyer_desc}, no del cliente registrado. No archivo nada. ¿Lo registro igual?` with [Sí]
[Cancelar]. XML only: a PDF has no structured buyer.

`CONFIRMING` is editable: an edit re-routes and fetches again, so an edit of the buyer drops the stored BR-F30
answer (`_drop_stale_answers`), and a second fetch must not add the same file twice.

Cases: other buyer, parked and no deliver job; same buyer, delivered; no XML buyer or a placeholder on a boleta,
delivered; an upload while parked does not deliver past the question.

Test: `uv run pytest -q tests/integration/test_pipeline_uploads.py tests/unit/test_rules_parity.py` `tests/integration/test_pipeline_fetch.py` in the same run.

## Step 11: Answer BR-F30 `[inline: state machine]`

Files: `src/invoicebot/pipeline/actions.py`, `tests/integration/test_pipeline_actions.py`.

[Sí] stores the answer and goes to `DELIVERING` with the kept files: no second fetch, so no portal or captcha run.
Do not reuse `invalid_ok`, which returns to `FETCHING_DOCS`. [Cancelar] cancels. A queued `route` job must not
overwrite the park.

Cases: [Sí] delivers once, a second tap does nothing; [Cancelar], cancelled; a `route` job while parked leaves it.

Test: `uv run pytest -q tests/integration/test_pipeline_actions.py`

## Step 12: Flag a receipt SUNAT still cannot find `[worker]`

Files: `src/invoicebot/pipeline/sunat_recheck.py`, `src/invoicebot/rules/messages_es.py`, `tests/integration/test_pipeline_sunat_recheck.py`.

In `_record`, when `count >= MAX_RECHECKS` and the verdict is BR-V01: flag `conflict` every required field with no
proof (source in `PRINTED_SOURCES`, or already flagged), save the reading, and queue the admin alert
`⚠️ SUNAT sigue sin registrar el comprobante #{id} ({serie}-{numero}). Sin prueba: {fields_desc}. Revísalo.` The state
does not change. On the validez path a missing answer at the third try counts only when the stored code is 0.

Cases: third code 0 with OCR fields, flagged, one alert, no new job, same state; second code 0, nothing; all fields
proven, alert with `ninguno`; cancelled invoice, nothing.

Test: `uv run pytest -q tests/integration/test_pipeline_sunat_recheck.py tests/unit/test_rules_parity.py`

## Step 13: Update the maps `[inline: docs]`

Files: `docs/platform-map.md`, `docs/architecture.md` (only where a flow or state diagram changes): BR-E12, R11, R12,
F30 and the third-code-0 alert.

Test: none; read the diff.
