# Plan: MVP phase 9t9 · ocr-followups

Roadmap: `docs/plan-mvp.md`, new row 9t9 (D217). Branch `feat/ocr-followups`, from `feat/portal-guide` (it holds 9t7).
Offline work only: no live run is needed; 9t4 stays paused at its step 19 and
9t5 `sunat-api` comes next.

The 9t7 finish review left five findings unfixed. This phase fixes them and measures the golden set before and after.

1. **A URL QR's query is trusted whatever the host.** `extract/qr_payload.py` `_url_query_fields` gives `serie`,
   `numero`, `fecha_emision`, `total` and the buyer at full confidence from any `http(s)` payload, so a QR pointing at
   an unknown site wins over OCR (`merge._merged_field`). Owner decision (2026-11-28): full trust only for a host the
   repo knows as an e-invoice provider, listed in `config/parsing_rules.yaml`; from any other host the query fields
   are `inferred` (confidence `INFERRED_CONFIDENCE`, 0.9), so they cannot anchor the QR (`_contradicts` already skips
   `inferred`), they confirm an OCR value they agree with, and where they disagree the OCR value stays, flagged
   `conflict` (a new merge rule for any `inferred` QR field).
2. **Retries run before corroboration.** `__main__._retries` keeps retrying while a field is below the threshold, but
   the final reading is `corroborate(merge(...))`, which may confirm that field. Retries stop on the same reading the
   pipeline keeps.
3. **Stale `tipo_doc_adq`.** `merge.best_of_reads` brings a taken issuer read's buyer only for the `_BUYER` names that
   read has; a `tipo_doc_adq` already in `kept` survives next to the other read's `num_doc_adq`.
4. **Report date-age noise.** `scripts/accuracy_report.py` judges each pair with today's date, so an old golden ticket's
   date counts as right-but-doubtful through `max_invoice_age_days`.
5. **e2e identity permissions.** `scripts/e2e_telegram.py` reads `~/.config/invoicebot-e2e/identity.txt` whatever its
   mode; it refuses a file group or others can read, as ssh does.

## Decision (D217, to add in step 1)

**The 9t7 review follow-ups** (ocr-followups plan, 9t9, owner 2026-11-28; amends D216). A URL QR's query fields are
trusted in full only when the URL's host is listed in `parsing_rules.yaml` `qr_url_hosts`; from another host they are
`inferred`. An `inferred` QR field never overrides a different OCR value: the OCR value stays, flagged `conflict`.
OCR retries stop when the corroborated reading has nothing missing or doubtful. A buyer brought with a taken issuer
brings its document type or none. The accuracy report judges a pair's date age against the expected date. The e2e
client refuses an identity file group or others can read.

## Step 1: D217, spec rows and roadmap row `[inline: spec text, owner decision]`

Files: `specs/05-open-questions.md`, `specs/02-requirements.md`, `docs/plan-mvp.md`.

- `specs/05-open-questions.md`: add a D217 row after D216 with the decision above; add "(amended by D217)" after
  D216's title.
- `specs/02-requirements.md`: R-2.1's URL QR item (D216) adds "trusted in full only from a host in `qr_url_hosts`,
  else `inferred` (D217)"; R-2.6's merge text adds "an `inferred` QR field that disagrees leaves the OCR value,
  flagged `conflict` (D217)"; R-2.3's doubtful-retry bullet says "doubtful once corroborated (D217)".
- `docs/plan-mvp.md`: a 9t9 row after 9t7: `ocr-followups` (owner 2026-11-28; plan: `docs/plan-mvp-ocr-followups.md`,
  D217), outcome "the 9t7 review follow-ups: a URL QR trusted only from a known host, retries judged on the
  corroborated reading, no stale buyer type, report date-age noise gone, e2e identity mode checked".

Test: `git diff --stat` shows only these three files, and `grep -c D217 specs/05-open-questions.md` is at least 1.

## Step 2: baseline measurement `[inline: measurement on the private golden set]`

Files: none committed.

- Run `uv run python scripts/accuracy_report.py --set ~/.local/share/invoicebot-golden --padron
  ~/.local/share/invoicebot-golden/padron.yaml` and keep its printed lines (aggregates only) in the session for step 9.

Test: the command exits 0 or 1 (its verdict), not 2.

## Step 3: `qr_url_hosts` in the parsing rules `[worker]`

