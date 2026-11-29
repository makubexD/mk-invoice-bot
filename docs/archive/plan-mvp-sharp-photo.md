# Plan: MVP phase 9t13 · sharp-photo

Roadmap: `docs/plan-mvp.md`, new row 9t13 (D222). Branch `feat/sharp-photo`, from `main`. One live run (step 9) on the
owner's own Telegram chat through `scripts/e2e_telegram.py`.

Owner live run, 2026-11-29, La Choza Náutica ticket sent four ways (live #68–#71):

- #68, Telegram photo (re-compressed): número misread, flagged for review. Fine.
- #69, the same compressed bytes sent as a file: read as a new invoice. #68's número had been corrected, so the natural
  key differed and BR-E04 missed an identical file.
- #70, the camera original sent as a file (4000×1868): the issuer RUC failed its check digit in every OCR pass and the
  buyer label read `CLIENTE <`, so `ocr_parse._add_rucs` put the owner's own RUC (the buyer) in `ruc_emisor`. The
  issuer-name hint was the three lines above it, ending with the buyer's name line, so `padron.with_padron` confirmed
  the owner's RUC at confidence 1.0. `parties.with_own_buyer` did not help: it swaps only when a buyer was also read.
  The first wrong-but-sure field seen live.
- #71, another camera original: all nine fields right, BR-E04 cancelled it as #68's duplicate.

The golden set could not see #70's error: `scripts/accuracy_report.py` applies the padrón but not the own-buyer step,
and the private padrón file has no row for the owner. #68, #70 and #71 are now in the private golden set (11 pairs).

Not in this phase: the La Choza QR (not even located at full size), IGV read as `TOY`/`JOY`, a padrón-assisted repair of
a one-digit RUC misread, and asking for "send as file". Each is a candidate once this phase's measurement is in.

## Decision (D222, to add in step 1)

**A read issuer RUC that is one of the profile's own RUCs is never the issuer, and an identical file is a duplicate**
(sharp-photo plan, 9t13, owner 2026-11-29; amends D199, D216 and BR-E04). When the read `ruc_emisor` is one of the
profile's own RUCs and no buyer was read, it is moved to the buyer (`num_doc_adq`, document type `6`, flagged
`inferred`) and the issuer stays unread, so BR-E01 asks for it. The OCR issuer-name hint never includes a buyer-label
line or anything above one. The buyer label tolerates OCR noise for its separator, and `CLIENTE` or `ADQUIRIENTE` at the
start of a line is a buyer label with any separator or none. BR-E04 also cancels an invoice whose photo or PDF has the
same SHA-256 as a file of another invoice in the same profile that is not failed or cancelled. The accuracy report
applies the own-buyer step like the pipeline, and a wrong-but-sure field fails its run.

## Step 1: D222, spec rows and roadmap row `[inline: spec text]`

Files: `specs/05-open-questions.md`, `specs/06-business-rules.md`, `docs/plan-mvp.md`.

- Add D222 (text above) after D221; mark D199, D216 "(amended by D222)".
- BR-E04's condition gains: "or the invoice's photo or PDF has the same SHA-256 as a file of another invoice in the
  same profile that isn't failed or cancelled (D222)".
- Roadmap: row 9t13 `sharp-photo` (owner 2026-11-29; plan: `docs/plan-mvp-sharp-photo.md`, D222) after 9t12, with a
  one-line scope.

Test: `grep -n "D222" specs/05-open-questions.md specs/06-business-rules.md docs/plan-mvp.md` shows all three.

## Step 2: an own RUC read as the issuer becomes the buyer `[worker]`

Files: `src/invoicebot/extract/parties.py`, `tests/unit/test_extract_parties.py`.

