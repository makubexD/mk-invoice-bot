# ERP E8: results

What a container left, how the month went and what is still open. Screens: `docs/mockups-e8-results.md`.

## 1. Decisions of the coordinator (2026-12-08)

The mock-ups' open points 1 to 9 take their recommended answers.

## 2. Requirements

A **container** is an accepted quotation; its number (`RK-2026-013`) is also its purchase's and its embarque's.

| ID    | Requirement                                                                                                                                                                                                                                                                                 |
| ----- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-W1  | The module `results` is off by default. With it off nothing of E8 shows: no `/resultados`, no question in Gastos, no register button.                                                                                                                                                       |
| R-W2  | Only the owner sees results. Another admin who opens them is refused.                                                                                                                                                                                                                       |
| R-W3  | Results are computed when asked. Nothing stores a result and nothing is sent on its own.                                                                                                                                                                                                    |
| R-W4  | A gasto belongs to one container or to none. It is never split.                                                                                                                                                                                                                             |
| R-W5  | The owner marks in `/admin` which categories are container costs. At the start: Transporte, Pallets, Fumigación and Agencia de carga.                                                                                                                                                       |
| R-W6  | Registering a gasto of a marked category in `/gastos` asks which container it is, with "De ninguno". It shows numbers, never amounts, so a person with Gastos only answers it. With no accepted quotation it does not ask.                                                                  |
| R-W7  | From a container's costs the owner links a recent gasto that has no container, of any category, or takes one off.                                                                                                                                                                           |
| R-W8  | A gasto that Compras opened for a supplier payment is goods: it cannot be linked and is never counted as a gasto.                                                                                                                                                                           |
| R-W9  | Sale: the export invoices less the credit notes of the embarque, once their amounts are read; until then the agreed proforma, marked "(proforma)".                                                                                                                                          |
| R-W10 | A balance closed with a note is its own line, "No se cobrará".                                                                                                                                                                                                                              |
| R-W11 | Goods are without IGV: the supplier invoice in the order's net to gross proportion, else the final order's net, less the supplier's credit notes in the same proportion. The difference to gross is shown as "IGV de la mercadería por recuperar".                                          |
| R-W12 | Gastos count in full: payments out less refunds.                                                                                                                                                                                                                                            |
| R-W13 | Amounts are in soles. The rate is the agreed quotation's; when it has none, the owner is asked once and the rate is kept for that container. The same rate converts costs paid in dollars.                                                                                                  |
| R-W14 | A missing number is named, never guessed: the screen says "provisional" and what is missing (export invoice, supplier invoice, purchase, gastos).                                                                                                                                           |
| R-W15 | The margin is the result over the sale in soles. No merma line.                                                                                                                                                                                                                             |
| R-W16 | The list shows the containers newest first, each with its result, margin and collected share.                                                                                                                                                                                               |
| R-W17 | A container counts in the month its embarque was loaded. The month shows sales, the containers' result, gastos with no container by category, what is left, and the IGV to recover. A container with no rate and a gasto in dollars with no container are named and left out of the totals. |
| R-W18 | The month also shows, as of today: to collect, to pay and the gastos with no invoice.                                                                                                                                                                                                       |
| R-W19 | After the bot files an invoice found in the mail, one button registers it in "Mi empresa". It then follows the usual invoice checks and messages. Never on its own.                                                                                                                         |

## 3. Texts

