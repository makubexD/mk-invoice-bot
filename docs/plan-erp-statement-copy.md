# A second PDF of a filed month (question 82, option B)

Owner approved B on 2026-12-20. A different PDF whose lines are about to be written is saved next to the month's
file, as `<name> (2).pdf`, so the book's numbers come from a file that can be opened (R-G55).

## Step 1: spec, text and question `[inline: user-facing copy]`

- Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/bank/texts_es.py`, `docs/owner-questions.md`.
- R-G55, E-D749 and BA-044; R-G33, R-G42 and R-G51 point to them. Question 82 marked decided and built.
- Test: `uv run pytest -q tests/unit/test_bank_texts.py` (or the module's text tests).

## Step 2: save the copy `[worker]`

- Files: `src/invoicebot/modules/bank/intake.py`, `tests/integration/test_bank_intake.py`.
- Only when this PDF's lines are about to be written: `drive.read` is `lines.Read`, and either the month has no row
  but has a file in Drive, or it has a row whose lines were never read (`store.lines_read` is false).
- "Same PDF" is the same extracted text (the saved bytes differ on every save of an encrypted PDF).
- Candidates: the month's file (`parse_file_name`) and its existing `(n)` names. Read each with `read_file`, open it
  with the unlocker; locked, unreadable or too large counts as different. Any candidate with equal text: no upload.
- Else upload as `statement_file_name(...)` with ` (n)`, the first `n >= 2` no file in the folder has.
- Row present: the row keeps its file; the answer is BA-044 (`name`, `copy`, `count`) instead of BA-023; audit
  `statement_copy_saved`. All Drive calls come before `source.context`.
- No row: the row records the copy, the normal BA-002/BA-011 names it.
- Tests (each with its result):
  1. Row without lines, different PDF: `(2)` uploaded, lines saved, BA-044, row still names the first file.
  2. Same plain PDF again, lines unread: no upload, BA-023.
  3. Same locked PDF again, lines unread: no upload, BA-023.
  4. Different PDF, lines already read: no upload, BA-008.
  5. Different PDF whose lines do not add up: no upload, BA-027.
  6. `(2)` taken by another content: the copy is `(3)`.
  7. File in Drive without row, different PDF: `(2)` uploaded and recorded in the row.
  8. `parse_file_name` gives `None` for a `(2)` name.
- Test: `uv run pytest -q tests/integration/test_bank_intake.py`.
