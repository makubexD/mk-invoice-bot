# E8 `erp-results`: chat mock-ups

Draft for the owner, 2026-12-08. No spec, plan or code yet. Every name, number and amount here is invented.

It answers three questions: what did this container leave, how did the month go, and what is still open. It builds on
the "result per container" screen already shown in the planning mock-ups.

**Cast.** Tú (admin). Hostelería Ejemplo SL (customer). Bebidas Ejemplo (supplier). Agencia Ejemplo (forwarder).

**Rules for every screen.** Only the admin sees results. Amounts are in soles. Goods are **without IGV**, the same
basis the quotation's suggested price uses (R-Q26). The bot computes when you ask: nothing is stored as a "result" and
nothing is sent on its own. A missing number is named, never guessed. `[ ]` is a button.

## 1. Result of one container

From `/resultados`, or `[Resultado]` on the embarque card.

```text
RS-001
Resultados · RK-2026-013 · Hostelería Ejemplo
Venta USD 15,400.00 (T.C. 3.40)      S/ 52,360.00
− Mercadería sin IGV                 S/ 44,000.00
− Gastos del embarque (3)            S/  2,960.00
= Resultado                          S/  5,400.00 · 10.3 %

Cobrado: USD 10,780.00 de 15,400.00 (70 %)
IGV de la mercadería por recuperar: S/ 7,920.00
⚠ 1 gasto sin factura
[Ver costos] [Otros embarques] [Mes]
```

When something is not final, the same screen says "provisional" and why:

```text
RS-002
Resultados · RK-2026-014 · Hostelería Ejemplo · provisional
Venta (proforma) USD 12,000.00 (T.C. 3.40)   S/ 40,800.00
− Mercadería sin IGV (pedido)                S/ 36,000.00
− Gastos del embarque (0)                    S/      0.00
= Resultado                                  S/  4,800.00 · 11.8 %

Falta: factura de exportación, factura del proveedor, gastos.
[Ver costos] [Otros embarques] [Mes]
```

A balance you closed with a note in Ventas ("Cerrar con nota") is taken off:

```text
RS-007
Resultados · RK-2026-011 · Hostelería Ejemplo
Venta USD 14,000.00 (T.C. 3.40)      S/ 47,600.00
− No se cobrará (USD 40.00)          S/    136.00
− Mercadería sin IGV                 S/ 42,400.00
− Gastos del embarque (3)            S/  2,772.00
= Resultado                          S/  2,292.00 · 4.8 %

IGV de la mercadería por recuperar: S/ 7,632.00
[Ver costos] [Otros embarques] [Mes]
```

The quotation has no exchange rate (asked once, then kept for this container):

```text
RS-003
Resultados · RK-2026-014
La cotización no tiene tipo de cambio.
Escríbelo (soles por 1 USD):
```

## 2. Costs of the container

```text
RS-004
Resultados · RK-2026-013 · costos
Mercadería
Bebidas Ejemplo · factura F001-120 · S/ 44,000.00 + IGV 7,920.00
Gastos
G-2026-12-04 · Transporte · S/ 1,180.00
G-2026-12-05 · Pallets · S/ 590.00 · sin factura
G-2026-12-09 · Agencia Ejemplo · USD 350.00 = S/ 1,190.00
[Añadir gasto] [Quitar gasto] [Volver]
```

```text
RS-005
Resultados · RK-2026-013
Gastos recientes sin embarque:
1. G-2026-12-02 · Fumigación · S/ 236.00
2. G-2026-12-07 · Movilidad · S/ 80.00
[1] [2] [Más] [Volver]
```

The list is not cut by age: newest first, 6 to a page. "Más" shows the next page, so an old gasto is still reachable (question 50).

```text
RS-005 (after "Más")
Resultados · RK-2026-013
Gastos recientes sin embarque:
1. G-2026-11-18 · Movilidad · S/ 45.00
2. G-2026-11-04 · Fumigación · S/ 236.00
[1] [2] [Más] [Volver]
```

## 3. Saying which container a gasto belongs to

One extra question (E-D033) when a gasto is registered in `/gastos`, only for categories marked as container costs
(transport, pallets, agency and the like). It shows numbers, never amounts, so a person with Gastos only can answer.

```text
RS-006
Gastos · G-2026-12-10 · Transporte
¿De qué embarque es?
[RK-2026-014] [RK-2026-013] [De ninguno]
```

## 4. Containers side by side

```text
RS-010
Resultados · embarques
RK-2026-014 · S/ 4,800.00 · 11.8 % · provisional
RK-2026-013 · S/ 5,400.00 · 10.3 % · cobrado 70 %
RK-2026-012 · S/ 3,944.00 ·  8.0 % · cobrado 100 %
RK-2026-011 · S/ 2,292.00 ·  4.8 % · cerrado con nota
[014] [013] [012] [011] [Mes] [Más]
```

## 5. The month

A container counts in the month it was loaded.

```text
RS-020
Resultados · diciembre 2026 (al 15/12)
Embarques cargados: 2 (012, 013)
Ventas                        S/ 101,660.00
Resultado de embarques        S/   9,344.00 · 9.2 %
− Gastos sin embarque         S/   2,190.00
= Queda en el mes             S/   7,154.00
IGV por recuperar de estos embarques: S/ 15,480.00

Hoy, de todos los meses:
Por cobrar: USD 16,620.00
Por pagar: S/ 12,000.00
Gastos sin factura: 3
[Gastos sin embarque] [Embarques] [Mes anterior]
```

