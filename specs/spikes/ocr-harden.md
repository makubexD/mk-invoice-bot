# Spike: ocr-harden golden set (9t6, D212)

Date: 2026-11-27. Host: the owner's laptop. Branch `feat/ocr-harden` at `74c2932`, before any D212 code.

## The set

Seven photos of paper receipts, all billed to an employer (flow B), each with a printed QR. Each one's expected
reading (D127) was written by reading the photo. Photos and expected files stay in the session scratchpad, never in
the repo.

- The owner's 6 WhatsApp photos from the private samples folder: three issuers, daylight, no shadow.
- Live #58's Telegram photo (1080 × 1920): a shadow across the ticket and glare on the QR's centre.
- Live #56's photo was gone: its `/data/tmp` job directories held no file by the time this ran, so it is not in the
  set.

Expected fields per photo: `ruc_emisor`, `tipo`, `serie`, `numero`, `fecha_emision`, `total`, `igv`, `base`,
`num_doc_adq`.

## #58, pass by pass

Probing the live helper on #58's photo (from the plan, aggregates only):

- **QR**: not decoded. Glare covers its centre; CLAHE, adaptive threshold, shadow division and 2x upscaling, on the
  full photo and on a crop, decode nothing.
- **RUC emisor**: every pass reads the keyword-anchored RUC with one or two confusable characters, so `\d{11}` never
  matches. One pass's text, mapped `U/O/D/Q→0`, `I/L/|→1`, `/→7`, gives the printed RUC, which passes the check digit
  and is the only candidate in the live padrón.
- **Número**: the best pass (fewest missing fields) read it at 0.18 and wrong; another pass read it at 0.61 and right.
  D200 keeps the best pass whole, so the better value was dropped.
- **Fecha**: the first pass read it right but with spaces after the separators, which the date pattern refuses; the
  other passes misread one year digit at confidence 0.0, and that value was kept.
- **Buyer RUC**: misread by a digit swap no character map fixes (out of scope; routing asks per BR-R04).

## Results

`uv run python scripts/accuracy_report.py --set <scratch dir>` with the live extraction settings (`max_image_px: 2000`,
`psm: 4`, `timeout_s: 30`; `config/example.yaml` holds the same values).

| Run    | Pairs | QR rate     | OCR-only rate | ruc_emisor | tipo | serie | numero | fecha_emision | total | igv | base | num_doc_adq |
| ------ | ----: | ----------- | ------------- | ---------: | ---: | ----: | -----: | ------------: | ----: | --: | ---: | ----------: |
| before |     7 | 71.4% (5/7) | n/a           |        6/7 |  7/7 |   7/7 |    6/7 |           6/7 |   7/7 | 5/7 |  0/7 |         6/7 |
| after  |     7 | 71.4% (5/7) | n/a           |        7/7 |  7/7 |   7/7 |    6/7 |           7/7 |   7/7 | 5/7 |  1/7 |         6/7 |

- **OCR-only rate is n/a**: every member has a printed QR, so the script's OCR-only rate (members without a QR) has
  nothing to count and prints `0.0%`. #58, whose QR does not decode, is scored under the QR rate.
- **#58 alone**: right on `tipo`, `serie` and `total`; wrong or missing on `ruc_emisor`, `numero`, `fecha_emision`,
  `igv`, `base` and `num_doc_adq`. Apart from `base`, every other miss in the row but one `igv` is #58's.
- **`base` is 0/7 before**: no reading of the set gives the taxable base the receipt prints, the 6 clean photos included. It
  is not a required field and is outside this plan; noted for a later look.

The after run is the branch at step 7 (`D212` items 1 to 5 in). No per-field rate dropped. #58 now reads `ruc_emisor`
(repaired, flagged `inferred`), `fecha_emision` and `base` right; `numero`, `igv` and `num_doc_adq` are still wrong.
The 6 clean photos read the same as before.

## #58 after, pass by pass

The helper probe re-run on #58's photo, each pass alone (R right, W wrong, - not read; confidence; `i` inferred):

