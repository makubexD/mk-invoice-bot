# Decision: the old loose files and rows (reconciliation, step 8)

For the owner. Synthetic values only. Nothing here is built; the build waits for your pick. Decision ids proposed:
E-D835 to E-D837 (the highest id in the specs, docs and sibling worktrees is E-D834; check again before taking them).

## The problem

The sheet-vs-database compare (`reconcile-compare`, `reconcile-exceptions`) finds many old things that nothing
explains: invoice files in the old Drive tree with no row in the book (`orphan_file`), book rows with no file
(`orphan_row`), and rows the database does not have (`only_sheet`).

The last read-only run (2026-12-22) covered 2025-01 to 2026-11, so its counts include October and November 2026, which
are after the cut-off below: 141 orphan files, 68 orphan rows, 32 `only_sheet` (those 32 are unverified: the report says
to check them before trusting). The number that matters here, how many sit before the cut-off, is not known yet; it
needs a run limited to the months before it. The old findings go back to Aug 2024.

The old working set was last edited on 2026-10-23, and the bot's first book rows are from 25 October. Before that the
old Drive and sheets were the books of record. The roadmap has no rule for what the new system does with the older
files, so the bulk load (step 8 in `docs/plan-reconciliation.md`) cannot start.

Nothing is lost whichever you pick: old files are never moved, renamed or written (the rule of the inventory).

## Option A: everything before the cut-off is history (recommended)

The old tree stays as it is. The new system files and reconciles only from the cut-off on. Older findings are kept in
the report and marked "history"; they are not offered again and are not counted as exceptions.

```
Conciliación: lo anterior al corte
Antes del 23/10/2026: 120 archivos sin fila, 60 filas sin archivo.
Quedan como historia. No se archiva nada.
[Ver la lista]  [Entendido]
```

- What you do: say "A" and give the cut-off date. The confirmation can be a report line you read; a bot screen is not
  needed and is not part of this option.
- Written where: one config value, the cut-off date. The reports mark and skip older findings. No Drive write, no
  sheet write, no filing.
- Reversible: yes. Change or remove the date and the findings count again; nothing was deleted.
- Cost: smallest. The compare and exceptions reports read the cut-off.
- Decisions that change: the roadmap line "treat as history or file" is settled. New E-D835: the cut-off and the
  "history" mark. The inventory's historic flag is today a code constant (`HISTORIC_BEFORE`, 2026-10-23); it would read
  the same config value, so there is one place for the date.
- Risk: an old invoice you may still need for the tax trail is not in the new system. It is still in the old tree.

## Option B: file only what matches a statement line

Old findings are filed only when a bank statement line confirms them (same amount, date within 3 days). The rest is
history as in A.

```
Archivos antiguos con línea de banco igual: 23
¿Archivo estos 23 con su fila?
[Ver la lista]  [Archivar 23]  [No]
```

- What you do: look at the list once, tap **Archivar 23** (or **No**).
- Written where: for each match, the file goes to its year folder in the new structure and a book row is added; the
  old copy is not touched.
- Reversible: the new rows can be annulled one by one; the old copy stays. A wrong match costs a correction each.
- Cost: medium to large. An orphan file today carries only its Drive id, number, year and month: no amount and no
  issuer. So B needs a reader for old Drive PDFs (most are PDF-only, the same limit as the 35 mails), a matcher against
  statement lines, a new "file an existing Drive file" path (no path does that today; the October batch files mail
  attachments), and a batch preview. It also needs the old statements loaded first: 37 EECC months are reported
  missing, expected to clear once #684 (the old file-name parser) is deployed.
- Decisions that change: new E-D836 (match rule and window); "nothing before the cut-off" no longer holds for matched
  files.
- Risk: statements do not cover cash or card payments, so some real invoices stay history anyway.

## Option C: file everything with one bulk approval

Every old file with a readable number, issuer and total is filed in one batch after you approve the dry run.

```
Archivo masivo (simulación)
Archivos: N. Listos: pocos. Necesitan revisión: la mayoría.
[Ver el CSV]  [Cancelar]
```

- What you do: read the dry-run CSV, approve a batch, then handle the rest by hand.
- Written where: a file and a book row per approved line, and a filing log row per file.
- Reversible: only by annulling each row. A bulk run that goes wrong is a big clean-up.
- Cost: largest. The same reader and the new Drive-file path as B, and the reader decides on years of PDFs; each wrong
  "ok" is a wrong tax record. Expect most files to need review, for lack of an XML.
- Decisions that change: new E-D837 (bulk approval, a stop threshold, a per-month cap) and the first-batch stop
  threshold (any refusal, total mismatch or growing exceptions), which was written for a batch of 2.
- Risk: a number written differently in the row than in the file (or two suppliers sharing a number) can make an
  already-booked invoice look like an orphan, and filing it would double it.

## Recommendation

**A.** The old tree is intact, the new system starts clean on a known date, and a missing old document is a lookup in
the old Drive, not a data-loss event. B can follow later for months where the statement is already loaded and an
audit needs the rows, as its own decision; C is not worth the wrong-record risk.

**Owner call:** A, B or C? If A: which cut-off, 2026-10-23 (last edit of the old set), 2026-10-25 (first bot rows) or
the end of that month?
