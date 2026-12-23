# Receipt reading, phase 4: flow from what is already read

Roadmap: `docs/plan-receipt-reading.md`. Done when the rescued live receipt routes with no question and a decoy set
shows no wrong flow.

## What today does (measured 2026-12-23)

The failed live receipt reads its buyer only from the rescued QR: source `qr`, flag `inferred` (the link's host is not
listed), value `owner.ruc`. The text reading gives no buyer. So BR-R04 still asks.

## Decisions (D248)

- **A QR buyer that is exactly ours is trusted** (owner, 2026-12-23): `owner.ruc` or `work.ruc`, whatever the link's
  host. No suffix or host trust is added. Amends D217 and BR-R04 for the buyer value only. It needs an issuer that was
  read and is not one of our RUCs, and never applies to a `conflict`.
- **The owner's DNI is trusted only on a boleta** (default taken without the owner, change it in review; flow C fetches
  nothing, so nothing catches a wrong filing; the loyalty-word list cannot be complete, so a loyalty line with another word, or a misread one, would still file) (`tipo` `03`, not inferred): from a QR, or from OCR when the DNI is
  tied to a buyer label (step 3 says how). Any other DNI is asked, as today. Amends D232.
- **A trusted buyer can be refused without a question** (default taken without the owner, change it in review; the
  phase 2 answer was "no refusal from an inferred buyer"), as one from a listed-host QR is today: BR-R05 (the sender's
  profile lacks the flow) and BR-R08 (a sure `tipo` the flow does not take). A doubtful `tipo` is still asked.

Not built, for the owner to change in review:

- **An OCR RUC below the threshold is still asked.** The parser takes the second valid RUC anywhere as the buyer when
  no line is labelled, and passes that disagree on the buyer are not flagged, so confidence is the only guard.
  Today's silent routing at 0.8 or more has the same gap: record it in `05`.
- **The near-miss name margin stays owner-only** (roadmap: "near-miss with name", which asks today for the employer).
  A rival company outside the fetched neighbours, or a longer name with the same start, would file to the employer's
  flow, which ends in a mail to HR. It needs its own design.
- **The PDF's buyer is not checked.** The roadmap's "document's buyer checked first" is BR-F30, built in phase 2 for
  the XML; a PDF has no structured buyer.
- **Still asked, safely:** a repaired OCR buyer that agrees with an unlisted-host QR; a DNI only a second OCR pass
  read; a DNI from a PDF's text.

Existing tests were checked: the route tests skip `_classify`, `test_flow_dni.py` uses a pipe QR (never `inferred`),
and the DNI parser tests have no buyer label. A test that now fails only because of D248 is a finding: stop and name it.

## Step 1: Write the rules into the specs `[inline: rules and user-facing flow]`

Files: `specs/02-requirements.md`, `specs/03-design.md`, `specs/05-open-questions.md` (D248, and the second-RUC
gap as an open question), `specs/06-business-rules.md` (BR-R04, BR-R10), `docs/platform-map.md` (flow routing).

Record the decisions above. Check: `grep -rn D248 specs docs` finds all five files.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: Trust a QR buyer that is exactly our RUC `[worker]`

Files: `src/invoicebot/extract/parties.py`, `src/invoicebot/pipeline/extract.py`, `tests/unit/test_extract_parties.py`.

`confirm_own_buyer(reading: Reading, own_rucs: frozenset[str]) -> Reading` returns the reading with `num_doc_adq` at
`FULL_CONFIDENCE` and no flag when all hold: its source is `qr`, its flag is `inferred` and its value is in
`own_rucs`; `ruc_emisor` is present and not in `own_rucs`; and the `QR_ISSUER` hint, when present, is not in
`own_rucs`. Any other reading is returned unchanged. No other field changes. `_classify` calls it just before
`with_own_buyer`.

Cases (unit):

| Buyer read                                         | Issuer    | Result                  |
| -------------------------------------------------- | --------- | ----------------------- |
| `qr` `inferred` 0.9, owner RUC                     | other     | no flag, confidence 1.0 |
| `qr` `inferred` 0.9, work RUC                      | other     | no flag, confidence 1.0 |
| `ocr` no flag 0.4, owner RUC                       | other     | unchanged               |
| `ocr` `inferred`, owner RUC                        | other     | unchanged               |
| `ocr` `conflict`, owner RUC                        | other     | unchanged               |
| `qr` `inferred`, a RUC not ours                    | other     | unchanged               |
| `qr` `inferred`, owner RUC                         | work RUC  | unchanged               |
| `qr` `inferred`, owner RUC                         | none read | unchanged               |
| `qr` `inferred`, work RUC, `QR_ISSUER` = owner RUC | other     | unchanged               |
| none read                                          | other     | unchanged               |

