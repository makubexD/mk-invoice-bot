# Spike: sharp-photo measurement (9t13, D222)

Run 2026-11-29 on the private golden set (11 pairs, outside the repo) with
`scripts/accuracy_report.py --set <set> --padron <padrón>`. The private padrón now also holds the profile's own two
RUCs (owner and work) with their padrón names, so the baseline at `main` can see live #70's error: before this, the
padrón had no row for the owner and the baseline read wrong-but-sure 0. Rates only; no values from the set.

| measure                      | `main` (no own-buyer step) | HEAD (`--own-ruc` owner, work) |
| ---------------------------- | -------------------------- | ------------------------------ |
| qr rate                      | 54.5%                      | 54.5%                          |
| ocr-only required-field rate | 0.0%                       | 0.0%                           |
| base                         | 45.5% (5/11)               | 45.5% (5/11)                   |
| fecha_emision                | 100.0% (11/11)             | 100.0% (11/11)                 |
| igv                          | 90.9% (10/11)              | 90.9% (10/11)                  |
| num_doc_adq                  | 54.5% (6/11)               | 63.6% (7/11)                   |
| numero                       | 90.9% (10/11)              | 90.9% (10/11)                  |
| ruc_emisor                   | 90.9% (10/11)              | 90.9% (10/11)                  |
| serie, tipo, total           | 100.0% (11/11)             | 100.0% (11/11)                 |
| revisa right-but-doubtful    | 15                         | 16                             |
| revisa wrong-but-sure        | **1**                      | **0**                          |
| revisa largest (one pair)    | 3                          | 5                              |
| pass                         | no                         | no                             |

At `main` the one wrong-but-sure field is live #70's `ruc_emisor`: the owner's RUC, confirmed by the padrón at
confidence 1.0. At HEAD `ruc_emisor` for #70 is missing instead, so the rate stays 10/11 while the field is asked for
(BR-E01), and the owner's RUC is the buyer, which raises `num_doc_adq` to 7/11.

`live-70-file` at HEAD, field by field:

| field         | result          |
| ------------- | --------------- |
| ruc_emisor    | missing (asked) |
| num_doc_adq   | right, doubtful |
| serie, numero | right, doubtful |
| fecha_emision | right, doubtful |
| tipo          | right           |
| base, total   | right           |
| igv           | missing         |

`pass: no` in both runs comes from the existing bars (QR rate and the OCR-only rate), not from wrong-but-sure; the
candidates named in the plan's "Not in this phase" (La Choza QR, IGV misread, padrón-assisted RUC repair) are what
would move them.
