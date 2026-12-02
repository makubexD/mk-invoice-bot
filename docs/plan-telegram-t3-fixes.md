# Plan: T4 `t3-fixes`

Roadmap: `docs/plan-telegram.md`, row T4. Branch: `feat/t3-fixes`. Decision: D232 (step 1).

The T3 live run (`specs/spikes/telegram.md`, `## T3`) left four bugs for the backlog. All four are offline code
fixes; none needs a live run. Smallest first. Paths are relative to the repo root.

| Bug | What is wrong                                                                   | Step |
| --- | ------------------------------------------------------------------------------- | ---- |
| 1   | A refused mail logs `smtp error 554` and nothing else                           | 2    |
| 2   | After `/reprocesar` of an invoice waiting for files, BR-F13 is not repeated     | 3    |
| 3   | A lone XML gets BR-E07's "el tipo de archivo no es compatible"                  | 4    |
| 4a  | OCR never reads a buyer DNI, so a no-QR boleta to the owner's DNI misses BR-R10 | 5, 6 |
| 4b  | The `UNROUTED_BUYER` gap labels a DNI buyer `RUC 99999999`                      | 7    |

## Step 1: D232, roadmap row `[inline: decision text]`

Files: `specs/05-open-questions.md`, `docs/plan-telegram.md`.

- D232 row after D231, the four decisions:
  - SMTP errors carry the server's reply text, with every address masked as `<address>`, whitespace collapsed and cut
    to 200 characters; it is the server's text, not an extracted value, so R-9.16 holds. Amends D205's "code only".
  - `/reprocesar` is an explicit ask, so its fetch round sends BR-F13 again; a round started by an edit still does
    not (D215 stands for edits).
  - A lone XML gets its own rule BR-E10 that says an XML needs its invoice's photo or PDF first. Amends D121.
  - OCR reads a buyer DNI after a `DNI` keyword when no buyer RUC was read (`tipo_doc_adq` `1`, flagged `inferred`),
    so BR-R10 can route it; the `UNROUTED_BUYER` subject names the document type (`DNI …` or `RUC …`).
- Roadmap row T4 `t3-fixes` after T3: `In progress (plan: docs/plan-telegram-t3-fixes.md, D232)`, the four bugs
  from T3.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: SMTP errors carry the server's text, addresses masked `[worker]`

Files: `src/invoicebot/sinks/mailer_smtp.py`, `tests/unit/test_sinks_mailer_smtp.py`.

- `SmtpError.__init__(self, code: int, reason: str = "")`: message `smtp error {code}`, plus `: {reason}` when
  `reason` is not empty; keep `self.code`, add `self.reason`.
- New `_server_reason(raw: bytes | str) -> str`: decode bytes as UTF-8 with `errors="replace"`, replace every
  address-like token (regex `[^\s<>@]+@[^\s<>@]+`) with `<address>`, collapse whitespace runs to one space, strip,
  cut to `MAX_SMTP_REASON_CHARS = 200` (module constant, with a `#:` comment citing D232).
- Use it where the text is dropped today: the AUTH reply (`code, reply = smtp.docmd(...)`, `SmtpError(code,
_server_reason(reply))`), the first refused recipient's text in `SMTPRecipientsRefused`, and `exc.smtp_error` in
  `SMTPResponseException`. Keep every `from None` (the cause still carries the raw text). Connection failures stay
  `SmtpError(0)` with no reason.
- Update the module docstring, `SmtpError`'s and `_session`'s docstrings: errors carry the code and the server's
  text with addresses masked (D232, R-9.16).
