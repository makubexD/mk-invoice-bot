# Plan: MVP phase 9t14 · ticket-amounts

Roadmap: `docs/plan-mvp.md`, new row 9t14 (D223). Branch `feat/ticket-amounts`, from `main`. One live run (step 9) on
the owner's own Telegram chat through `scripts/e2e_telegram.py`.

Golden-set diagnosis, 2026-11-29 (11 pairs, per pair, field names only; scratchpad scripts, nothing in the repo):

- `base` is missing on all six `photo-*` pairs (5/11 overall). Their OCR text prints the taxed base as `Sub-Total`,
  `sub-Total`, `Sub total`, `Operaciones gravadas` or `Op... Grayadas`; the one base keyword,
  `\b[OD0]\s?P\s?\.?\s?\.?\s?GRAVADAS?`, matches none of them. The SUNAT QR carries `igv` and `total` but no base.
- `igv` is missing on `live-70-file`: no IGV line was read at all, while `base` and `total` were read right.
- `live-63`, `live-64-tg` and `live-68-tg` print the IGV line as `TGV:`, `live-71-file` as `TOY:`.
- `num_doc_adq` is missing on four live pairs. On `live-71-file` the buyer RUC under `CLIENTE: RK EXPORT PERU S.A.C.`
  is read one digit off (check digit fails), so OCR keeps it as the unchecked buyer hint with the buyer's name. The
  pipeline repairs that through `buyer_match.match_buyer` (D213, D216), but `scripts/accuracy_report.py` never runs it,
  so the report undercounts what the pipeline stores. On `live-63`/`64` the buyer RUC line is cut (`RUCZ 999`): no fix
  here.

Not in this phase: the La Choza QR, the sharp-photo review leftovers (a later uploaded PDF as a file holder, an OCR-only
check before dropping a QR/XML own issuer, a `files.sha256` index, a line-start `Cliente …` slogan), asking for "send as
file", a buyer taken by its name alone when its RUC line is cut.

## Decision (D223, to add in step 1)

**The ticket's amounts complete each other** (ticket-amounts plan, 9t14, 2026-11-29; extends D216). The OCR base
keyword also takes `OPERACIONES GRAVADAS` and the common misreads of `OP. GRAVADAS` (several dots or commas, `V` read as
`Y` or `B`), and the IGV keyword takes `T`/`J` for `I` and `O`/`0` for `G` and `Y` for `V` (`TGV`, `TOY`, `JOY`). A
`SUB TOTAL` line is read as a hint only: it becomes the base when `total`, that base and `igv` agree (the D216 trio check),
and is dropped otherwise, never stored. When exactly one of `base` and `igv` is missing, `total` and the other are read,
no service charge, ICBPER or discount is read, and the derived value passes the IGV rate check, it is filled as
`total − igv` or `total − base`, flagged `inferred`, at the lower confidence of the two it came from and with that one's
source. `total` is never derived. The accuracy report applies the D213/D216 buyer match with the private padrón, as the
pipeline does with the live one.

## Step 1: D223 and roadmap row `[inline: spec text]`

Files: `specs/05-open-questions.md`, `docs/plan-mvp.md`.

- Add D223 (text above) after D222; mark D216 "(extended by D223)".
- Roadmap: row 9t14 `ticket-amounts` (2026-11-29; plan: `docs/plan-mvp-ticket-amounts.md`, D223) after 9t13, scope in
  one line: the base and IGV labels tickets really print, a sub-total that checks becomes the base, a missing base or
  IGV derived from the other two when the rate checks, the accuracy report runs the buyer match.

Test: `grep -n "D223" specs/05-open-questions.md docs/plan-mvp.md` shows both.

## Step 2: the base labels tickets print `[worker:low]`

Files: `config/parsing_rules.yaml`, `tests/unit/test_extract_ocr_parse.py`.

- `amounts.base` becomes `['\b[OD0]\s?P(?:ERACION(?:ES)?)?(?:\s?[.,]){0,3}\s?GRA[VYB]ADA?S?']`: it keeps every match
  today's pattern has (`OP . . GRAVADA` included). Before editing, run the file's tests once and keep every base case
  passing.
