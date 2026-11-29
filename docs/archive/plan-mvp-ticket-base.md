# Plan: MVP phase 9t15 · ticket-base

Roadmap: `docs/plan-mvp.md`, new row 9t15 (D224). Branch `feat/ticket-base`, from `main`. One live run (step 8) on the
owner's own Telegram chat through `scripts/e2e_telegram.py`.

Golden-set diagnosis, 2026-11-29 (the five pairs still without `base` after 9t14; scratchpad scripts, nothing in the
repo, field names and label shapes only):

- All five are restaurant tickets with a recargo al consumo (service charge, 3% to 10%) between the IGV and the total.
  `photo-1`, `photo-2`, `photo-5` and `photo-6` print it as `RC: S/ …`, `RC; S/ …` or `RC (4.0%): S/ …`; `photo-4` as
  `R.Cons DL25988 10.00% S/ : …` (the decree number). The one service-charge keyword is `RECARGO`, so none is read.
- Without the charge, `sub-Total + IGV ≠ total`: the sub-total hint is dropped (D223) and the derivation is blocked or
  off the rate. On `photo-2`, the first pass reads sub-total, IGV, RC and total; they add up once RC is a charge.
- `base` is not a required field, so the D198 retries stop as soon as the required fields are sure. On `photo-1` the RC
  amount is read only on the upscaled pass; on `photo-4` `Op. Gravadas` and the `R.Cons` amount only on the
  upscaled block-mode pass. `best_of_reads` already takes each amount and the `sub_total` hint from its best pass.
- Live #74 showed `⚠️ Revisa: discounts 0.00`: `FIELD_DESC` (`rules/messages_es.py`) has no Spanish name for `base`,
  `discounts`, `service_charge` or `icbper`, so the raw key is shown.
- 9t14 review leftovers: the IGV keyword also matches `10V` (`PILA 10V 2.50`), and `corroborate` run twice confirms a
  derived amount.
- The QR-rate jump in `specs/spikes/ticket-amounts.md` (54.5% at `main`, 81.8% at HEAD) is the buyer match: `qr_rate`
  counts QR pairs with every field right, and three more became fully right. The spike's sentence says otherwise.

Not in this phase: the La Choza QR, padrón-assisted RUC repair, asking for "send as file", a buyer taken by its name
alone, the sharp-photo review leftovers.

## Decision (D224, to add in step 1)

**A ticket's service charge is read, and the photo is read until its amounts are whole** (ticket-base plan, 9t15,
2026-11-29; extends D223). The service-charge keyword also takes `RC` and `R.CONS` (with an optional `DL 25988`), the
labels restaurants print for the recargo al consumo. The base or IGV derived from the other two (D223) also works when a
service charge, ICBPER or discount is read: `base = total − igv − charges + discounts` (and so for `igv`), at the lowest
confidence of the fields it came from, still fitting a rate to the cent. The D198 retries also run, within the same budget, while the amounts are half read: one of `base` and `igv` is there and the other still missing once the passes so far are corroborated. A ticket with neither keeps today's retries. The IGV keyword no longer takes
`0` for `G`, so `10V` is not an IGV line (amends D223). Every amount field has a Spanish name in the replies.

## Step 1: D224, roadmap row, spike correction `[inline: spec text]`

Files: `specs/05-open-questions.md`, `docs/plan-mvp.md`, `specs/spikes/ticket-amounts.md`.

- Add D224 (text above) after D223; mark D223 "(extended by D224)".
- Roadmap: row 9t15 `ticket-base` (2026-11-29; plan: `docs/plan-mvp-ticket-base.md`, D224) after 9t14, scope in one
  line: the recargo al consumo read as a charge, amounts derived through charges, retries until base and IGV are read,
  Spanish names for every amount, `10V` is not IGV.
- In the ticket-amounts spike, replace "this branch did not touch QR decoding" with the cause: `qr_rate` counts QR
  pairs with every field right, and the buyer match made three more of them right.

Test: `grep -n "D224" specs/05-open-questions.md docs/plan-mvp.md` shows both.

## Step 2: the recargo al consumo labels `[worker:low]`

Files: `config/parsing_rules.yaml`, `tests/unit/test_extract_ocr_parse.py`.

- `amounts.service_charge` becomes `['RECARGO', '\bRC\b', '\bR\.?\s?CONS(?:UMO)?\b(?:\s?D\.?\s?L\.?\s?\d{5})?']`.
  Before editing, run the file's tests once and keep every case passing.
