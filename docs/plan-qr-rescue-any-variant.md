# QR rescue from any variant (D252)

Live test, 2026-12-24 (#104, #105, #106, one photo): the QR was `checksum_failed` on the live app. The photo is
1196 x 2560; `extraction.max_image_px: 2000` shrinks it to 934 x 2000 before the QR search. At that size zxing
locates the code and fails its checksum only on `upscaled_2x`, `upscaled_3x` and the rotations, never on
`original`. `qr.py` keeps corners only for a failure on `original`, so `rescue_qr` never ran. (Phase 3 knew this
limit: `test_read_invoice_qr_without_corners_is_not_rescued`.)

Measured in the deployed image on that photo, resized to 1280 to 4000 px (notes outside the repo,
`../reports/ocr-case106-1224.md`):

- The rescue decodes or not depending on which failure's corners it gets; they differ by a pixel or two. A decode
  takes 0.3 to 0.4 s, a miss runs to the 2 s deadline through every version.
- Trying the three likeliest versions on every located position, mapped to the original image, decodes at 1600,
  1800, 2000, 2200, 2400, 2560 and 4000 px within 2 s (at most 9 tries of about 0.12 s). 3000 px needs 18 tries
  and 1280 px is never read. Today only 1600, 1800, 2400 and 2560 decode.

Decision D252 (step 1): a code that fails its checksum on any variant is rescued; its position is mapped to the
original image and the rescue runs there. The rescue takes every position, tries the three likeliest versions on
each one first, then the other versions, inside the same 2 s (D247 unchanged otherwise). No config key, no new
dependency, no migration. The reader's size cap is not changed.

Out of scope, noted for later: searching the QR on the photo before the size cap; the OCR misreading one digit of
the buyer RUC (it read 20612752161).

The worker is off: every step is inline.

**Before step 1:** run this plan's Opus review at high effort (`py-code-reviewer`, with `extract/qr.py`,
`extract/qr_rescue.py`, `extract/image.py`), and commit any fixes as `docs: plan qr rescue any variant edits`.

## Step 1: the decision and the spec `[inline: spec text, worker off]`

Files: `specs/05-open-questions.md`, `specs/03-design.md`, `specs/02-requirements.md`.

- `05-open-questions.md`: add row D252 after D251, with the decision above, the measurement in one sentence and
  "amends D247: the rescue is no longer limited to a failure on the original variant".
- `03-design.md` section 5, the Rescue item: "straighten it from each position the failed code was located at, on
  any variant, mapped to the original image; the three likeliest versions on every position first; at most 2 s".
- `02-requirements.md` R-2.1: after "its bent image is then rescued for at most 2 s (D247)" add "from every
  position it was located at, on any variant (D252)".

Test: `uv run pytest -q tests/unit/test_rules_parity.py` (the specs still parse), then `npx prettier --check` on
the three files.

## Step 2: map a variant's points back to the original `[worker]`

Files: `src/invoicebot/extract/image.py`, `tests/unit/test_extract_image.py`.

- Name the two scale literals of `variants`: `UPSCALE_FACTOR = 2.0`, `BOTTOM_UPSCALE_FACTOR = 3.0`.
- Add `to_original(name: str, points: np.ndarray, shape: tuple[int, int]) -> np.ndarray`: `points` is n x 2
  (x, y) on the variant `name` of an image of `shape` (height, width); return them as float32 on that image.
  `original` and `sharpened`: unchanged. `upscaled_2x`: divided by the factor. `upscaled_3x`: divided by the
  factor, then y plus the first row of `_bottom` (`int(height * (1 - BOTTOM_FRACTION))`; take it from one helper
  both use). `rotated_90`: `(y, height - 1 - x)`. `rotated_180`: `(width - 1 - x, height - 1 - y)`.
  `rotated_270`: `(width - 1 - y, x)`. Any other name: `ValueError` naming it.
- One home for the geometry: the docstring of `variants` says `to_original` is its inverse.

Test cases (`uv run pytest -q tests/unit/test_extract_image.py`), docstrings starting `R-2.1:`:

- parametrized over the seven names `variants` yields: a black 240 x 160 (height x width) image with one white
  8 x 8 block centred at (x 101.5, y 201.5), in the bottom 40 %; the centroid of the pixels over 127 in the
  variant, passed through `to_original`, is within 1.0 px of (101.5, 201.5);
- the result is float32 and n x 2 for n = 4 points;
- `to_original("mirrored", ...)` raises `ValueError` matching `mirrored`.

## Step 3: the rescue takes every position `[worker]`

