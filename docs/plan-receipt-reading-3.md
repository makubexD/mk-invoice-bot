# Receipt reading, phase 3: the QR

Phase 3 of `docs/plan-receipt-reading.md`: zxing first on every variant with both binarizers, "located, checksum
failed" reported and never parsed, then the rescue of a bent code (at most 2 s). Done when the failed live case decodes
with a valid checksum and no perturbed copy gives a wrong text. No migration.

Assumptions:

- D217 is unchanged (owner, 2026-12-23: no suffix trust). A rescued URL payload from an unlisted host stays `inferred`,
  so that receipt may still be asked. Filing it with no question is phase 4's done-when, not this one.
- The rescue is a port of the prototype in `../reports/ocr-scripts-1223/qr_mesh.py` and `qr_mesh2.py` (outside the
  repo, read only). It needs no new dependency: numpy solves the spline.
- OpenCV's detector runs only when zxing gave neither a SUNAT payload nor a code that failed its checksum.

## Step 1: Specify the QR reading `[inline: spec wording]`

Files: `specs/02-requirements.md`, `specs/03-design.md`, `specs/05-open-questions.md`.

- D247: the order above, the two binarizers, the failed-code rule, the rescue and its 2 s cap, D217 unchanged.
- R-2.1 still says zxing, WeChat, pyzbar, which the code never did: write zxing then OpenCV, and the new order.
- `03-design.md` section 5: the cascade, the rescue, and the closed sets the helper may report (R-9.16): decoder
  `zxing`, `opencv`, `rescue`; QR status `decoded`, `checksum_failed`, `not_found`.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: zxing first, a failed code is never parsed `[inline: return type change across its callers]`

Files: `src/invoicebot/extract/qr.py`, `src/invoicebot/extract/names.py`, `src/invoicebot/extract/__main__.py`,
`tests/unit/test_extract_qr.py`,
`tests/unit/test_helper.py`, `tests/unit/test_make_golden.py`.

- `test_helper.py`: every fake of `read_invoice_qr` returns a `QrRead` (no hit: `QrRead(None, "not_found", None)`).
  `test_make_golden.py` reads `.hit`. No assertion changes there.
- `names.py`: `QrStatus = Literal["decoded", "checksum_failed", "not_found"]`.
- `read_invoice_qr` returns a frozen `QrRead(hit: QrHit | None, status: QrStatus, corners: np.ndarray | None)`.
  `__main__.py` uses `.hit` and nothing else changes there in this step.
- First pass: zxing on every variant with `LocalAverage` and `GlobalHistogram`, `return_errors=True`. Only a result
  with `valid` true reaches `parse_qr_payload`; the text of any other result is never read.
- A result with `format == BarcodeFormat.QRCode` that is not valid sets `checksum_failed`. `corners` (4 x 2 float32: top left, top right, bottom
  right, bottom left) is kept only from the `original` variant, since other variants use other coordinates.
  When several codes fail on it, the first one's corners are kept.
- A URL payload with no fields is kept as the fallback hit but is not a SUNAT payload: it does not set `decoded` when
  a code failed, and it does not skip the OpenCV pass.
- Second pass, OpenCV over the variants: only when the first gave no SUNAT payload and no failed code.
- As today: a data payload returns at once; a URL payload is kept only when no variant gives data (R-2.8).

Cases (zxing faked at `zxingcpp.read_barcodes` where a real image cannot force the result), docstrings `R-2.1:`:

- clean code: `decoded`, decoder `zxing`, OpenCV not called;
- invalid result whose text is a well-formed SUNAT payload: no hit, `checksum_failed`, corners set from `original`;
- invalid result only on `upscaled_2x`: `checksum_failed`, corners `None`;
- valid result on `GlobalHistogram` only: hit;
- valid non-SUNAT code and nothing failed: OpenCV runs, `not_found`;
- blank image: `not_found`, no hit;
- a failed code on one variant and a valid payload on a later one: `decoded`;
- a URL code with no fields and a failed code: the URL is the hit, `checksum_failed`, corners set;
- the existing URL and two-code cases still pass.

Tests compare the attributes of a `QrRead`, never two values (it holds an array).

