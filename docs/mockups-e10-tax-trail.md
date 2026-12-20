# E10 `erp-tax-trail`: chat mock-ups

Draft for the owner, 2026-12-08. Sections 1 to 3 are built (2026-12-20, [spec](../specs/erp/tax/spec.md)); the rest is not. Every name, number and amount here is invented. Lowest priority
on the roadmap.

It answers two questions: is each month's tax paid, with its papers? And which export IGV refunds are still to arrive?

**Cast.** Tú (admin). Estudio Contable Ejemplo (accountants). Banco Ejemplo. Cambios Ejemplo (exchange house).

**Rules for every screen.** Only the admin. The bot never pays, declares or files anything with SUNAT, and never works
out how much tax is due: the amount is the one on the accountants' guide, as you confirm it. Nothing is matched by
guess: you tap. `[ ]` is a button.

## 1. `/impuestos`

```text
IM-001
Impuestos 2026
Nov · por pagar S/ 1,240.00 (guía recibida)
Oct · pagado S/ 980.00 · falta la constancia
Sep · completo
Devoluciones en trámite: 1 · S/ 8,500.00
Detracciones: saldo S/ 312.00 al 30/11
[Noviembre] [Octubre] [Otro mes] [Devoluciones] [Detracciones]
```

The 08:00 summary gets one line, only while a guide is unpaid: "Impuestos de noviembre: por pagar S/ 1,240.00".

## 2. One month

```text
IM-010
Impuestos · noviembre 2026
Guía: Guia_11-2026.pdf · S/ 1,240.00
Pago: —
Constancia: —
[Marcar pago] [Adjuntar archivo] [Volver]
```

A guide or a bank proof is a file you send here, or one you link from `/correo` (a new "Un mes de impuestos" button).

```text
IM-011
Impuestos · ¿Cuál es el pago?
1. 15/12 · Banco Ejemplo · S/ 1,240.00 · "Pago impuestos"
2. 12/12 · Banco Ejemplo · S/ 1,200.00 · "Pago SUNAT"
[1] [2] [No está] [Volver]
```

The rows are the ones already in the bank book. A month can have more than one payment.

## 3. Export IGV refunds

```text
IM-020
Devoluciones de IGV
1. Solicitud ago-2026 · S/ 8,500.00 · presentada 10/11
2. Solicitud may-2026 · S/ 6,100.00 · abonada 04/09
[1] [2] [Nueva solicitud] [Volver]
```

```text
IM-021
Devolución · agosto 2026 · S/ 8,500.00
Estado: presentada el 10/11
[Aprobada] [Marcar abono] [Rechazada] [Adjuntar archivo] [Volver]
```

"Marcar abono" lists incoming bank rows, as in IM-011. A refund is shown as income and never subtracted from the tax
paid.

## 4. Detracciones

```text
IM-030
Detracciones
Saldo al 30/11: S/ 312.00 (lo escribiste tú)
Este mes pagadas a proveedores: 2 · S/ 96.00
[Actualizar saldo] [Volver]
```

## 5. Bancos: ITF, fees and currency exchange

**Superseded in part (owner, 2026-12-19, E-D041):** ITF, fees and exchanges now come from the bank side, line by line:
[mockups-bank-movements.md](mockups-bank-movements.md). E10 keeps only the category split.

No screen of their own. "Impuestos y bancos" becomes two categories, **Impuestos** and **Bancos**. ITF and fees would
come from the monthly statement, one total per account and month. One question for each exchange:

```text
IM-040
Banco · ¿Es un cambio de moneda?
Salida USD 1,000.00 · 03/12 · "Cambio en Cambios Ejemplo"
Entrada S/ 3,400.00 · 03/12
[Sí, es cambio] [No]
```

A confirmed exchange is a transfer between our own accounts: neither an expense nor income, in every total.

## 6. What the screens use

| On screen                      | Source                                      | Missing today                                                                                   |
| ------------------------------ | ------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| Payments and refunds received  | The bank book rows (E4c)                    | The first load has not run. Old rows say in free text what they are and carry no tax month      |
| Tax month and amount to pay    | The accountants' guide, which comes by mail | A record per month. Reading the amount from the PDF is untested: until then you type it         |
| Proof of payment               | The bank's mail or a photo                  | These proofs are kept only in the mail today                                                    |
| Refund requests and status     | Nothing                                     | All of it. Whether the accountants can tell us when they file one is unknown                    |
| Detracciones balance           | Nothing                                     | No detraction account or statement in the system, and the book rows do not mark detracciones    |
| ITF and fees from statement    | The statements the bot already files        | The bot keeps only each statement's totals, not its lines. Reading lines needs a spike per bank |
| Currency exchange              | Two bank book rows                          | A mark that joins them and leaves them out of the totals                                        |
| Mail from accountants and bank | Correo sin atender (E7), off today          | The "Un mes de impuestos" link                                                                  |

## 7. Not in E10

Calculating or declaring any tax, SUNAT's own declaration or refund services, tax due-date calendars, accounting
entries, loans from partners.

## Open points

| #   | Question                                    | Recommended answer                                                                                             |
| --- | ------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| 1   | From which month does the trail start?      | January of the year it is built. Older years stay as plain rows in the book.                                   |
| 2   | ITF and fees: line by line from statements? | Superseded 2026-12-19 (E-D041): yes, line by line.                                                             |
| 3   | Track the detracciones balance?             | Not at first. Leave section 4 out until the accountants say what balance they can send each month.             |
| 4   | Who enters refund requests?                 | You, in three taps, when the accountants tell you. No mail reading.                                            |
| 5   | Build it in one piece?                      | No: months and refunds first (sections 1 to 3), then the category split and exchanges. The rest only if asked. |
