# Decision: the old loose files and rows (reconciliation, step 8)

For the owner. Synthetic values only. Nothing here is built; the build waits for your pick. Decision ids proposed:
E-D835 to E-D837 (the highest id in the specs, docs and sibling worktrees is E-D834; check again before taking them).

## The problem

The sheet-vs-database compare (`reconcile-compare`, `reconcile-exceptions`) finds many old things that nothing explains:
invoice files in the old Drive tree with no row in the book (`orphan_file`, 141 in the last read-only run), book rows
with no file (`orphan_row`, 68), and rows the database does not have (`only_sheet`, 32). They run from Aug 2024 to Sep 2026. The new system started filing on 2026-10-23, the date the old working set was last edited. Before that date the
old Drive and sheets were the books of record; the roadmap has no rule for what the new system does with the older
files. Without a rule the bulk load (step 8 in `docs/plan-reconciliation.md`) cannot start, and nobody knows whether
the 141 files are a backlog to file or just the past.

Nothing is lost whichever you pick: old files are never moved, renamed or written (the rule of the inventory), and
statement lines stay as they are.

## Option A: everything before 2026-10-23 is history (recommended)

The old tree stays as it is. The new system files and reconciles only from the cut-off on. Older findings are listed
once, marked "history", and never offered to you again.

```
Conciliación: revisión de lo antiguo
Hasta 22/10/2026: 141 archivos sin fila, 68 filas sin archivo.
Quedan como historia. No se archiva nada de esto.
[Ver la lista]  [Entendido]
```

- What you do: one tap, **Entendido**. Optionally open the list once.
- Written where: one setting in the database, the cut-off date (a config value, not code), and a "history" mark on
  each finding in the report. No Drive write, no sheet write, no filing.
- Reversible: yes. Change or remove the date and the findings count again; nothing was deleted.
- Cost: smallest. The compare and exceptions reports read the cut-off and skip findings older than it.
- Decisions that change: the roadmap line "treat as history or file" is settled. New E-D835: the cut-off and the
  "history" mark. The "historic" flag of the inventory (it assumes a gap window from 25 Oct 2026) takes its date from
  the same setting, so there is one place for it.
- Risk: an old invoice you may still need for the tax trail is not in the new system. It is still in the old tree.

## Option B: file only what matches a statement line

Old findings are filed only when a bank statement line confirms them (same amount and date within 3 days). The rest
is history as in A.

```
Archivos antiguos con línea de banco igual: 23
Archivar estos 23 con su fila?
[Ver la lista]  [Archivar 23]  [No]
```

- What you do: look at the list once, tap **Archivar 23** (or **No**). A second look is possible before the tap.
- Written where: for each match, the file goes to its month folder in the new structure and a book row is added
  through the supported path (the same filing the October batch uses); the old copy is not touched.
- Reversible: the new rows can be annulled one by one; the old copy stays. A wrong match is possible and costs a
  correction each.
- Cost: medium. A matcher between old files and statement lines, a batch preview, tests. It needs the old statement
  files to be loaded first (step 7: 37 EECC months are still missing).
- Decisions that change: new E-D836 (match rule and window); the filing rule "nothing before the cut-off" no longer
  holds for matched files.
- Risk: the statements do not cover cash or card payments, so some real invoices stay history anyway.

## Option C: file everything with one bulk approval

Every old file with a readable number, issuer and total is filed in one batch after you approve the dry run.

```
Archivo masivo (simulación)
141 archivos: 118 listos, 23 necesitan revisión.
[Archivar 118]  [Cancelar]
```

- What you do: read the dry-run CSV (118 lines), tap **Archivar 118**, then handle the 23 by hand.
- Written where: 118 files and 118 book rows in one run; a filing log row per file.
- Reversible: only by annulling each row. A bulk run that goes wrong is a big clean-up.
- Cost: largest. The same reader that files mail today (and its PDF-only limits) now decides on years of files; each
  wrong "ok" is a wrong tax record. Months of old rows would duplicate rows the old book already has.
- Decisions that change: E-D837 (bulk approval, a stop threshold, a per-month cap) and the first-batch rule that
  limits a run to 2 invoices.
- Risk: duplicates against the old book, which is still the sheet of record until the archive switch.

## Recommendation

**A.** The old tree is intact, the new system starts clean on a known date, and a missing old document is a lookup in
the old Drive, not a data-loss event. B can follow later for the months where the statement is already loaded and an
audit needs the rows, as its own decision; C is not worth the wrong-record risk.

**Owner call:** A, B or C? If A: is 2026-10-23 the right cut-off, or should it be the end of that month?