- Tests (docstrings `D224:`), built like `RECARGO AL CONSUMO 5.00` (line 257), with synthetic amounts: `RC: S/ 2.03`,
  `RC; S/ 1.24`, `RC (4.0%): S/ 1.01` and `R.Cons DL25988 10.00% S/ : 2.80` each give `service_charge` with that
  amount; `ARC 2.03`, `RCP 2.03` and `PRC: 2.03` give no `service_charge`.

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py tests/unit/test_extract_parsing_rules.py`

## Step 3: the derivation counts charges and discounts `[worker]`

Files: `src/invoicebot/extract/corroborate.py`, `tests/unit/test_extract_corroborate.py`.

- `_derived_trio_member`: drop the early return on a read charge or discount. With `charges = sum_amounts(reading,
CHARGE_FIELDS) or 0` and `discounts = reading.amount("discounts") or 0`, the derived `base` is `total − igv − charges +
discounts` and the derived `igv` is `total − base − charges + discounts`; the rate check (`DERIVED_TOLERANCE`) and
  `derived <= 0` stay. The confidence and source come from the weakest of `total`, the known member and every charge or
  discount field read with a non-zero amount (a zero line, as today, changes nothing). Update the docstrings of
  `corroborate` and `_derived_trio_member`.
- Tests (docstrings `D224:`), rates `DERIVE_RATES`:
  - total 30.90 (qr 1.0), igv 4.56 (qr 1.0), service_charge 1.01 (ocr 0.7) → base `25.33`, `inferred`, ocr, 0.7;
  - total 35.90 (ocr 0.9), base 28.05 (ocr 0.8), service_charge 2.80 (ocr 0.6) → igv `5.05`, `inferred`, ocr, 0.6;
  - total 95.00, igv 15.25, discounts 5.00 (all qr 1.0) → base `84.75`, `inferred`, qr, 1.0;
  - total 100.00, igv 15.25, discounts 10.00 (all qr 1.0) → base 94.75 is off every rate (17.06 at 18%) → same reading;
  - the existing `test_charge_blocks_the_derivation` (service_charge 5.00 on total 100.00, igv 15.25) now derives base
    `79.75`, which fails the rate (15.25 vs 14.355) → same reading: keep the test, rename it
    `test_charge_that_breaks_the_rate_fills_nothing` and update its docstring to `D223, D224:`.

Test: `uv run pytest -q tests/unit/test_extract_corroborate.py`

## Step 4: retry while base or IGV is missing `[worker]`

Files: `src/invoicebot/extract/__main__.py`, `tests/unit/test_helper.py`.

- `_needs_retry` also returns `True` when the corroborated `judged` reading has exactly one of `base` and `igv` (a
  derived one counting as present, so a derivable pair is whole). With neither, nothing changes: 15 existing tests
  hold only the required fields and keep their meaning. Name the pair in a module constant (`RETRY_AMOUNTS = ("base", "igv")`) with a one-line comment
  citing D224. `_missing_count` and `_doubtful_count` do not change. Update `_needs_retry`'s docstring.
- Tests (docstrings `D224:`), next to the existing `_needs_retry` tests in `test_helper.py`, built the same way:
  - every required field sure, total and igv read, no base, total minus igv off every rate → `True`;
  - the same with base read and the trio agreeing → `False`;
  - every required field sure, no base and no igv → `False`;
  - every required field sure, QR total and igv that derive a base at a rate → `False`.

Test: `uv run pytest -q tests/unit/test_helper.py`

## Step 5: Spanish names for every amount `[worker:low]`

Files: `src/invoicebot/rules/messages_es.py`, `tests/unit/test_messages_es.py`.

- `FIELD_DESC` gets `"base": "base imponible"`, `"service_charge": "recargo al consumo"`, `"icbper": "ICBPER"`,
  `"discounts": "descuentos"`.
- Test (docstring `D224:`): every name in `REQUIRED`, `AMOUNT_TRIO`, `CHARGE_FIELDS`, `"discounts"`, `"tipo_doc_adq"`
  and `"num_doc_adq"` has a `FIELD_DESC` entry; `fields_values_desc([("discounts", "0.00")])` is `descuentos 0.00`.

Test: `uv run pytest -q tests/unit/test_messages_es.py tests/unit/test_summary.py`

## Step 6: `10V` is not an IGV line `[worker:low]`

Files: `config/parsing_rules.yaml`, `tests/unit/test_extract_ocr_parse.py`.

- `amounts.igv` becomes `['\b[IT1J]\.?\s?[GO]\.?\s?[VY]\.?(?![A-Z])']` (no `0` for `G`). Before editing, run the
  file's tests once; every IGV case must still pass (`TGV`, `TOY`, `JOY`, `I.G.V.`, `IGV (18%)`).
- Test (docstring `D224:`): `PILA 10V 2.50` and `CARGADOR 1 0V 2.50` give no `igv`.

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py tests/unit/test_extract_parsing_rules.py`

## Step 7: a derived amount confirms nothing `[worker:low]`

Done, then reverted in review: an `inferred` member also marks every field of an untrusted QR (`with_url_trust`), so the
check stopped OCR base and IGV from confirming against such a QR total. `corroborate` runs once per reading; that is a
`shortcut:` note in its docstring, and `test_untrusted_qr_total_still_confirms_the_ocr_amounts` pins the QR case.

Test: `uv run pytest -q tests/unit/test_extract_corroborate.py`

## Step 8: measure, then a live check `[inline: private golden set and live run on the owner's chat]`

Files: `specs/spikes/ticket-base.md`.

- Run `uv run python scripts/accuracy_report.py --set ~/.local/share/invoicebot-golden --padron
~/.local/share/invoicebot-golden/padron.yaml --own-ruc <owner RUC> --own-ruc <work RUC>` (the live config's RUCs) at
  HEAD and at `main`, each under `/usr/bin/time -f %e` for the wall time. Baseline 2026-11-29 (9t14 HEAD): base 6/11,
  igv 10/11, right-but-doubtful 18, wrong-but-sure 0.
- Record both runs (rates and seconds only, no values) and, per pair, which fields are right, doubtful or missing.
  Expect base above 6/11 and wrong-but-sure still 0; a wrong-but-sure field is a stop. Name the wall-time change.
- Live: build and `deploy/deploy-live.sh <tag>` the branch image, send `photo-2.jpg` with `scripts/e2e_telegram.py send
--as-file`, and check the stored reading has `base` and `service_charge`. If BR-E04 cancels it as a duplicate, try
  `photo-5`. Cancel the test invoice with [✖️ Anular]. Record the reply's shape and the Revisa names, no values.

Test: the spike has both runs and the live outcome; wrong-but-sure at HEAD is 0.