- Tests (docstrings start `D232:`):
  - A 554 `SMTPResponseException` with text `b"5.7.1 Message rejected as spam"` raises `SmtpError` whose `str` is
    `smtp error 554: 5.7.1 Message rejected as spam`.
  - Rename `test_refused_recipient_raises_smtp_error_without_address` to
    `test_refused_recipient_raises_smtp_error_with_its_text_and_no_address`; refused text
    `b"5.1.1 <owner@example.com>: no such user"` gives `smtp error 550: 5.1.1 <<address>>: no such user`;
    `owner@example.com` is not in `str(exc)`; `__cause__ is None` still holds.
  - An AUTH reply 454 with text `b"4.7.0 Temporary   failure\r\n try later"` gives
    `smtp error 454: 4.7.0 Temporary failure try later`.
  - A 600-character reply is cut to 200 characters of reason.
  - Invalid UTF-8 (`b"\xff 5.7.1 blocked"`) does not raise anything but `SmtpError`, and the reason ends with
    `5.7.1 blocked`.
  - A connection failure is still exactly `smtp error 0`.

Test: `uv run pytest -q tests/unit/test_sinks_mailer_smtp.py`

## Step 3: `/reprocesar` repeats BR-F13 `[inline: picks how the round knows it came from /reprocesar; spec D215 line]`

Files: `src/invoicebot/pipeline/fetch.py`, `src/invoicebot/queue/outbox.py` or `src/invoicebot/pipeline/commands.py`
(whichever carries the marker), `specs/06-business-rules.md`, `tests/integration/test_pipeline_fetch.py` or
`tests/integration/test_commands.py`.

- Today `fetch.py` `_wait_notice` skips BR-F13 when any BR-F13 outbox row exists for the invoice (D215). After this
  step it skips only when the last BR-F13 is newer than the last `/reprocesar` of that invoice; an edit's new round
  still sends nothing. The marker is chosen in the step (e.g. the `REPROCESS_STARTED` reply carries a rule id the
  outbox can be asked about) with no schema change.
- Spec 06 line 114: "once per invoice: a new fetch round after an edit does not send it again (D215); a round
  started by `/reprocesar` does (D232)".
