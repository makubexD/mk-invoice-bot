# Mock-ups: old quotations and shipments (reconciliation phase 5)

Synthetic values. Not built: waits for the owner's pick on [decision-recon-p5-target.md](decision-recon-p5-target.md)
(E-D820). Option A is mocked in full; B shows only what changes in the live screens.

## Option A: read-only "Historial" (recommended)

The Ventas menu and the Embarques menu each get one button. History is never an action: nothing here creates, sends or
changes a row.

### Ventas menu

```
🧾 Ventas
[Nueva cotización]  [Por cobrar (3)]
[Catálogo]          [Historial]
[Salir]
```

### Search by old number

```
📚 Historial de cotizaciones antiguas (214).
Escribe el número de la proforma (por ejemplo Prof 12) o toca un año.
[2025]  [2026]  [Volver]
```

### Found

```
📚 Proforma 12
Fecha del archivo: 14/03/2025
Carpeta: Exportaciones / 2025 / Cliente A
Archivo: Prof 12.pdf
Es un registro antiguo: no se puede enviar, cobrar ni copiar.
[Otra proforma]  [Volver]
```

- Date is the Lima date of the file (what the inventory holds). The page says "Fecha del archivo", not "fecha de
  emisión", because that is all it knows.
- The file name and folder show only to people who may see Ventas (same right as **Mis cotizaciones**).

### Not found

```
📚 No encuentro la proforma 99 en el historial.
Revisa el número. Las cotizaciones nuevas (COT-2026-001 y siguientes) están en Mis cotizaciones.
[Buscar otra]  [Volver]
```

### Year list (ten per page, newest first)

```
📚 Historial 2026 (31):
· Prof 41 · 02/02/2026
· Prof 40 · 28/01/2026
· ... (10 lines)  … y 21 más.
[Siguiente]  [Volver]
```

### Embarques menu (only if the owner answers yes to question 2)

```
🚢 Embarques abiertos:
· ... (the open list)
[Cerradas]  [Historial]
```

```
🚢 Historial de embarques 2025 (38):
· Cliente A · 12 archivos · 03/2025 a 04/2025
· Cliente B · 7 archivos · 05/2025
· ... (10 lines)  … y 28 más.
[Siguiente]  [Volver]
```

A shipment line shows only the folder name, the file count and the first and last month: that is all the history table
holds. No booking, port or amounts.

### Admin texts

New kernel texts, editable in /admin: the five bot messages above, the **Historial**, **Otra proforma** and
**Buscar otra** buttons. No module setting; the button shows only when the history table is not empty, so a bot that
never applied `reconcile-history` shows nothing new.

## Option B: what changes in the live screens (not recommended)

An old proforma would appear in **Mis cotizaciones** next to the new ones:

```
🧾 Mis cotizaciones
· COT-2026-014 · Cliente C · USD 1,200.00 · enviada
· Prof 12 · Historial · sin total · antigua   ← new kind of row
```

Every such row needs a state the lapse, payment and reminder code treat as closed, a customer shown as "Historial", and
no total. The page above lists the cost per report; the screen is the easy part.

## Option C

No screen.
