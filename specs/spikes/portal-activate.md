# Spike: portal-activate probe (9t10, D218)

Date: 2026-11-28. Plan: `docs/archive/plan-mvp-portal-activate.md`. An owner-run probe from the session scratchpad, against
the public consult forms only; no SUNAT service was involved. The one real ticket used is "sample A" (PizzaDePieri);
its serie, número, date, amount and buyer stay out of the repo.

| Portal                                                             | Verified live                                                                                                                                                                                                                                                                           | Only seen in the form                                                                                                                                                                            | Outcome                                                                                                                                     |
| ------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------- |
| apisunat (`apisunat.com/buscar`, a private provider; PizzaDePieri) | no captcha; sample A found; the result page has `Descargar PDF`, `Descargar XML`, `Descargar CDR`; the PDF downloads directly; the XML comes as a zip with one `.XML` entry, byte-identical to sample A's XML; a made-up número shows `No encontramos ningún documento con estos datos` | fields issuer RUC, tipo, serie, número, buyer document type and number, all required (`Campo obligatorio` when empty); tipo and buyer type are rc-select dropdowns (class prefix `light-select`) | activate in 9t10: needs the buyer's document and the zipped XML (D218)                                                                      |
| lalucha (`comprobantes.ddns.net`, plain http, D76; La Lucha)       | the image captcha was read and accepted; the sample query gave `No hay registros` with the date as `yyyy-mm-dd` and as `dd/mm/yyyy`; the owner got the same by hand                                                                                                                     | PEBSA's software, field ids `bodyContentPlace_*` (PEBSA's are `ctl00_bodyContentPlace_*`); tipo labels `FACTURA ELECTRONICA` and `BOLETA DE VENTA`                                               | activate in 9t10: the flow works; the portal lacks that older invoice, as with PEBSA; the result page and downloads wait for a fresh ticket |
| infofact (`infofactperu.pe/consulta`; Huancahuasi)                 | no captcha; a made-up factura left the page on its loading spinner past 60 s                                                                                                                                                                                                            | MUI form: `txtRuc`, a `#demo-select-small` select (`Boleta`, `Factura`, `Nota de Crédito`), `txtNumSerie`, `txtTotal`                                                                            | stays `todo`: no real sample yet                                                                                                            |

## Live check (plan step 6)

Date: 2026-11-28. Rollback tag `live-2026-11-28-pre-portal-activate` on the live commit; live deployed at image
`c2053b3dc1d2` with the two portal files installed in the live config (deploy health check passed). The lookups ran
the bot's own `PortalFetcher` and browser helper from a scratchpad script on the host checkout at the same commit, with
sample A's values read from its XML and never printed; no chat was involved.

| Row                          | Result                                                                                                                                                 |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| (a) apisunat, sample A       | pass: reason `ok`; PDF and XML saved; the PDF starts with `%PDF`; the XML, served as a zip and unpacked by the helper, is byte-identical to sample A's |
| (b) apisunat, made-up número | pass: reason `not_found_yet`, no files                                                                                                                 |
| lalucha                      | waits for a fresh La Lucha ticket (owner, when one comes)                                                                                              |
| infofact                     | stays `todo`; waits for a real Huancahuasi ticket                                                                                                      |

## Finish review notes

- lalucha's download selectors are PEBSA's comma unions (`a:has-text('PDF'), input[value*='PDF']`). If a fresh
  result page shows both a link and a button, the click fails Playwright's strict mode and the fetch is technical;
  narrow them when the first fresh ticket shows the page.
- apisunat requires the buyer's document: a reading without one, or with a type outside `doc_adq_labels`, fails as a
  technical failure on each retry, as D218 says.
- Left for later: a download is written whole before any size check (true of the PDF too, before this phase); the
  zip's own size is now checked against `max_bytes.zip` before it is opened. Files from the plain-http lalucha portal
  are trusted as any portal's (D76), and their XML is still matched against the invoice.
- Plan deviations: the template tests live in `tests/unit/test_browser_form_render.py` (the plan's name is the
  integration test's); an unknown template name is rejected at render, as before, not at load; `unzip_xml` raises
  `ValueError`, which `form.py` turns into its `TechnicalFailure`, so the exception keeps its home and no import cycle
  forms.