Gastos asks and offers in its own texts (`GA-`, in the expenses spec's table). The results screens:

| ID     | Text                                                                                                                                                  |
| ------ | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| RS-001 | Venta{detail}: {sale}{written_off}\n− Mercadería sin IGV{order}: {goods}\n− Gastos del embarque ({n}): {gastos}\n= Resultado: {result}{margin}{notes} |
| RS-003 | La cotización no tiene tipo de cambio.\nEscríbelo (soles por 1 {currency}):                                                                           |
| RS-004 | Mercadería\n{goods}\nGastos\n{gastos}                                                                                                                 |
| RS-005 | Gastos recientes sin embarque:\n{lines}                                                                                                               |
| RS-008 | No puedo calcularlo: hay montos en {currency} y el tipo de cambio es de otra moneda.                                                                  |
| RS-009 | Solo el dueño ve los resultados.                                                                                                                      |
| RS-010 | {lines}                                                                                                                                               |
| RS-011 | Todavía no hay cotizaciones aceptadas.                                                                                                                |
| RS-012 | Escribe un número mayor que 0 y menor que 100, con hasta 4 decimales (soles por 1 {currency}).                                                        |
| RS-013 | ¿Qué gasto quito de este embarque?\n{lines}                                                                                                           |
| RS-014 | No hay gastos sin embarque.                                                                                                                           |
| RS-015 | Este embarque no tiene gastos.                                                                                                                        |
| RS-018 | Ese gasto ya cambió. No hice nada.                                                                                                                    |
| RS-101 | Qué dejó cada embarque                                                                                                                                |
| RS-102 | Ver costos                                                                                                                                            |
| RS-103 | Añadir gasto                                                                                                                                          |
| RS-104 | Quitar gasto                                                                                                                                          |
| RS-105 | Volver                                                                                                                                                |
| RS-106 | Más                                                                                                                                                   |
| RS-107 | Otros embarques                                                                                                                                       |
| RS-501 | Resultados                                                                                                                                            |
| RS-502 | (proforma)                                                                                                                                            |
| RS-503 | (pedido)                                                                                                                                              |
| RS-504 | (T.C. {rate})                                                                                                                                         |
| RS-505 | − No se cobrará ({amount}): {soles}                                                                                                                   |
| RS-506 | Cobrado: {received} de {sale} ({percent} %)                                                                                                           |
| RS-507 | IGV de la mercadería por recuperar: {amount}                                                                                                          |
| RS-508 | ⚠ Gastos sin factura: {n}                                                                                                                             |
| RS-509 | Falta: {missing}.                                                                                                                                     |
| RS-510 | factura de exportación                                                                                                                                |
| RS-511 | factura del proveedor                                                                                                                                 |
| RS-512 | compra                                                                                                                                                |
| RS-513 | gastos                                                                                                                                                |
| RS-514 | provisional                                                                                                                                           |
| RS-515 | {supplier} · factura {doc} · {net} + IGV {igv}                                                                                                        |
| RS-516 | {supplier} · pedido · {net} + IGV {igv}                                                                                                               |
| RS-517 | {supplier} · sin pedido confirmado                                                                                                                    |
| RS-518 | sin factura                                                                                                                                           |
| RS-519 | (nada)                                                                                                                                                |
| RS-520 | embarques                                                                                                                                             |
| RS-521 | cobrado {percent} %                                                                                                                                   |
| RS-522 | cerrado con nota                                                                                                                                      |
| RS-523 | falta el tipo de cambio                                                                                                                               |
| RS-524 | montos en otra moneda                                                                                                                                 |

## 4. Decisions

| ID     | Decision                                                                                                                                                                                     |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| E-D460 | The link is Gastos' own (a table beside the expense), so the question stays in the Gastos area and needs no results rights.                                                                  |
| E-D461 | The marked categories are a Gastos setting of a new kind, a set picked from a list. Unset means the four starting names.                                                                     |
| E-D462 | The rate asked for is kept by results, never written into the quotation.                                                                                                                     |
| E-D463 | Embarques has no public API while E6b is being built, so one read-only lookup in the kernel reads the load date and the invoice totals, as the capture lookup does.                          |
| E-D464 | `[Resultado]` on the embarque card waits until E6b is merged: `/resultados` is the way in.                                                                                                   |
| E-D465 | A mailed invoice enters capture as a message of the person who pressed, with its file already stored, so capture's pipeline is not changed.                                                  |
| E-D466 | A container has one rate: the quotation's currency in soles, dollars for a quotation in soles. An amount in another foreign currency leaves it with no result; it is named, never converted. |

## 5. Known limits

Charts, spreadsheet export, budgets, a year view, profit per product, IGV refunds and bank charges are not in E8.
Containers from before the system have no result. A supplier credit note lowers the goods only when Compras
records it.
