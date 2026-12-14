# Expected documents: chat mock-ups (R-G11, E-D063)

Draft for the owner, 2026-12-14. Nothing is built. Every name, number and amount here is invented.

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

**Who.** Whoever may change the expense (R-G23), as for "Adjuntar": the owner and `admin` profiles on any expense;
a `gastos` person on their own and on the ones they cover. A cancelled expense offers none of this.

## 1. Where it starts: the expense card

```text
Grifo Sur · Combustible
Pagos: S/ 120.00 · 14/12/2026 (pagado 120.00)
Factura: falta

[Registrar pago]
[Adjuntar]
[Cambiar categoría]
[Marcar sin factura]
[Anular]
[Falta un documento]      <- new
[Volver]
```

Seven rows at most, so WhatsApp shows one list.

## 2. What is missing

```text
¿Qué documento de G-2026-12-07 falta?        <- new

[Guía]
[Otro documento]
[Volver]                                     -> the card
```

Three options, so WhatsApp shows reply buttons.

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
- A file sent at this step gets the usual file question (R-G26); the step stays open.

### 2c. Already expected

The same document is still missing:

```text
Ya está anotado que falta guía.              <- new
```

then the card. Nothing is recorded.

## 3. Where it shows afterwards

No new screen and no new notice. The expense is in "Pendientes", the morning message (GA-018) and the summary:

```text
G-2026-12-07 · Grifo Sur · falta factura, guía
```

## 4. Saving the file later

"Adjuntar" then "Guía" fills the expected guía, as the code already does.

A named document is different. "Otro documento" takes its label from the **file's name**, so a file called
`IMG_2041.jpg` does not clear "falta Certificado". Proposed: GA-010 also lists each expected name.

```text
¿Qué adjuntas?

[Certificado]             <- new row, one for each expected name
[Factura]
[Guía]
[Cotización]
[Constancia de pago]
[Otro documento]
[Volver]                  -> the card
```

Pressing it asks for the file (GA-011) and files it under that name. WhatsApp holds 10 rows: with the five kinds
and "Volver", at most four expected names are listed, the oldest first.

## 5. Added by mistake

Nothing removes an expected document today, so it would stay "falta" until a file is saved. Proposed: the card gets
"Ya no falta" while something besides the invoice is expected.

```text
[Ya no falta]             <- new row on the card

¿Cuál ya no falta?        <- new
[guía]
[Certificado]
[Volver]                  -> the card
```

The press removes the expectation, writes an audit row and shows the card. This needs new code besides the screens.
The invoice is not listed: "Marcar sin factura" already covers it.

## 6. Old buttons

A press from an earlier card or question is handled as today: nothing is recorded and the person gets the usual
answer for a stale button.

## Open points for the owner

1. **Named documents (section 4).** List the expected names under "Adjuntar", as drawn? Without this, a named
   document is cleared only when the file happens to have that name. Recommended: yes.
2. **Removing (section 5).** Add "Ya no falta"? Recommended: yes.
3. **Other places to start.** Only the card, or also right after "Nuevo gasto"? Recommended: only the card.
4. **Two of the same.** Refuse a second "falta guía" while the first is open (section 2c)? A shipment with two
   guías would then get the second expected only after the first is saved. Recommended: refuse.
5. **Words.** "Falta un documento", "Ya no falta" and the new questions.