- `with_own_buyer(reading, own_rucs)`: keep today's swap. New case before it: when `ruc_emisor` is in `own_rucs` and
  `num_doc_adq` is None, return a reading where `num_doc_adq` is the old `ruc_emisor` field with `flag="inferred"`,
  `tipo_doc_adq` is `Field("6", "inferred"-flagged, same source and confidence as that RUC field)` (read how other
  inferred fields are built in `extract/fields.py` and copy that shape), and `ruc_emisor` and the OCR issuer-name hint
  (`ISSUER_NAME` from `extract/fields.py`, the key `with_padron` reads) are removed. Update the docstring (D199, D222).
- Tests (docstrings `D222:` or `D199:`), synthetic RUCs from `config/example.yaml`:
  - issuer own, no buyer → `ruc_emisor` absent, `num_doc_adq` is the own RUC flagged `inferred`, `tipo_doc_adq` `6`,
    no issuer-name hint;
  - issuer own, buyer foreign → swapped, as today;
  - issuer foreign, no buyer → unchanged (same object or equal);
  - issuer and buyer both own → unchanged.

Test: `uv run pytest -q tests/unit/test_extract_parties.py`

## Step 3: the pipeline asks for the issuer instead of confirming our RUC `[worker]`

Files: `tests/integration/test_pipeline_extract.py`.

