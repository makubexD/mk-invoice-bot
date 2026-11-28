# Spike: ocr-poor golden set (9t7, D216)

Date: 2026-11-28. Host: the owner's laptop. Branch `feat/ocr-poor` at `6942e4f`, before any D216 code.

## The set

Seven photos of paper receipts, each with a printed QR, kept in `~/.local/share/invoicebot-golden/` (outside the
repo, across sessions). Each one's expected reading (D127) was written by reading the photo, with both RUCs checked
against the mod-11 check digit.

- The owner's 6 WhatsApp photos from the private samples folder: three issuers, daylight, no shadow.
- The La Choza Náutica Minka ticket: a shadow across it and glare on the QR. Live #58, #62 and #63 are the same
  Telegram photo (the three job files have the same SHA-256), so it is one member, not two. It is the member 9t6 called
  #58, so this set is 9t6's set rebuilt.

Expected fields per photo: `ruc_emisor`, `tipo`, `serie`, `numero`, `fecha_emision`, `total`, `igv`, `base`,
`num_doc_adq`.

## Results

`uv run python scripts/accuracy_report.py --set ~/.local/share/invoicebot-golden` with the extraction settings of
`config/example.yaml` (`max_image_px: 2000`, `psm: 4`, `timeout_s: 30`, `review_threshold: 0.8`), which the live
config does not override.

| Run    | Pairs | QR rate     | OCR-only rate | ruc_emisor | tipo | serie | numero | fecha_emision | total | igv | base | num_doc_adq |
| ------ | ----: | ----------- | ------------- | ---------: | ---: | ----: | -----: | ------------: | ----: | --: | ---: | ----------: |
| before |     7 | 71.4% (5/7) | n/a           |        7/7 |  7/7 |   7/7 |    6/7 |           7/7 |   7/7 | 5/7 |  1/7 |         6/7 |
| after  |     7 | 85.7% (6/7) | n/a           |        7/7 |  7/7 |   7/7 |    7/7 |           7/7 |   7/7 | 7/7 |  1/7 |         6/7 |
| final  |     8 | 75.0% (6/8) | n/a           |        8/8 |  8/8 |   8/8 |    8/8 |           8/8 |   8/8 | 8/8 |  2/8 |         6/8 |

- **OCR-only rate is n/a**: every member has a printed QR, so the script's OCR-only rate has nothing to count. The La
  Choza ticket, whose QR does not decode, is scored under the QR rate.
- The row equals 9t6's _after_ row: nothing between 9t6 and this branch changed the reading.

## Revisa noise

A throwaway script (session scratchpad) ran the same helper and counted the fields that are right but still doubtful:
confidence under `review_threshold` or flagged, so the summary lists them in `⚠️ Revisa` although nothing is wrong.

| Run    | Right fields | Right but doubtful | By field                                                                     |
| ------ | -----------: | -----------------: | ---------------------------------------------------------------------------- |
| before |      53 / 63 |                  9 | `serie` 3, `numero` 2, `ruc_emisor` 1, `tipo` 1, `fecha_emision` 1, `base` 1 |
| after  |      56 / 63 |                  6 | `serie` 2, `numero` 2, `ruc_emisor` 1, `fecha_emision` 1                     |

Five of the 9 are the La Choza ticket's; the other 4 come from two of the clean photos. The helper's reading is
counted, before the pipeline's R-2.4 checks, so a failed check would add to it, never take away.

The after row is branch `feat/ocr-poor` at `2e833fb`, same set and settings. No per-field rate dropped. Of the 6
right-but-doubtful fields, 4 are the shadowed ticket's (`ruc_emisor`, `serie`, `numero`, `fecha_emision`) and 2 come
from one clean photo (`serie`, `numero`).

## Live check

Image `2e833fb45ecd` deployed with rollback tag `live-2026-11-28-pre-ocr-poor`; the shadowed ticket sent through the
Telethon client as live #64. Telegram recompresses a sent photo, so #64's bytes differ from the golden member's.

| Check                                 | Result                                                                            |
| ------------------------------------- | --------------------------------------------------------------------------------- |
| `⚠️ Revisa` lists at most 2 fields    | **fail**: 4 stored fields under 0.8 (`ruc_emisor`, `serie`, `numero`, `fecha`)    |
| BR-R04 does not ask for the own buyer | pass: buyer source `padron`, confidence 0.80                                      |
| A doubtful número asked by its button | not reached: #64 matched #62's key and was cancelled by BR-E04 before the summary |

Rolled back to `live-2026-11-28-pre-ocr-poor`. The summary was read from #64's stored reading, since BR-E04 cancels
before it is sent. All four doubtful fields were right.

Two causes, verified offline on #64's own bytes:

- **The padrón never saw the issuer hint.** `merge.best_of_reads` took `ruc_emisor` from a retry pass, but
  `nombre_emisor` stays the kept read's (step 12's `shortcut:`), and the kept read had no RUC, so no hint. Carrying
  the hint with the issuer gives a window ratio of 1.0 against the padrón name, which would confirm `ruc_emisor`.
