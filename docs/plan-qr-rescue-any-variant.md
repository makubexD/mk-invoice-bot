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

Plan review, 2026-12-24 (Opus, high), checked with a prototype of this plan on the dev machine (scripts outside
the repo, `../reports/ocr-scripts-1224/`):

- zxing reports a failure once per variant and binarizer, at positions a pixel or two apart: 2 to 17 positions a
  photo, 10 to 15 on the tests' creased codes. Exact copies are rare, so none is dropped.
- "Three likeliest versions on every position first" spends the 2 s before a small code's version is tried: of the
  tests' small creased codes (seeds 0 to 21), the five read today were all lost. In groups of three positions all
  five are read (13 tries at most), and one more.
- 30 perturbed copies of the photo at the 2000 px cap (small turn, scale, brightness, noise, JPEG): 17 rescued
  today, 28 in groups of three, none of the 17 lost, the same text every time. The photo itself decodes in 3 tries
  at 1600 to 2560 px and in 6 at 4000; 3000 px and 1280 px are still not read.

Decision D252 (step 1): a code that fails its checksum on any variant is rescued; its position is mapped to the
original image and the rescue runs there. The rescue takes every position, in the order found, in groups of three:
the typical versions (11 to 13) that fit on each position of the group, then the group's other versions, then the
next group, inside the same 2 s (D247 unchanged otherwise). While a URL was kept, only a failure on the original
variant is rescued, as today. No config key, no new dependency, no migration. The reader's size cap is not changed.

Step 3 rework, 2026-12-24, measured with the branch's code on the dev machine: with "the three nearest versions of
each position first", the tests' small creased code (version 5, where 11 is the only typical version that fits)
was read on try 13, after 1.1 to 1.3 s of the 2 s (0.5 s on `main`): a slower machine would lose it. With only the
versions 11 to 13 in the first pass it is read on try 9, in 0.7 to 0.8 s, and the same six of the small creased codes
(seeds 0 to 21) are read. A code large enough for 11 to 13 gets the same order as before, so the photo's numbers do
not move. `LIKELY_VERSIONS` became `LIKELY_SPREAD = 1`.

Finish review, 2026-12-24 (Opus, high), one High, checked with the branch's code: a version 5 code with larger
modules (7 to 10 px, so 11 to 13 fit) was read on `main` and ran out of the 2 s here or finished just inside it, 0 read of 5, 5 and 4 in one run and 3, 0 and 3 in the re-review (creased, seeds 0 to 21): after the nine typical tries its own version came about tenth among the group's others, tried nearest
12 first. Fix: the group's other versions go smallest first (`_candidate_versions`). All of those are read again, in
about 1.0 s (1.3 to 1.5 s on `main`); the 5 px test code is read on try 7, in about 0.4 s; versions 8, 11 and 15
lose nothing; the photo's 30 copies stay at 28. The numbers are in `specs/spikes/accuracy.md`. Also from the review:
the `to_original` tolerance is 0.5 px (1.0 passed a rotation off by one pixel), R-2.1 names the kept-URL exception,
and the kept-URL case asserts the hit.

Known limit: the first text the rescue reads wins, so a second bent code that is not the invoice's can be read
first.

Out of scope, noted for later: searching the QR on the photo before the size cap; the OCR misreading one digit of
the buyer RUC (it read 20612752161).

The worker is off: every step is inline.

**Before step 1:** run this plan's Opus review at high effort (`py-code-reviewer`, with `extract/qr.py`,
`extract/qr_rescue.py`, `extract/image.py`), and commit any fixes as `docs: plan qr rescue any variant edits`.

## Step 1: the decision and the spec `[inline: spec text, worker off]`

Files: `specs/05-open-questions.md`, `specs/03-design.md`, `specs/02-requirements.md`.

- `05-open-questions.md`: add row D252 after D251, with the decision above, the known limit, the measurement in
  one or two sentences and "amends D247: the rescue is no longer limited to a failure on the original variant".
- `03-design.md` section 5, the Rescue item: "straighten it from each position the failed code was located at, on
  any variant, mapped to the original image; positions in groups of three, the three likeliest versions of a group
  first; at most 2 s". Item 1 of the cascade: the corners are kept from every variant, mapped to the original.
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
  variant, passed through `to_original`, is within 0.5 px of (101.5, 201.5) (first 1.0, see the finish review);
- the result is float32 and n x 2 for n = 4 points;
- `to_original("mirrored", ...)` raises `ValueError` matching `mirrored`.

## Step 3: the rescue takes every position `[worker]`

Files: `src/invoicebot/extract/qr_rescue.py`, `src/invoicebot/extract/qr.py`,
`tests/unit/test_extract_qr_rescue.py`.

- `rescue_qr(gray, quads: Sequence[np.ndarray], *, deadline, clock=time.monotonic) -> str | None`. Each quad is
  4 x 2 float32 on `gray`.