- Tests (`D232:`):
  - Inbox wait, BR-F13 sent; `/reprocesar`; the next round's wait sends BR-F13 again (two BR-F13 rows).
  - `test_inbox_second_wait_sends_no_new_message` still passes unchanged (a later wait in the same round).
  - An edit's new round after BR-F13 sends no second BR-F13 (D215 kept).

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py tests/integration/test_commands.py tests/unit/test_rules_parity.py`

## Step 4: BR-E10 for a lone XML `[inline: user-facing copy, a spec row]`

Files: `src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`, `src/invoicebot/pipeline/intake.py`,
`specs/06-business-rules.md`, `tests/integration/test_intake.py`.

- New rule `BR-E10` (same state column as BR-E07), text along the lines of: `Recibí un XML, pero primero necesito
la foto o el PDF del comprobante. Envíamelo y, si me pide el XML, te lo pido aquí.` (final wording in the step).
- `intake.py` `_refuse_lone_xml` sends BR-E10 under rule id `BR-E10`; nothing else in intake changes.
- Spec 06: the BR-E07 row drops "an XML on its own, D121"; a BR-E10 row after BR-E09 with the backticked text.
- Tests (`D232:`): rewrite `test_lone_xml_gets_br_e07_and_creates_nothing` as `..._gets_br_e10_...` (exact text,
  `status == "stored"`, `invoice_id is None`, rule id `BR-E10`); the caps test for a lone XML
  (`test_lone_xml_refusal_names_the_photo_and_pdf_caps_separately`) is replaced by one that checks BR-E07 still
  names both caps for a real unsupported type, if no such test exists already.

Test: `uv run pytest -q tests/integration/test_intake.py tests/integration/test_cli_rehearse.py tests/unit/test_rules_parity.py`

## Step 5: OCR reads a buyer DNI `[worker]`

Files: `config/parsing_rules.yaml`, `src/invoicebot/extract/parsing_rules.py`, `src/invoicebot/extract/ocr_parse.py`,
`tests/unit/test_extract_ocr_parse.py`.

- `parsing_rules.yaml`: a `dni:` list after `ruc:`, one pattern:
  `'\bD\.?\s?N\.?\s?I\.?\s*[:;.,]?\s*(?:N[°º.]?\s*)?(?P<value>\d{8})(?!\d)'`, with a comment citing D232. If the
  file is copied elsewhere (grep for `parsing_rules`), keep the copies equal.
- `ParsingRules` gains `dni: tuple[ValuePattern, ...]`, loaded and validated exactly as `ruc` is (a named group
  `value` required).
- `ocr_parse.py`: in `_add_rucs`'s `else` branch (no buyer RUC), after the hints, call a new
  `_read_buyer_dni(searched, spans, rules) -> Field | None`: the first match of the `dni` patterns in `searched`;
  its confidence comes from the matched span as `_ruc_matches` does it; flag `inferred`. When found, set
  `fields["num_doc_adq"]` to it and `fields["tipo_doc_adq"] = _ocr_field(DNI_DOCUMENT_TYPE, <same confidence>,
flag="inferred")`. A buyer RUC, when read, always wins and the DNI is not looked for.
- Tests (`D232:`), each through `parse_ocr` with the `rules` fixture:
  - `DNI: 12345678` on a boleta with an issuer RUC and no buyer RUC gives `num_doc_adq` `12345678` and
    `tipo_doc_adq` `1`, both flagged `inferred`; `ruc_emisor` unchanged.
  - Parametrized keyword forms read the same value: `DNI 12345678`, `D.N.I.: 12345678`, `D.N.I. N° 12345678`,
    `dni:12345678`.
  - A buyer RUC on a buyer label line plus a `DNI: 12345678` line: `num_doc_adq` is the RUC and `tipo_doc_adq` `6`.
  - `DNI: 123456789` (9 digits) and `DNI: 1234567` (7 digits) give no `num_doc_adq`.
  - A bare `12345678` with no `DNI` keyword gives no `num_doc_adq`.

Test: `uv run pytest -q tests/unit/test_extract_ocr_parse.py tests/unit/test_extract_parsing_rules.py`

## Step 6: an OCR DNI boleta routes by BR-R10 `[worker]`

Files: `tests/unit/test_routing_router.py`.

- One test (`D232:`, next to `test_route_example_config_owner_dni_boleta_uses_br_r10`): OCR text of a boleta with an
  issuer RUC and `DNI: <the example owner's DNI>` goes through `parse_ocr`, then `route()` with the example config;
  the result is flow `personal_dni` by rule `BR-R10`. A second case with another DNI is unmatched (as
  `..._another_dni_is_unmatched` does it). Reuse that file's fixtures; if `parse_ocr` needs the parsing rules, load
  them as `tests/unit/test_extract_ocr_parse.py`'s `rules` fixture does. Only this file changes.

Test: `uv run pytest -q tests/unit/test_routing_router.py`

## Step 7: the `UNROUTED_BUYER` subject names the document type `[inline: user-facing copy, spec section 3]`

Files: `src/invoicebot/rules/messages_es.py`, `src/invoicebot/pipeline/route.py`, `specs/06-business-rules.md`,
`tests/integration/test_pipeline_route.py`, `tests/unit/test_gap_kinds.py`.

- `KIND_DESC["UNROUTED_BUYER"]` `Comprador sin flujo`; `KIND_SUBJECT["UNROUTED_BUYER"]` `{doc_label}
{num_doc_adq}` where `doc_label` is `DNI` for `tipo_doc_adq` `1`, else `RUC`. `_unrouted_sighting` gets the type
  from the reading. Fingerprint unchanged (`unrouted:{num_doc_adq}`), so open gaps keep matching.
- Spec 06: the `UNROUTED_BUYER` row in section 3 and the BR-R06 row ("unknown buyer RUC or DNI").
- Tests (`D232:`): three unrouted DNI-buyer invoices raise one gap whose subject is `DNI <num>`; the RUC case keeps
  `RUC <num>`; parity passes.

Test: `uv run pytest -q tests/integration/test_pipeline_route.py tests/unit/test_gap_kinds.py tests/unit/test_rules_parity.py tests/unit/test_github_issue_text.py`