Test: `uv run pytest -q tests/unit/test_extract_qr.py tests/unit/test_helper.py tests/unit/test_make_golden.py`

## Step 3: The pipeline accepts the QR status `[worker]`

Files: `src/invoicebot/pipeline/extract.py`, `src/invoicebot/logging.py`, `tests/integration/test_pipeline_extract.py`.

`_HelperResult` gains `qr: QrStatus | None = None`; `_log_outcome` logs it as `qr`; `EXTRA_FIELDS` gains `qr`. The
kept record already stores the whole result (R-2.16). This comes before step 4 because the model refuses unknown keys.

Cases: a helper result with `qr: "checksum_failed"` is logged with it and kept in the record; one without `qr` parses
as today; a value outside the set fails the step as an invalid result does today (R-9.16).

Test: `uv run pytest -q tests/integration/test_pipeline_extract.py`

## Step 4: The helper reports the QR status `[worker]`

Files: `src/invoicebot/extract/__main__.py`, `tests/unit/test_extract_qr.py`.

Every result has `"qr"`: the status of the read, on an unreadable result too (a located code with nothing read is the
case that matters), and `null` when no page was searched (bad input, too many pages, image not decoded). The module
docstring's JSON shape says so. An error after the QR read (deskew, binarize, `preprocess`, OCR) reports the status
already read, for a PDF too; only an error before or during the QR read gives `null`.

Cases: a QR photo gives `decoded`; a photo with a failed code and nothing else readable gives `error: unreadable` with
`checksum_failed`; a blank photo gives `not_found`; too many pages and unreadable bytes give `null`; `deskew` raising `cv2.error` after a failed code gives `unreadable`
with `checksum_failed`; a PDF with no text layer whose `preprocess` raises `cv2.error`, and one whose `read_text`
raises `MemoryError`, after a failed code, both give `unreadable` with `checksum_failed`. The failed-code cases fake `helper.read_invoice_qr`, so step 6 cannot change their result.

Test: `uv run pytest -q tests/unit/test_extract_qr.py`

## Step 5: The bent-code rescue `[worker:high: reasoning: numeric mesh port under the lint limits and a deadline checked inside its loops]`

Files: `src/invoicebot/extract/qr_rescue.py` (new), `tests/unit/test_extract_qr_rescue.py` (new).

`rescue_qr(gray, corners, *, deadline: float, clock: Callable[[], float] = time.monotonic) -> str | None`.

- Port `../reports/ocr-scripts-1223/qr_mesh2.py` (`canonical`, `phase_field`, `unwrap2`, `sample`, `decode_any`, the
  loop of `bent_qr`) and only `align_positions`, `template`, `find` and `tps` from `qr_mesh.py`; not that file's
  `rescue`, `bent_qr` or `locate`.
- Versions 2 to 40 whose module is 3 to 12 px, nearest 12 first. Template score 0.35 or more, at least 6 points.
  Fields per version: the plain spline, then for tiles of 10 and 6 modules the nine (x, y) offsets from 0, -1, 1. Each
  field is sampled at the biases 5, 0, 12, -6, and each sample is decoded by zxing.
- It decodes with `BarcodeFormats((BarcodeFormat.QRCodeModel2,))`: `QRCode` also matches Micro QR, which a bad mesh
  can fake. It returns a text only from a result with `valid` true and `extra["Version"] == str(version)` for the
  version being tried; any other result is skipped and the search goes on.
- It returns `None` once `clock()` passes `deadline`, checked before each version, after its setup, before each phase
  field and before each sampled field, so it overruns by one version's setup at most (about 0.5 s at version 40).
- `numpy.linalg.LinAlgError`, `cv2.error` and `MemoryError` give `None`.
- Restructure into small functions (complexity 10, 6 arguments). No `noqa`. No hard-coded version or host.

Cases, docstrings `R-2.1:`, synthetic codes from `zxingcpp.create_barcode` only:

