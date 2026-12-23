# Receipt reading, phase 1: keep the cases and measure

Roadmap: `docs/plan-receipt-reading.md`.

Today a photo is deleted at delivery and an edit overwrites `invoices.fields_json`, so a better reader cannot be
tried on old receipts and nothing says where reading fails. This phase keeps, under `<data_dir>/learning/<invoice
id>/`, a copy of every photo (made at download, so a helper crash loses nothing) and a record of the reading (each
pass, the QR outcome, timing). One script exports the kept cases: the proven ones in the golden-set layout of
`scripts/accuracy_report.py`, and for every case its final values, who confirmed each field, the questions asked and
how the flow was chosen. A second script turns that into a report with improvement ideas. No new table, no
migration.

The proposal page showed a database table; the record is a file beside the photo instead, so forget and reset remove
both together. Nothing leaves the host (the backup does not hold the data folder), and nothing from a real receipt
enters the repo (R-9.16, D54).

## Step 1: Specify the kept cases `[inline: spec wording]`

Files: `specs/02-requirements.md` (new R-2.16; amend R-9.7 and R-7.2), `specs/05-open-questions.md` (D245; mark D58
amended by it), `specs/03-design.md` (the `learning/` folder), `docs/platform-map.md`.

R-2.16: WHEN a photo is downloaded, THE SYSTEM SHALL keep a copy of it on the host, outside the invoice's temporary
folder, and WHEN the extract step has read it, a record of that reading (each pass, the QR outcome, the time taken,
no name read by OCR), until the invoice is purged (`invoice forget --purge`) or the data is reset. A failure to keep
them never fails the download or the extraction. They are never sent, uploaded or backed up.

R-9.7 and R-7.2 gain "except the copy R-2.16 keeps". D245 records the owner's decisions of 2026-12-23 (not open
questions): keep every photo of every flow and user, the employer's and receipt users' included (amends D58); keep
the telemetry. It notes the size (one photo per receipt, at most the photo byte cap), that a reset empties the
folder so the set is exported first, that a question older than the outbox retention (90 days) is lost unless
exported, and that apiperu was seen to reject a wrong total and a wrong date with code 0, SUNAT's "No existe" (2026-12-23).

Test: none; read the diff.

## Step 2: Record today's baseline `[inline: private data]`

Needs no code and no deploy. On this machine, outside the repo, in `~/receipt-learning-set/` (mode 0700, not under
a synced folder; keep it for the later runs):

1. Put in the failed live receipt and the owner's private samples that are photos, each as `<name>.jpg` or `.png`
   with `<name>.json`. Where the official XML exists, write it with `uv run python scripts/expected_from_xml.py
<xml>` (add `--no-qr` when the paper prints no QR); otherwise by hand in the same shape. `has_qr` means "the
   paper prints a QR", set by eye.
2. Add `padron.yaml` mapping each case's issuer RUC and both own RUCs to their razón social.
3. Check that the `extraction:` and `limits.media:` blocks of the live config equal `config/example.yaml`'s, which
   the report reads. If they differ, stop and say so.
4. Run the report in the app image with no network and only the set mounted, so a hostile photo reaches nothing:
   `time podman run --rm --network none --user 0 -v ~/receipt-learning-set:/set:ro <app image> python
scripts/accuracy_report.py --set /set --own-ruc <owner> --own-ruc <work> --padron /set/padron.yaml`. Exit code 1
   is expected (the set is under the R-2.9 targets). The pair count must equal the number of cases. "The extract helper failed for one pair": find it by running the set in halves, move it aside, count it as unread and note it.
5. On the host, read-only: the `duration_ms` of `step done` log lines with `step=extract` (median, largest), and
   `SELECT payload_json->>'rule_id', count(*) FROM outbox WHERE payload_json->>'rule_id' IN ('BR-D06', 'BR-E01', 'BR-E02', 'BR-E03', 'BR-E08', 'BR-E09', 'BR-R03', 'BR-R04', 'BR-R06', 'BR-R09', 'BR-S10', 'BR-V02', 'BR-V06', 'BR-V01') GROUP BY 1`, `SELECT state, count(*) FROM invoices GROUP BY 1` and `SELECT fetcher, ok,
count(*) FROM fetch_attempts GROUP BY 1, 2`.
6. Add a section "Private set, baseline 2026-12" to `specs/spikes/accuracy.md` by hand: set size, both rates, the
   per-field rates, `wrong_but_sure`, the Revisa line, seconds per case, the host's extract times and the counts of
   item 5. Numbers and field names only. Do not use `--write` without a path: it replaces the file.

Test: the pair count matches, and the new section holds no value, RUC or file name.

## Step 3: Keep a photo `[worker]`

