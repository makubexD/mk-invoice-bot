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

## 2. With the button (recommended): once sailed, a row in "Más"; a button on the closed card

Before "Zarpó" nothing changes and `/resultados` is the way in. On a sailed, open embarque the card does not change
either, and `[Más]` gains one row, above `Volver`:

```text
EM-109                         WhatsApp: [Elegir] opens
Embarques · RK-2026-013          Cambiar proforma
Más                              Descartar versión
                                 Cambiar carga
                                 Encargado de carga
                                 Corregir factura
                                 Correos
                                 Anular embarque
                                 Resultado          ← new
                                 Volver
```

Telegram shows the same rows as buttons under the message, one per row.

Why only once sailed: a WhatsApp list holds 10 rows, and "Más" can already hold 10 before sailing (a newer version
waiting gives both `Cambiar proforma` and `Descartar versión`, plus `Cambió precinto` and `Zarpó`). An eleventh row
would stop the whole list from being sent. After sailing those last two are gone, so this is the longest case: 9.

The closed card, on both channels:

```text
EM-011
Embarques · RK-2026-012
Hostelería Ejemplo · booking EBKG0000000
✓ Proforma v1
  … every step ✓ …
✓ Zarpe y DAM regularizada
Cobrado: USD 15,400.00 de 15,400.00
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

There from the first day, and one press fewer. On WhatsApp the next step, the card's main button, is hidden behind
`[Elegir]` on every open embarque that has one, so this is not recommended.

## 4. What it opens, and "Volver"

The same screen `/resultados` shows for that container: RS-001 (marked provisional while something is missing),
RS-008 when some amounts are in a currency the rate is not for, or RS-003 asking the rate. On RS-003 the next thing
typed is read as the rate, as today.

The result keeps its own buttons (`[Ver costos] [Otros embarques] [Mes]`; RS-003 has no `[Ver costos]`) and gets
**no** "Volver" to the card: a fourth button would turn them into a WhatsApp list. The card stays above in the chat,
and its buttons still work. The "Volver" buttons inside the costs screens stay as they are.

A cancelled embarque has no card. A card whose sale was cancelled in Ventas (EM-033) gets no button.

## 5. For the plan that builds it

- The screen exists (`res_card<quotation id>`). Missing: `modules/results/api.py` with a `card_button` on it, as
  `sales/api.py` has. The "owner only" rule (R-W2) should be answered there, not copied into Embarques.
- `.importlinter`: `results-private` needs a new `ignore_imports` entry for
  `exports.** -> results.api`, and the name of `exports-uses-module-apis` then needs updating.
- Whether results is on: `ctx.module_on("results")`, as Gastos does.
- The label: a new EM- text in Embarques, as "Cambiar proforma" is for the Ventas button.
- Specs: results R-W1 and its E-D464 row, and the exports spec's card and "Más" buttons.
- Tests: owner and another admin, results on and off, open before and after sailing, closed, and the longest "Más"
  (at most 10 rows).

## Open points

1. Only once sailed, in "Más" and on the closed card (section 2), or a fourth button on the card (section 3)?
2. Is `Resultado` the label?
3. No "Volver" from the result to the embarque card: agreed?