- a payload large enough for version 7 or more, bent with a fixed, seeded crease and blur so that zxing fails its
  checksum: the rescue returns exactly the payload (search the bend parameters while writing, then fix them);
  build it with `create_barcode(text, BarcodeFormat.QRCode, ec_level="M")`, 250 characters, `to_image(scale=5)`, a
  60 px white border and the crease and blur of `qr_robust.py` with a seeded generator; corners from zxing's failed
  result (`return_errors=True`);
- zxing faked to return a valid result of another version first, then the right one: the right text;
- the same kind of code with noise over half of it: `None`;
- corners over a blank area: `None`;
- a clock already past the deadline: `None`, and zxing is not called;
- a module under 3 px: `None`.

Every case but the deadline one passes `clock=lambda: 0.0, deadline=1.0`.

If no bend can be found that zxing fails and the rescue reads, stop and say so; don't weaken the case.

Test: `uv run pytest -q tests/unit/test_extract_qr_rescue.py`

## Step 6: Use the rescue `[worker]`

Files: `src/invoicebot/extract/qr.py`, `src/invoicebot/extract/names.py`, `tests/unit/test_extract_qr.py`.

When both passes give no hit with fields, the status is `checksum_failed` and there are corners, call `rescue_qr` with
`deadline = time.monotonic() + RESCUE_S` (`2.0`). A text that gives fields is the hit (decoder `rescue`, variant
`original`, status `decoded`). A URL with no fields becomes the hit, with the same decoder, variant and status, only
when there is no hit yet. Anything else leaves the read as it was, and a field-less URL hit already found stays. `QrDecoder` gains `rescue`. The time comes out of the retry budget, which
starts before the QR read; the first OCR read keeps its full `ocr.timeout_s`, and the total stays under
`helper_timeout_s`.

Cases (`rescue_qr` faked): text returned gives a hit with decoder `rescue`; a URL payload from an unlisted host is
still `inferred` after `with_url_trust`; `None` and a non-SUNAT text leave `checksum_failed`; not called when a payload
decoded, when nothing was located, or when corners are `None`; a
field-less URL hit with a failed code calls the rescue, and a rescued payload with fields replaces it; a rescued
field-less URL with no earlier hit is kept; the closed-set test lists the three decoders.

Test: `uv run pytest -q tests/unit/test_extract_qr.py tests/unit/test_extract_qr_rescue.py`

## Step 7: Report and export the QR outcome `[worker]`

Files: `scripts/learning_report.py`, `scripts/export_learning_set.py`, `tests/unit/test_learning_report.py`,
`tests/integration/test_export_learning_set.py`.

- The report looks at the record's `qr` before its `decoder`: `checksum_failed` counts as `located, checksum failed`
  even when a decoder is set (a field-less URL hit), and `not_found` as `not located`; a record without the key (kept
  before this phase) is counted as today. A
  record with `qr: "decoded"` and no decoder counts as `decoded, no fields`.
- The export sets `has_qr` when `qr` is `decoded` or `checksum_failed` too, so those cases are no longer counted to
  check.

Cases: one record for each of the four report lines, `checksum_failed` with decoder `zxing` counting as `located, checksum failed`; an export of a `checksum_failed` record, and of a `decoded` one with no decoder, has `has_qr: true` and no
`check`; an old record without `qr` behaves as today.

Test: `uv run pytest -q tests/unit/test_learning_report.py tests/integration/test_export_learning_set.py`

## Step 8: Measure on the real photos `[inline: private data]`

Scripts stay in the scratchpad. Read only, counts and times only; no value, RUC, host or file name is written down.

- The failed live receipt's photo (the one photo in `../reports/receipts/`), at the helper's `max_px`: status, decoder
  and milliseconds.
- 30 perturbed copies (the recipe in `../reports/ocr-scripts-1223/qr_robust.py`), read by `read_invoice_qr` so the
  2 s cap applies: direct, rescued, failed, wrong
  texts, median and worst time.
- The golden set and the private photo set, with the roadmap's accuracy run: no field rate falls, and `wrong_but_sure`
  does not rise from the 2026-12-23 baseline.

Add them to `specs/spikes/accuracy.md`. If the live photo does not decode, or any copy gives a wrong text, stop and tell
the owner.

Test: the counts add up to 30; the section holds no value, RUC, host or file name.