| Pass                   | ruc_emisor | tipo     | serie  | numero | fecha_emision | total  |
| ---------------------- | ---------- | -------- | ------ | ------ | ------------- | ------ |
| first (binarized)      | -          | R 0.15   | -      | -      | R 0.72        | R 0.92 |
| 1 deskewed             | -          | R 0.68   | R 0.31 | W 0.31 | -             | -      |
| 2 upscaled             | -          | R 0.18 i | R 0.18 | W 0.18 | W 0.00        | -      |
| 3 upscaled, block mode | R 0.69 i   | R 0.78   | R 0.43 | W 0.43 | W 0.00        | -      |
| 4 crop                 | -          | R 0.56   | R 0.61 | R 0.61 | -             | R 0.97 |
| 5 crop                 | -          | -        | -      | -      | W 0.00        | -      |
| helper keeps           | R 0.69 i   | R 0.78   | R 0.43 | W 0.43 | R 0.72        | R 0.92 |

- **Finding: the retries stop before the pass that reads the número right.** The retry loop runs only while a
  required field is missing (D198). Before D212 the RUC was never read, so every pass ran; now pass 3 repairs it,
  nothing is missing, and pass 4 (the only one with the right número, at 0.61) never runs. Best-of-passes keeps pass
  3's número at 0.43: wrong, but below `review_threshold`, so the summary lists it under `⚠️ Revisa` (D80, D189)
  rather than showing it as read. Live row (b) of step 9, "número right", would fail as the branch stands.

## Live check (step 9)

Live #59, 2026-11-27: the branch at `ebaeccf` deployed live, and the owner resent the La Choza Náutica Minka ticket on
Telegram (flow A). No QR decoded; OCR only.

| Row | Check                                            | Result                                                                         |
| --- | ------------------------------------------------ | ------------------------------------------------------------------------------ |
| a   | issuer RUC repaired, found in the padrón, named  | pass: `inferred`, confidence 0.69, razón social from the padrón                |
| b   | número and fecha right                           | fecha right (0.72); número wrong at 0.43, the step 8 finding                   |
| c   | a field below the threshold is shown as doubtful | not reached: the route asked BR-R03 first; moved to step 16                    |
| d   | routes to RK Export or asks BR-R04               | **fail**: asked BR-R03 ("boleta sin datos" on a factura); D213, steps 10 to 15 |
| e   | the fetch step and the printed consulta URL      | no printed URL read (`printed_url` empty), so nothing was fetched              |
| f   | flow B untouched                                 | pass: no flow B code changed on the branch, no flow B invoice since the deploy |

- **Why (d) failed**: every one of #59's six passes reads the buyer RUC 2 or 3 digits off, so it fails the check digit
  and no buyer is kept; with no buyer, routing is BR-R03, not BR-R04. Three passes read the buyer name close to the
  padrón's razón social for `owner.ruc`; two put the `CLIENTE:` label after other text on its line, which the
  line-anchored `buyer_label` misses. D213 (owner, 2026-11-27) infers the buyer only when a near RUC and the name
  agree.

## Live check of D213 (step 16)

Live #61 and #62, 2026-11-28: the branch at `b0ea5fa` deployed live; the owner cancelled #59 and resent the same La
Choza Náutica Minka photo (byte for byte, flow A). #61 was cancelled after the review below and the photo resent as
#62 to walk the happy path one message at a time. No QR decoded; OCR only.

| Row | Check                                             | Result                                                                                                                                                        |
| --- | ------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| a   | BR-R04 asks with RK Export (Drive) pre-selected   | pass: the inferred buyer RUC is the printed one; the owner answered [Sí]                                                                                      |
| b   | the issuer reads as in step 9                     | pass: `inferred`, 0.69, razón social from the padrón                                                                                                          |
| c   | a cleanly read buyer RUC still routes silently    | pass offline only: the golden set's 6 clean photos read the buyer at 0.94 to 1.0, not inferred, so BR-R04's condition is false; no live flow A photo was sent |
| d   | flow B untouched                                  | pass: no flow B code changed on the branch, no flow B invoice since the deploy                                                                                |
| e   | after confirming, a doubtful field shows doubtful | pass: the wrong número (0.43) is listed under `⚠️ Revisa`; [✏️ Corregir] with `numero=…` stored it as `user` and re-ran the fetch chain                       |

