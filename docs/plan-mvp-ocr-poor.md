# Plan: MVP phase 9t7 · ocr-poor

Roadmap: `docs/plan-mvp.md`, row 9t7 (D214). Branch `feat/ocr-poor`, from `feat/portal-guide` (it holds 9t6 and 9y).
9t4 `portal-guide` stays paused at its step 19; 9t8 comes after 9t4 (D214).

What live #63 showed (2026-11-28, La Choza, the same ticket as #62), checked by running the helper offline on its photo
(aggregates only, no values here):

- **QR**: found in every variant, never decoded (about 4 px per module, glare and shadow; zxing checksum errors). 24
  preprocessings by 6 decoders, WeChat's CNN and super-resolution, angle and scale sweeps: no decode. A hand-made
  anchor-fitted grid sampler decoded it once in 450 tries, too fragile to ship. When it decodes, the payload is a URL
  whose query holds `doc_type`, `doc_serie`, `doc_number`, `issue_date`, `client_number` and `total` (comma decimal),
  and `extract/qr_payload.py` keeps only the URL: the query fields are dropped (a bug).
- **Retries**: `_retries` in `extract/__main__.py` stops as soon as no required field is missing. The crop pass, the
  only one that read the número right (0.61), never ran, because an earlier pass had read a wrong número at 0.18.
- **IGV and base**: every pass reads `IGV` as `TGV` and the base label as `DP. GRAVADA` or `OP .GRAVADA`; the rules in
  `config/parsing_rules.yaml` miss all three. Base and IGV are not carried between passes either (D212 takes only the
  required fields). With no base or IGV, `check_totals` passes trivially and confirms nothing.
- **Nothing confirms a field.** A field's confidence is Tesseract's word confidence averaged over the regex match, and
  doubtful under `review_threshold` (0.8). The R-2.4 checks can only flag a field, never vouch for one, so the summary
  listed 8 fields in `⚠️ Revisa`. With the corroborations below, 6 of them have independent evidence on the ticket.
- **Buyer**: OCR read the buyer RUC 2 digits off (it fails the check digit). D213 matched `owner.ruc` by its name at
  0.867, under D215's 0.9, so BR-R04 asked. On the live padrón there are 485 valid RUCs within 2 digits of the read
  one; the owner's name scores 0.867 and the best of the others 0.381. The owner (2026-11-28): "smart, not a tuned
  constant"; "the bot should do everything".

Decision this plan proposes (step 1):

- **D216 A poor photo is read until it is sure, and the ticket vouches for its own fields** (amends D198, D212, D213,
  D215).
  1. **Retries.** The helper's retries also run while a required field that the QR does not give is below
     `extraction.review_threshold`, within the same OCR budget (D198), and each field keeps its best pass (D212).
  2. **Amounts.** `base`, `igv` and the other amounts also take their best pass across the reads. The IGV label may be
     read as `TGV` or `1GV`, and the base label as `DP` or `0P`, with stray spaces and dots around the period.
  3. **Corroboration.** A field read by OCR is confirmed (confidence 1.0, its source unchanged) when the ticket itself
     backs it:
     - `total`, `base` and `igv`, when base + IGV (+ charges − discounts) equals the total and the IGV matches a
       configured rate, all three read;
     - `total`, when a card payment line (`TARJETA`, `VISA`, `MASTERCARD`) prints the same amount;
     - `tipo`, when its header keyword (`FACTURA ELECTRÓNICA`) and the serie's letter agree;
     - `ruc_emisor`, when the padrón holds it and its razón social matches (≥ 0.7) the issuer name printed above the
       RUC line.

     A failed check still flags as before (R-2.4); corroboration never lowers a confidence.

  4. **The own buyer.** A buyer RUC that fails the check digit is matched against every valid RUC the padrón holds
     within the same number of digits as the routing RUC D213 found. `owner.ruc` is taken silently (source `padron`,
     confidence its name ratio, flag `inferred`, no BR-R04) when its name ratio is the best of that neighbour set and
     at least 0.3 above the next best (`MIN_NAME_MARGIN`). This replaces D215's 0.9 ratio. Any other D213 match still
     asks BR-R04.
  5. **URL QR.** A QR whose payload is a URL also yields the fields its query carries: `doc_type`, `doc_serie`,
     `doc_number`, `issue_date`, `client_number` and `total` (a comma decimal accepted), source `qr`.

