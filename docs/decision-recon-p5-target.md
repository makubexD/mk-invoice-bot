# Decision: what the old quotations and shipments become (reconciliation phase 5)

For the owner. Synthetic values only. Nothing here is built; the build waits for your pick. Source:
[plan-reconciliation.md](plan-reconciliation.md) (phase P5, gate item 9) and
[plan-reconcile-history.md](plan-reconcile-history.md) (#661). Decision ids: E-D820 to E-D823 (the highest id on main
and in every sibling worktree is E-D803).

## Where we are

`reconcile-history` (#661) can copy the old proformas (`Prof<n>`) and the shipment folders under `Exportaciones` into two
tables, `history_quotes` and `history_shipments`. It runs as a dry run by default and has not been applied live.
Nothing reads those tables, so no screen shows them and nothing links them to Ventas or Embarques.

What the two tables hold (all that a file name and a date can give):

| Table               | Holds                                                                          |
| ------------------- | ------------------------------------------------------------------------------ |
| `history_quotes`    | old number (`Prof12`), file name and folder, the document date (the file date) |
| `history_shipments` | shipment folder, year, how many files, first and last file date                |

What the live rows need and the history cannot give: Ventas needs a customer, a currency, a total, a state and who
created it; Embarques needs the confirmed quotation, a customer, who confirmed it and (to be useful) a booking, port and
load date. None of that is in a file name.

## The three options

### A. History stays reference: a read-only "Historial" screen (recommended)

The history rows stay in their own tables. Ventas and Embarques each get one extra button, **Historial**, that finds an
old proforma by its old number and shows its date and where the file is. Nothing is created in Ventas or Embarques.

| Effect on           | Result                                                                                                                         |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| Numbering           | None. `COT-YYYY-NNN` is untouched and the old `Prof<n>` numbers are never reused: a new quote cannot clash.                    |
| Reports             | Month, payment and reminder reports see only live rows, so old quotations never show as open, lapsed or unpaid.                |
| Exports             | The exports module (documents, packing lists, bills of lading, reminders) never reads history: no old shipment is chased.      |
| Old-book retirement | The old sheets can be retired, but the Drive folder must stay: Historial only points at the files.                             |
| Risk                | Lowest. One read-only query per screen, no migration beyond the two history tables (already merged as 0082, not yet deployed). |
| Cost                | Small: four screens in Ventas and one in Embarques, about eight kernel texts, no new tables.                                   |

### B. History rows become real Ventas and Embarques rows

A mapping creates a `sales_quotes` row for every old proforma and an `exports_operations` row for every shipment folder.

What maps: the old number (kept as the visible number), the document date (as `created_at`), the file (as the version's
file). What cannot map from a name and has to be invented or left empty: customer, currency, total, state, and the five required columns (`customer_id` twice, `created_by`, `confirmed_by`, `quote_id`), the quotation behind each shipment, and for each quote a `sales_versions` row (`language`, `terms` and `validity_days` are required). `state` defaults to `draft` and `pay_state` to `pending`, so a plain insert makes open, unpaid quotes, and the state check has no historic value (a constraint migration). One live operation per quote (`exports_operations_live`) means every old shipment needs its own placeholder quote. A mapping needs
either a placeholder customer ("Historial") and a placeholder owner, or the owner filling the customer of every old row
by hand.

| Effect on           | Result                                                                                                                                                                                                                                                  |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Numbering           | The old numbers would sit in the `COT-` table (`number` is UNIQUE and free text), so the check that the next number is unused has to learn a second pattern. Duplicates (two files, one number) are already conflicts in the planner and stay unmapped. |
| Reports             | Every old row enters the month, payment and lapse reports with no total and a placeholder customer: they must be filtered out of each of the about 50 queries in 12 files or they show as open and unpaid.                                              |
| Exports             | Old shipments would show as open operations and trigger reminders, bank matching and the SUNAT checks unless each reader filters them.                                                                                                                  |
| Old-book retirement | Looks complete (everything is in one place) but the data inside is placeholders, so it is not a record the books can rest on.                                                                                                                           |
| Risk                | High. This is the reason the history tables were kept apart in #661.                                                                                                                                                                                    |
| Cost                | Large: the mapping, a "historic" state in every reader, tests per reader, and the owner's hand work on customers.                                                                                                                                       |

### C. Leave them in the old sheets and Drive

Nothing is built. The old proformas and shipment folders stay where they are; nobody looks them up from the bot.

| Effect on           | Result                                                                                                        |
| ------------------- | ------------------------------------------------------------------------------------------------------------- |
| Numbering           | None.                                                                                                         |
| Reports             | Unchanged.                                                                                                    |
| Exports             | Unchanged.                                                                                                    |
| Old-book retirement | The old sheets and the Drive folder must stay, because they are the only place the old quotations are listed. |
| Cost                | Zero, and `reconcile-history` is never applied.                                                               |

## Recommendation

**A.** It answers the one real question the old rows serve ("did we quote this customer before, and where is the file?")
without putting placeholder rows in the live books. B costs the most and gives rows that cannot be trusted; C is fine only
if the old sheets are kept forever. A can later grow into B for one customer at a time if a real need appears (a person
fills the customer, then the row is promoted).

## What each answer starts

- **A:** apply `reconcile-history` live (after the October batch, see gate items 1 and 4), then build the **Historial**
  screens (mock-ups in [mockups-recon-history.md](mockups-recon-history.md)). About four steps in Ventas, one in
  Embarques.
- **B:** a new plan with the mapping and the "historic" filter in every reader; review at full tier.
- **C:** close gate item 9; keep the old sheets.

## Questions for the owner

1. **A, B or C?** (E-D820)
2. If A: should **Historial** also list the shipments (folder, year, files, dates), or only the old proformas? Shipment
   folders give only a count and two dates, so the list is short on facts. (E-D821)
3. If A: may the search also find an old number typed as `Prof 12`, `prof-012` or `12`? The planner already treats the `Prof` forms
   as one number; a bare `12` is new. (E-D822)
4. If B is chosen anyway: the placeholder customer name and owner for the old rows. (E-D823)