Golden set re-run (step 8's set and command, branch at `b0ea5fa`): the same per-field rates as step 8's after row; no
rate dropped.

Findings for the next phase (owner goals, 2026-11-28: read poor photos better; ask for exactly the fields missing,
interactively; reach the printed site even when the store has no portal entry, and prefill it):

- **Buyer RUC unread, asked by design.** Every pass misses the buyer RUC digits (printed lighter); D213 matches it by a
  near RUC and the `CLIENTE:` name, so BR-R04 asks even though the match is right. Candidate D213 amendment: route
  silently when the inferred buyer is `owner.ruc` and the name matches the padrón at ≥ 0.9 (owner to decide).
- **Printed URL unread.** The anchor line reads as `Coteidta CPE cm:`, so `printed_url_anchor` never matches and the
  strip re-read never runs; a targeted 2x re-read of the bottom band gives fragments only. The receipt crop keeps
  1535 of 1920 rows and cuts the bottom of the ticket, where the URL is. With no URL, [🔗 Enseñar el portal] falls to
  BR-F02, whose text names `Consulte su comprobante en…` where this ticket prints `Consulta CPE en:`.
- **QR not decoded**: the shadow line crosses it; 18 contrast and upscale variants of the QR region decode nothing.
- **A wrong número blocks the mailbox fetch**: `email_inbox` matches attachment names on serie-número, so before the
  correction it could never find this invoice.
- **Revisa is noisy**: 8 fields listed, one wrong; the buyer fields stay listed after the owner confirmed them on
  BR-R04, and tipo, base and the buyer document are named but not shown.
- **A correction restarts the fetch round**: the summary and BR-F13 are posted again, while the first BR-F13 keeps its
  live buttons; [✏️ Corregir] and [✏️ Lo escribo] can both be open with no sign which one a text answers.
- **Spec drift**: BR-E09 (`06`) and R-2.x (`02`, line 75) still say a required field below `review_threshold` goes to
  `CONFIRMING`; since D80, D126 and D189 the code lists it under `⚠️ Revisa` and the invoice goes on.

## Live check of smart-edit (D215, step 15)

Image `212a8ea6bced`; rollback tag `live-2026-11-28-pre-smart-edit`. The owner resent #62's photo as #63; the field
steps ran through Telegram Web driven by Claude in Chrome. No QR decoded; OCR only.

| #   | check                                    | result                                                                                                                     |
| --- | ---------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| a   | own buyer routes without BR-R04          | fail, by threshold: the read name scored 0.867 against the padrón name, under `MIN_OWN_BUYER_NAME_RATIO` 0.9; BR-R04 asked |
| b   | `⚠️ Revisa` shows the values             | pass: six fields, each with its value; after [Sí] the buyer is no longer listed under Revisa or Deducido                   |
| c   | tap a field, then correct one            | pass: [✏️ número] sent BR-E09 with `✅ 2890`; `numero=2830` re-routed and found #62 (BR-E04, #63 cancelled)                |
| d   | one BR-F13                               | pass: one BR-F13 summary in the outbox after the fetch round                                                               |
| e   | BR-F13 buttons BR-S02 while a field asks | fail: [📎] answered while `numero` was pinned, because `handle_press` clears the pin before `send_pdf` checks it           |

No rollback: (a) is the OCR read, not the smart-edit code, and (e) is fixed in the finish review. The stale `✅ 2890`
after (e) answered BR-S02 as a callback toast.

Diagnosis of #63 by re-running the helper on the photo (aggregates; the next phase, `ocr-poor`, takes them up):

- **QR**: detected in every variant, never decoded (about 4 px a module, glare and shadow; zxing checksum error). More
  than 200 decoder and preprocessing combinations, the WeChat detector included, read nothing; a fitted-grid sampler
  read it once in 450 tries. Its payload is a URL whose query names type, serie, número, date, buyer and total, and
  `parse_qr_payload` keeps only the URL.
- **Retries stop early**: `_retries` stops once no required field is missing; the crop pass that reads número right
  (0.61) never ran.
- **Amount labels**: Tesseract reads `IGV` as `TGV` and `OP. GRAVADA` as `DP. GRAVADA`, so IGV is never found and the
  totals check passes without checking.
- **Nothing confirms a field**: base + IGV = total, the SUB TOTAL, card and amount-in-words lines, the serie letter
  against the header, and the issuer's check digit with its padrón name all agree on this ticket and none lowers
  Revisa, which would drop from eight fields to two.
- **Own buyer**: 485 valid RUCs lie within two digits of the read; the owner scores 0.867 and the best other 0.381. A
  margin over that neighbour set, or an exact valid read of `owner.ruc`, replaces the fixed 0.9.
