# Receipt reading, phase 5: tilted views and candidates

Roadmap: `docs/plan-receipt-reading.md`. Rules: `specs/06-business-rules.md`; the decision is recorded as D249.

## What the measurement showed (2026-12-23)

The local set is 9 photos with expected files (`~/receipt-learning-set`). The live host has no kept case yet (no photo
has arrived since phase 1 was deployed), and it does not run phase 4. The repo's `extraction` config equals the live
one.

- Required fields: 51 of 54 right. The other 3 are missing, and no OCR pass read them, so candidates alone recover
  nothing.
- One photo misses `serie` and `numero`. Reading it turned 2 degrees recovers both in about 1 s. CLAHE and background
  flattening recover only `numero`.
- One photo misses `fecha_emision`. No view tried recovers it (CLAHE, flattening, sharpening, 3x bands, 2 degrees,
  four page modes).
- `scripts/accuracy_report.py` today: wrong-but-sure 1 (`service_charge`, read by OCR, on one photo),
  right-but-doubtful 13, `pass: no`. It is not a required field and this phase does not fix it.

So this phase adds the two tilted views and returns candidates. The angles come from one photo: the kept live set is
the real test, and the phase is not marked done on the local set alone.

Not in this phase: storing candidates for an invoice (phase 6 is the first to use them), candidates for a PDF (its
text is exact), and CLAHE or flattened views (they add nothing over the tilt here).

## Step 1: Read the photo tilted as the last retries `[worker]`

Files: `src/invoicebot/extract/__main__.py`, `tests/unit/test_helper.py`.

Add `_tilted_candidates(straight)` and yield from it at the end of `_candidates`, after the crop, so a photo that
reads today reads the same. It yields `straight` turned by `+TILT_DEGREES` and then `-TILT_DEGREES` (2.0) about its
centre, same shape, white outside, psm `None`, each image as its own deskewed image (as the upscaled ones). Each is
built only when asked for. A `cv2.error` or `MemoryError` skips that one view. Mark it `shortcut:`, saying the angle
was measured on one photo.

Cases:

- A first read that is complete and sure builds no tilted view.
- With every earlier candidate still missing a field, the reads run in this order: plain, upscaled, upscaled block
  mode, binarized crop, plain crop, tilted +2, tilted -2.
- A field only a tilted read gives is filled in the result.
- A tilted view keeps the input's shape and its corners are white.
- `cv2.warpAffine` raising for the first angle still reads the second.
- A budget with less than `MIN_RETRY_S` left after the crop reads no tilted view.

Test: `uv run pytest -q tests/unit/test_helper.py`

## Step 2: Collect candidates from the reads `[worker]`

Files: `src/invoicebot/extract/candidates.py` (new), `tests/unit/test_extract_candidates.py` (new).

`candidates(reading, reads, threshold) -> dict[str, list[str]]`. `reading` is the final `Reading`; `reads` are the
`Reading`s of each OCR pass and of the QR. A
`REQUIRED` field is unsettled when `reading` lacks it, holds it with a flag, or holds it below `threshold`. For each
unsettled one: the values of `reading` (and its `alternative`) and of every read, distinct by
`merge.same_value`, the reading's value first, then by how many reads gave it, then by highest confidence. At most
`MAX_CANDIDATES = 4` per field, a size limit of this result only; how
phase 6 spends its SUNAT calls across fields is phase 6's own limit. A field with no value anywhere has no key. No other field is
ever returned, so no name or buyer is.

Cases:

- Every required field sure and unflagged gives `{}`.
- A field below the threshold gives the reading's value first, then the other values.
- A flagged field above the threshold is unsettled; its `alternative` is listed.
- A field missing from the reading but in one read (half of a serie and numero pair) is listed.
- `10.5` and `10.50` for `total` are one candidate; two dates that are equal are one.
- Two values: the one more reads gave comes first; a tie goes to the higher confidence.
- Five distinct values give four.
- A doubtful `razon_social` or `num_doc_adq` gives no key.

Test: `uv run pytest -q tests/unit/test_extract_candidates.py`

## Step 3: The helper returns the candidates `[worker]`

Files: `src/invoicebot/extract/__main__.py`, `src/invoicebot/pipeline/extract.py`, `tests/unit/test_helper.py`.

Files also: `tests/integration/test_pipeline_extract.py`.

The photo result gains `"candidates"`, from `candidates(reading, ...)` over the passes (each built with
`reading_from_json` from its fields) and the QR reading when there is one, with `review_threshold`. `_HelperResult` gains
`candidates: dict[str, list[str]] = {}` (the model forbids extra keys, so both change together). The PDF and the
unreadable results carry no key.

Cases:

- A photo read with a doubtful `total` given differently by two passes returns both values under `total`.
- A QR value that disputes the OCR one is among that field's candidates.
- A sure reading returns `"candidates": {}`.
- `_HelperResult` accepts a payload with and without the key.
- Extracting a result with candidates puts no candidate value in any log record (integration).

Test: `uv run pytest -q tests/unit/test_helper.py tests/integration/test_pipeline_extract.py`

## Step 4: Keep the candidates out of the case record `[worker]`

Files: `src/invoicebot/pipeline/learning.py`, `tests/unit/test_pipeline_learning.py`.

`keep_reading` drops `candidates` from the record: they live until the invoice is confirmed or cancelled (owner,
2026-12-23), and the record outlives that. Its `passes` already hold each pass's values.

Cases: a result with candidates writes a record without the key; `passes` and `reading` are written as before.

Test: `uv run pytest -q tests/unit/test_pipeline_learning.py`

## Step 5: Report how often the right value is a candidate `[worker]`

Files: `scripts/accuracy_report.py`, `tests/unit/test_accuracy_scripts.py`.

The report prints and `--write` stores two more lines: `candidates: N/M required fields` (the expected value is the
reading's value or among its candidates, by `same_value`) and `slowest read: S s` (the helper's `ms`). `pass:` does
not change. No value, RUC or file name is printed.

Cases: a right value counts; a wrong value with the right one among the candidates counts; neither does not; a pair
with no reading counts its required fields as not found; the slowest of two reads is printed.

Test: `uv run pytest -q tests/unit/test_accuracy_scripts.py`

## Step 6: Record D249 `[inline: spec wording]`

Files: `specs/05-open-questions.md`, `specs/03-design.md`.

D249: the two tilted views, what `candidates` holds, that nothing stores or logs it yet, and the known limit that the
angle comes from one photo. Design 03: the helper result's `candidates` key.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 7: Measure on the local set `[inline: private data]`

Files: `specs/spikes/accuracy.md`, `docs/plan-receipt-reading.md`.

Run the report over `~/receipt-learning-set` with its padrón and the live own RUCs and DNI, passed at run time and
written nowhere. Gate: no per-field rate drops, the only wrong-but-sure is still that `service_charge`, the `serie` and `numero` photo reads in
full, and the slowest read is under the OCR timeout. If the gate fails, stop and tell the owner. Add a section with
the counts, naming the fields still not found. Put in the roadmap row that the phase is built and waits for the kept
live set; do not tick it.

Test: the section holds counts and field names only, no value, RUC or file name.
