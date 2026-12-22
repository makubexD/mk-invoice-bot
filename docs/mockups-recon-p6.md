# Mock-ups: month-end comparison and the archive switch (reconciliation phase 6)

Design only, nothing built. Decisions E-D798 to E-D802 are in `docs/plan-reconciliation.md`. Synthetic values.

## The month-end message today (GA-023 with GA-030)

```text
Revisión de Noviembre
...
Libro antiguo y libro nuevo: difieren en Banco A · PEN (S/ 12.50), Banco B · USD (US$ 3.00)
```

When every pair matches:

```text
Libro antiguo y libro nuevo: coinciden en todos los bancos y monedas
```

## Owner question P6-a: who receives the comparison

Today: whoever receives the monthly check. The line is read-only and stores nothing.

| Option                    | Effect                                            |
| ------------------------- | ------------------------------------------------- |
| Same people (recommended) | No change; one message a month                    |
| Owner only                | Other Gastos holders no longer see the comparison |

## Owner question P6-b: rename the old book at the flip?

After `old_book_archived` is true the bot stops writing to the old book. The name stays unless you choose otherwise.

| Option                                     | Effect                                                       |
| ------------------------------------------ | ------------------------------------------------------------ |
| Later, with the final switch (recommended) | Name unchanged now; R-G39 renames it with " (archivo)" later |
| At the flip                                | Old book becomes "<name> (archivo)" when the flag is set     |

## Owner question P6-c: may the bot stop writing to the old book by a setting?

R-G39 stops the old-book writes with the "Usar libro nuevo" menu, after R-G41 to R-G48. This asks for a one-way setting
instead, allowed only while the last monthly check matched.

| Option                                             | Effect                                               |
| -------------------------------------------------- | ---------------------------------------------------- |
| Setting, with the matched-check gate (recommended) | Stops the writes without building the menu; one-way  |
| Wait for the menu                                  | Nothing built now; the old book keeps receiving rows |

## Owner question P6-d: where do your own rows go after the flip?

You type rows in the old book today. After the flip it no longer receives anything.

| Option                        | Effect                                               |
| ----------------------------- | ---------------------------------------------------- |
| Through the bot (recommended) | You send the row to the bot; it goes to the database |
| Keep typing in the old book   | Not possible: the bot would not read it any more     |