Files: `src/invoicebot/pipeline/learning.py` (new), `tests/unit/test_pipeline_learning.py` (new).

Module docstring: "Keep each receipt photo and its reading, so a better reader can be tried on it (R-2.16)."
`LEARNING_DIRECTORY = "learning"`. `keep_photo(data_dir: Path, invoice_id: int, photo: Path) -> None` copies the
photo to `<data_dir>/learning/<id>/photo.png` when its first bytes are `PNG_SIGNATURE`
(`invoicebot.channels.media_limits`), else `photo.jpg`. Both folders get mode `DIRECTORY_MODE` (`chmod`, as
`pipeline/fetch_key.py` does), the file 0600. A second call overwrites. Any `OSError` logs one warning
`"photo not kept"` with `invoice_id`, `error_type` and `where` (`invoicebot.logging.error_where`), and returns. No
path or file name in the log. Plain function; the caller runs it in a thread.

Test cases (`uv run pytest -q tests/unit/test_pipeline_learning.py`), docstrings starting `R-2.16:`:

- a source named `file` (no suffix) with JPEG bytes: `learning/7/photo.jpg`, same bytes, mode 0600, folder 0700;
- PNG bytes: the copy is `photo.png`;
- a second call with other bytes: one file, the new bytes;
- a missing source: no exception, no file, one WARNING whose message and extras do not contain `str(tmp_path)`.

## Step 4: Keep the photo at download `[worker]`

Files: `src/invoicebot/pipeline/handlers.py`, `tests/integration/test_pipeline_handlers.py`.

In `make_download_handler`'s `handle`, after `source.download(...)` returns and before the `FileRecord` is built,
`if attachment.kind == "photo": await asyncio.to_thread(keep_photo, data_dir, job.invoice_id, media.path)`. Name
R-2.16 in the handler's docstring. No signature change; do not touch `pipeline/extract.py` or `app.py`.

For the PDF case, build the message and handler as `test_oversized_pdf_cancels_the_invoice_and_replies_br_e07` does, with a small body (`_queue_photo` and `_run_download` are photo only).

Test cases (`uv run pytest -q tests/integration/test_pipeline_handlers.py -k kept`), docstrings starting `R-2.16:`,
using the file's `_queue_photo`, `_run_download` and `_png_header`:

- a photo download leaves `tmp_path/learning/<id>/photo.png` with the body's bytes, and the `files` row still
  points under `tmp/`;
- a PDF download under the cap leaves no `learning` folder;
- the oversized-photo setup of `test_oversized_image_cancels_the_invoice_and_replies_br_e07` leaves none;
- with `tmp_path/learning` made a regular file before the run, the download still stores one `files` row and one
  `extract` job.

## Step 5: The helper reports each pass `[worker]`

Files: `src/invoicebot/extract/__main__.py`, `src/invoicebot/pipeline/extract.py`, `tests/unit/test_helper.py`,
`tests/integration/test_pipeline_extract.py`.

For a photo the helper's result gains `"passes"` and `"ms"` (whole read, integer). One entry per OCR read, the first
included, in order: `{"psm": int | null, "size": [width, height], "ms": int, "fields": <reading_to_json(
without_hints(reading))["fields"], or {} when the read gave none>}`. Record the retries by wrapping the
`_CandidateReader` passed to `_retries`; add no argument to `_retries` or `_read_photo`, and no `noqa`. Time the passes and the whole read with `time.perf_counter()`; add no `time.monotonic()` call, since a test feeds it exactly two ticks. Add the two keys in `_read_photo`, not in `_payload` or `_unreadable` (PDFs share them). A photo that ends `unreadable` after OCR keeps its passes; one that cannot be decoded reports `passes: []`.
`_HelperResult` gains `passes: list[dict[str, Any]] = []` and `ms: int | None = None`. PDFs report neither. The
reading the pipeline uses does not change. The values go to stdout only, never to a log.

Test cases (`uv run pytest -q tests/unit/test_helper.py -k passes` and `tests/integration/test_pipeline_extract.py`),
docstrings starting `R-2.16:`, with `test_helper.py`'s `_fake_ocr` for a single read and `_Spy` for retries:

- a complete first read: one pass, its `fields` equal the fields read, `ms` is an integer;
- five empty readings then a full one: six entries with `psm` `[None, None, None, 6, None, None]`;
- a reading with `nombre_emisor` and `nombre_adq` hints: neither name appears anywhere in `passes`;
- a PDF: no `passes`;
- every existing test of both files still passes.

## Step 6: Keep the record of a read `[worker]`

Files: `src/invoicebot/pipeline/learning.py`, `src/invoicebot/pipeline/extract.py`, `src/invoicebot/app.py`,
`tests/integration/test_pipeline_extract.py`.

