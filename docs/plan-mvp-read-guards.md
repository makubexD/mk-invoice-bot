# Plan: 9t21 `read-guards`

Roadmap: `docs/plan-mvp.md`, row 9t21. Branch: `feat/read-guards`. Decision: D227 (step 1).

From the 2026-11-29 roadmap audit (carry-overs of the `ocr-buyer`, `portal-guide` and `portal-url`
reviews, and Telegram T1): places where a reading is filled or trusted from the wrong evidence. Paths are under
`src/invoicebot/` unless they start with `tests/` or `specs/`.

1. D199 swaps after the QR merge (`pipeline/extract.py` calls `extract/parties.with_own_buyer`), so an OCR reading
   whose two RUCs are crossed while the QR had them right keeps `conflict` on both after the swap and goes to review
   for nothing.
2. D199 also swaps when the buyer is a DNI (`tipo_doc_adq` 1), making an 8-digit issuer.
3. D200 fills `tipo` on its own (`extract/merge.best_of_reads`), so a kept `F001` without `tipo` can take `03` from a
   read that saw a `B` serie.
4. D210/D211 let a QR win with one agreeing anchor (`extract/merge._contradicts`), and `ruc_emisor` is the same for
   every ticket of a store, so another ticket's QR from the same store is taken silently.
5. SUNAT look-alikes (`sunat.gob.pe.<other>`, `5unat.gob.pe`) can be offered as portal candidates
   (`pipeline/portal_guess`): only `is_sunat_host` (the domain or a subdomain) is refused.
6. A Telegram `.xml` sent as `application/octet-stream` is refused (`channels/telegram/parse._document_content`).

Defaults taken without the owner (D227 records them; change them in review):

- (1) fixed in `merge`, which needs no own RUCs: when the OCR's issuer is the QR's buyer and the OCR's buyer is the
  QR's issuer, the OCR's two RUC fields swap before the merge, so both are then confirmed.
- (2) a buyer counts as a RUC only when it is 11 ASCII digits and its `tipo_doc_adq` is absent or `6`; an own issuer
  with any other buyer takes the D222 path (own RUC becomes the buyer, the issuer is asked for), the read buyer is
  dropped.
- (3) when the result has a `serie`, another read's `tipo` is a candidate only when that read gives the same `serie`;
  with no `serie` in the result, as today.
- (4) `ruc_emisor` corroborates only when it is the only shared anchor; when `total` or `fecha_emision` is shared too,
  one of those must agree.
- (5) a host is SUNAT-like when one of its labels, with the digit and letter look-alikes folded (`0`→`o`, `1`→`l`,
  `5`→`s`, `8`→`b`, `vv`→`w`, `rn`→`m`), is `sunat`; such a strip gives no candidate and no candidate host may be
  one.
- (6) Telegram only: `application/octet-stream` with a file name ending `.xml` (any case) is an `xml` attachment
  stored as `application/xml`; the XML parser still validates the content.

Not in this phase: swapping the name hints with the RUCs (D199 never did); `5unat.gob.pe` typed by the owner as a
correction (BR-F15 typed path, `pipeline/portal_check`); an octet-stream `.xml` on WhatsApp.

## Step 1: D227 and the spec lines `[inline: spec and decision text]`

Files: `specs/05-open-questions.md`.

- D227 row after D226 with items 1–6 and the defaults above; it amends D199 (items 1, 2), D200 (3), D210 and D211 (4)
  and D192 (5). Each amended row gets `(amended by D227)` after its title, as D210 has `(amended by D211)`.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: crossed RUC roles take the QR's before the merge `[worker]`

Files: `src/invoicebot/extract/merge.py`, `tests/unit/test_extract_merge.py`.

- New private `_with_qr_roles(ocr: Reading, qr: Reading) -> Reading`: when `ocr` and `qr` both give `ruc_emisor` and
  `num_doc_adq`, the two OCR values differ, `ocr`'s `ruc_emisor` equals `qr`'s `num_doc_adq` and `ocr`'s
  `num_doc_adq` equals `qr`'s `ruc_emisor` (plain string equality after `strip()`), return `ocr` with the two `Field`s
  swapped (each keeps its source, confidence and flag); otherwise return `ocr` itself. Docstring cites D199 and D227.
