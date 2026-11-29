# Spike: ticket-amounts measurement (D223)

Run 2026-11-29 on the private golden set (11 pairs, outside the repo) with
`scripts/accuracy_report.py --set <set> --padron <padrón> --own-ruc <owner> --own-ruc <work>`, the live config's RUCs.
Rates only; no values from the set.

| measure                      | `main`         | HEAD (`c34f24765aac`) |
| ---------------------------- | -------------- | --------------------- |
| qr rate                      | 54.5%          | 81.8%                 |
| ocr-only required-field rate | 0.0%           | 0.0%                  |
| base                         | 45.5% (5/11)   | 54.5% (6/11)          |
| fecha_emision                | 100.0% (11/11) | 100.0% (11/11)        |
| igv                          | 90.9% (10/11)  | 90.9% (10/11)         |
| num_doc_adq                  | 63.6% (7/11)   | 100.0% (11/11)        |
| numero                       | 90.9% (10/11)  | 90.9% (10/11)         |
| ruc_emisor                   | 90.9% (10/11)  | 90.9% (10/11)         |
| serie, tipo, total           | 100.0% (11/11) | 100.0% (11/11)        |
| revisa right-but-doubtful    | 16             | 18                    |
| revisa wrong-but-sure        | **0**          | **0**                 |
| revisa largest (one pair)    | 5              | 8                     |
| pass                         | no             | no                    |

`num_doc_adq` rises because the report now runs the buyer match (the four `live-*` pairs whose buyer was missing at
`main`). The QR rate rises for the same reason: `qr_rate` counts QR pairs with every field right, and the buyer match made three more of them right.

Per pair, the fields that differ between the runs (R right, D right but doubtful, w wrong but doubtful, M missing):

| pair         | `main`                 | HEAD                   |
| ------------ | ---------------------- | ---------------------- |
| live-63      | num_doc_adq M          | num_doc_adq R          |
| live-64-tg   | num_doc_adq M          | num_doc_adq R          |
| live-68-tg   | num_doc_adq M          | num_doc_adq R          |
| live-70-file | base R, igv M, total R | base D, igv w, total D |
| live-71-file | num_doc_adq M          | num_doc_adq R          |
| photo-3      | base M                 | base R                 |

Unchanged in both runs: `photo-1`, `photo-2`, `photo-4`, `photo-5` and `photo-6` still have no base (every other
field right, `photo-1`'s serie and número doubtful); `live-68-tg`'s número is wrong but doubtful; `live-70-file`'s
`ruc_emisor` is missing (asked, D222). On `live-70-file` an IGV is now read but wrong, so the sum fails and base, IGV
and total are all flagged doubtful (the step 8 rule): no field is wrong-but-sure.

## Live check

Image `c34f24765aac` built and deployed with `deploy/deploy-live.sh`; `photo-3.jpg` sent from the owner's chat
through `scripts/e2e_telegram.py send --as-file`.

- #74 accepted, no BR-E04 duplicate. The reply is the usual card (factura, emisor with the padrón name, total), "Leído
  de: texto; QR: RUC del emisor", routed to Trabajo, "Deducido del comprobante: base, tipo de documento del cliente",
  and one Revisa line for `discounts`, then the fetch-failed follow-up (portal unknown, Outlook watch until tomorrow,
  [Enseñar el portal] / [Te envío el PDF]).
- The stored reading has `base` (source `ocr`), with `igv`, `ruc_emisor`, `num_doc_adq`, `tipo_doc_adq` from the QR
  and the rest from OCR; state was `FETCHING_DOCS`.
- Cancelled with [✖️ Anular] (`🚫 Cancelado`); stored state `CANCELLED`.
- Found in passing: the Revisa line names the field by its internal key (`discounts`), not a Spanish label. Not in this
  phase; a follow-up for the reply copy.
