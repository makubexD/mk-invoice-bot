# Mock-ups: choose which pending bank line to answer (brief 1221-2200)

Synthetic values. Not built: waits for the owner's pick.

Today `Pendientes` lists up to 10 lines but asks only the first (the question the bot already asked, else the oldest
statement's first unanswered line, `unknown.pending_question`). With 51 open lines, a November line cannot be reached
without answering or parking about 40 others. Lines are listed oldest statement first (R-G45).

## Option A: month buttons under the list (recommended)

```
🏦 Movimientos pendientes (51):
· BCP soles ··0000 · 03/10 · salió S/ 999.00 · "TRANSF ..."
· ... (10 lines)  … y 41 más.
Elige el mes a responder:
[Octubre (28)]  [Noviembre (23)]
```

- A button asks the first unanswered line of that month, with the usual six buttons.
- The question gets one more button, **Saltar**: the line stays open (no answer stored) and the next line of the same
  month is asked; the skipped ones come back after the others.
- Needs a new screen argument (month) and two kernel texts; bank and expenses modules only, no migration.

## Option B: only Saltar (smaller)

The question gets **Saltar** and nothing else changes: a person skips forward line by line (about 40 taps to reach
November).

## Option C: newest first

Ask the newest statement's lines first. No new button, but October is then the one that is hard to reach.

**Owner call:** A, B or C? Also: should **Saltar** leave a line open forever, or park it as `later`?