`keep_reading(data_dir: Path, invoice_id: int, result: Mapping[str, Any]) -> None` writes `record.json` (0600,
folder as in step 3) holding `result` with every name in `HINTS` (`invoicebot.extract.fields`) removed from
`result["reading"]["fields"]`; when `result["reading"]` is `null` (an unreadable photo), write the result as is. Write `record.json` only when it does not exist yet: the first read is kept. `OSError` is logged as in step 3.
`ExtractInputs` gains `data_dir: Path | None = None` (`None` keeps nothing), and `app.py`'s `_extract_handler` passes
`settings.data_dir`. `make_extract_handler` is at the complexity cap: put the photo and `None` checks in a new
module-level coroutine and give the handler one unconditional call to it, after the helper returns and before the
failure rules, passing `result.model_dump()`. A helper crash or timeout leaves the photo with no record, which is
how the report counts it.

`_run_handler` in that test file already has 6 arguments (the lint cap): do not add one. Add a helper `_run_keeping(pool, invoice_id, data_dir)` that calls `make_extract_handler` with `ExtractInputs(..., data_dir=data_dir)`; for the hints case monkeypatch `extract_module.run_extract_helper` as `_run_handler_with_reading` does, with `_reading_with_buyer_hints`.

Test cases (`uv run pytest -q tests/integration/test_pipeline_extract.py -k learning`), docstrings starting
`R-2.16:`:

- a photo that reads well leaves `record.json` with `passes`, `variant`, `decoder` and `ms`;
- a photo that ends in BR-E01 leaves it too;
- a helper result with `reading: null` leaves `record.json` with `passes`, and the invoice ends `EXTRACT_FAILED` as before;
- a second run for the same invoice leaves the first file's bytes;
- hint names in the helper's reading are not in the file;
- a PDF leaves nothing;
- `ruff check src tests` still passes with no new `noqa`.

## Step 7: Forget and reset remove the cases `[worker]`

Files: `src/invoicebot/ops/forget.py`, `src/invoicebot/ops/reset.py`, `tests/integration/test_ops_forget.py`.

Add `data_dir / LEARNING_DIRECTORY / str(target.invoice_id)` to `derived_candidates` in `_plan_files`, and
`LEARNING_DIRECTORY` to `HOST_FOLDERS`. No housekeeping change (it only walks the folders it names) and no new reset
test (the existing ones loop over `HOST_FOLDERS`).

Test cases (`uv run pytest -q tests/integration/test_ops_forget.py tests/integration/test_ops_reset.py`):

- new, `R-2.16:` two seeded invoices, each with `learning/<id>/photo.jpg` written after `_seed`;
  `ForgetRequest(first, False, True, True)` reports `files: removed 6`, the first folder is gone and the second's
  photo stays;
- new, `R-2.16:` apply without purge (`ForgetRequest(id, False, False, True)`) leaves the photo;
- the existing forget tests still say 5 and the reset tests pass unchanged.

## Step 8: Export the cases `[worker]`

Files: `scripts/export_learning_set.py` (new), `tests/integration/test_export_learning_set.py` (new).

`export_learning_set.py --out DIR`. Data folder and database from `Settings()`, pool from `create_pool`
(`invoicebot.store.db`), as `scripts/import_padron.py` does. `main` returns 1 with an `error:` line, before opening
the database, when `DIR` resolves inside the repo or `DATABASE_URL` is unset. `DIR` is made with mode 0700, files 0600. Each all-digit folder of `learning/` holding `photo.jpg` or `photo.png` and having an invoice row is a case;
symlinks are skipped. A case whose photo's SHA-256 matches no `files.sha256` of that invoice is counted `mismatch`
and skipped (ids repeat after a restore).

