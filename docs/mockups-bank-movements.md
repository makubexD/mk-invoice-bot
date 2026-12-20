# Bank movements from the bank side: mock-ups (E-D041, R-G41 to R-G48)

For the owner to review. Phases A to D are built; phase E is not. Every name, number and amount is invented. Spec:
[mvp4a](../specs/erp/mvp4a/spec.md); phases: [plan-erp-bank-movements.md](plan-erp-bank-movements.md).

Expenses and customer payments stay as they are. This is about the other rows of the book: ITF, bank fees, currency
exchanges, partner loans.

## 1. ITF, calculated the same day

No message. The bot adds one row per account and day to the book.

```text
Movimientos del 03/12, Banco A · PEN
  Pago recibido   S/ 12,400.00   ITF 0.60
  Pago a proveedor S/ 3,500.00   ITF 0.15
  Peaje             S/ 850.00    ITF 0.00
Fila en el libro:
  03/12/2026 · ITF -- calculado · salida S/ 0.75
```

The rule is per movement: 0.005 %, rounded down to a multiple of 0.05, then added up. (On the day's total it would
give 0.80, which is wrong.) A day that adds up to 0.00 gets no row. A transfer between your own accounts pays none.

## 2. Sending the statement: everything matches

```text
Banco A · PEN · noviembre 2026. Movimientos: 42. Coinciden: 39.
ITF confirmado: 14 días.
Comisiones agregadas: 2 (S/ 18.00).
Por preguntar: 1.
```

The summary is one message to the admins, with no buttons: each difference is its own question (section 3), and lines
the bot does not know are counted and then asked one at a time (section 4). A confirmed ITF row reads `ITF` (it loses the word "calculado"), and an added fee row reads
`Comisión bancaria`.

## 3. A difference: nothing changes without your answer

```text
Banco A · PEN · 03/12
ITF: el libro dice S/ 0.75, el banco S/ 0.80.
[Está bien] [Corregir]
```

- **Corregir:** the book takes the bank's S/ 0.80.
- **Está bien:** the book keeps S/ 0.75. The monthly check will still show the S/ 0.05.

The same screen is used when one book row and one bank line of the same day differ only in the amount.

At the end, rows of the book that the bank does not have are listed, and nothing is changed:

```text
En el libro y no en el estado:
· 14/11 · salida S/ 120.00 · "Taxi ejemplo"
```

## 4. A line the bot does not know

```text
Banco A · PEN · 12/11 · entrada S/ 3,400.00
"TRANSF CAMBIOS EJEMPLO"
¿Qué es?
[Elegir ▾]
  Cambio de moneda
  Préstamo de socio
  Es un gasto
  Cobro de cliente
  Otro
  Después
```

A counterpart you answered before comes first, and you still tap it:

```text
Banco A · PEN · 26/11 · entrada S/ 1,700.00
"TRANSF CAMBIOS EJEMPLO"
La vez pasada: cambio de moneda.
[Cambio de moneda] [Otra cosa]
```

| Answer            | What happens                                                                      |
| ----------------- | --------------------------------------------------------------------------------- |
| Cambio de moneda  | Row "Cambio de moneda". The other leg is asked from the other account's statement |
| Préstamo de socio | Asks "¿De qué socio?"; row "Préstamo de socio -- {nombre}"                        |
| Es un gasto       | Nothing written: "Regístralo en /gastos; después lo reconozco."                   |
| Cobro de cliente  | Nothing written: "Regístralo como cobro en la venta; después lo reconozco."       |
| Otro              | Asks a short name; row with that name                                             |
| Después           | Stays pending, shown in "Estados de cuenta"                                       |

## 5. The lines do not add up

```text
Banco A · PEN · noviembre 2026. Guardé el PDF, pero no escribí nada en el libro:
las líneas no suman los totales del estado.
Salidas: líneas S/ 18,190.00, estado S/ 18,240.00.
```

With unreadable totals: "…no pude leer los totales del estado." The admin gets the message, whoever sent the file.

## 6. The same statement again

```text
Ese estado ya está registrado. No cambié nada.
```

A statement filed before this existed has no lines read: sending it again reads them.

## 7. The reminder, twice a day

From day 1, at 09:00 and 18:00 (both changed in /admin). It names every account that is missing (this also settles
question 58).

```text
Faltan por enviar (2):
Banco A · soles
Banco B · dólares
Envíamelos como PDF, en cualquier orden.
[Confirmar] [Más tarde] [Ver carpeta]
```

`Confirmar` is for a month you will not send:

```text
¿Cerrar sin estado de cuenta?
[Elegir ▾]
  Banco A · PEN
  Banco B · USD
  Volver
```

```text
Banco B · dólares · noviembre 2026 queda sin estado.
Sus ITF calculados quedan "sin verificar". Si envías el PDF después, los reviso.
[Sí, cerrar] [Volver]
```

```text
03/11/2026 · ITF -- sin verificar · salida USD 0.10
```

The reminder for that account and month stops. The others go on.

## Points to confirm

| #   | Question                                                   | Answer (owner, 2026-12-19/20)                                                                            |
| --- | ---------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| 1   | Which movements does ITF count?                            | Every row of the book for the account and day, the owner's too                                           |
| 2   | How does the bot know a movement is between your accounts? | Marked when the statement asks '¿Entre tus cuentas?'; no new question when the movement is recorded      |
| 3   | Do bank fees pay ITF?                                      | No                                                                                                       |
| 4   | The bank posts the ITF the next day                        | Row dated the movement's day; a bank line of that day or the next matches it                             |
| 5   | Your own ITF rows typed today                              | A date set in /admin, empty = off; the owner fills it (the 1st of a month)                               |
| 6   | "Está bien" means keep the book                            | 'Está bien' keeps the book, 'Corregir' writes the bank's amount; nothing changes without the answer      |
| 7   | IBK and dollar accounts                                    | One formula for every bank and currency: 0.05 per full 1,000 of each movement, in the account's currency |
| 8   | "Confirmar" with several old months                        | It closes all the missing months of the account picked                                                   |

For point 2, "Cambio de moneda" gets a second question, "¿Entre tus cuentas?" with `[Sí] [No, con un tercero]`.
