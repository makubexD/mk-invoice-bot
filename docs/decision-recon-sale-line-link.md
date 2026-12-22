# Decision: linking a "Cobro de cliente" line to a book row (reconciliation)

For the owner. Synthetic values only. Nothing here is built; the build waits for your pick. Decision ids proposed:
E-D824 to E-D826 (the highest id in the specs and docs on main is E-D823; check sibling worktrees before taking them).

## The problem

An incoming dollar transfer is answered "Cobro de cliente" (GA-585). By the spec this writes nothing (R-G45, E-D738);
the line stays open and the periodic pass links it to a book row added later, only when the dates are at most 3 days
apart (`_MAX_DAYS`, R-G43, E-D740). A real transfer whose book row was entered 4 days later is never linked, and there
is no screen to pick a row by hand. Today the bot also has no way to say which shipment or client the money was for.

## Option A: wider window, owner picks the row (recommended)

After the tap on **Cobro de cliente** the bot looks for unlinked book rows with the same amount and currency within 7
days and offers them. Nothing else changes: no sheet write.

```
"TRANSF RECIBIDA EXTERIOR"
IBK dólares ··0000 · 12/10 · entró US$ 5,000.00

Encontré filas del libro con el mismo monto:
[16/10 · Cobro Expo 12 · US$ 5,000.00]
[Ninguna]
```

```
Listo: unida a "Cobro Expo 12" (16/10).
```

- Taps: **Cobro de cliente**, then one row (or **Ninguna**, which leaves the line open as today).
- Written where: only the link between the bank line and the row, in the database (the same link R-G43 makes).
  The sheet is not touched.
- Reversible: yes, the link can be removed from the line; the row is unchanged.
- Decisions that change: E-D738 (the answer now ends in a link when the owner picks one), E-D740 (window 3 days for
  automatic links stays; 7 days only for the offered list). New E-D824: the offer window and its no-write rule.
- Cost: one screen, two or three kernel texts, expenses module only, no migration.

## Option B: Option A plus an optional label

As A, then one more step: the bot offers to add the shipment and client to the row's concept.

```
Unida a "Cobro Expo 12" (16/10).
¿Añado el embarque y el cliente al concepto?
[Sí, escribir]  [No]
```

```
Escribe: Expo y cliente (ej. "Expo 12 - Cliente Demo").
> Expo 14 - Cliente Demo
Listo. El concepto queda: "Cobro Expo 12 - Expo 14 - Cliente Demo".
```

- Taps: as A, then **Sí, escribir**, then one typed line (at most 60 characters, never logged, as E-D738).
- Written where: the link as in A, and the row's concept in the sheet through the supported correction path (the one
  used for edits of a movement row), never by hand.
- Reversible: the link yes; the concept only by a second correction. The known limit of E-D738 applies: a row edited
  in the sheet goes gone and its line stays linked.
- Decisions that change: E-D738, E-D740, and the rule that "Cobro de cliente" writes nothing becomes "writes only
  when the owner asks for a label". New E-D825 (label format) and E-D826 (which role may edit the concept).
- Cost: A plus a text step, a sheet write and its tests; a sheet write is the riskiest part.

## Option C: keep today's rule, label only on the bank line

Nothing is offered. The owner can add a short note that stays on the bank line (database only); the book row keeps its
old concept and the unlinked case stays unlinked.

```
"TRANSF RECIBIDA EXTERIOR" · entró US$ 5,000.00
Cobro de cliente. ¿Quieres anotar un detalle?  [Escribir]  [No]
```

- Written where: the bank line only. No row is linked or changed.
- Reversible: yes, delete the note.
- Decisions that change: none; E-D738 and E-D740 stay. A line whose row is 4 days later stays open for ever.
- Cost: smallest, but it does not solve the problem.

## Recommendation

**A.** It fixes the real case (row 4 days later) with no sheet write, so the book keeps one writer. B can follow later
as its own decision once A has run for a month and the label is still wanted.

**Owner call:** A, B or C? If A or B: is 7 days the right window?
