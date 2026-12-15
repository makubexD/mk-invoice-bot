# Mock-up: choose what each flow downloads

Question 48 in [owner-questions.md](owner-questions.md). Nothing here is built. Names and numbers are invented.

## Today

Each flow in the config already lists the files it must have, `required_docs`. The fetch step, the manual-upload
step and the failure message all read that one list. It is edited in the config file, not in /admin.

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
      Puedes enviarme el PDF aquí y lo completo.
```

The first line names the XML even for a flow that never needed it; the last line already follows the flow ("el PDF").

## Where it lives

A new row in Ajustes for each flow, owner only, like the other Ajustes rows. Each row is a three-way choice.

```text
Ajustes › Captura › Mi empresa (Google)

Qué descargo de cada factura:
  (•) Solo el PDF
  ( ) Solo el XML
  ( ) El PDF y el XML

[Guardar]  [Volver]
```

| Choice          | Stored value | What the fetch step looks for and requires      |
| --------------- | ------------ | ----------------------------------------------- |
| Solo el PDF     | `[pdf]`      | The PDF. An XML that comes along is still kept. |
| Solo el XML     | `[xml]`      | The XML. A PDF that comes along is still kept.  |
| El PDF y el XML | `[xml, pdf]` | Both; the invoice waits for both.               |

Boletas a mi DNI shows no row: it fetches nothing.

**Defaults equal today.** Mi empresa (Google) starts as "Solo el PDF", Trabajo (Microsoft) as "El PDF y el XML",
whatever the config file says now: the first time the row is shown it reads the file's value, and a saved change
sits on top of it.

## What changes in the fetch steps

- `required_docs` is read from the stored change first, then the config file. Nothing else reads a second copy.
- Each fetcher already takes the kinds from the flow (Perunio asks for `pdf`, `xml` or both; the mailbox and the
  portals return what they find). With "Solo el PDF" a fetch that finds only the PDF is complete; with "El PDF y
  el XML" the same find is `missing_docs` and the chain goes on, as today.
- `chat_documents` (what "Ver documentos" posts) and `manual_uploads` (what you may send by hand) are not touched.
  Both can still list the XML.

## The failure messages

BR-F07 names what the flow needs instead of a fixed "XML/PDF". The wording is edited in /admin like the rest.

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
2. If the XML came too, it is stored and attached to the mail as before; it is never waited for.
3. If nothing is found, the invoice ends in "MANUAL_REQUIRED" with the message above and asks only for the PDF.
4. A PDF you send by hand completes it. An XML you send by hand is stored too, but does not change the outcome.

## Edge cases

| Case                                      | What happens                                                              |
| ----------------------------------------- | ------------------------------------------------------------------------- |
| You change the choice while invoices wait | They are checked again at their next fetch, with the new list.            |
| Switching Google to "Solo el XML"         | The Google flow then fails on a PDF-only find; the message names the XML. |
| Several flows, one saved change each      | Independent; each is audited like any other setting.                      |

## Open question

Question 48: build it as drawn (a per-flow row in Ajustes, owner only, with the message following the choice)?