- `merge` calls it on `ocr` right after the two `None` checks, before `_contradicts`. Update the module and `merge`
  docstrings with one sentence each.
- Tests (docstrings start with `R-2.6, D227:`), using the file's existing reading helpers:
  - OCR issuer `A`, buyer `B`; QR issuer `B`, buyer `A` → merged `ruc_emisor` `B` and `num_doc_adq` `A`, both flag
    `None` and confidence `FULL_CONFIDENCE`.
  - OCR `A`/`B`; QR `B`/`C` (only one crossed), totals agree → `ruc_emisor` is the QR's `B` (source `qr`) and
    `num_doc_adq` the QR's `C` (source `qr`), as before this step.
  - OCR `A`/`B`; QR issuer `B` and no buyer → no swap: `ruc_emisor` follows today's rule (QR's `B`, totals agree),
    `num_doc_adq` stays the OCR's `B`.
  - OCR with no buyer; QR `B`/`A` → no swap, `num_doc_adq` is the QR's `A`.

Test: `uv run pytest -q tests/unit/test_extract_merge.py`

## Step 3: a buyer that is not a RUC is never swapped in `[worker]`

Files: `src/invoicebot/extract/parties.py`, `tests/unit/test_extract_parties.py`.

- In `with_own_buyer`, a read buyer is swapped only when `_is_ruc_buyer(reading)`: `num_doc_adq` is `RUC_LENGTH`
  ASCII digits (`isascii() and isdigit()`) and `tipo_doc_adq` is absent or `RUC_DOCUMENT_TYPE`. An own issuer with
  any other buyer goes to `_own_issuer_as_buyer` (D222), which already overwrites `num_doc_adq` and `tipo_doc_adq`.
  The early return for a buyer that is itself an own RUC stays first. Docstrings cite D227.
- Tests (docstrings start with `R-2.4, D227:`); own RUC `O`, other RUC `R` (11 digits), DNI `D` (8 digits):
  - issuer `O`, buyer `D` with `tipo_doc_adq` `1` → `num_doc_adq` `O` flag `inferred`, `tipo_doc_adq` `6` flag
    `inferred`, no `ruc_emisor`, no `nombre_emisor`.
  - issuer `O`, buyer `R` with `tipo_doc_adq` `1` → same D222 result as the case above.
  - issuer `O`, buyer `R` with `tipo_doc_adq` `6` → swapped: `ruc_emisor` `R`, `num_doc_adq` `O`.
  - issuer `O`, buyer `R` with no `tipo_doc_adq` → swapped.
  - issuer `O`, buyer `12345678901x`-shaped junk (12 characters) with no type → D222 result.

Test: `uv run pytest -q tests/unit/test_extract_parties.py`

## Step 4: `tipo` comes only from a read with the same serie `[worker]`

Files: `src/invoicebot/extract/merge.py`, `tests/unit/test_extract_merge.py`.

- In `best_of_reads`, the `serie`/`numero` pair is decided before `tipo` (move `_SERIE_NUMERO` first in `groups`).
  When the result then has a `serie`, another read is a `tipo` candidate only when it gives a `serie` that
  `same_value("serie", …)` with the result's; `kept` is always the base. With no `serie` in the result, `tipo` is
  chosen as today. Keep `_best_read` under the complexity cap: pass the filtered `others` for `tipo` rather than
  adding another branch inside it. Docstring sentence citing D227.
