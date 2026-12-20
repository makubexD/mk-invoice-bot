# Plan: statement zip, review leftovers of PR #617 (R-G55)

The media memory use and the 20-entry cap stay as they are.

## Step 1: accept the other zip mime types `[worker]`

Files: `src/invoicebot/channels/media_limits.py`, `tests/unit/test_media_limits.py`.

`is_zip_document` also returns `True` for `application/x-zip` and `multipart/x-zip`. Extend the existing
parametrized R-G55 test with both mimes, each with result `True`.

Test: `uv run pytest -q tests/unit/test_media_limits.py`

## Step 2: name a too large PDF and a PDF that failed `[worker]`

Files: `src/invoicebot/kernel/zip_files.py`, `src/invoicebot/modules/bank/intake.py`,
`src/invoicebot/modules/bank/texts_es.py`, `tests/unit/test_kernel_zip_files.py`.

- `Entry` gets `too_big: bool = False`: `True` only for a `.pdf` member over the cap (by its declared size or by
  what is read); `data` stays `None`.
- New texts after `BA-054`, verbatim: `BA-055` "No pude archivar: {names}. Envíalos de nuevo en un momento." and `BA-056` "Sin cambios, pesan
  demasiado: {names}."
- `_Left` gets `TOO_BIG` and `FAILED`. A `too_big` entry is `TOO_BIG` (BA-056), not `NOT_STATEMENT`.
- In `_answer_zip`, `StorageUnavailable`, `TimeoutError` and `RuntimeError` from one `_take_pdf` mark that name
  `FAILED` (BA-055) and the loop goes on. Each such failure logs the error type only, no file name. Any other
  exception still ends the zip.
- Summary order: BA-050, BA-051, BA-056, BA-055.
- `_answer_zip` returns the first such exception. `_read_and_file` raises it after its K-001 `try`, so the
  admins are still told (K-033) and the person gets no K-001 on top of BA-055. Remove the `shortcut:` comment.

Test: `uv run pytest -q tests/unit/test_kernel_zip_files.py` (a PDF over the cap has `too_big` True, a `.txt`
and a PDF within the cap have it False).

## Step 3: end-to-end tests and spec `[worker]`

Files: `tests/integration/test_bank_intake.py`, `specs/erp/mvp4a/spec.md`.

Tests (R-G55), next to the existing zip tests:

1. A statement and a second statement whose Drive upload raises `StorageUnavailable`, listed first: the good one
   is filed, BA-055 names the failed one, no K-001 reply, and the after-commit job fails (admins told).
2. A PDF over the pdf cap beside a good one: the good one is filed, BA-056 names the big one, no BA-050.
3. A zip over the compression ratio: BA-054, nothing filed.
4. A zip with an encrypted member: BA-052, nothing filed.
5. Only one month pending, a zip whose first PDF files it (BA-011, focus closes) and then a non-statement PDF:
   BA-050 is still sent; a second case with another statement as second PDF files both.

Spec: in R-G55 add that a PDF over the size limit is named as too large, and that a PDF whose filing fails is
named while the others go on. Add rows BA-055 and BA-056 to the texts table.

Test: `uv run pytest -q tests/integration/test_bank_intake.py -k zip`
