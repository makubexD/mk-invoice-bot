# Expected documents: chat mock-ups (R-G11, E-D063)

Decided by the owner 2026-12-14 and built with the recommended options (E-D699). Every name, number and amount here is invented.

Today an expense expects only its invoice. `changes.expect_document` can record a guía or a named document as
expected, but no screen calls it. These screens add that.

Texts marked "new" have no ID yet; the spec gives them one.

## 0. Both channels

| Item             | WhatsApp                                 | Telegram                        |
| ---------------- | ---------------------------------------- | ------------------------------- |
| Up to 3 options  | reply buttons, title up to 20 characters | inline buttons, the same titles |
| 4 or more        | a list, up to 10 rows                    | inline buttons, the same titles |
| Text with button | up to 1024 characters                    | the same text                   |

The words are the same on both. In the drawings, `[ ]` is one button or list row.

**Who.** Whoever may change the expense (R-G23), as for "Adjuntar": the owner and people with the `admin` area on any
expense; a `gastos` person on their own and on the ones they cover. A cancelled expense offers none of this.

## 1. Where it starts: the expense card

```text
Grifo Sur · Combustible
Pagos: S/ 120.00 · 14/12/2026 (pagado S/ 120.00)
Factura: falta

[Registrar pago]
[Adjuntar]
[Cambiar categoría]
[Marcar sin factura]
[Anular]
[Falta un documento]      <- new
[Volver]
```

Eight rows at most with "Ya no falta", so WhatsApp shows one list.

## 2. What is missing

```text
¿Qué documento de G-2026-12-07 falta?        <- new

[Guía]
[Otro documento]
[Volver]                                     -> the card
```

Three options, so WhatsApp shows reply buttons. Text typed here gets the same question again.

### 2a. Guía

One press records it and shows the card again:

```text
Anotado: falta guía.                         <- new

Grifo Sur · Combustible
Pagos: ...
Factura: falta
Falta: guía
```

### 2b. Otro documento

```text
¿Cómo se llama el documento? Hasta 20 letras.    <- new

[Volver]                                         -> step 2
```

The person types `Certificado`:

```text
Anotado: falta Certificado.                  <- new

Grifo Sur · Combustible
...
Falta: Certificado
```

- A longer name is cut to 20 characters, and leading dots go (the same rule as a file's label).
- A name with nothing left after cleaning gets the question again.
- A file sent at this step gets the usual file question (R-G26); choosing "Adjuntar" there leaves this step.
- `factura`, `guía` and `cotización` are refused as names. They are our own words: `factura` would be read as the
  invoice, and a named "guía" would never be filled by "Adjuntar" then "Guía".

### 2c. Already expected

The same document is still missing (names compared without regard to capitals):

```text
Ya está anotado que falta guía.              <- new
```

then the card. Nothing is recorded. The code has no such check today.

## 3. Where it shows afterwards

No new screen and no new notice. The card shows "Falta: ...". The expense appears in the places that already list
missing documents:

| Place                    | What it shows                                    |
| ------------------------ | ------------------------------------------------ |
| "Pendientes"             | a row with the number and the payee              |
| Morning message (GA-018) | `G-2026-12-07 · Grifo Sur · falta factura, guía` |
| Summary                  | a count, and a row per number                    |

## 4. Saving the file later

"Adjuntar" then "Guía" fills the expected guía, as the code already does.

A named document is saved with "Otro documento", which takes its label from the file's name (D10). So it clears
"falta Certificado" only when the file is named "Certificado". A compressed photo has no name and is labelled `foto`,
which clears nothing. Proposed: GA-010 lists each expected name, and pressing it files the document under that name.

```text
¿Qué adjuntas?

[Certificado]             <- new row, one for each expected name
[Factura]
[Guía]
[Cotización]
[Constancia de pago]
[Otro documento]
[Volver]                  <- new: this list has none today
```

As with the other rows: a file already waiting is saved at once, otherwise the bot asks for it (GA-011). WhatsApp
holds 10 rows: with the five kinds and "Volver", at most four expected names are listed, the oldest first.

A file that arrives by mail keeps its own name. One named "Certificado" clears "falta Certificado" with no press, and
a guía filed from mail counts as a named document, so it does not clear an expected guía.

## 5. Added by mistake

Nothing removes an expected document today, so it would stay "falta" until a file is saved. Proposed: the card gets
"Ya no falta" while something besides the invoice is expected, for the same people as above.

```text
[Ya no falta]             <- new row on the card

¿Cuál ya no falta?        <- new
[Guía]
[Certificado]
[Volver]                  -> the card
```

The press removes the expectation, writes an audit row and shows the card. This needs new code besides the screens.
The invoice is not listed: "Marcar sin factura" already covers it.

## 6. Old buttons

Card buttons work from an old card too, as they do today: an old "Falta un documento" opens step 2. The answers in
steps 2 and 5 are tied to their question, so an old one records nothing and gets the usual stale-button answer.

## Open points for the owner

1. **Named documents (section 4).** List the expected names under "Adjuntar", as drawn? Without it, or "Ya no
   falta", a named document stays "falta" for good unless its file has that very name. Recommended: yes; otherwise offer "Guía" only.
2. **Removing (section 5).** Add "Ya no falta"? Recommended: yes.
3. **Other places to start.** Only the card, or also right after "Nuevo gasto"? Recommended: only the card.
4. **Two of the same.** Refuse a second "falta guía" while the first is open (section 2c)? A shipment with two
   guías would then get the second expected only after the first is saved. Recommended: refuse.
5. **Words.** "Falta un documento", "Ya no falta" and the new questions.
6. **Mail (section 4).** Is it right that a mail file clears a named document by its name alone, and that a guía from
   mail does not clear "falta guía"? Recommended: leave both until the screens are in use.