- Tests (docstrings start with `R-2.6, D200, D227:`):
  - kept `F001`/`12` no `tipo`; other `B001`/`12` with `tipo` `03` at 0.9 → result has no `tipo`.
  - kept `F001`/`12` no `tipo`; other `F001`/`12` with `tipo` `01` at 0.9 → `tipo` `01` from the other read.
  - kept `F001`/`12` no `tipo`; other with `tipo` `03` and no `serie` → no `tipo`.
  - kept with no `serie`/`numero` and no `tipo`; other `B001`/`12` with `tipo` `03` → pair and `tipo` `03` taken.
  - kept `F001`/`12` at 0.5 with no `tipo`; other `B001`/`12` at 0.9 with `tipo` `03` → pair `B001`/`12` and `tipo`
    `03` both from the other read.
  - kept `F001`/`12` with `tipo` `01` at 0.5; other `B001`/`12` with `tipo` `03` at 0.9 and pair at 0.4 → `tipo`
    stays `01`, flagged `conflict` (D216's disagreement flag still sees the other read).

Test: `uv run pytest -q tests/unit/test_extract_merge.py`

## Step 5: the store-wide RUC alone does not let a QR win `[worker]`

Files: `src/invoicebot/extract/merge.py`, `tests/unit/test_extract_merge.py`.

- `_contradicts`: build `shared` as today; `deciding` is the shared anchors other than `ruc_emisor` when there are
  any, else `shared`. Return `bool(deciding) and not any(same_value(*anchor) for anchor in deciding)`. Docstring cites
  D210, D211 and D227.
- Tests (docstrings start with `R-2.6, D210, D227:`); in each, OCR and QR disagree on `serie`:
  - `ruc_emisor` agrees, `total` and `fecha_emision` differ → OCR `serie` kept, flagged `conflict`.
  - `ruc_emisor` agrees, `total` differs, QR has no `fecha_emision` → OCR `serie`, `conflict`.
  - `ruc_emisor` agrees, `total` agrees → QR `serie` (source `qr`).
  - only `ruc_emisor` shared (QR has no `total` and no `fecha_emision`) → QR `serie`.
  - `ruc_emisor` agrees, QR `total` differs but is `inferred`, no QR `fecha_emision` → QR `serie` (only the RUC is
    shared).
  - `ruc_emisor` differs, `fecha_emision` agrees → QR `serie`.
- An existing test that expects a QR win with only the RUC agreeing and `total` or the date disagreeing now expects
  the conflict: change its expectation and cite D227 in its docstring; name it in the summary.

Test: `uv run pytest -q tests/unit/test_extract_merge.py`

## Step 6: SUNAT look-alike hosts are never offered `[worker]`

Files: `src/invoicebot/pipeline/portal_guess.py`, `tests/unit/test_pipeline_portal_guess.py`.

- New `_SUNAT_LABEL = "sunat"`, `_SUNAT_FOLDS = (("vv", "w"), ("rn", "m"), ("0", "o"), ("1", "l"), ("5", "s"),
("8", "b"))` and `_looks_like_sunat(host: str) -> bool`: `is_sunat_host(host)`, or any label of `host.lower()` with
  each fold applied in order equals `_SUNAT_LABEL`. Docstring cites R-5.2 and D227.
- `candidate_urls` and `_is_portal_url` call `_looks_like_sunat` where they call `is_sunat_host` today.
- Tests (docstrings start with `R-5.2, D227:`), `candidate_urls(strip, None, frozenset())`:
  - `sunat.gob.pe.evil.com/x` → `()`.
  - `SUNAT.GOB.PE.EVIL.COM/x` → `()`.
  - `5unat.gob.pe/x` → `()`.
  - `www.sunat.gob.pe/x` → `()` (as today).
  - `misunat.pe/x` → not empty (`sunat` only inside a label).
  - `tienda.pe/x` → not empty, and none of its candidates' hosts has a label folding to `sunat`.

Test: `uv run pytest -q tests/unit/test_pipeline_portal_guess.py`

## Step 7: a Telegram `.xml` sent as octet-stream is kept `[worker]`

Files: `src/invoicebot/channels/telegram/parse.py`, `tests/unit/test_telegram_parse.py`.

- In `_document_content`, when `document_kind(mime)` is `None`, `mime` is `"application/octet-stream"` and the
  document's `file_name` (`_str_field`) ends with `.xml` in any case, the attachment is `kind="xml"` with
  `mime="application/xml"`. Named constants for the two mime strings and the suffix. Docstring cites R-1.4 and D227.
- Tests (docstrings start with `R-1.4, D227:`), through the module's public parse entry and its existing update
  builders:
  - octet-stream, `factura.XML` → one attachment, kind `xml`, mime `application/xml`.
  - octet-stream, `foto.jpg` → no attachment, the text kept.
  - octet-stream, no `file_name` → no attachment.
  - `text/xml`, `factura.txt` → kind `xml` (mime decides, as today).
  - `application/pdf`, `factura.xml` → kind `pdf`.

Test: `uv run pytest -q tests/unit/test_telegram_parse.py`
