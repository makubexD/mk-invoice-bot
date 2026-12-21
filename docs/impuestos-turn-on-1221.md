# Impuestos: what it does and what turning it on needs (2026-12-21)

Read-only preparation. The module `tax` is **off** and stays off until the owner says so. Nothing was written live.

## 1. What it does today on main

Phase A of E10 is built (plan steps 1 to 9, `docs/plan-erp-tax-trail.md`). Admin only, chat command `/impuestos`.

- **Home:** this year's months with data, refunds in progress, the two latest closed months, "Otro mes", "Devoluciones" (R-TX3).
- **Month card:** its state comes from the guide, the amount, the payment and its proof (R-TX4). "Adjuntar archivo" files a PDF, JPG or PNG into Drive (R-TX6). "Escribir importe" takes the amount you type (E-D775). "Marcar pago" lists the bank-book outflows in soles and you tap the one that paid it (R-TX5).
- **Refunds (IGV de exportación):** request with an amount and optional day, then approve, reject or mark paid; "Marcar abono" lists bank-book inflows (R-TX7, R-TX8).
- **08:00 summary:** one line per month that has an amount and no payment (R-TX9).
- **/correo "Un mes de impuestos":** files a mail's PDF, JPG or PNG into a closed month as guide or proof (R-TX10).
- **Categories:** "Impuestos" and "Bancos" are offered, "Impuestos y bancos" is hidden (R-TX12, migration `0077_tax_categories.py`). Tables come from `0076_tax_trail.py`.
- The bot never declares, pays or works out a tax (R-TX2). There is no SUNAT call.

**Tested** (each test docstring starts with its requirement ID): `test_tax_module` (R-TX1, R-TX11: no start without `expenses`, Drive folders or the media seam), `test_tax_state` (R-TX3/4), `test_tax_book`, `test_tax_records`, `test_tax_refunds` (R-TX5/7/8, one live refund per month), `test_tax_files` (R-TX6, `_2` naming, bad type, Drive refusal), `test_tax_screens` (admin only, home, card), `test_tax_summary` (R-TX9), `test_tax_categories` (R-TX12), `test_inbox_tax` (R-TX10: retry, lost hold, second press). Not tested against real Drive or the real bank book: no first load of the book has run.

## 2. What is missing before it can be turned on

| Missing                                                                                                                              | Evidence                                                                 |
| ------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------ |
| The "Carpeta de impuestos" Drive folder, its link sent in /admin "Módulos" → "Impuestos" → "Datos"                                   | `modules/tax/module.py:62` (`tax.folder_id`, required: `settings.py:19`) |
| `expenses` on and working first                                                                                                      | `module.py:51` raises `ModuleOff("needs expenses")`                      |
| Drive folders and the media seam in the server                                                                                       | `module.py:53`                                                           |
| `inbox` on, only for "Un mes de impuestos" in /correo                                                                                | R-TX10; `modules/inbox/screens_tax.py`                                   |
| First month (default 2026-01, change in "Fechas y horarios")                                                                         | `settings.py:20`, `module.py:63`                                         |
| A deploy of main that has migrations 0076 and 0077                                                                                   | not deployed yet (project notes)                                         |
| Bank-book rows to tap: the first load (E4c) must have run, or "Marcar pago" lists nothing                                            | `mockups-e10-tax-trail.md` section 6                                     |
| Stale manual: `docs/manual/turn-on.md` order table and "You enter" table have no `tax` row, `handover.md` still says "mock-ups only" | lines 31-42, 91-104; `handover.md:26,113`                                |

SUNAT inputs: **none** are needed. No new Google scope: Drive access from `expenses` is reused. The Drive folder and the first load of the bank book are the only owner inputs.

## 3. Turn-on checklist, in order

1. **We:** deploy main (migrations 0076, 0077). Nothing changes for users: the module is off.
2. **We:** add a `tax` row to the turn-on tables in `docs/manual/turn-on.md` and fix `handover.md` (docs PR).
3. **Owner:** Gastos is on and the bank book has been loaded (otherwise "Marcar pago" is empty).
4. **Owner:** make the Drive folder for the accountants' guides and payment proofs, share it with the bot's Google account.
5. **Owner:** /admin "Módulos" → "Impuestos" → "Datos": send the folder link. The bot checks the folder.
6. **Owner:** "Encender" → "Confirmar". The bot restarts; check the card says "encendido".
7. **Owner:** `/impuestos`, open last month, attach the guide, type its amount, "Marcar pago", tap the bank row. Check the 08:00 line the next morning.
8. **Owner (optional):** with `inbox` on, file one accountants' mail with "Un mes de impuestos".
9. **We:** add the walk to `docs/manual/live-run.md` and record the result.

The first-month choice (step 5b, "Primer mes de impuestos") is the owner's too; the default is January 2026.

## 4. Flows that still need an approved mock-up first

Not built, not approved: **Detracciones** (E-D772). Its mock-up is below. The owner approves it, or edits it, before any build. The bank-exchange question (IM-040) is not repeated here: ITF, fees and exchanges moved to E4d (`mockups-bank-movements.md`).

```text
IM-030
Detracciones
Saldo al 30/11: S/ 312.00 (lo escribiste tú)
Este mes depositadas por compras: 2 · S/ 96.00
Este mes usadas para pagar impuestos: ninguna
Facturas con detracción sin depositar: 1
[Actualizar saldo] [Depósitos del mes] [Sin depositar] [Volver]
```

```text
IM-031  Actualizar saldo
¿Cuánto dice la cuenta de detracciones al 30/11?  (Escribe el monto en soles.)
[Cancelar]
```

```text
IM-032
Saldo al 30/11: S/ 340.00 · Antes: S/ 312.00 (escrito el 31/10)
[Guardar] [Corregir] [Volver]
```

```text
IM-034  Sin depositar
1. Proveedor Ejemplo SAC · F001-140 · detracción S/ 52.00 · factura 02/11
[Ya la deposité] [Volver]
```

```text
IM-035
Noviembre: pagaste impuestos con detracciones S/ 60.00
Eso baja el saldo de S/ 340.00 a S/ 280.00. ¿Lo anotas?
[Sí, anotar] [No] [Volver]
```

(IM-033, "Depósitos del mes", is in `docs/mockups-e10-tax-trail.md` section 4.) The balance is the number you typed; the bot only adds and subtracts what you tap, and nothing goes to the 08:00 summary.

**Open for the owner:** (6) does a purchase invoice carry a detracción mark? Until answered, "Sin depositar" lists only invoices you mark. (7) May a detracción pay a tax month, as a note you confirm (IM-035)? Recommended: yes.

Detracciones are **not** needed to turn Impuestos on: phase A works without them.