```text
RS-021
Resultados · diciembre 2026 · gastos sin embarque
Impuestos y bancos      S/ 1,250.00
Contabilidad            S/   600.00
Servicios               S/   340.00
Total                   S/ 2,190.00
[Volver]
```

"Por cobrar", "Por pagar" and the missing invoices open the lists `/ventas`, `/compras` and `/gastos` already have;
they are not rebuilt here.

## 6. A mailbox invoice into "Mi empresa"

The expenses spec leaves to E8 that an invoice found in the mail also enters the invoice register the bot already keeps
for the company (E-D035). Today it is only filed in the gasto folder. One button, after the invoice is filed:

```text
RS-030
Gastos · G-2026-12-08
Factura F002-318 archivada.
¿La registro también en Mi empresa?
[Registrar] [No]
```

It then follows the usual invoice checks and messages. Missing today: a way to hand a mailed file to that register,
without changing how photos are processed.

## 7. Where each number comes from

| Number                             | Source                                                                                                               | Filled by                            | Missing today                                                                                                                         |
| ---------------------------------- | -------------------------------------------------------------------------------------------------------------------- | ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------- |
| Venta                              | Agreed proforma total (`sales_versions.total`); once read, export invoices less credit notes (`exports_files.total`) | Ventas; the PDF sent to the embarque | The invoice amount is not read yet (E6b is to build it)                                                                               |
| T.C.                               | `sales_versions.rate` of the agreed version                                                                          | The price suggestion                 | Often empty (typed prices); the automatic SUNAT rate does not work yet                                                                |
| Mercadería                         | Purchases made from that sale (same RK number): supplier invoice, else the final order                               | Compras                              | The invoice has only its total with IGV: the order's net/gross proportion is applied. Supplier refunds and credit notes are not built |
| IGV por recuperar                  | Order gross less net                                                                                                 | Compras                              | An estimate; what SUNAT really returns is not recorded (E10)                                                                          |
| Gastos del embarque                | `expenses_payments` of the linked gastos, in full                                                                    | Gastos                               | **The link does not exist**: gasto to embarque, and the "container cost" mark on categories. Gastos have no IGV split                 |
| Cobrado                            | `sales_shares` over the sale total                                                                                   | "Registrar pago" in Ventas           | Nothing. A balance closed with a note is subtracted as its own line, "No se cobrará"                                                  |
| Mes                                | `exports_operations.load_date`                                                                                       | The embarque card                    | Nothing                                                                                                                               |
| Por cobrar, Por pagar, sin factura | The same queries as the existing lists                                                                               | Already there                        | Nothing                                                                                                                               |
| Gastos sin embarque                | Gastos of the month with no link, except the supplier payments already counted as Mercadería                         | Gastos                               | The link                                                                                                                              |

A supplier payment creates a gasto on its own (E5c). That gasto is **not** added again to the container.

Also missing: Ventas, Compras, Embarques and Gastos are all switched off, so there is no real data yet. Containers
from before the system will have no result.

## 7b. A credit note with no readable number (owner question 52)

Invented example: the export invoice is USD 15,400.00. The forwarder's mail brought one credit note of USD 1,000.00 whose
number the bot could not read, and the same PDF was filed twice by mistake.

**Option A, each file counts; the sale says what is missing.** Today's behaviour.

```text
RS-001 (A)
Resultados · RK-2026-013 · Hostelería Ejemplo
Venta USD 13,400.00 (T.C. 3.40)      S/ 45,560.00
⚠ 2 notas de crédito sin número: escríbelo
...
```

The sale is USD 1,000.00 too low until the number is typed, because the second copy counts too. Two different notes
of USD 1,000.00 and USD 500.00 count right (USD 13,900.00).

**Option B, proforma until every counted note has its number.** Recommended.

```text
RS-002 (B)
Resultados · RK-2026-013 · Hostelería Ejemplo · provisional
Venta (proforma) USD 15,400.00 (T.C. 3.40)   S/ 52,360.00
⚠ Faltan los números de 2 notas de crédito
...
```

No wrong total is ever shown. Once the numbers are typed, the same copy is seen as a duplicate and the sale is
USD 14,400.00.

## 8. Not in E8

Charts, a spreadsheet export, budgets or forecasts, a year view, profit per product or customer, IGV refunds and bank
charges (E10), accounting figures (the accountant's books remain the official ones).

## Open points

| #   | Question                                                        | Recommended answer                                                                                                                                                          |
| --- | --------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1   | Show the result without IGV, or with everything paid?           | Without IGV on the goods, with "IGV por recuperar" on its own line. It matches how prices are set today.                                                                    |
| 2   | Gastos carry no IGV split. Count them in full?                  | Yes. They are small next to the goods and this errs on the safe side.                                                                                                       |
| 3   | The quotation has no exchange rate: what then?                  | Ask once on the result screen. The same rate converts costs paid in dollars: simpler than the rate of each payment day, which quotation prices use (R-Q26), but less exact. |
| 4   | Should one gasto be split between two containers?               | No. A gasto belongs to one container or to none.                                                                                                                            |
| 5   | Which categories ask "¿De qué embarque es?"                     | You mark them in `/admin`; start with transport, pallets, fumigation and agency.                                                                                            |
| 6   | Who sees results?                                               | Only the admin.                                                                                                                                                             |
| 7   | A monthly message on its own?                                   | No. `/resultados` when you want it.                                                                                                                                         |
| 8   | Should merma lower the result?                                  | No separate line: what you paid and what you invoiced already include it.                                                                                                   |
| 9   | Also put invoices found in the mail into "Mi empresa" (RS-030)? | Yes, one button, never on its own. Skip it if the accountant only needs the gasto folder.                                                                                   |