- **Even then 3 fields stay doubtful**: `serie` and `numero` at 0.61 (one read, the pair's lower confidence) and
  `fecha_emision` at 0.72. Nothing in D216 confirms them on this ticket: its QR does not decode, and no step corroborates
  the date or the número.

## Variant comparison

Before choosing the fix, each candidate ran as a throwaway patch over the same 8 photos: the set plus #64's bytes as
Telegram delivered them (`live-64-tg`). Each reading went through the helper, the live padrón's issuer name and the
pipeline's doubtful rule. Every run repeated exactly; V0 reproduced live #64 (4 doubtful fields).

| Variant                                   | Right and sure | Right but doubtful | Wrong but sure | Largest Revisa |
| ----------------------------------------- | -------------: | -----------------: | -------------: | -------------: |
| V0: branch at `2e833fb`                   |             39 |                  9 |              0 |              4 |
| V1: the issuer name moves with the issuer |             40 |                  8 |              0 |              3 |
| V2: V1 + two passes that agree confirm    |             42 |                  6 |              0 |              3 |
| V3: V1 + `review_threshold` 0.7           |             44 |                  4 |              0 |              2 |

- On #64 the passes really disagree: 3 reads of the serie/número pair give 3 different pairs, and of 4 date reads 3
  give one date and 1 another, the right one being the 1. A majority vote would pick the wrong date.
- V2 gains only on a clean photo and keeps the #58 risk (every pass misreading the same digit alike), so it stays out.
- V3 reaches 2 only by showing the disputed date as sure; "wrong but sure" stays 0 only because the best pass happened
  to be right. The set has no wrong required reads, so it cannot show that risk.
- Chosen: V1, plus a disagreement between passes flagged `conflict` (plan steps 17 and 18). On this ticket 3 Revisa
  fields is the honest result; the target becomes "every Revisa field is doubtful or disputed".

## Final measurement and live check

Branch `feat/ocr-poor` at `2bddefc` (V1 plus the `conflict` flag), same settings. The set now holds 8 photos: the 7
above plus `live-64-tg`. `padron.yaml` beside the set maps its 4 issuers to their names in the live padrón, and the
report ran with `--padron`. The _final_ row above is that run.

- The two shadowed members (`live-63`, `live-64-tg`) are the 2 QR misses and the 2 `num_doc_adq` misses: the helper reads no buyer there, and the pipeline fills it from the padrón later. Over the first 7 photos the row
  equals the _after_ row, so no per-field rate dropped. `base` gains `live-64-tg`'s.
- The script prints `pass: no` because its R-2.9 gate needs OCR-only members and the set has none (the OCR-only rate
  above is n/a, as before).
- Revisa line: `right-but-doubtful 8, wrong-but-sure 0, largest 6`. The 8 are `serie` 3, `numero` 3, `fecha_emision`
  2: 6 on the two shadowed members, 2 on `photo-1`. On each shadowed member all three are flagged `conflict`, so every
  doubtful field of theirs is disputed.

| Run   | Right fields | Right but doubtful | Wrong but sure | By field                                 |
| ----- | -----------: | -----------------: | -------------: | ---------------------------------------- |
| final |      64 / 72 |                  8 |              0 | `serie` 3, `numero` 3, `fecha_emision` 2 |

Live: image `2bddefcf97dd` deployed, rollback tag `live-2026-11-28-pre-ocr-poor`. #63's photo sent again through the
Telethon client became live #65. Telegram delivered the same bytes as #64 (same SHA-256 as `live-64-tg`).

| Check                                          | Result                                                                                     |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------ |
| BR-E04 cancels #65 as #62's duplicate          | pass: `CANCELLED`, the duplicate reply names #62                                           |
| BR-R04 does not ask for the own buyer          | pass: buyer source `padron`, confidence 0.80                                               |
| Every stored Revisa field doubtful or disputed | pass: 3 fields, `serie` 0.61, `numero` 0.61, `fecha_emision` 0.72, each flagged `conflict` |
| Stored Revisa equals the report's list         | pass on the stored fields; the report lists 3 more (below)                                 |
| A doubtful número asked by its button          | **pending**: needs the same ticket from another angle that reaches the summary             |

The report's list for #65's bytes adds `nombre_emisor`, `nombre_adq` and `num_doc_adq_unchecked`. All three are
inferred and below 0.8, and none of them is in the stored reading: they are the OCR hints the pipeline drops
(`without_hints`) before saving it. They are not scored, so `right-but-doubtful` was unaffected, but `largest` counted
them and printed 6 where the summary shows 3. The live check passes, so the image stays deployed.

The finish review moved the hint stripping into `extract/fields.py`, and the report now uses it too. Rerun on the same
set: `right-but-doubtful 8, wrong-but-sure 0, largest 3`, the same as #65's stored Revisa.

## 9t9 follow-ups (D217)

Date: 2026-11-28. Branch `feat/ocr-followups`. `scripts/accuracy_report.py` on the same private golden set (8 pairs)
and padrón, before step 3 and after step 8. The two runs print the same lines:

```text
accuracy report: 8 pair(s), 2026-11-28
qr rate: 75.0%
ocr-only required-field rate: 0.0%
per-field rates:
  base: 25.0% (2/8)
  fecha_emision: 100.0% (8/8)
  igv: 100.0% (8/8)
  num_doc_adq: 75.0% (6/8)
  numero: 100.0% (8/8)
  ruc_emisor: 100.0% (8/8)
  serie: 100.0% (8/8)
  tipo: 100.0% (8/8)
  total: 100.0% (8/8)
revisa: right-but-doubtful 8, wrong-but-sure 0, largest 3
pass: no
```

No field rate moved, wrong-but-sure stays 0 and right-but-doubtful stays 8, so the golden set's QR readings come from
a pipe payload or a listed host, and none of its 8 right-but-doubtful fields was date-age noise. `pass: no` is still
only the R-2.9 OCR-only gate (the set has no OCR-only member).
