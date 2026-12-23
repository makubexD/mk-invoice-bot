# Receipt reading, phase 1: keep the cases and measure

Roadmap: `docs/plan-receipt-reading.md`.

Today a delivered photo is deleted and an edit overwrites `invoices.fields_json`, so a better reader cannot be tried
on old receipts. The extract handler keeps a copy of each photo and of its first reading under
`<data_dir>/learning/<invoice id>/`. A script turns the confirmed invoices into the golden-set layout that
`scripts/accuracy_report.py` already scores. No new table, no migration, no new report.

Kept until "forget" or "reset" removes it. PDFs are not kept. Nothing leaves the host, and nothing from a real
receipt enters the repo (R-9.16, D54).

## Step 1: Specify the kept cases `[inline: spec wording]`

Files: `specs/02-requirements.md` (R-2.16), `specs/05-open-questions.md` (D245, owner: keep every receipt),
`specs/03-design.md` (the `learning/` folder), `docs/platform-map.md` (a new sink).

R-2.16: WHEN the extract step reads a photo, THE SYSTEM SHALL keep a copy of it and of that reading, if any, on the
host until the invoice is forgotten or the data reset. A failure to keep them never fails the extraction.

Test: none; read the diff.

## Step 2: The module that keeps a case `[worker]`

Files: `src/invoicebot/pipeline/learning.py` (new), `tests/unit/test_pipeline_learning.py` (new).

`LEARNING_DIRECTORY = "learning"`. `keep_case(data_dir: Path, invoice_id: int, photo: Path, result: Mapping[str,
object] | None) -> None`: copies `photo` to `<data_dir>/learning/<id>/photo<suffix>` and writes `first.json` with
`result` (the helper's reading and QR variant), or no `first.json` when `result` is `None`. A later read of the same
invoice replaces both. Every `OSError` is logged with `error_where` and swallowed; no path or value is logged.

Test cases (`uv run pytest -q tests/unit/test_pipeline_learning.py`):

- a photo and a result: both files exist, the copy has the same bytes, `first.json` round-trips;
- `result=None`: only the photo;
- a second call with another photo and `None`: the new photo, and the old `first.json` is gone;
- a missing source photo: no exception, one warning.

## Step 3: Keep a case when a photo is read `[worker]`

Files: `src/invoicebot/pipeline/extract.py`, `src/invoicebot/app.py`,
`tests/integration/test_pipeline_extract.py`.

`ExtractInputs` gains `data_dir: Path | None = None` (`None` keeps nothing); `_extract_handler` passes
`settings.data_dir`. In `make_extract_handler`, for `kind == "photo"` only, call `keep_case` through
`asyncio.to_thread` after the helper returns, before the failure rules run, and also when the helper times out
(with `None`).

Test cases (`uv run pytest -q tests/integration/test_pipeline_extract.py -k learning`):

- a photo that reads well leaves `photo.jpg` and `first.json`;
- a photo that ends in BR-E01 leaves both too;
- a helper timeout leaves the photo only;
- a PDF leaves nothing.

## Step 4: Forget and reset remove the cases `[worker]`

Files: `src/invoicebot/ops/forget.py`, `src/invoicebot/ops/reset.py`, and their existing test files.

Add `LEARNING_DIRECTORY` to the folders `_plan_files` derives and to `HOST_FOLDERS`. Housekeeping must not prune it.

Test cases:

- forgetting an invoice removes its `learning/<id>` folder and leaves another invoice's;
- a reset empties `learning/`;
- `housekeep` leaves `learning/<id>` of a `DONE` invoice in place.

## Step 5: Export the confirmed cases as a golden set `[worker]`

Files: `scripts/export_learning_set.py` (new), `tests/integration/test_export_learning_set.py` (new).

`export_learning_set.py --data DIR --out DIR`, with the database URL read as the other scripts and the CLI read it.
For each `learning/<id>` whose invoice is confirmed (SUNAT `estado_cp` 1, or state `DONE`), write `<id>.<suffix>` and
`<id>.json` in the `Expected` shape of `extract/accuracy.py`: `fields` from the invoice's final `fields_json`,
`has_qr` true when `first.json` names a QR variant. It refuses an `--out` inside the repo, and prints counts only.

Test cases (`uv run pytest -q tests/integration/test_export_learning_set.py`):

- a SUNAT-confirmed invoice and a `DONE` one are exported; the expected values are the edited ones, not the first;
- an invoice waiting for data, and a folder with no invoice, are skipped;
- an `--out` inside the repo exits non-zero and writes nothing;
- the output holds no field value.

## Step 6: Record the baseline `[inline: private data]`

After deploy. Build the set outside the repo: the exported cases, plus the failed live receipt kept in the host's
reports folder with a hand-written expected file, plus the owner's private samples that are photos. Set `has_qr` by
eye where the receipt prints a QR. Run `uv run python scripts/accuracy_report.py --set <dir> --write <file outside
the repo>` and write the rates and the set size, numbers only, into this plan.

Test: the report runs over every case.
