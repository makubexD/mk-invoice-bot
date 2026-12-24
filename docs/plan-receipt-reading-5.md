# Receipt reading, phase 5: tilted views

Roadmap: `docs/plan-receipt-reading.md`. Rules: `specs/06-business-rules.md`; the decision is recorded as D249.

## Scope (owner, 2026-12-23)

The roadmap holds phase 5 until the kept set has a real size, and the live host has no kept case. The owner waived
that wait for the tilted views only.

Candidates (every value kept, returned by the helper, counted by the report) still wait. Nothing reads them before
phase 6, they recover nothing on the local set, and a kept case already stores every pass. When they are built,
`serie` and `numero` must stay one pair (D200, D212), and "unsettled" should follow `doubtful_fields` and
`missing_required`.

## What the measurement showed (2026-12-23)

The local set is 9 photos with expected files (`~/receipt-learning-set`), read with the local Tesseract, not the app
image.

- Required fields: 51 of 54 right; with the views turned +2 and -2 degrees, 53 of 54.
- One photo gives both: its `serie` and `numero`. Turned +2 it reads them; -2 reads neither, and neither do -1, -0.5,
  0.5, 1, 1.5, 2.5 or 3.
- On 6 altered copies of that photo (turned, scaled, JPEG 60, brighter) the tilt changed neither field.
- Three photos pay for the two extra reads, about 2 to 4 s each. Right-but-doubtful goes from 13 to 14.

So these are two more cheap samples, not a tilt correction. The kept live set is the real test, and the phase is not
marked done on the local set alone.

## Step 1: Read the photo tilted as the last retries `[worker]`

Files: `src/invoicebot/extract/__main__.py`, `tests/unit/test_helper.py`.

Add `_tilted_candidates(straight)` and yield from it at the end of `_candidates`, after the crop. It yields `straight`
turned by `+TILT_DEGREES` and then `-TILT_DEGREES` (2.0) about its centre, same shape, white outside, psm `None`, each
image as its own deskewed image (as the upscaled ones). Each is built only when asked for. A `cv2.error` or
`MemoryError` skips that one view. Mark it `shortcut:`: measured on one photo, gained nothing on altered copies of it,
and the turn cuts a few pixels at the edges. Name the two views in the module docstring and in the `_candidates`
docstring, where the retry order is listed.

A field only a tilted view reads has no other read to dispute it, so it is as sure as its confidence says: the
step 3 gate on wrong-but-sure is what watches this.

The retries stop as soon as `needs_retry` no longer holds, so a photo settled earlier reads as before. One that
reaches the tilted views can now have a value replaced or flagged `conflict` by them.

Five tests in `test_helper.py` count the reads and run out of fake readings. Give each two more empty reads and keep
its final assertion:

- `test_photo_crop_with_the_same_shape_adds_no_read`
- `test_photo_tied_reads_keep_the_earlier_and_re_read_the_strip_on_its_image`
- `test_photo_better_crop_reading_re_reads_the_strip_on_the_crop`
- `test_photo_field_no_read_has_stays_missing`
- `test_photo_failed_crop_adds_no_read`

New cases:

- A first read that is complete and sure builds no tilted view.
- With every earlier candidate still missing a field, the reads run in this order: plain, upscaled, upscaled block
  mode, binarized crop, plain crop, tilted +2, tilted -2.
- A field only a tilted read gives is filled in the result.
- A tilted read that gives another `total`, surer than the first read's, gives its value flagged `conflict`
  (`merge._flag_disagreements` flags any complete read that differs, so a tilt cannot silently overrule a read).
- A tilted read that gives the same `total` as the first leaves it unflagged.
- A tilted view of a dark image keeps its shape and has white corners.
- `cv2.warpAffine` raising for the first angle still reads the second.
- A budget with less than `MIN_RETRY_S` left after the crop reads no tilted view.

Test: `uv run pytest -q tests/unit/test_helper.py`

## Step 2: Record D249 `[inline: spec wording]`

Files: `specs/05-open-questions.md`, `docs/plan-receipt-reading.md`.

D249: the two tilted views, the thin evidence (one photo, nothing on altered copies), the owner's waiver for them, and
that candidates wait for kept cases. Roadmap: note the waiver where it says phases 5 to 7 wait, and put in row 5 that
the tilted views are built and the candidates wait. Do not tick it.

Test: `grep -rn D249 specs docs/plan-receipt-reading.md`

## Step 3: Measure on the local set `[inline: private data]`

Files: `specs/spikes/accuracy.md`.

Run `scripts/accuracy_report.py` over `~/receipt-learning-set` twice, in throwaway containers of the live app image
with no network: once with the image's own code (`main`), once with this checkout's `src/` mounted read-only and
first on `PYTHONPATH` (mount `scripts/` and `config/` too, the same way in both runs). Check first that
`invoicebot.extract` imports from the mount in the second run. Do not touch the running containers. Pass the padrón, the own RUCs and the DNI at run time and
write them nowhere. Run it without `--write`, which would replace the whole `accuracy.md`; it exits 1 because of the
known wrong-but-sure field. Time each photo both ways from the helper's `ms`, with a throwaway script in the
scratchpad that prints positions and seconds only.

Gate:

- No per-field rate drops.
- The only wrong-but-sure is still that `service_charge`.
- The `serie` and `numero` photo reads both.
- Right-but-doubtful rises by at most 1; name the new field.
- No photo takes more than 4 s longer.

If the gate fails, stop and tell the owner. Add a section to `accuracy.md` by hand with both runs' counts, the fields
still not found and the altered-copy result above.

Test: the section holds counts, times and field names only, no value, RUC or file name.
