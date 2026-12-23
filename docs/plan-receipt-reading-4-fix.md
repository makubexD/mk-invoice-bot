# Receipt reading, phase 4 fix: the open review High

Roadmap: `docs/plan-receipt-reading.md`. PR #721 is not merged until this is done and reviewed. "Step 7" and D248 are
from `docs/plan-receipt-reading-4.md`.

## Step 1: Decide in `merge` whether the print disputes the QR `[inline: review High, user-facing flow]`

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