Out of scope: QR recovery past the decoders (no preprocessing decoded #63's; the grid sampler is too fragile); a
"send it as a file" tip (it needs a detector for a QR that is present but undecodable); character-level confidence
(número no longer drags serie once the retries run); the roadmap row's crop and consult-anchor items (#63's crop pass
read well, and its consult anchor matched). Corroborating `fecha` or `numero` by agreement between passes stays out:
#58 showed every pass misreading the same digit in the same way.

An early live tool (owner interested, 2026-11-28): a Telethon client that sends a photo to the bot from the owner's
Telegram account and prints its replies, so live checks run from the terminal (steps 2 to 4).

## Step 1: D216, spec rows and roadmap row `[inline: spec text, owner decisions]`

Files: `specs/05-open-questions.md`, `specs/02-requirements.md`, `specs/06-business-rules.md`, `docs/plan-mvp.md`.

- `specs/05-open-questions.md`: add a D216 row after D215 with the decision above. Add "(amended by D216)" after the
  titles of D198, D212, D213 and D215.
- `specs/02-requirements.md`: R-2.3's retry and best-pass bullets gain items 1 and 2; R-2.4 gains a corroboration
  paragraph (item 3) saying that a confirmed field is not doubtful; R-2.1's QR bullet gains item 5.
- `specs/06-business-rules.md`: BR-R04's condition drops "matched at ≥ 0.9 (D215)" for "an own buyer taken by its
  name margin (D216)".
- `docs/plan-mvp.md` row 9t7: replace the outcome with "a shadowed or faint ticket reads until it is sure: retries
  while a required field is doubtful, IGV and base read through common misreads, the ticket's own arithmetic, card line,
  header and issuer name confirm fields, the owner's buyer is taken by its name margin over the padrón's neighbours,
  a URL QR's query is read (D216); measured on a private golden set with #58 and #63 added".

Test: `npx prettier --check specs/05-open-questions.md specs/02-requirements.md specs/06-business-rules.md docs/plan-mvp.md`.

## Step 2: add Telethon as a dev dependency `[inline: vetting a new dependency]`

Files: `pyproject.toml`, `uv.lock`.

- Run the `py-add-package` skill for `telethon` with `--dev` (dependency group `dev`). It is used only by
  `scripts/e2e_telegram.py`, never by `src/`.
- Stop if the vetting flags a CVE or an unmaintained release.

Test: `uv run python -c "import telethon"` and `uv run lint-imports`.

## Step 3: the Telethon live client `[worker]`

Files: `scripts/e2e_telegram.py` (new), `tests/unit/test_e2e_telegram.py` (new).

- Module docstring: "Drive the live bot from the owner's Telegram account for live checks (D216); dev only, never
  imported by `src/`."
