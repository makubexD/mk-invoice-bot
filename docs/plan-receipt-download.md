# Receipt download: roadmap

Phase 8 of `docs/plan-receipt-reading.md`, split in two. It is drafted before phases 5 to 7 finish because those wait
for a set of real kept photos and this one does not.

| Phase | What                                                                                               | Done when                                                                               |
| ----- | -------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| 1     | Perunio runs only after SUNAT code 1; flow A gets `perunio`; the owner hears of an unknown QR link | A SUNAT-confirmed receipt from a new issuer gets its file without the sender            |
| 2     | R-5.9: a flow A receipt SUNAT confirmed is filed at once as "PDF pendiente"                        | The row exists before the PDF, and a PDF that arrives later is attached to the same row |

Phase 2 is large: today a sender's upload is accepted only in `MANUAL_REQUIRED`, the fetch job stops outside
`FETCHING_DOCS`, and delivery deletes the local files. It gets `docs/plan-receipt-download-2.md` when it starts.
