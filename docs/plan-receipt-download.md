# Receipt download: roadmap

Phase 8 of `docs/plan-receipt-reading.md`, split in two. It is drafted before phases 5 to 7 finish because those wait
for a set of real kept photos and this one does not.

| Phase | What                                                                                               | Done when                                                                               |
| ----- | -------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| 1     | Perunio runs only after SUNAT code 1; flow A gets `perunio`; the owner hears of an unknown QR link | A SUNAT-confirmed receipt from a new issuer gets its file without the sender            |
| 2     | R-5.9: a flow A receipt SUNAT confirmed is filed at once as "PDF pendiente"                        | The row exists before the PDF, and a PDF that arrives later is attached to the same row |

Phase 1 is built (`docs/plan-receipt-download-1.md`, 2026-12-23, D250, BR-F31). Its "After merge" host steps, `perunio`
in the live flow A among them, wait for the owner's GO, so row 1's "done when" is not proven yet. The link of BR-F31
is plain text since D253 (`docs/plan-blocked-link-plain.md`). The bot following such a link by itself is D254
(`docs/plan-qr-link-autolearn.md`), planned and not built.

Phase 2 is large: today a sender's upload is accepted only in `MANUAL_REQUIRED`, the fetch job stops outside
`FETCHING_DOCS`, and delivery deletes the local files. Its plan is `docs/plan-receipt-download-2.md`.

Phase 2 is built (`docs/plan-receipt-download-2.md`, 2026-12-23, D251, BR-D30), with `deliver_without_docs` off. Turning
it on in the live flow A got the owner's GO on 2026-12-23; the follow-ups (BR-D31, the purge report) are built
(`docs/plan-early-row-followups.md`), and its host steps turn the switch on after the merge.