Files: `src/invoicebot/extract/parsing_rules.py`, `config/parsing_rules.yaml`, `tests/unit/test_extract_parsing_rules.py`
(new: no test module for `parsing_rules.py` exists yet).

- `ParsingRules` gains `qr_url_hosts: tuple[str, ...]` (required). A validator rejects an empty tuple, an entry that is
  not a lower-case host name (`[a-z0-9-]+(\.[a-z0-9-]+)+`, no scheme, no path, no port) and a duplicate, with a
  `ValueError` naming the entry.
- `config/parsing_rules.yaml` gains `qr_url_hosts:` with a comment `# hosts whose QR URL query is trusted in full (D217)`
  and these entries, sorted: `apisunat.com`, `asp401r.paperless.com.pe`, `asp402r.paperless.com.pe`,
  `comprobantes.facturactiva.com`, `consulta.miwally.com`, `idbiperu.pse.pe`, `sy.ecomprobantes.pe`,
  `www.infofactperu.pe`.
- Tests (docstrings start `D217`): (a) the repo's `config/parsing_rules.yaml` loads and its `qr_url_hosts` holds
  `sy.ecomprobantes.pe`; (b) an empty list is refused; (c) `HTTPS://x.pe`, `x.pe/path`, `x.pe:443`, `Upper.pe` and a
  bare `localhost` are each refused; (d) a duplicate entry is refused.

Test: `uv run pytest -q tests/unit/test_extract_parsing_rules.py tests/unit/test_extract_ocr_parse.py`.

## Step 4: an unknown host's query fields are inferred `[worker]`

Files: `src/invoicebot/extract/qr_payload.py`, `src/invoicebot/extract/__main__.py`,
`tests/unit/test_extract_qr_payload.py`.

- `qr_payload.py`: new public `with_url_trust(reading: Reading, hosts: Collection[str]) -> Reading`. When
  `reading.document_url` is `None`, or its `urlsplit(...).hostname` (lower-cased; `None` counts as unknown) is in
  `hosts`, it returns `reading` itself. Otherwise every field gets `confidence=min(field.confidence,
  INFERRED_CONFIDENCE)` and `flag="inferred"` (a field already flagged `inferred` keeps its lower confidence); the
  URL is kept. Docstring cites D217. `parse_qr_payload` is unchanged.
- `__main__.py` `_read_photo`: `qr_reading = None if hit is None else with_url_trust(hit.reading, rules.qr_url_hosts)`.
  The PDF path is untouched (a PDF's QR, if read, goes through the same line only if it already shares it; do not add
  a new call site).
- Tests (`D217`, synthetic values only): (a) a URL on `sy.ecomprobantes.pe` with a full query comes back unchanged
  (`is` the same object); (b) the same query on `example.com` gives every field flag `inferred` at 0.9 and keeps
  `document_url`; (c) a host differing only in case (`SY.ECOMPROBANTES.PE`) is trusted; (d) a pipe payload (no URL)
  comes back unchanged; (e) a URL with no host (`https:///x?doc_serie=F001`) is unknown.

Test: `uv run pytest -q tests/unit/test_extract_qr_payload.py tests/unit/test_helper.py`.

## Step 5: an inferred QR field never overrides OCR `[worker]`

Files: `src/invoicebot/extract/merge.py`, `tests/unit/test_extract_merge.py`.

- `_merged_field`: when the values differ, return `qr_field` only if `qr_wins and qr_field.flag != "inferred"`; else
  `replace(ocr_field, flag="conflict")`. Agreement is unchanged (both `inferred` keeps the OCR field, otherwise full
  confidence). Docstring adds "an `inferred` QR field that disagrees leaves the OCR value flagged `conflict` (D217)".
- Tests (`D217`): (a) an OCR `serie` `F001` and an inferred QR `serie` `F002`, QR not contradicted: the result is
  `F001`, flag `conflict`; (b) a non-inferred QR `serie` `F002` in the same case still wins (unchanged behavior); (c) an
  inferred QR `total` equal to OCR's confirms it at 1.0, flag `None`; (d) an inferred QR field OCR lacks is added as
  given.
- Stop condition: if an existing test in `test_extract_merge.py` or `test_helper.py` expects an inferred QR field to
  win a disagreement, do not change that test: stop and report it.

Test: `uv run pytest -q tests/unit/test_extract_merge.py tests/unit/test_helper.py tests/unit/test_extract_qr.py`.

