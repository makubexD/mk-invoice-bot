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

| Option                    | Effect                                       |
| ------------------------- | -------------------------------------------- |
| Same people (recommended) | No change; one message a month               |
| Owner only                | The accountants no longer see the comparison |

## Owner question P6-b: rename the old book at the flip?

After `old_book_archived` is true the bot stops writing to the old book. The name stays unless you choose otherwise.

| Option                                     | Effect                                                       |
| ------------------------------------------ | ------------------------------------------------------------ |
| Later, with the final switch (recommended) | Name unchanged now; R-G39 renames it with " (archivo)" later |
| At the flip                                | Old book becomes "<name> (archivo)" when the flag is set     |
