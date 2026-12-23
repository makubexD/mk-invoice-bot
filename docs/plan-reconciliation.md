# Plan: reconciliation of the old Drive, mail and sheet history with the new ERP

Single roadmap for phases 0 to 6. Status facts are taken from
[recon-readiness-1221.md](recon-readiness-1221.md) (audit, 2026-12-21, refreshed 2026-12-22); nothing is invented here.
No amounts, names or RUCs appear. Live is main commit `1b48143f98e2`, migration head 0087 (deploy tag file
`current_tag`), file dated 2026-12-22. Everything merged up to and including #699 is live; later merges (#700, #702,
#703, #704, #705) are not live.

The existing plan files number their own steps differently (step 1, 3, 4, 6, 7). This table is the one numbering for
the phases.

## Phases

| Phase | What                                                                                 | Plan file                                                          | PRs                          | Status                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| ----- | ------------------------------------------------------------------------------------ | ------------------------------------------------------------------ | ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| P0    | Drive inventory (step 1, `reconcile-inventory`) including the historic flag (step 3) | [plan-reconcile-inventory.md](plan-reconcile-inventory.md)         | #655, #658                   | Built: yes. Merged: #655, #658. Live: yes (deployed in `1b48143f98e2`). Live run: `reconcile-inventory` done (939 rows). Missing: the owner's Drive account signed in on the host; owner decision on the cut-off that makes a file "historic" (the first-batch page assumes the gap window starts 25 Oct 2026).                                                                                                                                                                                                                                                                                                                                                                                                    |
| P1    | Mailbox gap-window dry run (`mailbox-dry-run`)                                       | [plan-mailbox-dry-run.md](plan-mailbox-dry-run.md)                 | #656                         | Built: yes. Merged: #656. Live: yes (deployed in `1b48143f98e2`). Dry run live (199 rows). Code missing: none; data: re-run with the current build (amounts, #665).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| P2    | Sheet vs database compare (step 4, `reconcile-compare`)                              | [plan-reconcile-sheet-compare.md](plan-reconcile-sheet-compare.md) | #654                         | Built: yes. Merged: #654. Live: yes (deployed in `1b48143f98e2`). Compare live run done (259 rows). Missing: a real run for more than October; the report shows many old loose files and rows (Aug 2024 to Sep 2026) with no owner rule for them; owner decision: treat as history or file.                                                                                                                                                                                                                                                                                                                                                                                                                        |
| P3    | Exceptions list and missing statement months (`reconcile-exceptions`)                | [plan-reconcile-exceptions.md](plan-reconcile-exceptions.md)       | #660                         | Built: yes. Merged: #660. Live code: yes (deployed in `1b48143f98e2`); run not confirmed live. No count of missing `EECC` months exists; needs the inventory run (done live) before it can run.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| P4    | Live filing tool: `mailbox-file` / `mailbox-unfile` (step 7)                         | [plan-mailbox-filing.md](plan-mailbox-filing.md)                   | #663, #665, #668, #697, #699 | Built: yes. Merged: #663, #665, #668, #697 (pending-row link, two accounts in a currency), #699 (PDF-mail filing with no XML, files the guía, R-9.16). Live: yes (deployed in `1b48143f98e2`). No live filing yet (`mailbox_filing_log` has 0 rows). Dry run first, then `--apply` after the owner approves; decision page #668 waits for the owner's A/B/C; PDF-only mails now have a path via #699.                                                                                                                                                                                                                                                                                                              |
| P5    | Old quotations and shipments loaded as history tables (step 6, tooling only)         | [plan-reconcile-history.md](plan-reconcile-history.md)             | #661                         | Built: tooling only. Merged: #661. Live: yes (deployed in `1b48143f98e2`). #661 loads into history tables (dry run default), not into Ventas / Embarques; nothing maps history rows to live quotations or shipments, and no screen shows them; needs an owner decision on the target and a build.                                                                                                                                                                                                                                                                                                                                                                                                                  |
| P6    | Parallel month-end report and read-only archive switch                               | this file, Phase 6 plan below                                      | #696, #698, #700, #702, #705 | Built: the stop-writing switch (`old_book_archived`, flag off, #696; docs/plan-recon-p6-build.md), the sale-line-link offer after Cobro de cliente (#698, E-D824), the owner runbook (`docs/reconciliation-runbook.md`, #700, #702), and the read-only month definition-of-done check (`reconcile-month-done --month YYYY-MM`, R-9.16, #705; [plan-recon-month-done.md](plan-recon-month-done.md)). Merged: #696, #698, #700, #702, #705. Live: #696 and #698 are live (deployed in `1b48143f98e2`); #700, #702 and #705 are not live. R-G38 is built (GA-030 in the monthly check, E-D265); design for the archive switch decided in E-D798 to E-D803; owner answers P6-a to P6-d done 2026-12-22 (all option 1). |