For every case write `DIR/telemetry/<id>.json`: `record` (`record.json`, or `null`), `fields` (from `load_reading`:
value, source, confidence, flag per name), `typed`, `proven`, `state`, `flow_id`, `rule_id`, `answers` (`flow_data_json->'answers'`, or `{}`), `created_at`, `updated_at`, `fetch` (`[fetcher, ok, reason]` of the invoice's `fetch_attempts` rows, in id order), and `questions`: `[rule_id, created_at]` of the invoice's `outbox` rows whose `payload_json->>'rule_id'` is a question rule, in id order. It is overwritten on each run.

Question rules are the ids in `RULES` (`invoicebot.rules.catalog`) whose `state` is `CONFIRMING`, `CONFIRM_INVALID` or `EXTRACT_FAILED`, plus `BR-E09`. A field's source says who confirmed it last, and SUNAT's confirmation overwrites `user`, so `typed` lists the names in `REQUIRED` whose source is `user`, or whose source is `sunat` and whose value is missing from `record.reading.fields` or differs from it by `same_value` (`invoicebot.extract.merge`); `typed` is `null` when there is no record; when `record.reading` is `null`, every name in `REQUIRED` with source `user` or `sunat` is typed. (An issuer/buyer swap, D199, shows `ruc_emisor` as typed: a known limit.) `proven` lists the proven names.

A field is proven when its source is not in `PRINTED_SOURCES` (`invoicebot.pipeline.questions`) and it has no flag.
When every name in `REQUIRED` is proven and `fecha_emision` parses with `date.fromisoformat`, also write the golden
case `DIR/<id>.jpg|png` and `DIR/<id>.json`: `{"has_qr": <`record.decoder` is not null, or any field has source "qr">, "fields": {proven names in
EXPECTED_FIELDS: value as string}}`. When `<id>.json` exists, write neither it nor the photo, so a hand-set `has_qr` survives and a reused id never pairs a new photo with old values.

Print one line of counts only: exported, already there, unproven, mismatch, `has_qr` to check by eye (false).

Test cases (`uv run pytest -q tests/integration/test_export_learning_set.py`), script loaded as
`tests/unit/test_accuracy_scripts.py` loads one, RUCs from `tests/synthetic_rucs.txt`, docstrings starting
`R-2.16:` or `D127:`. Set `DATABASE_URL` to `db_pool.conninfo` and `DATA_DIR` to `tmp_path` with `monkeypatch`, and call `await asyncio.to_thread(script.main, [...])`, as `tests/integration/test_check_erp_config_stored.py` does (`main` runs its own loop):

- six required from `sunat`, `igv` and `tipo_doc_adq` from `qr`, `base` from `ocr`: exported; `load_expected` reads
  it; `has_qr` true; `fields` holds the six and `igv`, not `base` or `tipo_doc_adq`; photo bytes equal;
- `serie` from `user`, the rest `qr`: exported with the typed value;
- `serie` from `ocr`: telemetry written, no golden case, counted unproven;
- a required field from `qr` flagged `inferred`: unproven;
- every required field from `user`: `has_qr` false, counted to check;
- a folder with no invoice and a folder named `abc`: nothing written;
- a photo whose hash is not in `files`: counted mismatch, nothing written;
- an existing `<id>.json` keeps its bytes;
- telemetry holds `record`, `flow_id`, `answers`, the field sources and a seeded BR-R03 `outbox` row, and not a seeded BR-V01 row;
- `serie` absent from the record and `sunat` in the final reading: `typed` is `["serie"]`;
- every field from `xml` and a decoder in the record: `has_qr` true;
- `--out` inside the repo returns 1 and creates nothing;
- the printed line holds none of the stored values.

## Step 9: The report `[worker]`

Files: `scripts/learning_report.py` (new), `tests/unit/test_learning_report.py` (new).

`learning_report.py --set DIR` reads `DIR/telemetry/*.json` and prints, with counts, field names, rule ids and times
only, never a value:

- cases, and filed with no question (state `DONE`, `questions` empty, `typed` empty, no `manual` row in `fetch`; a `null` `typed` is counted apart);
- questions by rule id; fetch outcomes by fetcher; flow by `flow_id` and by how it was chosen: picked by the sender (`answers.flow`), buyer confirmed (`answers.buyer_ok` is true), else by rule;
- per required field: how often each source gave the final value;
- QR: decoded by variant and decoder, not decoded, no record (crash, timeout or PDF);
- passes, over the `proven` fields only: how often each pass position was the first whose value equals the final one (`same_value`), how often it gave a different value, and median and largest `ms`;
- "Look at": the three fields most often in `typed`, the most asked rule, and every pass position that never gave a
  required field first.

A file that is not valid JSON is counted `unreadable` and skipped.

Test cases (`uv run pytest -q tests/unit/test_learning_report.py`), docstrings starting `R-2.16:`: two synthetic
cases (one silent, one asked with `serie` typed) give the counts above, and one case each for a picked flow, a confirmed buyer and a flow by rule; a `null` record is counted; a broken file is
counted; an empty folder prints zero cases and exits 0; no value from the input appears in the output.

## After phase 1

Deploy, then at any later date, and at least every 80 days: in the app container run the export into a new `/tmp`
folder that already holds a copy of the set's `telemetry/` owned by the container's user (so questions the outbox has since dropped stay), copy its `telemetry/` back over `~/receipt-learning-set/` and each golden file only where it is not there yet
(`cp -n`), then delete the `/tmp` folder. Set `has_qr` by eye on the cases counted to check and run both reports
(the accuracy one as in step 2). That run is each later phase's gate. After an `invoice forget --purge`, delete
`<id>.*` and `telemetry/<id>.json` from the set.