Files: `src/invoicebot/extract/qr_rescue.py`, `src/invoicebot/extract/qr.py`,
`tests/unit/test_extract_qr_rescue.py`.

- `rescue_qr(gray, quads: Sequence[np.ndarray], *, deadline, clock=time.monotonic) -> str | None`. Each quad is
  4 x 2 float32 on `gray`.
- `LIKELY_VERSIONS: Final = 3`. Order of tries: for every quad, its first `LIKELY_VERSIONS` candidate versions
  (`_candidate_versions(quad)`); then for every quad, its other versions. The deadline is checked before each
  try, as today. The first text wins. No quads: `None`. The `except` stays around the whole search.
- `qr.py` only passes `[read.corners]` in this step, so behavior is unchanged.

Test cases (`uv run pytest -q tests/unit/test_extract_qr_rescue.py tests/unit/test_extract_qr.py`), docstrings
starting `R-2.1:`:

- every existing case passes with `_rescue` sending `[corners]`;
- `[quad on a blank area, the creased code's failed corners]` returns the payload (a first position that reads
  nothing does not stop the search);
- `[]` returns `None`;
- with `_try_version` replaced by a recorder that returns `None` and two quads of the same width: the first six
  calls are quad 0 with its three likeliest versions, then quad 1 with the same three, and every later call has a
  version outside those three;
- the deadline: with a clock already past it, `_try_version` is never called for two quads.

## Step 4: keep the failures of every variant `[worker]`

Files: `src/invoicebot/extract/qr.py`, `tests/unit/test_extract_qr.py`, `tests/unit/test_helper.py`.

- `QrRead.corners` becomes `quads: tuple[np.ndarray, ...]`, each 4 x 2 float32 on the original photo, empty when
  nothing is to be rescued. Update the docstrings (module, `QrRead`, `_Search`).
- `_Search.keep_failure(variant, position, shape)` appends `to_original(variant, _quad(position), shape)` for any
  variant, in the order found, so a failure on `original` comes first. `failed_original`, `failed_elsewhere`,
  `has_failure` and the status rules stay as they are: when a URL was kept, a failure on another variant alone
  still gives `decoded`, and no rescue.
- `_rescued` runs when the status is `checksum_failed` and there are quads, and passes them all with the one
  `RESCUE_S` deadline. The rescued hit stays variant `original`, decoder `rescue`.
- `test_helper.py`: the three `QrRead(..., None)` become `QrRead(..., ())`.

Test cases (`uv run pytest -q tests/unit/test_extract_qr.py tests/unit/test_helper.py
tests/unit/test_extract_qr_rescue.py`), docstrings starting `R-2.1:`:

- `test_read_invoice_qr_without_corners_is_not_rescued` is replaced (D252 reverses it): a failure located only on
  `upscaled_2x` at corners C, rescue faked to return the payload: status `decoded`, decoder `rescue`, variant
  `original`, the rescue called once with one quad equal to C / 2;
- a failure on `original` at C and another on `rotated_180` at C: the rescue gets two quads, C first, then each
  point of C as `(width - 1 - x, height - 1 - y)`;
- a failure only on `upscaled_2x` and the rescue returns `None`: `checksum_failed`, no hit, and `quads` has one
  entry;
- a bare URL read and a failure only on another variant: `decoded` with the URL hit, the rescue not called
  (unchanged rule);
- the existing corner assertions read `quads` (one quad equal to `CORNERS`; `()` when decoded or not found);
- `_fake_rescue` records the list of quads it was given; the time-budget case still holds.

## Check before the PR (private case, nothing committed)

Build the image from the branch and run the helper with the live arguments (`2000 10485760 tesseract spa 4 30
/app/config/parsing_rules.yaml 0.8 0.18,0.105,0.10`) on the kept photo of case 106, with no network. Expected:
`qr: decoded`, `num_doc_adq` 20612262161 and `serie`/`numero` FF02/2830 from `qr`. If it is not decoded, stop and
say so: the fix does not do what this plan claims.

## After merge (host steps; the owner asked for the fix and a clean retest, 2026-12-24)

1. `git log <live tag>..origin/main`: a deploy must add only this plan's PR. Otherwise tell the owner the list first.
2. Deploy. `deliver_without_docs` stays `true` in flow A.
3. Ask the owner to send the same photo again (#104 and #106 are cancelled). Expected: no "No pude leer bien el
   RUC del cliente" question (D248 trusts a QR buyer equal to our RUC), then, if SUNAT confirms it, the
   `PDF pendiente` row. If the question still comes, read the kept record and report which field held it back.
