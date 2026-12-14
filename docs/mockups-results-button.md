# `[Resultado]` on the embarque card: mock-up (E-D464)

Draft for the owner, 2026-12-14. Nothing is built. Every name, number and amount here is invented.

[mockups-e8-results.md](mockups-e8-results.md) already shows the result screen as opened "from `/resultados`, or
`[Resultado]` on the embarque card". This page says where that button sits.

**Who sees it:** the owner, and only while the results module is on. Nobody else gets the button, so nobody else
meets "Solo el dueño ve los resultados." (RS-009) from here.

**Label:** `Resultado` (9 characters; a button holds 20, a list row 24).

## 1. The card today

An open embarque, sailed, waiting for its DAM:

```text
EM-011
Embarques · RK-2026-013
Hostelería Ejemplo · booking EBKG0000000
✓ Proforma v1
✓ Carga
✓ Unidad
✓ Guía de remisión
✓ Ticket de balanza
✓ Packing list y factura
✓ BL
→ Zarpe y DAM regularizada
Cobrado: USD 10,780.00 de 15,400.00
[Subir DAM] [Archivos] [Más]
```

A closed embarque has the same text, every step `✓`, and one button: `[Archivos]`.

On WhatsApp a message holds three reply buttons. With four or more, all of them move into a list opened by
`[Elegir]`. Telegram shows one button per row and has no such change.

## 2. With the button (recommended): a row in "Más", a button on the closed card

The open card does not change. `[Más]` gains one row, above `Volver`:

```text
EM-109                         WhatsApp: [Elegir] opens
Embarques · RK-2026-013          Cambiar proforma
Más                              Cambiar carga
                                 Encargado de carga
                                 Corregir factura
                                 Cambió precinto
                                 Zarpó
                                 Correos
                                 Anular embarque
                                 Resultado          ← new
                                 Volver
```

Telegram shows the same rows as buttons under the message, one per row. A WhatsApp list holds 10 rows; this is the
longest case, so "Más" is then full. The next row anyone adds needs a second page.

The closed card, on both channels:

```text
EM-011
Embarques · RK-2026-012
Hostelería Ejemplo · booking EBKG0000000
✓ Proforma v1
  … every step ✓ …
✓ Zarpe y DAM regularizada
[Archivos] [Resultado]
```

## 3. The other option: a fourth button on the open card

```text
WhatsApp                               Telegram
EM-011                                 EM-011
  … the card text …                      … the card text …
[Elegir]                               [Subir DAM]
  Subir DAM                            [Archivos]
  Archivos                             [Resultado]
  Resultado                            [Más]
  Más
```

One press fewer for the owner on Telegram. On WhatsApp the next step, the card's main button, is hidden behind
`[Elegir]` on every open embarque, so this is not recommended.

## 4. What it opens, and "Volver"

The same screen `/resultados` shows for that container: RS-001, the provisional RS-002, RS-007, RS-008 for a
currency with no rate, or RS-003 asking the rate. On RS-003 the next thing typed is read as the rate, as today.

The result keeps its own buttons (`[Ver costos] [Otros embarques] [Mes]`) and gets **no** "Volver" to the card:
a fourth button would turn them into a WhatsApp list. The card stays above in the chat, and its buttons still work.
"Volver" inside the costs screens goes back to the result, as today.

A cancelled embarque has no card. A card whose sale was cancelled in Ventas (EM-033) gets no button.

## 5. For the plan that builds it

- Results needs a screen that opens one quotation's result, and a public `card_button` for it, as
  `sales/api.py` has; `.importlinter` needs the line that lets exports import it.
- Embarques must be told whether results is on.

## Open points

1. "Más" row and closed-card button (section 2), or a fourth button on the card (section 3)?
2. Is `Resultado` the label?
3. No "Volver" from the result to the embarque card: agreed?