Test: `uv run pytest -q tests/unit/test_extract_parties.py`

## Step 3: Mark a DNI that is tied to a buyer label `[worker]`

Files: `src/invoicebot/extract/fields.py`, `src/invoicebot/extract/ocr_parse.py`,
`tests/unit/test_extract_ocr_parse.py`.

New hint `BUYER_DNI_ANCHORED = "num_doc_adq_anchored"`, listed in `HINTS`. A DNI match of the `dni` rules is anchored
when all hold:

1. A line holds a `buyer_label` match at its start that ends in one of `:;.,!|<>-` (`CLIENTE FRECUENTE` does not).
2. The DNI is on that line, or on one of the next `BUYER_LINES` lines and starts its line with `DNI`.
3. No line from the label to the DNI holds `FRECUENTE`, `BONUS`, `PUNTOS`, `TARJETA` or `SOCIO`, ignoring case.
4. The text after the label is not `VARIOS` (a sale to nobody in particular).

The parser takes the first anchored match (before an earlier unanchored one) for `num_doc_adq`, still `inferred`, and
adds the hint with the same value and confidence. With none anchored it behaves as today.

Cases: `CLIENTE: ANA DNI <n>`, hint; `CLIENTE:` then a name line then `DNI <n>`, hint; an unanchored DNI first and an
anchored one later, the anchored value with the hint. No hint, field as today: `CLIENTE FRECUENTE DNI <n>`;
`CLIENTE BONUS` / `TARJETA 123` / `DNI <n>`; `CLIENTE: VARIOS` / `PUNTOS BONUS DNI <n>`; `CLIENTE: VARIOS` /
`TARJETA BONUS` / `DNI <n>`; a mid-line `ATENCION AL CLIENTE:` then `DNI <n>`; `CLIENTE: VARIOS` / `DNI <n>`. `without_hints` drops the hint.

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py`

## Step 4: Trust the owner's DNI on a boleta `[worker]`

Files: `src/invoicebot/extract/parties.py`, `src/invoicebot/pipeline/extract.py`, `src/invoicebot/app.py`,
`tests/unit/test_extract_parties.py`.

`ExtractInputs` gains `owner_dni: str | None = None` (last field), set from `cfg.owner.dni` in `app.py`.
`confirm_own_dni(reading: Reading, owner_dni: str | None) -> Reading` sets `num_doc_adq` to `FULL_CONFIDENCE` with no
flag when all hold: its value equals `owner_dni`; `tipo` is `03` with no flag; and it is source `qr` with flag
`inferred`, or source `ocr` with flag `inferred` and the `BUYER_DNI_ANCHORED` hint equal to it. `_classify` takes
`owner_dni` and calls it beside `confirm_own_buyer`.

Cases: anchored `ocr` on a boleta, confirmed; `qr` `inferred` on a boleta, confirmed; `ocr` without the hint,
unchanged; hint with another value, unchanged; anchored on `tipo` `01`, unchanged; `tipo` `03` `inferred`, unchanged;
`conflict`, unchanged; source `pdf`, unchanged; another DNI, unchanged; `owner_dni` `None`, unchanged.

Test: `uv run pytest -q tests/unit/test_extract_parties.py`

## Step 5: The accuracy report reads as the pipeline does `[worker]`

Files: `scripts/accuracy_report.py`, `tests/unit/test_accuracy_scripts.py`.

`as_stored` calls `confirm_own_buyer` and `confirm_own_dni` just before `with_own_buyer`, as `_classify` does (R-2.9).
It gains `owner_dni: str | None = None`, and `build_report` takes it from a new `--owner-dni` argument, beside `--own-ruc` (the report's config is the example one).

Cases: a `qr` `inferred` own buyer is stored with no flag; an anchored owner DNI on a boleta is stored with no flag;
with no own RUCs and no owner DNI the reading is stored as before.

Test: `uv run pytest -q tests/unit/test_accuracy_scripts.py`

## Step 6: The decoy set, end to end `[worker]`

Files: `tests/integration/test_flow_decoys.py` (new).

One table-driven test from a helper result through extract and route. Setup, all needed or rows pass vacuously:

- Inject the helper result as `tests/integration/test_pipeline_extract.py` does, by monkeypatching
  `run_extract_helper`. `test_flow_dni.py` draws a real QR and can't inject one.
- Load a copy of `config/example.yaml` with `20XXXXXXXXX` and `20YYYYYYYYY` replaced by two numeric RUCs from
  `tests/synthetic_rucs.txt`, so routing rules and owner and work agree. The issuer is a third one, with a padrón row; clear the padrón first, with a fixture like the one in `test_pipeline_extract.py`.
- Pass `owner_dni=cfg.owner.dni`. Totals stay under 50, so BR-D06 does not ask.

| Case (buyer link host unlisted)                                         | Expected                       |
| ----------------------------------------------------------------------- | ------------------------------ |
| `qr` `inferred` owner RUC, no OCR buyer                                 | flow A, no question            |
| `qr` `inferred` work RUC, `tipo` `01`                                   | flow B, no question            |
| `ocr` work RUC at confidence 0.4                                        | asked, BR-R04                  |
| `ocr` repaired (`inferred`) owner RUC                                   | asked, BR-R04                  |
| `qr` `inferred` RUC that is not ours                                    | asked, BR-R04                  |
| `merge()` of an OCR buyer (another RUC) and a QR buyer (owner RUC)      | asked, BR-R04                  |
| `qr` `inferred` owner RUC, `tipo` `07` sure                             | cancelled, BR-R08              |
| `qr` `inferred` owner RUC, issuer not read                              | BR-E01, buyer still `inferred` |
| Anchored owner DNI, `tipo` `03`                                         | flow C, no question            |
| Unanchored owner DNI, `tipo` `03`                                       | asked, BR-R04                  |
| Unanchored owner DNI, `tipo` `01`                                       | asked, BR-R04, not cancelled   |
| `qr` `inferred` work RUC, sent by the `asistente` profile (flow A only) | cancelled, BR-R05              |
| Anchored DNI of another person, `tipo` `03`                             | asked, not filed               |

A case that does not give its expected result is a bug: stop and say so, don't change the expectation.

Test: `uv run pytest -q tests/integration/test_flow_decoys.py`

## Step 7: Measure on the failed live receipt `[inline: private data]`

Scripts stay in the scratchpad; no value, RUC, host or file name is written down. Run the helper on the photo in
`../reports/receipts/` with the live config, apply `_classify` and `_decide`, and add to `specs/spikes/accuracy.md`:
the rule that decided, whether a question was asked, and the buyer's source. If it still asks, stop and tell the owner.

Test: the section says "no question" and holds no value, RUC, host or file name.

## Step 8: Decide in `merge` whether the print disputes the QR `[inline: review High, user-facing flow]`

Files: `src/invoicebot/extract/fields.py`, `src/invoicebot/extract/merge.py`, `src/invoicebot/extract/parties.py`,
`tests/unit/test_extract_parties.py`, `tests/integration/test_flow_decoys.py`, `specs/05-open-questions.md`.

`_contradicted` cannot tell a field both readers agree on from one only OCR read, so a link QR carrying just `total`
(or just `issue_date`), disputed by the print, still gives a trusted buyer. `merge()` compares the `total` and
`fecha_emision` that both readings have, with `same_value`, `inferred` QR fields included: when one differs and none
agrees, it adds a hint (in `HINTS`, so never stored). The hint survives the corroboration passes. `_contradicted`
reads the hint instead of sources and flags, which also covers a PDF (source `pdf`). Keep the earlier conflict cases
asked. Record in D248 that the hint also gates the anchored OCR DNI, on purpose.

Cases, each built with `merge` (links through `parse_qr_payload`): QR `total` only, disputed, date read by OCR, asked;
QR date only, disputed, asked; one agreed and one disputed, trusted; PDF with one agreed and one disputed, trusted;
QR anchor the print lacks, trusted. Then re-run the live receipt (step 7): no question.

Test: `uv run pytest -q tests/unit/test_extract_parties.py tests/integration/test_flow_decoys.py`
