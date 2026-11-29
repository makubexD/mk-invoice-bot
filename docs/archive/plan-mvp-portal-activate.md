# Plan: MVP phase 9t10 · portal-activate

Roadmap: `docs/plan-mvp.md`, row 9t10. Branch `feat/portal-activate`, from `main` after #65.

Goal (owner priority, 2026-11-28): when the store is already defined, the bot reaches its site, fills the form,
handles a captcha and downloads the files. Only La Leña and PEBSA have an `active` portal file. This phase activates
the next defined stores whose portal a person can use without a reCAPTCHA.

What the spike showed (2026-11-28, owner-run probe in the session scratchpad, no SUNAT involved):

- **apisunat** (`apisunat.com/buscar`, a private e-invoicing provider's lookup; store PizzaDePieri): no captcha.
  The form asks for the issuer RUC, tipo, serie, número and the **buyer's document type and number**, which are
  required ("Campo obligatorio" when empty). The tipo and buyer-type widgets are rc-select dropdowns (class prefix
  `light-select`). A real sample was found; the result page has `Descargar PDF`, `Descargar XML` and `Descargar CDR`
  links. The PDF is a direct download; the **XML comes as a zip** holding one `.XML` entry, byte-identical to the
  sample. A número that does not exist shows `No encontramos ningún documento con estos datos`.
- **lalucha** (`comprobantes.ddns.net`, plain http, D76; store La Lucha): the same software as PEBSA, with field ids
  `bodyContentPlace_*` (PEBSA's are `ctl00_bodyContentPlace_*`). Tipo labels `FACTURA ELECTRONICA` and `BOLETA DE
VENTA`. The captcha was read and accepted; the sample gave `No hay registros` with the date as `yyyy-mm-dd` and as
  `dd/mm/yyyy`, and the owner got the same by hand. So the flow works and the portal lacks that (older) invoice, as
  with PEBSA; the result page and downloads wait for a fresh ticket.
- **infofact** (`infofactperu.pe/consulta`; store Huancahuasi): no captcha; MUI form (`txtRuc`, a `#demo-select-small`
  select with `Boleta`, `Factura`, `Nota de Crédito`, `txtNumSerie`, `txtTotal`). A made-up factura left the page on
  its loading spinner past 60 s. No sample exists, so it stays `todo` until a real ticket.

## Step 1: spike record and D218 `[inline: spike results and the decision text]`

Files: `specs/spikes/portal-activate.md` (new), `specs/05-open-questions.md`, `docs/plan-mvp.md`.

- Write the spike file from the section above: per portal, what was verified live and what was only seen in the form.
  No real RUC other than the store's own, no serie, número, date, amount or name; the sample is "sample A".
- Add **D218 Portal templates may use the buyer's document, and a portal's XML may come zipped** (9t10 plan): (1) a
  portal field template may name `num_doc_adq` and `doc_adq_label`; the label comes from the portal's
  `doc_adq_labels` map keyed by SUNAT document type (`"6"` RUC, `"1"` DNI), as `tipo_label` comes from `tipo_labels`;
  a template naming a value the reading lacks fails the fetch as a technical failure, as an unlabelled tipo does
  today. (2) An XML download that is a zip is opened in the helper: it must pass the channel zip limits (entries,
  ratio), hold exactly one `.xml` entry (any case), and that entry must fit the XML size limit; the entry is saved as
  the XML file and the zip is dropped. Anything else is a technical failure.
- Roadmap: add row 9t10 `portal-activate` after 9t9, naming this plan and D218.

Test: `npx prettier --check specs/spikes/portal-activate.md specs/05-open-questions.md docs/plan-mvp.md`.

## Step 2: buyer values on the fetch invoice `[worker]`

Files: `src/invoicebot/fetchers/base.py`, `src/invoicebot/pipeline/fetch.py`, `tests/unit/test_fetch_invoice.py`
(new, or the existing unit test of `fetch_invoice` if there is one: search first).

- `FetchInvoice` gets `tipo_doc_adq: str | None = None` and `num_doc_adq: str | None = None` (after `total`, before
  `document_url`). Its docstring names D218.
- `fetch_invoice` fills them from `reading.value("tipo_doc_adq")` and `reading.value("num_doc_adq")`. They are
  optional: a reading without them still gives a `FetchInvoice` (no new `RuntimeError`).
- The helper request (`fetchers/browser/protocol.py`) carries `FetchInvoice` as it is; check that the new fields
  serialize through `HelperRequest` with no change there. If they do not, stop and report.

Tests (docstrings start with `D218`):

| case                                                                                                      | expected                   |
| --------------------------------------------------------------------------------------------------------- | -------------------------- |
| reading with `tipo_doc_adq` `6` and an 11-digit `num_doc_adq`                                             | both on the `FetchInvoice` |
| reading without buyer fields                                                                              | both `None`, no error      |
| `HelperRequest` round-trip (`model_dump_json` then `model_validate_json`) of an invoice with buyer fields | equal                      |

Test: `uv run pytest -q tests/unit/test_fetch_invoice.py`.

## Step 3: buyer values in portal templates `[worker]`

Files: `src/invoicebot/config/models.py`, `src/invoicebot/fetchers/browser/form.py`,
`tests/unit/test_browser_form.py` (the existing unit test of `form.py`; search for it first and add to it).

- `Portal` gets `doc_adq_labels: dict[str, str] = Field(default_factory=dict)`, next to `tipo_labels`, with a comment
  naming D218.
- `form.py`: `_ALLOWED_NAMES` adds `num_doc_adq` and `doc_adq_label`; `_SELECTOR_NAMES` adds `doc_adq_label` (a pick
  selector may name it, as with `tipo_label`). `_values` adds `num_doc_adq` when the invoice has one and
  `doc_adq_label` when `portal.doc_adq_labels` has the invoice's `tipo_doc_adq`. The `KeyError` message in `_render`
  becomes generic: `portal field template {template!r} names a value this invoice lacks` (it covers both cases).
  Search the tests for the old message text and update any assertion on it.

Tests (docstrings start with `D218`):

| case                                                                                                                           | expected                                                    |
| ------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------- |
| a field `"{num_doc_adq}"` and an invoice with an 11-digit buyer                                                                | that value is typed                                         |
| a pick `{ pick: ".light-select-item-option[title='{doc_adq_label}']" }` with `doc_adq_labels: {"6": "RUC"}` and buyer type `6` | the option selector renders with `RUC`                      |
| a template naming `num_doc_adq` for an invoice without a buyer                                                                 | `ValueError` whose message says the invoice lacks the value |
| a template naming `doc_adq_label` for buyer type `1` with only `"6"` labelled                                                  | `ValueError` as above                                       |
| a portal file with an unknown name `{foo}`                                                                                     | still rejected at load, as today                            |

Test: `uv run pytest -q tests/unit/test_browser_form.py`.

## Step 4: a zipped XML download `[worker]`

Files: `src/invoicebot/fetchers/browser/zipped_xml.py` (new), `src/invoicebot/fetchers/browser/form.py`,
`tests/unit/test_browser_zipped_xml.py` (new).

- `zipped_xml.py` has one function `unzip_xml(path: Path, max_xml_bytes: int, max_entries: int, max_ratio: int) ->
None`: when `path` starts with `PK\x03\x04`, it calls `channels.media_limits.check_zip(path, max_entries,
max_ratio)` (if the import contracts forbid `fetchers` → `channels`, move nothing: copy no code; stop and report),
  requires exactly one entry whose name ends in `.xml` in any case and no other entries, reads that entry through
  `ZipFile.open` with a read cap of `max_xml_bytes + 1` (more is rejected), and replaces `path`'s content with the
  entry's bytes (write to a temp file in the same directory, then `os.replace`). Every rejection raises
  `TechnicalFailure` (the helper's existing exception). A file that does not start with the zip magic is left alone.
  Module docstring names D218.
- `form.py` `_download_one`: after an `xml` download is saved and before its size is reported, call `unzip_xml` with
  the XML limit from `max_bytes` and the zip limits the helper already receives. If the helper request has no zip
  limits today, use constants `MAX_ZIP_ENTRIES = 1` and `MAX_ZIP_RATIO = 100` in `zipped_xml.py` and drop those two
  parameters.

Tests (build zips in `tmp_path` with `zipfile`; docstrings start with `D218`):

| case                                                      | expected                             |
| --------------------------------------------------------- | ------------------------------------ |
| a zip with one `F001-1.XML` entry                         | the file now holds the entry's bytes |
| a plain XML file                                          | unchanged                            |
| a zip with two entries                                    | `TechnicalFailure`                   |
| a zip whose single entry is `a.pdf`                       | `TechnicalFailure`                   |
| a zip whose entry is larger than `max_xml_bytes`          | `TechnicalFailure`                   |
| a zip with a compression ratio above the limit            | `TechnicalFailure`                   |
| a file starting with `PK\x03\x04` that is not a valid zip | `TechnicalFailure`                   |

Test: `uv run pytest -q tests/unit/test_browser_zipped_xml.py tests/unit/test_browser_form.py`.

## Step 5: the apisunat and lalucha portal files `[inline: values from the spike]`

Files: `config/portals/apisunat.yaml`, `config/portals/lalucha-ddns.yaml`, `docs/runbook.md`.

- `apisunat.yaml` becomes `active`: `tipo_labels` `{"01": "Factura", "03": "Boleta de Venta"}`,
  `doc_adq_labels` `{"6": "RUC", "1": "DNI"}`; fields `#buscar_doc_ruc` `{ruc_emisor}`, `#buscar_doc_type` a pick on
  `.light-select-item-option[title='{tipo_label}']`, `#buscar_doc_serie` `{serie}`, `#buscar_doc_numero` `{numero}`,
  `#buscar_adquirente_tipo_id` a pick on `.light-select-item-option[title='{doc_adq_label}']`,
  `#buscar_adquirente_id` `{num_doc_adq}`; `submit: "button[type=submit]"`; downloads
  `pdf: "a:has-text('Descargar PDF')"`, `xml: "a:has-text('Descargar XML')"`; `not_found:
"text=No encontramos ningún documento"`; notes with the spike date and the zip. Confirm the option selectors with
  one owner-run probe (step 6) before the commit if the title attribute is not on the options.
- `lalucha-ddns.yaml` becomes `active` with the captcha (`image: "img[src*='CaptchaImage.axd']"`, `input:
"#bodyContentPlace_txtCaptcha"`, `solver: [user]`), `tipo_labels` `{"01": "FACTURA ELECTRONICA", "03": "BOLETA DE
VENTA"}`, fields as PEBSA's with the `bodyContentPlace_` ids (emisor select `La Lucha Partners`, fecha
  `{fecha:%Y-%m-%d}`), PEBSA's download selectors and `not_found`, and a note that downloads are unverified until a
  fresh ticket (as PEBSA's).
- infofact stays `todo` (CI refuses a PR that adds a non-active portal); its form is in the spike file.
- Runbook "Add a portal": one paragraph on `doc_adq_labels`, `{num_doc_adq}` and a zipped XML download (D218).

Test: `uv run python scripts/check_config.py config/example.yaml && uv run pytest -q tests/unit/test_config_portals.py`
(or the existing portal-file test; search for it), `npx prettier --check docs/runbook.md`.

## Step 6: live check `[inline: owner-run lookup, needs the owner]`

Files: `specs/spikes/portal-activate.md`.

Build and deploy the branch image to live (rollback tag first), install the two portal files in the live config and
reload. Then, owner-run: (a) the bot's own helper against apisunat with sample A's values through a scratchpad script
that calls the portal fetcher (no chat): PDF and XML saved, the XML byte-identical to the sample; (b) the same with a
número that does not exist: `not_found_yet`. Rows for lalucha and infofact wait for a fresh ticket from those stores
(owner, when one comes). Record the rows with no invoice values.

Test: `npx prettier --check specs/spikes/portal-activate.md`.