Next to the existing `_classify` / own-buyer tests (read how they build a reading and the profile's own RUCs), add
(docstring `D222:`): a reading whose `ruc_emisor` is the profile's own RUC, no `num_doc_adq`, and an issuer-name hint
naming the owner's padrón name → the invoice is not routed with that issuer: `ruc_emisor` is missing from the stored
reading, the owner's RUC is the buyer, and the outcome is BR-E01 (`EXTRACT_FAILED`, asks for the issuer), with no
`ruc_emisor` confidence of 1.0 anywhere. If the file's harness cannot reach `_classify`, test through the public entry
it already uses.

Test: `uv run pytest -q tests/integration/test_pipeline_extract.py`

## Step 4: a noisy buyer label is still a buyer label `[worker]`

Files: `config/parsing_rules.yaml`, `tests/unit/test_extract_ocr_parse.py`.

- `buyer_label` becomes:
  `'^\W*(?:SE[ÑN]OR(?:\(?ES\)?)?|SR(?:\(?ES\)?)?\.?)\s*[:;.,!|<>]|^\W*(?:CLIENTE|ADQUIRIENTE)\b|\b(?:CLIENTE|ADQUIRIENTE)\s*[:;.,!|<>]'`
  and its comment says a line-start CLIENTE/ADQUIRIENTE needs no separator and `<>` are OCR misreads of `:` (D222).
- Tests (docstrings `D222:`), each OCR text built like the file's existing buyer-label tests, with a `RUC:` line of an
  invalid 11-digit number above `FACTURA ELECTRONICA` and the buyer RUC (valid, synthetic) on the line after the label:
  - `CLIENTE < ACME SAC` → the valid RUC is `num_doc_adq`, `ruc_emisor` absent;
  - `CLIENTE > ACME SAC`, `CLIENTE ACME SAC`, `CLIENTE- ACME SAC` → same;
  - `SEÑOR(ES) < ACME SAC` → same;
  - `ATENCION AL CLIENTE 01-800` mid-line with a valid RUC below → not a buyer line (the RUC is `ruc_emisor`);
  - `EL SEÑOR DE LOS MILAGROS SAC` as the issuer name line → not a buyer line.

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py`

## Step 5: the issuer-name hint stops at a buyer label `[worker]`

Files: `src/invoicebot/extract/ocr_parse.py`, `tests/unit/test_extract_ocr_parse.py`.

- `_read_issuer_name(searched, spans, ruc_line)` takes a new argument, the set of buyer-label line numbers (already
  computed by the caller for `_RucMatch.is_buyer`; pass it through, don't recompute). The lines it may use are those
  after the last buyer-label line before `ruc_line`; none left → None. Docstring cites D216, D222.
- Tests (docstrings `D222:`):
  - issuer name lines, then `CLIENTE: ACME SAC`, then `MOZO: X`, then the issuer's `RUC:` line → the hint is `MOZO: X`
    only, never contains `ACME`;
  - three name lines then the `RUC:` line, no buyer label → unchanged (the three lines).

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py`

## Step 6: an identical file is a duplicate `[worker]`

Files: `src/invoicebot/store/invoices.py`, `src/invoicebot/pipeline/route.py`, `tests/integration/test_pipeline_route.py`.

- `store/invoices.py`: `async def file_holder(conn, invoice_id: int, profile_id: str) -> Duplicate | None` — the oldest
  other invoice (`id <> invoice_id`) of `profile_id` whose state is not `FAILED` or `CANCELLED` and that has a `files`
  row of kind `photo` or `pdf` whose `sha256` equals the `sha256` of a `photo` or `pdf` file of `invoice_id`. One
  parameterized SQL query; returns `Duplicate(invoice_id, created_at)`. Docstring: BR-E04, D222. Does not commit.
- `route._claim`: first `duplicate = await file_holder(conn, invoice_id, profile_id)`; return it when found, else the
  natural-key claim as today. Docstring adds D222.
- Tests (docstrings `D222:`), using the file's existing helpers to create invoices and files:
  - invoice B with the same photo SHA-256 as routed invoice A, but a different número → B `CANCELLED` with BR-E04 naming
    A;
  - same, but A is `CANCELLED` → B is not cancelled for the file;
  - same SHA-256 in another profile → B not cancelled;
  - same SHA-256 as A's `xml` file only → B not cancelled (only photo/pdf count).

Test: `uv run pytest -q tests/integration/test_pipeline_route.py`

## Step 7: the accuracy report sees what the pipeline stores `[worker]`

Files: `scripts/accuracy_report.py`, `tests/unit/test_accuracy_scripts.py`.

- New repeatable option `--own-ruc RUC` (11 digits, validated like the padrón keys). `as_stored(reading, padron,
own_rucs)` applies `with_own_buyer(reading, own_rucs)` first, then the padrón, then `without_hints`, the pipeline's
  order. `build_report` passes it through.
- `_verdict`: a report with `wrong_but_sure > 0` prints `pass: no` whatever else passes (D222).
- Tests (docstrings `D222:`): `as_stored` with an own RUC read as issuer and no buyer → issuer absent, buyer set; with
  no `--own-ruc` → today's behaviour; a report with one wrong-but-sure field → `pass: no`; a bad `--own-ruc` → argparse
  error.

Test: `uv run pytest -q tests/unit/test_accuracy_scripts.py`

## Step 8: measure on the golden set `[inline: private golden set]`

Files: `specs/spikes/sharp-photo.md`.

- Add the owner's RUC and padrón name to the private `~/.local/share/invoicebot-golden/padron.yaml` (outside the repo).
- Run `uv run python scripts/accuracy_report.py --set ~/.local/share/invoicebot-golden --padron <that file> --own-ruc
<owner RUC>` at HEAD, and the same at `main` without `--own-ruc` (baseline 2026-11-29: 11 pairs, QR 54.5%, ruc_emisor
  10/11, num_doc_adq 6/11, revisa right-but-doubtful 15, wrong-but-sure 0).
- Record both outputs (rates only, no values) and, for `live-70-file`, which fields are right, doubtful or missing.

Test: the spike exists with both runs; `wrong-but-sure` at HEAD is 0 and `live-70-file` has no `ruc_emisor`.

## Step 9: live check `[inline: live run on the owner's chat]`

Files: `scripts/e2e_telegram.py`, `specs/spikes/sharp-photo.md`.

- `e2e_telegram.py send` gains `--as-file` (`force_document=True`); document it in the module docstring.
- Deploy the branch image (`podman build` + `deploy/deploy-live.sh <tag>`), then send `live-70-file.jpg` with
  `--as-file`: expect the bot to ask for the issuer (BR-E01), not the flow; cancel it. Send `live-68-tg.jpg` twice as a
  file: the second is cancelled by BR-E04 naming the first; cancel the first.
- Record the replies (rule ids and shape, no values) in the spike.

Test: the spike's live section names the outcome of each send.