- Its credentials live in one age file, `~/.config/invoicebot-e2e/e2e.age` (outside the repo), a YAML mapping with
  `api_id`, `api_hash`, `bot` (the bot's `@username`) and, after login, `session` (a Telethon `StringSession`). The
  file is decrypted with `pyrage` and the identity at `~/.config/invoicebot-e2e/identity.txt`; the script writes the
  file back encrypted to that identity's recipient, mode 0600. No credential is read from the environment, printed or
  logged.
- Subcommands (argparse):
  - `login`: asks for the phone number and the code on the terminal (Telethon's `start()`), then stores `session`.
  - `send PHOTO`: sends the file as a photo to `bot` and prints the bot's replies.
  - `text TEXT`: sends `TEXT` and prints the replies.
  - `press LABEL`: presses the inline button whose text equals `LABEL` on the newest bot message that has one, and
    prints the replies. No such button exits 2 with `error: no button "LABEL"`.
  - Every subcommand that waits takes `--wait S` (default 60) and `--idle S` (default 10): it collects the bot's new or
    edited messages until `S` seconds have passed, or `--idle` seconds have passed with nothing new.
- Pure helpers, tested without Telethon's network:
  - `format_message(text: str, buttons: Sequence[Sequence[str]]) -> str`: the text, then one `[label]` line per button
    row, labels separated by two spaces.
  - `find_button(messages: Sequence[BotMessage], label: str) -> tuple[int, int, int] | None`: the message id, row and
    column of the button on the newest message that has it. `BotMessage` is a frozen dataclass (`id`, `text`,
    `buttons`).
  - `load_credentials(data: Mapping[str, object]) -> Credentials`: validates the YAML (`api_id` an int, `api_hash` and
    `bot` non-empty strings, `bot` starting with `@`, `session` optional) and raises `ValueError` naming the bad key,
    never its value.
- Tests (`D216`):
  - (a) `format_message` with no buttons, one row and two rows.
  - (b) `find_button` picks the newest message holding the label, returns `None` when absent, and matches exactly
    (`✏️ total` is not `✏️ total2`).
  - (c) `load_credentials` accepts a full mapping and one without `session`; it refuses a missing `api_id`, a string
    `api_id` and a `bot` without `@`, and no error message holds a value from the mapping.

Test: `uv run pytest -q tests/unit/test_e2e_telegram.py` and
`uv run ruff check scripts/e2e_telegram.py tests/unit/test_e2e_telegram.py`.

## Step 4: log in and smoke-test the client `[inline: owner's Telegram login, live bot]`

Files: `docs/runbook.md` (a short "Live checks from the terminal" section).

- The owner creates the API id and hash at my.telegram.org and writes `e2e.age` (the runbook section gives the
  `age-keygen` and `age -r` commands); then runs `! uv run python scripts/e2e_telegram.py login`.
- I run `text /ayuda` against the live bot and check that the help reply prints. No transcript goes into the repo.
- Runbook section: the file layout, the four subcommands, and that the session grants full access to the owner's
  account (revoke it under Telegram's active sessions).

Test: `npx prettier --check docs/runbook.md`.

## Step 5: baseline on a private golden set `[inline: private photos, expected values read by eye]`

Files: `specs/spikes/ocr-poor.md` (new).

- In `~/.local/share/invoicebot-golden/` (outside the repo, kept across sessions): the owner's 6 photos from the
  private samples folder, #58's photo and #63's photo (from the live container's `/data/tmp` while they exist, else
  ask the owner for the files), each with its expected JSON (`{"has_qr": ..., "fields": {...}}`, D127) read from the
  photo. Reuse 9t6's expected values where they were written.
- Run `uv run python scripts/accuracy_report.py --set ~/.local/share/invoicebot-golden` with the live config's
  extraction settings and record the QR rate, the OCR-only rate and the per-field rates as the **before** row. Also
  count, by a throwaway script in the scratchpad, how many right fields are still doubtful under 0.8 (the Revisa
  noise). Aggregates only: no values, no file names.

Test: `npx prettier --check specs/spikes/ocr-poor.md`.

## Step 6: the helper knows the review threshold and the IGV rates `[worker]`

Files: `src/invoicebot/extract/__main__.py`, `src/invoicebot/pipeline/extract.py`,
`tests/unit/test_helper.py`, `tests/integration/test_pipeline_extract.py`.

- `__main__.py`: `ARGUMENT_COUNT = 9`; after the rules path come `review_threshold`, a float in `[0, 1]`, and
  `igv_rates`, comma-separated decimals in `[0, 1]`, at least one. Anything else is a bad invocation (`EXIT_FAILURE`).
  They are carried in `_Options.review_threshold` and `_Options.igv_rates` (a tuple of `Decimal`). Update the module
  docstring's invocation line.
- `pipeline/extract.py`: the helper command passes `str(cfg.extraction.review_threshold)` and the rates joined by
  commas after the rules path.
- Use the real test file names that hold the helper's argv tests (search for `ARGUMENT_COUNT` and `"invoicebot.extract"`
  under `tests/`); keep at most 4 files.
- Tests (`D216`): (a) the argv with a threshold and `0.18,0.10` parses; (b) thresholds `1.5`, `-0.1` and `x` are
  refused; (c) rates `` and `0.18,x` are refused; (d) the pipeline's command carries the configured values.

Test: the two test files above, with `uv run pytest -q`.

## Step 7: retry while a required field is doubtful `[worker]`

Files: `src/invoicebot/extract/__main__.py`, `tests/unit/test_helper.py`.

- `_retries` takes the threshold. Its loop runs while the filled reading, merged with the QR, misses a required field
  **or** holds a required field outside the QR's fields whose confidence is below the threshold (D216). The best read is
  still the one with the fewest missing fields; the result is still `_filled` (best pass per field).
- Add `_doubtful_count(reading, qr, threshold) -> int` next to `_missing_count`, docstring citing D216.
- Update `_retries`' docstring and the module docstring's retry sentence.
- Tests (`D216`), with `read_text` faked as the existing retry tests do:
  - (a) A first read with every required field but número at 0.18 runs the next candidates; a later read with número
    at 0.9 wins it.
  - (b) A first read with every required field at or above the threshold runs no retry.
  - (c) A field the QR gives does not trigger a retry, whatever its OCR confidence.
  - (d) The budget still stops the loop (an existing budget test, extended to a doubtful field).

Test: `uv run pytest -q tests/unit/test_helper.py`.

## Step 8: IGV and base read through common misreads `[worker:low]`

Files: `config/parsing_rules.yaml`, `config/example.yaml` (only if it embeds the rules), `tests/unit/test_extract_ocr_parse.py`.

- `igv: ['\b[IT1]\.?\s?G\.?\s?V\.?\b']`.
- `base: ['\b[OD0]\s?P\s?\.?\s?\.?\s?GRAVADAS?']`.
- Tests (`D216`): `IGV 18% 17.20`, `TGV 18% 17.20`, `1GV 17.20`, `I.G.V. 17.20` read igv; `OP. GRAVADA 95.60`,
  `DP. GRAVADA 95.60`, `OP .GRAVADA 95.60`, `0P GRAVADAS 95.60` read base; `TOTAL IGV` is still not read as the total,
  and `GRAVADA` alone (no OP) reads no base.

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py`.

## Step 9: amounts take their best pass `[worker]`

Files: `src/invoicebot/extract/merge.py`, `tests/unit/test_extract_merge.py`.

- `best_of_reads`: besides `REQUIRED`, the fields in `AMOUNT_FIELDS` other than `total` (`base`, `igv`,
  `service_charge`, `icbper`, `discounts`) each take their best read by the same score, one field per group, never
  from a read where the QR gives the field. Update the docstring (D216).
- Tests (`D216`):
  - (a) `kept` lacks igv and another read has it: igv is taken.
  - (b) Both have base, the other at a higher confidence: the other's is taken.
  - (c) A QR igv: no OCR igv is taken.
  - (d) The existing D212 tests still pass.

Test: `uv run pytest -q tests/unit/test_extract_merge.py`.

## Step 10: the ticket's arithmetic and header confirm fields `[worker]`

Files: `src/invoicebot/extract/corroborate.py` (new), `src/invoicebot/extract/__main__.py`,
`tests/unit/test_extract_corroborate.py` (new).

- Module docstring: "Confirm OCR fields that the ticket itself backs (D216); pure, no I/O."
- `corroborate(reading: Reading, rates: Sequence[Decimal]) -> Reading`:
  - when `total`, `base` and `igv` are all present, `check_totals` passes with them (charges and discounts as in
    `validate._failed_checks`) and `check_igv_rate` passes, each of the three that is not `qr` or `xml` gets confidence
    `FULL_CONFIDENCE`, source and flag unchanged;
  - when `tipo` is unflagged (read from its header keyword) and `DOCUMENT_TYPE_BY_SERIE_LETTER` maps the serie's first
    letter to the same code, `tipo` gets `FULL_CONFIDENCE`;
  - a confidence is never lowered; with nothing confirmed, `reading` itself is returned.
- Reuse `check_totals`, `check_igv_rate` and the charge sum from `validate.py`; make `_sum_amounts` and
  `CHARGE_FIELDS` importable there if needed rather than copying them.
- `__main__.py` `_read_photo`: `reading = corroborate(merge(ocr_reading, qr_reading), options.igv_rates)` (step 6's
  option; pass it down the way `rules` is passed).
- Tests (`D216`): (a) 95.60 + 17.20 = 112.80 at 18%: all three confirmed; (b) the sum is off by 1.00: nothing
  confirmed, confidences unchanged; (c) no igv: nothing confirmed; (d) a QR total stays `qr` at its confidence;
  (e) header `01` and serie `F001`: tipo confirmed; (f) tipo inferred from the serie (flag `inferred`): not confirmed;
  (g) header `03` and serie `F001`: not confirmed.

Test: `uv run pytest -q tests/unit/test_extract_corroborate.py tests/unit/test_helper.py`.

## Step 11: a card line confirms the total `[worker]`

Files: `src/invoicebot/extract/fields.py`, `config/parsing_rules.yaml`, `src/invoicebot/extract/corroborate.py`,
`tests/unit/test_extract_corroborate.py`.

- `fields.py`: `CARD_TOTAL = "card_total"` (a hint, like the D213 buyer hints), added to `AMOUNT_FIELDS` so the rules
  file may name it.
- `parsing_rules.yaml` `amounts`: `card_total: ['\bTARJETA\b', '\bVISA\b', '\bMASTER\s?CARD\b']`.
- `corroborate`: a `card_total` equal to `total` confirms `total` (unless `qr` or `xml`). `card_total` is always
  removed from the result, so it never leaves the helper.
- Tests (`D216`): (a) `VISA 112.80` with total 112.80 read at 0.5: total confirmed, no `card_total` in the result;
  (b) `TARJETA 100.00` with total 112.80: not confirmed; (c) no card line: unchanged; (d) the rules file loads.

Test: `uv run pytest -q tests/unit/test_extract_corroborate.py tests/unit/test_extract_ocr_parse.py`.

## Step 12: the issuer name is read as a hint `[worker]`

Files: `src/invoicebot/extract/fields.py`, `src/invoicebot/extract/ocr_parse.py`, `src/invoicebot/pipeline/extract.py`,
`tests/unit/test_extract_ocr_parse.py`.

- `fields.py`: `ISSUER_NAME = "nombre_emisor"`, a hint like `BUYER_NAME`.
- `ocr_parse.py`: when `ruc_emisor` is read, `nombre_emisor` holds the up to 3 non-empty lines above the issuer RUC's
  line, joined by a space and cut to 120 characters, with the confidence of those words. No RUC, no hint.
- `merge.best_of_reads` needs no change: the hint stays `kept`'s (it follows the issuer only when the issuer moves;
  leave a `shortcut:` comment if it does not).
- `pipeline/extract.py`: the hint is removed before the reading is stored, in the same place the buyer hints are.
- Tests (`D216`): (a) two name lines above `RUC: 20…`: the hint joins them; (b) the RUC on the first line: no hint;
  (c) a 300-character line is cut to 120; (d) the stored reading never holds `nombre_emisor` (pipeline test, if the
  existing buyer-hint test file covers it; else a unit test on the removal function).

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py`.

## Step 13: the padrón confirms the issuer `[worker]`

Files: `src/invoicebot/extract/padron.py`, `src/invoicebot/extract/buyer_match.py`, `src/invoicebot/pipeline/extract.py`,
`tests/unit/test_extract_padron.py` (new: `with_padron` has no unit test yet).

- Move `_squash` from `buyer_match.py` to `extract/padron.py` as `squash_name` and import it back (one home).
- `extract/padron.py` `with_padron(reading, razon_social)`: when the padrón name is given and the `nombre_emisor` hint
  is present, `ruc_emisor` (source `ocr`, any flag) gets `FULL_CONFIDENCE` when the best `SequenceMatcher` ratio
  between the squashed padrón name and any window of the squashed hint of the same length is ≥
  `MIN_BUYER_NAME_RATIO` (import it). The razón social still comes from the padrón as today.
- `pipeline/extract.py`: `_with_padron` keeps the hint until `with_padron` ran, then the hint is dropped (step 12's
  removal runs after it).
- Tests (`D216`): (a) hint "RESTAURANT EL CANGREJO DORADO SAC" against the padrón's name with a different legal
  suffix spelling: confirmed; (b) an unrelated name: unchanged; (c) no hint: unchanged; (d) a `qr` issuer: unchanged;
  (e) the buyer-match tests still pass with the moved `squash_name`. Synthetic names only.

Test: `uv run pytest -q tests/unit/test_extract_padron.py tests/unit/test_extract_buyer_match.py`.

## Step 14: the padrón answers many RUCs at once `[worker:low]`

Files: `src/invoicebot/store/padron.py`, `tests/integration/test_store_padron.py`.

- `names(conn, rucs: Sequence[str]) -> dict[str, str]`: one `SELECT ruc, razon_social FROM … WHERE ruc = ANY(%s)`
  (the table and columns `lookup` uses), at most `MAX_PADRON_BATCH = 20000` RUCs (more raises `ValueError`); an empty
  list returns `{}` without a query.
- Tests (`D216`): (a) three RUCs, two in the table: two names; (b) empty: `{}`; (c) 20001 RUCs: `ValueError`.

Test: `uv run pytest -q tests/integration/test_store_padron.py`.

## Step 15: the own buyer is taken by its name margin `[worker:high: reasoning: the neighbour set and margin rule replace D215's ratio across buyer_match and the pipeline; the edge cases (ties, the issuer, several routing RUCs) need judgment]`

Files: `src/invoicebot/extract/buyer_match.py`, `src/invoicebot/pipeline/extract.py`,
`tests/unit/test_extract_buyer_match.py`, `tests/integration/test_pipeline_route.py`.

- `buyer_match.py`:
  - `neighbour_rucs(read_ruc: str, max_diffs: int) -> list[str]`: every 11-digit string within `max_diffs` digits of
    `read_ruc` (itself excluded) that passes `is_valid_ruc`, sorted. `max_diffs` is at most
    `MAX_BUYER_RUC_DIGIT_DIFFS`.
  - `MIN_NAME_MARGIN = 0.3` replaces `MIN_OWN_BUYER_NAME_RATIO` (D216).
  - `match_buyer(reading, names_by_ruc, own_ruc, neighbour_names)`: D213's match is unchanged. When the single match
    is `own_ruc`, its ratio is compared with the best ratio of `neighbour_names` (padrón names of the neighbour set,
    `own_ruc` and the issuer left out); when it beats that by at least `MIN_NAME_MARGIN`, the buyer is source
    `padron`, confidence the ratio, flag `inferred`. Otherwise the D213 result (source `ocr`, BR-R04 asks).
  - A helper `own_match_distance(reading, own_ruc) -> int | None` gives the digits between the hint and `own_ruc`, so
    the pipeline knows which neighbour set to fetch.
- `pipeline/extract.py` `_with_buyer_match`: when the hint is within distance of `owner.ruc`, fetch
  `names(conn, neighbour_rucs(hint, distance))` (step 14) and pass it in; else pass `{}`.
- Unit tests (`D216`):
  - (a) Own name 0.867, best neighbour 0.381: `padron`, confidence 0.867.
  - (b) Own name 0.95, a neighbour at 0.80: `ocr` (margin 0.15).
  - (c) No neighbours: `padron` when the own ratio ≥ `MIN_BUYER_NAME_RATIO`.
  - (d) A work RUC match: `ocr`, whatever the margin.
  - (e) `neighbour_rucs` at 1 digit: every result valid, none equal to the input, count ≤ 99.
  - (f) The issuer's RUC among the neighbours is ignored.
- Route tests (`D216`): (g) the #63 shape (own RUC, 2 digits off, margin 0.49) routes without BR-R04; (h) margin 0.1
  asks BR-R04.

Test: `uv run pytest -q tests/unit/test_extract_buyer_match.py tests/integration/test_pipeline_route.py`.

## Step 16: a URL QR yields its query fields `[worker]`

Files: `src/invoicebot/extract/qr_payload.py`, `tests/unit/test_extract_qr_payload.py`.

- An `http(s)` payload keeps `document_url` and also parses its query (`urllib.parse.parse_qs`, the URL capped at
  `MAX_PRINTED_URL_CHARS` × 4 characters first): `doc_type` → `tipo` (through `_document_type` with the serie),
  `doc_serie` → `serie` (`QR_SERIE_SHAPE`), `doc_number` → `numero` (`NUMERO_PATTERN`, `canonical_numero`),
  `issue_date` → `fecha_emision` (`parse_date`), `total` → `total` (`parse_amount` after a comma decimal becomes a
  point), `client_number` → the buyer through `_buyer_fields`' rules. A value of the wrong shape is dropped alone; the
  others stay. Source `qr`.
- Update the docstring of `parse_qr_payload` (D216).
- Tests (`D216`), synthetic values: (a) a full query; (b) `total=112,8` reads `112.8`; (c) a bad `doc_number` drops
  only `numero`; (d) a URL with no query keeps only `document_url`, as before; (e) a pipe payload is unchanged.

Test: `uv run pytest -q tests/unit/test_extract_qr_payload.py`.

## Step 17: the issuer name moves with the issuer `[worker]`

Files: `src/invoicebot/extract/merge.py`, `tests/unit/test_extract_merge.py`.

Live #64 (spike, "Live check"): `best_of_reads` took `ruc_emisor` from a retry pass while `nombre_emisor` stayed the
kept read's, and the kept read had no RUC, so the padrón never saw a hint (step 12's `shortcut:`).

