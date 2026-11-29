# Spike: ticket-base measurement (D224)

Run 2026-11-29 on the private golden set (11 pairs, outside the repo) with
`scripts/accuracy_report.py --set <set> --padron <padrón> --own-ruc <owner> --own-ruc <work>`, the live config's RUCs,
each run under `/usr/bin/time -f %e`. Rates and seconds only; no values from the set.

| measure                      | `main` (9t14)  | HEAD (`0bfb2124f811`) |
| ---------------------------- | -------------- | --------------------- |
| qr rate                      | 81.8%          | 81.8%                 |
| ocr-only required-field rate | 0.0%           | 0.0%                  |
| base                         | 54.5% (6/11)   | 100.0% (11/11)        |
| fecha_emision                | 100.0% (11/11) | 100.0% (11/11)        |
| igv                          | 90.9% (10/11)  | 90.9% (10/11)         |
| num_doc_adq                  | 100.0% (11/11) | 100.0% (11/11)        |
| numero                       | 90.9% (10/11)  | 90.9% (10/11)         |
| ruc_emisor                   | 90.9% (10/11)  | 90.9% (10/11)         |
| serie, tipo, total           | 100.0% (11/11) | 100.0% (11/11)        |
| revisa right-but-doubtful    | 18             | 20                    |
| revisa wrong-but-sure        | **0**          | **0**                 |
| revisa largest (one pair)    | 8              | 8                     |
| pass                         | no             | no                    |
| wall time                    | 96.5 s         | 102.2 s               |

`main` matches the 9t14 baseline. The wall time rises by 5.7 s (about 6%) over the 11 pairs: the retry while the
amounts are half read is the likely cause (a second variant on the pairs that need it); not profiled.

Per pair, the fields that differ between the runs (R right, D right but doubtful, w wrong but doubtful, M missing):

| pair    | `main` | HEAD            |
| ------- | ------ | --------------- |
| photo-1 | base M | base R          |
| photo-2 | base M | base R          |
| photo-4 | base M | base D, total D |
| photo-5 | base M | base R          |
| photo-6 | base M | base R          |

Unchanged in both runs: the `live-*` pairs (serie and número doubtful, `fecha_emision` doubtful on four of them),
`live-68-tg`'s número wrong but doubtful, and `live-70-file` (IGV wrong but doubtful, so base and total are doubtful
too; `ruc_emisor` missing). `photo-1`'s serie and número stay doubtful. Beyond the scored fields, `photo-3` flags
`discounts` and `photo-6` flags `service_charge` as doubtful. No field is wrong-but-sure in either run.

## Live check

Image `0bfb2124f811` built and deployed with `deploy/deploy-live.sh`; `photo-2.jpg` sent from the owner's chat
through `scripts/e2e_telegram.py send --as-file`.

- #75 accepted, no BR-E04 duplicate. Extract read it on the first variant (no retry) with no doubtful field, so the
  reply had no Revisa line.
- The portal registry fetched the PDF and XML (`facturactiva-la-lena`), so the XML reading replaced the OCR one: the
  stored reading has `base` and `service_charge`, every field with source `xml`. The reply is the card (factura,
  emisor with the padrón name, total), "Leído de: XML", routed to Trabajo, "Encontré el PDF y el XML. Lo archivo…",
  then the BR-D10 archived message with [📂 Abrir carpeta] and [📎 Ver documentos].
- **Not cancelled.** Flow B delivered it within a minute: filed to the OneDrive folder and mailed through Outlook to
  the work address; state `DONE`. [✖️ Anular] is valid only until `DELIVERING`, so the test invoice could not be
  cancelled. The owner decides whether to remove the filed copy and the mail. `photo-5` was not sent, as it could be
  filed the same way.
- Found in passing: the `invoices.base` column is NULL on every live row (9 of 9) while `fields_json` holds the base.
  It predates this phase; a follow-up.

## After the finish review

The review found that a derived pair can fit a reduced rate to the cent with an unread charge (an S/0.50 ICBPER on a
base near S/100 at 10% fits 10.5%), so a wrong IGV was stored as sure. By the owner's decision a derived base or IGV
is now always doubtful (confidence 0), and `RC` is a charge only with `:`, `;` or `(` after it (an item like RC Cola
is not). Rerun at `90549d9`: every rate as at HEAD above, right-but-doubtful 21 (one derived base now asked),
wrong-but-sure **0**, 97.0 s.