## Step 6: retries judge the corroborated reading `[worker]`

Files: `src/invoicebot/extract/__main__.py`, `tests/unit/test_helper.py`.

- `_retries` already has 6 parameters (the lint cap): replace `threshold: float` with `needs_retry: Callable[[Reading |
  None], bool]`, and its loop condition with `needs_retry(_filled(best[1], reads, qr_reading))`.
- `_needs_retry(filled, qr, threshold, rates)` returns `_missing_count(filled, qr) > 0 or _doubtful_count(judged, qr,
  threshold) > 0`, where `judged = None if filled is None else corroborate(merge(filled, qr), rates)`.
  `_doubtful_count` is unchanged (it still skips the QR's field names).
- `_read_photo` passes `partial(_needs_retry, qr=qr_reading, threshold=review_threshold, rates=igv_rates)`. Update the
  `_retries` docstring: "doubtful once corroborated (D217)".
- Tests (`D217`): (a) a first read whose `total`, `base` and `igv` are each at 0.6 but agree at an 18% rate, every other
  required field at 1.0: no candidate is read (the fake reader counts calls: 0); (b) the same read with `igv` not
  agreeing: the candidates are read (calls ≥ 1); (c) a first read missing `ruc_emisor`: the candidates are read, as
  before. Update existing `_retries` tests only for the new parameter, keeping their expectations.

Test: `uv run pytest -q tests/unit/test_helper.py`.

## Step 7: a brought buyer brings its type or none `[worker]`

Files: `src/invoicebot/extract/merge.py`, `tests/unit/test_extract_merge.py`.

- `best_of_reads`, where a taken `ruc_emisor` brings the read's buyer: also drop `tipo_doc_adq` from the result when
  that read has no `tipo_doc_adq` (so the result holds the read's `num_doc_adq` and its type, or the number alone).
  Implement it by building the taken buyer from `_BUYER` and removing `kept`'s `tipo_doc_adq` from the merged fields
  in that branch only; no new parameter.
- Tests (`D217`): (a) `kept` has no `num_doc_adq` but a `tipo_doc_adq` `6`; the other read gives a better `ruc_emisor`
  and a `num_doc_adq` without type: the result has the other read's `num_doc_adq` and no `tipo_doc_adq`; (b) when the
  other read has both, both are taken (existing behavior, keep or add the test).

Test: `uv run pytest -q tests/unit/test_extract_merge.py`.

## Step 8: report and e2e follow-ups `[worker]`

Files: `scripts/accuracy_report.py`, `scripts/e2e_telegram.py`, `tests/unit/test_accuracy_scripts.py`,
`tests/unit/test_e2e_telegram.py`.

- `accuracy_report.py` `revisa_counts`: the date passed to `review_fields` is the pair's expected `fecha_emision` (as a
  `date`) when the expected file has one, else `today`. Docstring: "a pair's date age is judged against its expected
  date, so an old golden ticket is not noise (D217)". Nothing else changes; the printed and written date stays today.
- `e2e_telegram.py` `_load_identity`: before reading, `IDENTITY_PATH.stat().st_mode & 0o077` non-zero raises
  `ValueError("the identity file must be readable only by its owner (chmod 600)")`. The message holds no path content
  beyond that text.
- Tests (`D217`): (a) a pair whose expected and read date is 2020-01-15, all fields read at 1.0 and right, with today
  2026-11-28: right-but-doubtful is 0 (it was 1); (b) the same with a read date at 0.5: `fecha_emision` is still
  doubtful; (c) an identity file at mode 0644 is refused with that message; (d) at 0600 it loads (use `tmp_path` and
  monkeypatch `IDENTITY_PATH`).

Test: `uv run pytest -q tests/unit/test_accuracy_scripts.py tests/unit/test_e2e_telegram.py`.

## Step 9: final measurement `[inline: measurement on the private golden set]`

Files: `specs/spikes/ocr-poor.md`.

- Rerun step 2's command. Append a `## 9t9 follow-ups (D217)` section with both runs' aggregate lines (rates,
  wrong-but-sure, largest Revisa; no values from a ticket). Expected: no field rate drops, wrong-but-sure stays 0, and
  right-but-doubtful does not rise. A drop is a finding: stop and report it before the finish.

Test: the section is present and `git diff --stat` shows only `specs/spikes/ocr-poor.md`.
