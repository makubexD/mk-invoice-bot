# Plan: 9t16 `base-column`

Roadmap: `docs/plan-mvp.md`, row 9t16. Branch: `feat/base-column`.

`invoices.base` (migration 0001, `NUMERIC(12, 2)`) is NULL on every live row: `store/invoices.save_reading` writes
`igv` and `total` but never `base`, although the reading in `fields_json` holds it (found in the 9t15 finish). R-2.6
keeps the whole reading in `fields_json` and the amounts in typed columns, so `base` belongs there too.

Not in this phase: a backfill of old rows (they are live test invoices, removed in the end-of-development cleanup);
the IGV rate check by `fecha_emision` (the owner's option, still a candidate).

## Step 1: save_reading writes the base `[inline: a one-line store fix and its test]`

Files: `src/invoicebot/store/invoices.py`, `tests/integration/test_invoices_store.py`.

- `save_reading` sets `base = %s` with `reading.amount("base")`, between `fecha` and `igv`; the docstring's
  "Amounts" sentence already covers it.
- The test helper `_reading()` gains `"base": Field(value="42.54", source="ocr", confidence=0.9)` (42.54 + 7.36 =
  49.90).
- `test_save_reading_writes_the_typed_columns` selects `base` too and expects `Decimal("42.54")`.
- New `test_save_reading_stores_a_missing_base_as_null`: a reading without `base` leaves the column NULL.

Test: `uv run pytest -q tests/integration/test_invoices_store.py -k save_reading`
