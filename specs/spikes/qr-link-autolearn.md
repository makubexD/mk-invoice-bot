# Spike: following an unknown QR link (D254)

Date: 2026-12-24. Plan: `docs/plan-qr-link-autolearn.md`. The receipt is live capture #108 (flow A, a factura, SUNAT
code 1, still `FETCHING_DOCS`): its QR link points at a PVSOFT portal (`<store>.pvr.net.pe`), a host the bot does not
know, so `qr_url` ended `guard_blocked` and the admins got BR-F31. Everything below ran on the development machine,
outside the live bot, with scratch scripts that print shapes and never values. No message went to any chat.

## The link

The amounts below are examples, not the receipt's.

`https://<host>/facturacion/consulta?doc_type=..&doc_serie=..&doc_number=..&issue_date=..&client_number=..&total=..`

| Parameter       | What it holds        | As the QR writes it                             |
| --------------- | -------------------- | ----------------------------------------------- |
| `doc_type`      | `tipo`               | the SUNAT code (`01`)                           |
| `doc_serie`     | `serie`              | as printed                                      |
| `doc_number`    | `numero`             | 8 digits, zero-padded                           |
| `issue_date`    | `fecha`              | `YYYY-MM-DD`                                    |
| `client_number` | the buyer's document | 11 digits                                       |
| `total`         | `total`              | decimal comma, no trailing zero (as in `118,5`) |

Every parameter is one of the receipt's values, so the whole link can be rebuilt from a reading that has no QR.

## What was tried

| Try                                                                | Result                                                                                                                                                                                           |
| ------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| The existing portal probe (`fetchers.browser.probe`), link as read | `no_submit`. It maps all six fields (`tipo`, `fecha`, `serie`, `numero`, `num_doc_adq`, `total`) but the form has two submit buttons, one hidden (`fv-hidden-submit`), so it finds no single one |
| The existing probe, link with no query                             | `no_submit`, same form                                                                                                                                                                           |
| The existing probe, link with `total=118.50`                       | `technical` (a Playwright error: the page searches by itself and changes while the probe reads the form)                                                                                         |
| Plain HTTP `GET` of the link, any total                            | 200, 15 KB of HTML with no link and no result: the page builds its result with scripts                                                                                                           |
| Chromium, link as read                                             | "No se encontró resultados. Verifique los datos ingresados", no link, settled in about 2 s                                                                                                       |
| Chromium, `total=118.50`                                           | three visible links on the same host, settled in about 2 s                                                                                                                                       |
| Chromium, `total=118.5`                                            | the same three links                                                                                                                                                                             |
| Chromium, `total=118.50` and the number without zero padding       | neither links nor a not-found text within 10 s: the page does not search                                                                                                                         |
| Chromium, `total=118.50` and the date as `DD/MM/YYYY`              | not found                                                                                                                                                                                        |
| Chromium, `total=118.50` and an empty `client_number`              | neither links nor a not-found text within 10 s                                                                                                                                                   |

The page asked nothing from another host: every request (document, styles, scripts, its own `POST`s) went to the
portal's host. It set no cookie.

## The three links

Each is a plain `<a href target="_blank">` with an icon and no text. Downloaded with plain HTTP and no cookie:

| Link (path shape)                                                                      | Answer                   | Check                                                                |
| -------------------------------------------------------------------------------------- | ------------------------ | -------------------------------------------------------------------- |
| `/facturacion/api_fact/.../cpe_xml/produccion/<ruc>/<ruc>-<tipo>-<serie>-<numero>.XML` | `application/xml`, 17 KB | `xml_reason` is `None`: it matches the invoice                       |
| the same path with `R-` before the file name (the CDR)                                 | `application/xml`, 5 KB  | `xml_invalid`: not an invoice, so it is dropped                      |
| `/facturacion/comprobante/ticket/<id in base64>`                                       | `application/pdf`, 43 KB | its text holds the issuer's RUC, the serie, the number and the total |

The PDF's link has neither "pdf" in its address nor a text, so the probe's rule for finding a download (a control
whose text or address says `pdf` or `xml`) would miss it. Its address holds an internal id, so it cannot be built
from the receipt: the page has to be opened.

## What this decides

- The existing probe cannot be reused as it is: it needs a form it can submit, and this page needs none.
- A browser is needed (scripts), but only to render: the files are ordinary links that the bot's guarded HTTP client
  can download. So the browser opens the link and reports the page's links, and the bot downloads and checks them.
- The comma in the total is the only thing wrong with the link as read. Writing one value another way, the total
  first, finds the files on the second try.
- A variant the page refuses to search costs the whole wait, so the tries are ordered: the total first, then the
  number, then the date, and the wait is capped at 10 s.
- Local note: the development machine's Chromium was older than the one Playwright expects; it was reinstalled with
  `uv run playwright install chromium-headless-shell` before the tests.
