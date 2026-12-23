# Receipt reading: roadmap

Goal: a receipt photo is read, filed to the right flow (RK Export, Cignium, own DNI or none) and downloaded without
the sender typing. The bot asks only after every attempt. Proposal page:
<https://claude.ai/artifact/En1NEvCtmiy1cSh2D75FdK>.

Measured by receipts filed with no question. On the live host on 2026-12-23 that was 1 of 7: a reading question on 2,
a flow question on 3, and 2 of 6 downloads ended in `MANUAL_REQUIRED`.

Owner's layer order (2026-12-23): read the fields (photo, QR or a PDF sent by hand), then SUNAT says the receipt
exists, and only then does Perunio try the download.

Each phase gets its own `docs/plan-receipt-reading-<n>.md` when it starts.

| Phase | Stage    | What                                                                                                                                                  | Done when                                                                                              |
| ----- | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| 1     | Read     | Keep every photo and its telemetry; record the baseline                                                                                               | A new photo leaves a replayable case and a record; the baseline is in `specs/spikes/accuracy.md`       |
| 2     | Safety   | Close the wrong-value and wrong-flow holes in today's code (below)                                                                                    | Each hole has a test that holds or flags it                                                            |
| 3     | Read     | QR: zxing first on every variant with both binarizers; "located, checksum failed" reported and never parsed; then the rescue of a bent code (cap 2 s) | The failed live case decodes with a valid checksum; no wrong text on the perturbed set                 |
| 4     | Flow     | Flow from what is already read: the document's buyer checked against it first, then exact own RUC, near-miss with name, own DNI on a boleta           | The rescued case routes with no question; a decoy set shows no wrong flow                              |
| 5     | Read     | More views, every value kept; the helper returns candidates for the unsettled required fields                                                         | The right value is among the candidates for every required field of every kept case, inside the budget |
| 6     | SUNAT    | On a code 0 the next candidate is tried; a count of calls per month                                                                                   | The failed live case is confirmed with no question; calls per receipt stay within the agreed cap       |
| 7     | Ask      | What is still open is asked with candidate buttons, the flow named in the same message                                                                | A partial reading needs one tap, not typing                                                            |
| 8     | Download | Own plan, `docs/plan-receipt-download.md`: Perunio in flow A only after SUNAT code 1; a QR link on an unknown host goes to the owner                  | A SUNAT-confirmed receipt from a new issuer gets its file without the sender                           |
| 9     | Flow     | Priors only: company names and short forms, issuer history to preselect and order                                                                     | Look-alike names always ask; history never decides alone                                               |
| 10    | Read     | A second OCR engine: offline trial on the kept set first, the host last                                                                               | It fixes a kept case, breaks none and fits inside the app container's 900 MiB                          |

Phase 2 fixes, from the reviews of 2026-12-23:

- A SUNAT code 0 that is still 0 after the last re-check flags the fields that have no proof and tells the admins.
- A repaired serie is `inferred`, and the raw form is kept as a second candidate.
- Amounts are confirmed to the cent; a trio off by 0.01 to 0.05 with an OCR member is doubtful. Today a total five
  cents off passes at full confidence (checked by running `corroborate`). This amends R-2.4: count first how many
  correct receipts are a few cents off.
- A SUNAT code 1 does not clear a `conflict` on the number.
- A QR or XML that names one of our RUCs as issuer is a document we issued: refused, never swapped into a purchase.
- No refusal (BR-R08) from an inferred buyer or `tipo`: ask.

Every phase holds: no wrong value goes unflagged, and the helper stays inside its time limit. Both are read from
what phase 1 leaves. Phase 3 can run while phase 1's cases collect; phases 5 to 7 wait for a kept set of real size.

Owner questions, each asked when its phase starts:

- Phase 2: a boleta with no buyer: always flow C, always ask, or by history? A document our own company issued:
  refuse? Does our company ever invoice the employer? A receipt made out to another company: refuse, or allow after
  a second step? The official document names another buyer after routing: hold and ask (recommended)?
- Phase 3: trust a per-issuer QR host suffix (D217), or leave it to phase 4 and the SUNAT check?
- Phase 5: may the helper return candidate values, stored until confirmed (R-9.16)?
- Phase 6: Q12 said alert only, before a pick existed. Cap a receipt at today's four calls, pick included?
- Phase 7: may BR-E01 name the flow before the reading is complete?
- Phase 8: add `perunio` to the live flow A chain (needs a GO; check the secret and credits)? May flow A file the
  row and photo at once when SUNAT confirms, marked "PDF pendiente" (R-5.9)?
- Phase 10: is ONNX Runtime with its models acceptable on the host?
