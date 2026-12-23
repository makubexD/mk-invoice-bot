# Receipt reading: roadmap

Goal: a receipt photo is read without asking the sender to type, so SUNAT validation and the file downloads run on
their own. Proposal page: <https://claude.ai/artifact/En1NEvCtmiy1cSh2D75FdK>.

Each phase gets its own `docs/plan-receipt-reading-<n>.md` when it starts.

| Phase | What                                            | Done when                                                         |
| ----- | ----------------------------------------------- | ----------------------------------------------------------------- |
| 1     | Keep every photo and its first reading; measure | A new receipt leaves a replayable case; a baseline is recorded    |
| 2     | Read a bent QR (straighten, decode again)       | The live case that failed decodes with a valid checksum           |
| 3     | Crop to the paper and zoom before giving up     | The live case reads all required fields; no saved case gets worse |
| 4     | Name the flow early; offer candidate buttons    | A partial reading needs one tap, not typing                       |
| 5     | Match a flow by company name                    | Look-alike names always ask                                       |
| 6     | A second OCR engine, silent trial first         | It fixes a saved case, breaks none and fits the 2 GB host         |

The order differs from the proposal page: the reading fixes come before the chat and name work, because the two
reviews of the failed live receipt found the fault in the reading.

Every phase holds: no wrong value goes unflagged, and the extract helper stays within its time limit.

Owner questions, each asked when its phase starts:

- Phase 4: may the helper return candidate values (R-9.16)? May BR-E01 name the flow before the reading is complete?
- Phase 6: is ONNX Runtime with its models acceptable on the host?