## Order and gates

From the missing pieces in [recon-readiness-1221.md](recon-readiness-1221.md), in order. `[owner action]` marks a
step only the owner can do.

| #   | Item                                                                                                                                                 | Blocks                                                                                                                     | Type                                                                             | Status                                                                   |
| --- | ---------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| 1   | Deploy main (migrations for inventory, history, filing log, plus 0076/0077)                                                                          | First live filing                                                                                                          | [owner action]                                                                   | Done up to `1b48143f98e2` (later merges #700-#705 still not live)        |
| 2   | Re-run `mailbox-dry-run` with the current build so the report carries issuer, total and currency (#665)                                              | First live filing                                                                                                          | Read-only, minutes                                                               | —                                                                        |
| 3   | Answer decision page #668 (A, B or C; A recommended: the October batch is 2 invoices)                                                                | First live filing                                                                                                          | [owner action]                                                                   | —                                                                        |
| 4   | Run `reconcile-inventory`, then `reconcile-compare` and `reconcile-exceptions` live (read-only)                                                      | First live filing: they are the "check afterwards" of the first batch, and the stop threshold in #668 reads the exceptions | Read-only runs; needs #1 and the inventory run before the other two              | —                                                                        |
| 5   | PDF-only mails route: built in #699 (PDF-mail filing with no XML, files the guía, R-9.16)                                                            | Bulk (not the first batch of 2)                                                                                            | Built                                                                            | Done (built in #699)                                                     |
| 6   | Two unreadable XML files that travel with the two `ok` invoices: check whether the parser needs a small fix                                          | Later, unless the 2 invoices need them                                                                                     | Small follow-up if a parser gap; files are private mail                          | —                                                                        |
| 7   | Missing `EECC` months and the November BCP row 20/11: run the exceptions report live, then load statements through the existing intake (R-G54/R-G55) | Bulk                                                                                                                       | [owner action] data; needs #4 (inventory + exceptions)                           | —                                                                        |
| 8   | Owner rule for the old loose files and rows (Aug 2024 to Sep 2026): history only, or file                                                            | Bulk                                                                                                                       | [owner action] decision ([page](decision-recon-old-files.md)); needs P2 live run | —                                                                        |
| 9   | Phase 5 target: decide whether history rows become real Ventas / Embarques rows and build the mapping and a read-only view                           | Old-quotation part of the bulk load only                                                                                   | [owner action] decision, then a build ([page](decision-recon-p5-target.md))      | —                                                                        |
| 10  | Phase 6: build the parallel month-end report and the read-only archive switch (plan below)                                                           | Before the old book is retired                                                                                             | Later                                                                            | Done (built; see P6: #696, #698 live; #700, #702, #705 merged, not live) |
| 11  | Roadmap file `docs/plan-reconciliation.md` so phases 0 to 6 have one source                                                                          | Nothing                                                                                                                    | Done by this file                                                                | Done                                                                     |

Gates in one line: #1 -> #2, #3, #4 -> first live filing (P4 `--apply`); #4 (inventory first) -> P3 live run; #4 and
#5, #7, #8 -> bulk; #9 -> old quotations/shipments into Ventas / Embarques; #10 -> old book retired.

## Phase 6 plan

Spec: `specs/erp/mvp4a/spec.md` R-G38 (parallel run: each monthly check adds GA-030 comparing old and generated totals
per bank and currency), GA-030, E-D265, R-G39 (the switch: after it the bot stops writing to the old book and renames it
" (archivo)"; the accountants' copy is generated from the database), E-D266 (nothing of R-G39 is built) and E-D041
(closed: the switch ships after R-G41 to R-G48). No real values; fixtures synthetic.

Steps 1 and 2 settle the spec and the design before any code. Any step whose design the specs do not fix is marked
`[inline: design decision]`.

### Step 1: spec re-read and current monthly check `[inline: spec re-read of R-G38 and the monthly check's report]`

Files: none changed. Read `specs/erp/mvp4a/spec.md` rows R-G38, GA-030, R-G39, E-D265, E-D266 and the monthly check
code (`src/invoicebot/modules/expenses/books_check.py`, `month_message.py`, `sync.py`, `totals.py`) and record what the
monthly check reports today (the GA-030 line, only when `generated_book` is set; old book read fresh, new side the
database) and what the week/month-end comparison addition must report beyond it. Test:
`uv run pytest -q tests/integration/test_expenses_month_message.py` (baseline before any change).

### Step 2: report shape and archive-switch semantics `[inline: design decision]`

Files: none changed. Decide and record in the PR (R-G38 fixes the comparison per bank and currency but not the
month-end report's shape or who receives it; R-G39 describes the final switch, not a standalone read-only archive
switch):

- The monthly comparison report: read-only, an addition to the monthly check, totals per bank and currency from the
  old book vs the generated book; where it is shown/saved and how a difference is named.
- The read-only archive switch for the old book (R-G39): what it flips (the bot stops writing to the old book; whether
  the old book is renamed with " (archivo)" here or in the later switch), and what stays writable (the database, the
  generated "Libro de bancos", the accountants' copy; the old book stays readable and is never rewritten).

No test command (decision only).

### Decisions (steps 1 and 2, 2026-12-22)

Step 1 found: the monthly check already carries the parallel comparison. `books_check.compare` (E-D265) reads the old
book fresh from the configured tab and every tab holding the checked month, takes the generated side from the database
(`totals.by_bank`), and returns one difference per bank and currency (in plus out). `month_message.run` adds it as GA-030
to the GA-023 message, only when `generated_book` is set. `sync.py` writes the old book through `book.append_pending`
and the generated book through `generated.refresh`. So R-G38 is built; what is missing is the stop-writing switch and
the runbook.

- **E-D798** The month-end comparison report is the existing GA-030 line of the GA-023 monthly message, not a new
  message. A difference is named `{bank} · {currency} ({amount})`, the absolute in plus out difference, first entries then "y N más" (E-D265).
  Nothing new is shown or stored; step 3 only closes test gaps.
- **E-D799** The report goes to whoever receives GA-023 today. Owner answered P6-a (option 1, 2026-12-22): no other recipient
  (mock-up in `docs/mockups-recon-p6.md`).
- **E-D800** The archive switch is one boolean in the expenses settings, `old_book_archived` (default false) and it is
  R-G39's stop-writing effect, so it keeps R-G39's gate: it can be turned on only while the last monthly check
  matched (GA-032's rule, checked at config load or first sync by reading the stored check result) and with
  `generated_book` set. This is a spec change (R-G39 has no standalone flag): the owner approved it (P6-c, option 1,
  2026-12-22) and it is in the spec.
- **E-D801** Review of #686 found the flag cannot be a skip in `sync.py` alone. (a) A bot row is `pending` until the
  old-book write makes it `present` (`book.py` `append_pending`), and the generated book and GA-030 read only
  `present` rows, so skipping the write would freeze both. A row's database state must stop depending on the old-book
  write first (a separate "placed in old book" marker, expand-only migration). (b) The accountants' copy
  (`copy.refresh`) copies the old book's columns A to M, so it freezes at the flip unless it is rebuilt from the
  database (R-G39's last sentence). (c) The old book is written from `after.py`, `invoices.py`, `screens_unknown.py`,
  `screens_difference.py`, `reconcile.py`, `itf.py` and inside `sync.py` (`_rewrite_stale`, `_sync_itf`), through
  `book.py` and `book_owner.py` write functions. The guard goes at that seam, not in `sync.py`.
- **E-D803** After the flip: GA-030 is no longer sent (the old book has no new rows, so it would only report
  differences); the owner stops typing in the old book and owner rows are entered through the bot (owner answered P6-d, option 1, 2026-12-22). Still writable: the database, the generated "Libro de bancos", the copy built from the database. Flipping back
  is out of scope (rows held meanwhile would need a replay); the runbook says the flip is one-way. No menu, GA-026,
  GA-031 or GA-032 text is built (E-D266).
- **E-D802** The " (archivo)" rename is not part of this switch: R-G39 pairs it with the final menu switch, which
  waits for R-G41 to R-G48. Owner answered P6-b (option 1, 2026-12-22): no rename at the flip; " (archivo)" comes later with the final menu switch.

IDs E-D798 to E-D803 were checked against `specs/`, `docs/` and every sibling worktree (highest taken: E-D797). They are in
`specs/erp/mvp4a/spec.md`. The owner's answers (2026-12-22) are final, so steps 4 to 6 below may start.

### Step 3: read-only monthly comparison report `[worker]`

Files: `tests/integration/test_expenses_month_message.py`, `tests/unit/test_books_check.py` (new, pure
totals/difference cases). By E-D798 there is no new report: add only the missing tests for `books_check.compare` and
GA-030, and fix `books_check.py` or `month_message.py` only if a test finds a bug. Reuse `book_guard` and the fresh
old-book read. Tests (docstrings start with the requirement/rule ID): matching books; a differing pair per bank and
currency; no `generated_book`, no report; no writes to either book. Test:
`uv run pytest -q tests/integration/test_expenses_month_message.py tests/unit/test_books_check.py`.

### Step 4: decouple a row's state from the old-book write `[inline: design decision]`

Waits for the owner's answers (E-D800). Add an expand-only migration and a "placed in old book" marker so a bot row is
`present` (visible to the generated book and GA-030) without the old-book write; the old-book write sets the marker.
Flag off: behavior unchanged. Files and tests are listed when the step starts (it touches `book.py`, `generated.py`,
`books_check.py`, a migration and their tests; split in two if over 4 files).

### Step 5: accountants' copy from the database `[worker]`

Files: `src/invoicebot/modules/expenses/copy.py`, `tests/integration/test_expenses_copy.py` (extend). Build the copy
from the database in the same file, tab and columns A to M (R-G39) when `old_book_archived` is on; flag off keeps
copying the old book. Test: `uv run pytest -q tests/integration/test_expenses_copy.py`.

### Step 6: the stop-writing guard and `old_book_archived` `[worker]`

Files: `src/invoicebot/modules/expenses/settings.py` (`old_book_archived`, E-D800 gate), the write seam in `book.py` and
`book_owner.py` (one guard every old-book writer passes; callers listed in E-D801 are not edited), `month_message.py`
(no GA-030 when on, E-D803), `tests/integration/test_expenses_sync.py`. Tests: flag off keeps today's behavior; flag on
writes nothing to the old book from any of the writers in E-D801; generated book and copy still refresh; the old book
read still works; config validation refuses the flag without `generated_book` or without a matched last check. No
rename (E-D802). Test: `uv run pytest -q tests/integration/test_expenses_sync.py`.

### Step 7: owner runbook `[worker]`

Files: `docs/reconciliation-runbook.md` (new; or the section chosen in step 2). For the owner: what the parallel
month-end comparison report shows, how to read a per-bank-and-currency difference, when to flip the read-only archive
switch, what it flips, what stays writable and how to flip it back; no real RUCs, names, amounts or Drive ids. Test:
`npx prettier --check docs/reconciliation-runbook.md` (load nvm first with `source ~/.nvm/nvm.sh`).