- Tests (docstrings `D223:`), built like the file's existing amount tests (synthetic amounts): `Op... Grayadas. S/ 84.75`,
  `Operaciones gravadas. S/:84,75`, `OP. GRAVADA 84.75`, `OP . . GRAVADAS 84.75` and `0P GRABADAS 84.75` each give
  `base` `84.75`; `Operaciones exoneradas S/ 0.00` gives no `base`.

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py tests/unit/test_extract_parsing_rules.py`

## Step 3: the IGV label's misreads `[worker:low]`

Files: `config/parsing_rules.yaml`, `tests/unit/test_extract_ocr_parse.py`.

- `amounts.igv` becomes `['\b[IT1J]\.?\s?[GO0]\.?\s?[VY]\.?(?![A-Z])']`. Before editing, run the file's tests once and
  keep every IGV case passing.
- Tests (docstrings `D223:`): `TGV: S/ 15.25`, `TOY: S/ 15.25`, `JOY: 15.25`, `I.G.V. 15.25`, `IGV (18%): 15.25` each give
  `igv` `15.25`; `TOYOTA 15.25` and `IGVA 15.25` give no `igv`.

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py tests/unit/test_extract_parsing_rules.py`

## Step 4: a sub-total that checks becomes the base `[worker]`

Files: `src/invoicebot/extract/fields.py`, `src/invoicebot/extract/corroborate.py`,
`tests/unit/test_extract_corroborate.py`.

- `fields.py`: `SUB_TOTAL = "sub_total"` next to `CARD_TOTAL`, with a comment like it (a hint the corroboration step
  consumes, never stored, D223), and add it to `AMOUNT_FIELDS`.
- `corroborate.corroborate`: first, when `base` is missing and a `sub_total` hint is present, try the reading with
  `base` set to the hint's field (same value, source, confidence, flag `None`). If `_confirmed_amounts` of that reading
  returns the trio, carry on with it (so the trio is confirmed at full confidence as today); otherwise carry on with the
  original. The `sub_total` hint is popped from the result either way, like `card_total`. Update the docstrings.
- Tests (docstrings `D223:`), built like the file's existing ones, rates `(0.18,)`:
  - total 100.00, igv 15.25, sub_total 84.75, no base → base 84.75, all three at full confidence, no `sub_total`;
  - total 100.00, igv 15.25, sub_total 90.00 → no base, no `sub_total`, total and igv confidences unchanged;
  - base 84.75 read and sub_total 90.00 → base stays 84.75, no `sub_total`;
  - no sub_total → result equal to today's for an unconfirmed reading (the same object when nothing changes).

Test: `uv run pytest -q tests/unit/test_extract_corroborate.py`

## Step 5: read the sub-total line `[worker:low]`

Files: `config/parsing_rules.yaml`, `tests/unit/test_extract_ocr_parse.py`.

