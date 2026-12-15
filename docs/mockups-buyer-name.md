# Mock-up: the razón social beside the RUC (BR-R03, BR-R07)

Spec 06 §1 writes `{buyer_desc}` for a RUC as `del RUC 20… (Razón social)`. The bot shows the RUC only
(`buyer_desc` in `rules/messages_es.py`). This page shows both texts before anyone builds it. All names and
numbers are invented. No code changes with this page.

## BR-R03: which flow?

Today:

```text
Bot:  Este comprobante está a nombre del RUC 20000000002. ¿En qué flujo lo registro?
      [ Gastos ] [ Embarques ] [ Cancelar ]
```

Proposed:

```text
Bot:  Este comprobante está a nombre del RUC 20000000002 (COMERCIAL EJEMPLO S.A.C.). ¿En qué flujo lo registro?
      [ Gastos ] [ Embarques ] [ Cancelar ]
```

## BR-R07: refused

Today:

```text
Bot:  Este comprobante está a nombre del RUC 20000000002, que no corresponde a ninguno de tus flujos, así que no lo proceso.
```

Proposed:

```text
Bot:  Este comprobante está a nombre del RUC 20000000002 (COMERCIAL EJEMPLO S.A.C.), que no corresponde a ninguno de tus flujos, así que no lo proceso.
```

The sentence, the buttons and the button rules do not change. Only the words for the buyer grow.

## Where the name comes from

The SUNAT padrón table the bot already keeps (`store/padron.py`, `lookup`, R-2.5), read when the message is
written. No new download, no SUNAT or Perunio call, no new column: the name is not saved on the invoice.

The other places do not have it, or should not be used:

- The XML names the buyer, but only the buyer's number is read today.
- OCR reads a buyer name as a hint and drops it on purpose (D216): it is unchecked text from a photo.
- The QR has the buyer's number only.
- The store files hold your own companies, which are not an unknown buyer.
- The ERP catalog is off limits to capture.

## The other cases

| Case                                                                  | Words for the buyer                                    |
| --------------------------------------------------------------------- | ------------------------------------------------------ |
| RUC found in the padrón                                               | `del RUC 20000000002 (COMERCIAL EJEMPLO S.A.C.)`       |
| RUC not in the padrón, or the padrón is empty (after a restore, D119) | `del RUC 20000000002` (as today, no empty parentheses) |
| DNI                                                                   | `del DNI 00000000` (as today: the padrón has no DNIs)  |
| Another document type                                                 | `del documento X0000000` (as today)                    |
| Boleta with no buyer                                                  | `de ningún cliente (boleta sin datos)` (as today)      |
| Factura whose buyer could not be read (D213)                          | `de un cliente que no pude leer` (as today)            |

A failed lookup never holds or changes the message: it falls back to today's words.

## Length

WhatsApp allows 1024 characters in a message with buttons (BR-R03) and 4096 in a plain one (BR-R07). Today's
sentences are under 130 characters, so a full legal name fits. The build would still cut a name at 100
characters, with `…`, so a damaged padrón line cannot break the send. The name is shown as one line, in the
padrón's capital letters.

## Open points for the owner

1. **RUC that starts with 10** (a person with a business). The padrón name is that person's own name. Show it too,
   or only for company RUCs? Recommended: show it; it is printed on the invoice the sender just sent.
2. **The 100-character cut.** Recommended: keep it.
3. **Estado and condición** (ACTIVO, HABIDO) are in the same padrón row. Recommended: do not show them here.
