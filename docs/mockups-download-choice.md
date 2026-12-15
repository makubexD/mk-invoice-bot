# Mock-up: choose what each flow downloads

Question 48 in [owner-questions.md](owner-questions.md). Nothing here is built. Names and numbers are invented.

## Today

Each flow in the config already lists the files it must have, `required_docs`. Six places read it straight from the
config: the fetch step, the manual-upload step (and its BR-D09 reply), the portal probe, BR-F07, BR-F13 and the
Perunio fetcher (fixed once at start-up). It is edited in the config file, not in /admin.

| Flow                | `required_docs` in `config/example.yaml` | What happens with the XML                                  |
| ------------------- | ---------------------------------------- | ---------------------------------------------------------- |
| Mi empresa (Google) | `[pdf]`                                  | Not needed to finish; kept when a fetcher brings it (D142) |
| Boletas a mi DNI    | `[]`                                     | Nothing is fetched                                         |
| Trabajo (Microsoft) | `[xml, pdf]`                             | Needed: the invoice waits until both are in                |

So the choice you ask for exists for the file kinds, but only as a config edit. Two things are still not what you
want:

1. A live config that still says `[xml, pdf]` on the Google flow keeps asking for the XML. /admin shows no such
   setting, so you cannot see or fix it there.
2. The failure message always says "XML/PDF", whatever the flow needs.

```text
Bot:  ❗ No pude obtener el XML/PDF de F001-00000123. Intenté:
      • Portal del comercio: no encontré el comprobante
      (BR-F01 line trimmed)
      Puedes enviarme el PDF aquí y lo completo.
```

The first line names the XML even for a flow that never needed it; the last line already follows the flow ("el PDF").

## Where it lives

A new row in Ajustes for each flow, owner only, like the other Ajustes rows. Each row is a three-way choice.

**Cost, said plainly.** Ajustes holds ERP module settings today (groups: files, company, accounts, schedules, sales,
purchases, expenses, exports, packing design, messaging). No capture setting is there, and `pipeline/` imports nothing
from `kernel/`. This would be the first per-flow capture setting. The route is the one `sunat/lookups` already takes:
app wiring resolves the stored value and hands the flow list to capture, so `pipeline/` and `rules/` stay untouched.
That wiring must replace the six readers above, and Perunio must read the list when it fetches, not at start-up, or
a saved change reaches it only after a restart.

```text
Ajustes › Captura › Mi empresa (Google)

Qué descargo de cada factura:
  (•) Solo el PDF
  ( ) Solo el XML
  ( ) El PDF y el XML

[Guardar]  [Volver]
```

The buttons follow the existing choice cards in Ajustes; the radio drawing is only a sketch.

| Choice          | Stored code | Read as      | What the fetch step looks for and requires      |
| --------------- | ----------- | ------------ | ----------------------------------------------- |
| Solo el PDF     | `pdf`       | `[pdf]`      | The PDF. An XML that comes along is still kept. |
| Solo el XML     | `xml`       | `[xml]`      | The XML. A PDF that comes along is still kept.  |
| El PDF y el XML | `both`      | `[pdf, xml]` | Both; the invoice waits for both.               |

A short code is stored and turned into the list when read, so Ajustes' choice lookup keeps working. Trabajo's list
becomes `[pdf, xml]` instead of today's `[xml, pdf]`, so the message names the PDF first.

Boletas a mi DNI shows no row: it fetches nothing.

**Defaults equal today.** Each row starts from the config file's value (Solo el PDF for Mi empresa in
`example.yaml`, El PDF y el XML for Trabajo); a saved change sits on top. If the file holds a list that matches no
choice (empty on a flow with fetchers, or another kind), the row shows no choice selected, says so, and the file's
list keeps working until you pick one. A live config that still says `[xml, pdf]` on the Google flow therefore shows
as "El PDF y el XML" until you change it, which is exactly the case you want to see.

## What changes in the fetch steps

- The six readers take the flow's list from one resolver: the saved change first, then the config file.
- Each fetcher takes the kinds from the flow (Perunio asks for `pdf`, `xml` or both; the mailbox and the portals
  return what they find). With "Solo el PDF" a fetch that finds only the PDF is complete; with "El PDF y el XML" the
  same find is `missing_docs` and the chain goes on, as today.
- `chat_documents` (what "Ver documentos" posts) and `manual_uploads` (what you may send by hand) are not touched.
  Both can still list the XML. A flow set to "Solo el XML" with `chat_documents: [pdf]` would have little to post, and
  Trabajo's sinks (OneDrive folder, mailer) expect both files, so the screen warns when a sink expects a kind the
  choice drops.

## The failure messages

BR-F07's first line names what the flow needs instead of a fixed "XML/PDF". Its text stays in `rules/messages_es.py`
(capture texts are not editable in /admin today); only the kinds come from the flow, through the same `docs_desc`
that builds the last line.

```text
Mi empresa (Google), "Solo el PDF":
Bot:  ❗ No pude obtener el PDF de F001-00000123. Intenté:
      • Portal del comercio: no encontré el comprobante
      Puedes enviarme el PDF aquí y lo completo.

Trabajo (Microsoft), "El PDF y el XML":
Bot:  ❗ No pude obtener el PDF y el XML de F001-00000123. Intenté:
      • Portal del comercio: no encontré el comprobante
      Puedes enviarme el PDF y el XML aquí y lo completo.
```

The same list feeds both the first line and the last one, so they cannot disagree. "Solo el XML" reads "No pude
obtener el XML de ..." and "Puedes enviarme el XML aquí".

## How a flow that skips the XML finishes

1. The fetch finds the PDF: the files are stored and the invoice goes on to deliver, as today.
2. If the XML came too, it is stored and goes to the sinks with the PDF (Google Drive for Mi empresa); it is never
   waited for.
3. If nothing is found, the invoice ends in "MANUAL_REQUIRED" with the message above and asks only for the PDF.
4. A PDF you send by hand completes it. An XML you send by hand is stored too, but does not change the outcome.

## Edge cases

| Case                                               | What happens                                                      |
| -------------------------------------------------- | ----------------------------------------------------------------- |
| You change the choice while invoices wait to fetch | They are checked again at their next fetch, with the new list.    |
| An invoice already in MANUAL_REQUIRED              | Not rechecked at once; the next upload or "Reintentar" checks it. |
| Switching Google to "Solo el XML"                  | A PDF-only find then fails; the message names the XML.            |
| Several flows, one saved change each               | Independent; each is audited like any other setting.              |

## Open question

Question 48: build it as drawn (a per-flow row in Ajustes, owner only, with the message following the choice)?