- `amounts` gains `sub_total: ['\bSUB\s?[-.]?\s?TOTAL']`, after `discounts` (no trailing `\b`: OCR reads `sub-Totali`).
- Tests (docstrings `D223:`): `Sub-Total: S/ 84.75`, `sub total 84,75`, `sub-Totali S/ 84.75` and `SUBTOTAL 84.75` each
  give a `sub_total`
  of `84.75` and no `base`; `TOTAL 100.00` with a `Sub-Total: 84.75` line gives `total` `100.00` (the total keyword's
  `SUB` lookbehind still holds).

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py tests/unit/test_extract_parsing_rules.py tests/unit/test_helper.py`

## Step 6: a missing base or IGV comes from the other two `[worker]`

Files: `src/invoicebot/extract/corroborate.py`, `tests/unit/test_extract_corroborate.py`.

- After the confirmations, `corroborate` fills one missing trio member (D223): when `total` is positive, exactly one of
  `base` and `igv` is missing, the other is read, `sum_amounts(reading, CHARGE_FIELDS)` and `discounts` are none or
  zero, and `check_igv_rate(base, igv, rates)` holds for the derived pair, set the missing field to `total − igv` or
  `total − base`. Format the value as the reading's other amounts are stored (read how `ocr_parse` and `qr_payload`
  write an amount; two decimals). The field takes `flag="inferred"`, the lower confidence of the two inputs, and the
  source of that input (ties: `total`'s). The derived pair never confirms anything at full confidence. A negative or
  zero derived value fills nothing. Extract a helper; keep each function under the complexity cap.
- Tests (docstrings `D223:`), rates `(0.18, 0.10)`:
  - total 100.00 (qr, 1.0), igv 15.25 (qr, 1.0), no base → base 84.75, `inferred`, qr, 1.0;
  - total 110.00 (ocr, 0.9), base 100.00 (ocr, 0.7), no igv → igv 10.00 at the 10% rate, `inferred`, ocr, 0.7;
  - total 100.00, igv 30.00, no base → nothing filled (rate fails);
  - total 100.00, igv 15.25, service_charge 5.00, no base → nothing filled;
  - total 100.00, igv 15.25, discounts 0.00, no base → base filled;
  - base and igv both missing → nothing filled; all three read → unchanged by this step;
  - step 4's sub-total case still confirms all three at full confidence (adoption runs first).

Test: `uv run pytest -q tests/unit/test_extract_corroborate.py tests/unit/test_helper.py`

## Step 7: the accuracy report runs the buyer match `[worker]`

Files: `scripts/accuracy_report.py`, `tests/unit/test_accuracy_scripts.py`.

- `as_stored(reading, padron, own_rucs, owner_ruc=None)`: after the padrón lookup and before `without_hints`, when
  `padron` and `owner_ruc` are given and the reading has the `UNCHECKED_BUYER_RUC` hint, apply
  `buyer_match.match_buyer(reading, names_by_ruc, owner_ruc, neighbours)` where `names_by_ruc` maps each own RUC found
  in the padrón to its name, and `neighbours` is, when `own_match_distance(reading, owner_ruc)` is not None, the padrón
  names of `neighbour_rucs(hint, distance)` found in the padrón, else `{}` (the pipeline's `_with_buyer_match` and
  `_neighbour_names` in `pipeline/extract.py`, with the private padrón in place of the table). Say in the docstring that
  the private padrón holds few neighbours, so the margin check is looser than live.
- The owner RUC is the first `--own-ruc` given; `build_report` passes it through. Document it in the module docstring
  and `--own-ruc`'s help.
- Tests (docstrings `D223:`), synthetic RUCs from `config/example.yaml` (make a valid one-digit-off pair with
  `neighbour_rucs`): a reading whose unchecked buyer RUC is one digit off the owner's and whose buyer name is the
  padrón's owner name → `num_doc_adq` is the owner's RUC, `inferred`, no hints; the same with no `--own-ruc` → no
  buyer, no hints; a neighbour in the padrón whose name matches as well as the owner's → no buyer.

Test: `uv run pytest -q tests/unit/test_accuracy_scripts.py`

## Step 8: a sum that fails flags its amounts `[inline: judgment, found by the step-9 measurement]`

Files: `src/invoicebot/extract/validate.py`, `tests/unit/test_extract_validate.py`, `specs/05-open-questions.md`.

Found by the first measurement run (2026-11-29): with the IGV keyword widened (step 3), one OCR pass of
`live-70-file` reads an IGV at the configured 10% rate where the ticket's is 10.5%. `total` is flagged because
`base + igv ≠ total`, but the IGV passes its rate check, so it was a wrong-but-sure field. D223 gains: when the totals
check fails, `base` and `igv` read below full confidence are doubtful too, not only `total`.

- `_failed_checks`: when `check_totals` fails, also add `base` and `igv` when present with confidence below
  `FULL_CONFIDENCE` (a QR or confirmed value stays trusted). Keep `doubtful_fields`' order rules. Update the docstring.
- Tests (docstrings `D223:`): totals fail with base and igv from OCR below full confidence → `total`, `base`, `igv`
  doubtful; totals fail with igv at full confidence → `igv` not doubtful; totals agree → no amount doubtful.

Test: `uv run pytest -q tests/unit/test_extract_validate.py tests/unit/test_extract_corroborate.py`

## Step 9: measure, then a live check `[inline: private golden set and live run on the owner's chat]`

Files: `specs/spikes/ticket-amounts.md`.

- Run `uv run python scripts/accuracy_report.py --set ~/.local/share/invoicebot-golden --padron
~/.local/share/invoicebot-golden/padron.yaml --own-ruc <owner RUC> --own-ruc <work RUC>` (the live config's RUCs,
  `~/.local/share/invoicebot/config/config.yaml`; the repo's `config/config.yaml` is stale) at HEAD and at `main`.
  Baseline 2026-11-29 (9t13 HEAD): base 5/11, igv 10/11, num_doc_adq 7/11, right-but-doubtful 16, wrong-but-sure 0.
- Record both runs (rates only, no values) and, per pair, which fields are right, doubtful or missing. Expect base above
  5/11 and wrong-but-sure still 0; a wrong-but-sure field is a stop.
- Live: build and `deploy/deploy-live.sh <tag>` the branch image, send one `photo-*` pair that prints `Sub-Total` with
  `scripts/e2e_telegram.py send`, and check the stored reading has `base` (the way earlier spikes read a stored
  reading). If BR-E04 cancels it as a duplicate, try another `photo-*`. Cancel the test invoice with [Cancelar]. Record
  the reply's rule ids and shape, no values.

Test: the spike has both runs and the live outcome; wrong-but-sure at HEAD is 0.
