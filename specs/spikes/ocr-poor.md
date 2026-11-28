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

- **OCR-only rate is n/a**: every member has a printed QR, so the script's OCR-only rate has nothing to count. The La
  Choza ticket, whose QR does not decode, is scored under the QR rate.
- The row equals 9t6's _after_ row: nothing between 9t6 and this branch changed the reading.

## Revisa noise

A throwaway script (session scratchpad) ran the same helper and counted the fields that are right but still doubtful:
confidence under `review_threshold` or flagged, so the summary lists them in `⚠️ Revisa` although nothing is wrong.

| Run    | Right fields | Right but doubtful | By field                                                                     |
| ------ | -----------: | -----------------: | ---------------------------------------------------------------------------- |
| before |      53 / 63 |                  9 | `serie` 3, `numero` 2, `ruc_emisor` 1, `tipo` 1, `fecha_emision` 1, `base` 1 |

Five of the 9 are the La Choza ticket's; the other 4 come from two of the clean photos. The helper's reading is
counted, before the pipeline's R-2.4 checks, so a failed check would add to it, never take away.