- `LIKELY_SPREAD: Final = 1` and `QUAD_GROUP: Final = 3`. Order of tries, from one generator: the quads are
  taken in groups of `QUAD_GROUP`, in the order given; for each group, every quad's candidate versions
  (`_candidate_versions(quad)`) within `LIKELY_SPREAD` of `TYPICAL_VERSION`, then every quad's other versions; then
  the next group (see "Step 3 rework" above; first written as each quad's first three versions). The
  deadline is checked before each try, as today. The first text wins (a `shortcut:` comment names the known
  limit). No quads: `None`.
- The `except` moves around one try, in a small helper: a quad that raises `cv2.error`, `LinAlgError` or
  `MemoryError` reads nothing and the search goes on.
- `qr.py` only passes `[read.corners]` in this step, so behavior is unchanged.

Test cases (`uv run pytest -q tests/unit/test_extract_qr_rescue.py tests/unit/test_extract_qr.py`), docstrings
starting `R-2.1:`:

- every existing case passes with `_rescue` sending `[corners]`;
- `[quad on a blank area, the creased code's failed corners]` returns the payload (a first position that reads
  nothing does not stop the search);
- `[]` returns `None`;
- with `_try_version` replaced by a recorder that returns `None` and four quads of the same width: the first nine
  calls are quads 0, 1 and 2, each with its three likeliest versions; then quads 0, 1 and 2 with every other
  version; only then quad 3, its three likeliest first (a small code's version is not starved by later positions);
- (rework) two quads 150 px wide, where no version over 8 fits: every version of quad 0, 2 up to 8, then every
  version of quad 1; in the four-quad case a quad's other versions are in rising order;
- `_try_version` raising `cv2.error` for the first quad and returning the payload for the second: the payload;
- the deadline: with a clock already past it, `_try_version` is never called for two quads.

## Step 4: keep the failures of every variant `[worker]`

Files: `src/invoicebot/extract/qr.py`, `tests/unit/test_extract_qr.py`, `tests/unit/test_helper.py`.

- `QrRead.corners` becomes `quads: tuple[np.ndarray, ...]`, each 4 x 2 float32 on the original photo, empty when
  nothing is to be rescued. Update the docstrings (module, `QrRead`, `_Search`).
- `_Search.keep_failure(variant, position, shape)` appends `to_original(variant, _quad(position), shape)` for any
  variant, in the order found, so a failure on `original` comes first (`_search_zxing` passes `gray.shape[:2]`).
  `failed_original`, `failed_elsewhere`, `has_failure` and the status rules stay as they are: when a URL was kept,
  a failure on another variant alone still gives `decoded`, and no rescue.
- `result()` gives the quads of every variant while no URL was kept, and only those of `original` once one was
  (the code that failed elsewhere may be the URL's own).
- `_rescued` runs when the status is `checksum_failed` and there are quads, and passes them all with the one
  `RESCUE_S` deadline. The rescued hit stays variant `original`, decoder `rescue`.
- `test_helper.py`: the three `QrRead(..., None)` become `QrRead(..., ())`; so does `FAILED_READ` in
  `test_extract_qr.py`.

Test cases (`uv run pytest -q tests/unit/test_extract_qr.py tests/unit/test_helper.py
tests/unit/test_extract_qr_rescue.py`), docstrings starting `R-2.1:`:

zxing is asked once per binarizer, so a fake that fails on a variant gives two quads. Where a case counts quads,
its fake fails for `LocalAverage` only. The 800 x 800 canvas has the same shape on `original`, `sharpened` and the
rotations: the `rotated_180` case tells them apart by a mark on the canvas (a grey pixel in one corner).

- `test_read_invoice_qr_without_corners_is_not_rescued` is replaced (D252 reverses it): a failure located only on
  `upscaled_2x` at corners C, rescue faked to return the payload: status `decoded`, decoder `rescue`, variant
  `original`, the rescue called once with one quad equal to C / 2;
- a failure on `original` at C and another on `rotated_180` at C: the rescue gets two quads, C first, then each
  point of C as `(width - 1 - x, height - 1 - y)`;
- `test_read_invoice_qr_failure_off_the_original_has_no_corners` is replaced too: a failure only on `upscaled_2x`
  and the rescue returns `None`: `checksum_failed`, no hit, and `quads` has one entry;
- a bare URL read and a failure only on another variant: `decoded` with the URL hit, the rescue not called
  (unchanged rule);
- a bare URL read, a second code failing on `original` at `OTHER_CORNERS` and on `upscaled_2x`: the rescue gets
  only the quad at `OTHER_CORNERS`;
- `test_read_invoice_qr_failed_checksum_is_never_parsed` (its fake fails on every image): the first quad equals
  `CORNERS`, and every quad is 4 x 2 float32; `quads` is `()` when decoded or not found;
- `_fake_rescue` records the list of quads it was given; the time-budget case still holds.

## Step 5: the measured numbers `[inline: runs on the private photo]`

Files: `specs/spikes/accuracy.md`.

With the branch's code (not the prototype), on the dev machine: the 30 perturbed copies of the photo at the
2000 px cap (seed 7, as in `../reports/ocr-scripts-1224/`), read by `read_invoice_qr`. Add them under "QR rescue"
as a dated paragraph and one table row: direct, rescued, failed, wrong text, median and worst ms, next to the
same run on `main`. Counts and times only, no payload text. If fewer are rescued than on `main`, stop and say so.

Test: `npx prettier --check specs/spikes/accuracy.md`.

## Check before the PR (private case, nothing committed)

Build the image from the branch and run the helper with the live arguments (`2000 10485760 tesseract spa 4 30
/app/config/parsing_rules.yaml 0.8 0.18,0.105,0.10`) on the kept photo of case 106, with no network. Expected:
`qr: decoded`, `num_doc_adq` the owner's own RUC and `serie`/`numero` FF02/2830 from `qr`. If it is not decoded, stop and
say so: the fix does not do what this plan claims.

## After merge (host steps; the owner asked for the fix and a clean retest, 2026-12-24)

1. `git log <live tag>..origin/main`: a deploy must add only this plan's PR. Otherwise tell the owner the list first.
2. Deploy. `deliver_without_docs` stays `true` in flow A.
3. Ask the owner to send the same photo again (#104 and #106 are cancelled). Expected: no "No pude leer bien el
   RUC del cliente" question (D248 trusts a QR buyer equal to our RUC), then, if SUNAT confirms it, the
   `PDF pendiente` row. If the question still comes, read the kept record and report which field held it back.
