# Decision: attach documents to a hand-typed bank book row

For the owner. Synthetic values only. Nothing here is built; the build waits for your pick. Decision ids proposed:
E-D830 to E-D833 (the highest id on main is E-D826; check sibling worktrees before taking them).

## The problem

Goal: every bank statement line has its sheet row and its documents (invoice, guía) in Drive. Today:

- `/gastos` lists only expenses the bot made. A row you typed by hand in the book ("FACTURA PENDIENTE", the pending
  mark) is not in it, so "Nuevo gasto" for that payment appends a second row: a duplicate.
- `mailbox-file` links a pending row (R-9.16, `mailbox_filing_link.decide`) only for a mail with XML, a row whose out
  amount equals the invoice group's total (tolerance 0.05, 45-day window), or two invoices summing to it. It has no
  guía, and it cannot put one invoice on two rows.

## What is wanted

From chat, pick one pending book row (or two), send the invoice PDF and the guía, and get: the files in Drive, the
row's concept updated with the document names (as `names.linked_concept` does today), and no new row.

## Proposed behaviour (same for every option)

1. A new button on the `/gastos` list: **Fila pendiente**. It lists the book's pending rows (concept ends with the
   pending mark, notes columns H to K empty, as `_candidate` requires), newest first, 8 per page, each as
   `fecha · concepto · S/ monto`.
2. The person taps one row (or, with **Dos filas**, two). The bot asks for the files: invoice PDF or photo, then guía
   (**Sin guía** skips it). Reading and Drive naming reuse "Adjuntar" (`screens_attach`, `drive`).
3. **Exact total only.** The invoice total must equal the row amount (two rows: their sum), to the cent. If it does
   not, the bot says so and offers **Elegir otra fila**, **Ya la pagué por otro monto** (asks, files nothing yet) and
   **Cancelar**. It never links on a near match here: a person is choosing, so the tolerance of the mail path does not
   apply.
4. On the answer the files go to Drive, the concept gets the document names, and the row is marked filed. One
   transaction in the database (outbox for the sheet write, as everywhere); a restart before it commits loses nothing
   filed.
5. A row already linked or with notes cannot be picked (it is not listed).

## Mock-up

```
🧾 Filas pendientes del libro (3):
[12/11 · FACTURA PENDIENTE ACME · S/ 1,180.00]
[14/11 · FACTURA PENDIENTE TRANSP · S/ 354.00]
[20/11 · FACTURA PENDIENTE ACME · S/ 590.00]
[Dos filas]  [Volver]
```

```
Elegiste: 12/11 · ACME · S/ 1,180.00
Mándame la factura (PDF o foto).
[Cancelar]
```

```
Factura F001-123 · total S/ 1,180.00 · coincide con la fila.
Mándame la guía, o toca:
[Sin guía]  [Cancelar]
```

```
✅ Archivado. Fila 12/11 ahora dice: "ACME F001-123 GR T001-45".
Archivos en Drive: Compras/2026-11/...
```

Total differs:

```
La factura suma S/ 1,100.00 y la fila dice S/ 1,180.00. No la archivo.
[Elegir otra fila]  [Ya la pagué por otro monto]  [Cancelar]
```

## Options

- **A (recommended): the screen above.** New screen and texts in the expenses module; reuses the mail path's concept
  rule and the "Adjuntar" file steps; no migration. One invoice on two rows is **Dos filas** only (sums must match).
- **B: smaller.** Only one row, no **Dos filas**; the two-row case stays a hand job.
- **C: automatic.** On "Nuevo gasto", if a pending row of the same amount exists, ask "¿Es esta fila?" before
  appending. Fewer taps, but it only helps when the person starts from "Nuevo gasto", and several equal rows still
  need the list.

## Owner calls

1. A, B or C?
2. Should **Ya la pagué por otro monto** exist (a part payment or a bank fee), or is the exact match the only way?
3. After filing, should the row's pending mark be removed, or kept with the document names added as the mail path does?
4. Who may use it: only the book owner, or any person with the expenses area?

No code is touched by this page.
