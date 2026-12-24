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
| 1 ✅  | Read     | Keep every photo and its telemetry; record the baseline                                                                                               | A new photo leaves a replayable case and a record; the baseline is in `specs/spikes/accuracy.md`       |
| 2 ✅  | Safety   | Close the wrong-value and wrong-flow holes in today's code (below)                                                                                    | Each hole has a test that holds or flags it                                                            |
| 3 ✅  | Read     | QR: zxing first on every variant with both binarizers; "located, checksum failed" reported and never parsed; then the rescue of a bent code (cap 2 s) | The failed live case decodes with a valid checksum; no wrong text on the perturbed set                 |
| 4 ✅  | Flow     | Flow from what is already read: the document's buyer checked against it first, then exact own RUC, near-miss with name, own DNI on a boleta           | The rescued case routes with no question; a decoy set shows no wrong flow                              |
| 5     | Read     | More views, every value kept; the helper returns candidates for the unsettled required fields. Tilted views built (D249); candidates wait             | The right value is among the candidates for every required field of every kept case, inside the budget |
| 6     | SUNAT    | On a code 0 the next candidate is tried; a count of calls per month                                                                                   | The failed live case is confirmed with no question; calls per receipt stay within the agreed cap       |
| 7     | Ask      | What is still open is asked with candidate buttons, the flow named in the same message                                                                | A partial reading needs one tap, not typing                                                            |
| 8     | Download | Own plan, `docs/plan-receipt-download.md`: Perunio in flow A only after SUNAT code 1; a QR link on an unknown host goes to the owner                  | A SUNAT-confirmed receipt from a new issuer gets its file without the sender                           |
| 9     | Flow     | Priors only: company names and short forms, issuer history to preselect and order                                                                     | Look-alike names always ask; history never decides alone                                               |
| 10    | Read     | A second OCR engine: offline trial on the kept set first, the host last                                                                               | It fixes a kept case, breaks none and fits inside the app container's 900 MiB                          |

Phase 3 follow-up, built 2026-12-24 (D252, `docs/plan-qr-rescue-any-variant.md`): on the live host the rescue never
ran for cases #104 to #106, because the size cap leaves the checksum failure on the upscaled and rotated views only.
The rescue now starts from every position the code was located at, on any view.

Phase 2 fixes, from the reviews of 2026-12-23:

- A SUNAT code 0 that is still 0 after the last re-check flags the fields that have no proof and tells the admins.
- A repaired serie is `inferred`, and the raw form is kept as a second candidate.
- Amounts are confirmed to the cent; a trio off by 0.01 to 0.05 with an OCR member is doubtful. Today a total five
  cents off passes at full confidence (checked by running `corroborate`). This amends R-2.4: count first how many
  correct receipts are a few cents off.
- A SUNAT code 1 does not clear a `conflict` on the number.
- A QR that names one of our RUCs as issuer is a document we issued: refused, never swapped into a purchase. (An XML
  must match the issuer already read, so it never sets one.)
- No refusal (BR-R08) from an inferred buyer or `tipo`: ask.

Every phase holds: no wrong value goes unflagged, and the helper stays inside its time limit. Both are read from
what phase 1 leaves. Phase 3 can run while phase 1's cases collect; phases 5 to 7 wait for a kept set of real size.
One exception (owner, 2026-12-23, D249): the tilted views of phase 5.

Owner answers (2026-12-23), binding on each phase's plan:

- Phase 2: a boleta with no buyer printed is always asked; history may only preselect.
- Phase 2: a document our own company issued is refused with a message. The company never invoices the employer.
- Phase 2: a receipt made out to another company is refused, naming the buyer read, with a correct-the-buyer button.
- Phase 2: an official document that names another buyer stops the invoice and asks; nothing is filed or mailed.
- Phase 3 (D217): no trust for a per-issuer QR host suffix; the SUNAT check confirms.
- Phase 5: the helper may return candidate values, kept until the invoice is confirmed or cancelled, never logged.
- Phase 6 (changes Q12): a receipt costs at most four SUNAT calls, candidates included; the alert stays.
- Phase 7: BR-E01 names the flow in the same message.
- Phase 8: add `perunio` to the live flow A chain, after building the only-after-SUNAT-code-1 gate, ahead of the
  other download work; check the secret and credits first.
- Phase 8 (R-5.9): a flow A receipt SUNAT confirmed is filed at once, marked "PDF pendiente"; the PDF is attached
  when it arrives.
- Phase 10: try the second engine offline on the kept set first; decide on the host after the results.