- `best_of_reads`: when `ruc_emisor` is taken from another read, `nombre_emisor` comes from that same read, and is
  dropped when that read has none. When `ruc_emisor` stays `kept`'s, so does the hint. Remove the `shortcut:` comment
  and add the hint to the docstring.
- Tests (`D216`): (a) `kept` without a RUC, another read with RUC and hint: the result carries that read's hint; (b)
  the other read has the RUC but no hint, `kept` has a hint: no hint in the result; (c) the RUC stays `kept`'s: `kept`'s
  hint stays.

Test: `uv run pytest -q tests/unit/test_extract_merge.py`.

## Step 18: passes that disagree flag a conflict `[worker]`

Files: `src/invoicebot/extract/merge.py`, `tests/unit/test_extract_merge.py`.

The spike's comparison (V2) showed #64's passes reading 3 different serie/número pairs and 2 different dates, with the
right date the minority. Agreement between passes still never confirms a field (out of scope above, #58); a
disagreement now always reaches `⚠️ Revisa`.

- `best_of_reads`: for `tipo`, `fecha_emision`, `total` and the `serie`/`numero` pair (compared as one), when the
  result's value came from OCR and any read in `kept` or `others` gives that field (or the whole pair) a different
  value, the result's field gets flag `conflict` (both pair fields). Values compare as `same_value` does. A read
  lacking the field is no disagreement. A field already flagged keeps its flag, a field named in `qr_names` is never
  flagged, and `ruc_emisor` is left out: its `inferred` flag drives D212's padrón check and the padrón confirms it.
- Tests (`D216`): (a) two reads with different `fecha_emision`: the result's is `conflict`; (b) two reads with the
  same `numero` but different `serie`: both pair fields `conflict`; (c) reads that agree: no flag, confidence
  unchanged; (d) one read lacks `total`: no flag; (e) a QR field is never flagged; (f) differing `ruc_emisor` reads:
  no flag; (g) an `inferred` field keeps `inferred`.

Test: `uv run pytest -q tests/unit/test_extract_merge.py`.

## Step 19: the accuracy report counts the Revisa noise `[worker]`

Files: `scripts/accuracy_report.py`, `tests/unit/test_accuracy_scripts.py`.

The spike's throwaway comparison becomes the report, so each later change is measured the same way before a deploy.

- `--padron FILE`: an optional YAML mapping of RUC to razón social (private, kept beside the golden set, never in the
  repo). When given, each reading goes through `extract.padron.with_padron` with its issuer's name, as the pipeline
  does.
- New output lines after the per-field rates: `revisa: right-but-doubtful N, wrong-but-sure N, largest M`, where a
  field is doubtful when `pipeline.summary.review_fields` names it (today's date), counted over each pair's expected
  fields. `--write` records them too. The pass verdict is unchanged.
- Tests (`D216`): (a) a right field under the threshold counts as right-but-doubtful; (b) a wrong field above it
  counts as wrong-but-sure; (c) `--padron` confirms an OCR issuer whose hint matches; (d) without `--padron` the
  output keeps its earlier lines unchanged above the new one.

Test: `uv run pytest -q tests/unit/test_accuracy_scripts.py`.

## Step 20: measure after and live check `[inline: private photos and the owner's live bot]`

Files: `specs/spikes/ocr-poor.md`.

- Write `padron.yaml` beside the golden set from the live padrón (the issuers of the set only). Rerun the report with
  `--padron` on the set, which now holds #64's photo as Telegram delivered it (`live-64-tg`). Record the **after** row
  and the revisa line. Pass: no per-field rate below the before row, wrong-but-sure 0, and on the shadowed ticket every
  Revisa field is below the threshold or `conflict` (the spike's V1 gave 3: `serie`, `numero`, `fecha_emision`).
- Deploy the branch image with a rollback tag (`live-<date>-pre-ocr-poor`).
- With the Telethon client, send #63's photo again. BR-E04 cancels it as #62's duplicate after the reading is saved
  (the duplicate key is RUC + serie + número, so an altered copy of the photo cannot avoid it), so check the saved
  reading: the buyer's source is `padron` (BR-R04 would not ask), and `review_fields` over it equals the report's list
  for the received bytes (copied from the container's `/data/tmp`). Record the aggregates. Roll back if a check fails.
- The doubtful-número button needs a receipt that reaches the summary: when the owner sends the same ticket from
  another angle, check that the summary's Revisa list matches the report for those bytes and that a doubtful número is
  asked through its field button. Until then, record that check as pending.

Test: `npx prettier --check specs/spikes/ocr-poor.md`.
