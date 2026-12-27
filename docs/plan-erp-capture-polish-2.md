# Capture polish 2: the folder says what was bought, and a book row goes where its date belongs

Roadmap: `docs/plan-erp-capture-gastos.md`. The first polish (`docs/plan-erp-capture-polish.md`, PR #745) is live,
and its live proof passed on 2026-12-26. The owner then raised four points. This plan builds two of them, leaves one
as it is with the reason, and undoes the proof so the same receipt is sent once more.

1. **Folder name.** The bot names an expense's folder number and vendor (`08_<vendor>`). The owner's own folders of a
   meal carry a word first (`13_Comida_<vendor>`). Built: steps 2 to 4.
2. **The number.** The proof got 08 and left 07 unused, because the undo before it kept the month's counter. Host
   step 6 sets the counter back, so the receipt is 07.
3. **"Abrir libro" opens the book, not the row.** Left as it is: see "Left out".
4. **A book row by date.** The bot writes its row after the last one, so a payment of October lands under the rows
   of November. Built: steps 5 and 6, after the inspection below.

## The inspection (point 4), measured on the live book on 2026-12-26

- **The owner keeps the book by date.** Of the 831 rows the owner wrote (sheet rows 7 to 837), 9 are under a later
  date, all inside their own month. The 16 rows the bot wrote (838 to 853) are in the order they were written:
  October, November, October again. So the disorder is the bot's, and the owner's request is the book's own habit.
- **A row's number is its last known place, by design.** `expenses_book_rows.sheet_row` is checked against the
  sheet before every write. A rewrite (R-G16) writes only where the row still holds the stored values, else where
  exactly one row holds them. The owner sync (R-G17) runs once a day and after an expense's own writes; the rows of a
  statement (ITF, fees) and of an unknown line are written with no sync after. It matches a bot row at its place and
  else by its values, and an owner row by the digest of its cells, in sheet order. A row the owner moves or inserts
  is followed today, except that of two equal rows only one gets its place stored. So the bot renumbers after its
  own insert and does not lean on the sync.
- **What an insert shifts.** Every row under it, on the sheet and in `expenses_book_rows`. Nothing else keeps a row
  number that is written through: the mail filing's undo log (`mailbox_filing_log`, empty on live) compares the row
  with what it logged before it writes and skips a row that moved; a "Fila N" button (GA-022) is checked against
  the row's values when it is pressed (`book.rewrite_at`).
- **What an insert does to the owner's sheet.** Columns H to N of the rows read (834 to 853) are empty: there is no
  running balance and no formula per row. The totals of rows 2 to 5 are sums over fixed ranges from row 7
  (`SUMIF($A$7:$A$2199, …)`, `SUM(D7:D1246)`), and Sheets widens a range when a row is inserted inside it. The
  filter and the two colour rules of column A are ranges too. No protected range, no merged cell.
- **The Sheets API can do it in one request.** `spreadsheets.batchUpdate` with `insertDimension` and `updateCells`
  applies both or neither. The adapter sends each request once and never retries (`GoogleSheetRows._send`).

## Design notes

- **Where a row goes.** Find the last row of the tab whose date (column B) is on or before its own, then the first
  dated row under that one: the new row is inserted right above it. Rows with no date between the two (a note, a
  blank line, a date the bot cannot read) stay with the row above them. A row of the same date goes under the rows
  of that date, so a day keeps the order things arrived in. When no dated row comes under it, the new row is the
  latest and is written after the last row with anything in A to K, as today, with no insert. So a row with only a
  note in column K at the end of the book is never pushed down (plan review, 2026-12-26).
- **What counts as a date.** A cell of column B that is text and that `names.parse_date_text` reads (`d/m/yyyy`).
  An empty cell, a number or any other text is no date.
- **Disorder pushes a row down, never up.** The other rule, "before the first row dated after it", puts a row among
  old months when one old row carries a wrong late date. With the rule chosen, a wrong date in the sheet can only
  send a new row lower, toward where it goes today.
- **When no place is found the row is appended.** A row with no date, or dated before every row of the book (a
  mistyped year), is written after the last row, where the owner looks first.
- **One request, both or neither.** The new port method `insert_row` inserts the row and writes its cells in one
  `batchUpdate`. A blank row can never be left in the book. The new row takes the format of the row above it.
- **The write keeps its three marks.** The chosen row is stored with `book_row_append_started` before the request,
  `book_row_append_landed` after it, and the row is read back before it is `present`, as R-G15 has it. The started
  mark says when the row is an insert. An insert that never happened leaves another row at that place, so the place
  is cleared and chosen again.
- **An insert whose answer was lost is renumbered when it is found** (plan review, 2026-12-26). The next run finds
  the row at its place with a started mark that says insert and no landed mark. It then stores the landed mark and
  renumbers the rows under it, in one transaction, before it marks the row present; a landed mark is there from then
  on, so it cannot happen twice. Without this, two inserts with lost answers, the second above the first, would
  leave the first with a stale number, and the next run would clear it and insert it again. The owner sync waits
  while a pending row has a place (`_append_unresolved`), so it has not moved those numbers in between. A rewrite or
  a correction that finds one of those rows by its values in that window stores its true place, and the renumber
  then adds one: such a row was found alone by its values, so the next write to it finds it again.
- **A placed row is settled before a new one is placed** (plan re-review, 2026-12-26). A row with a lower id can
  become pending later (an ITF row of zero that gets its amount). Placed first, it would take a number from the
  sheet as it is now, and the lost insert settled after it would add one to it. So a run takes the pending rows
  that have a place first, then the others, each group in id order: at most one lost insert is open at a time.
- **The rows under it are renumbered with the landed mark.** In the transaction that stores
  `book_row_append_landed`, every stored row of that tab at or under the place, except `gone` ones, gets its number
  plus one. Without it two equal bot rows under the insert (two fees of one day) would keep a stale number: the sync
  counts one of them without storing its place.
- **Known limit, as today.** A request applied by Google whose answer was lost, after which the owner moves that
  row before the next run, is written again. That is the `shortcut:` already on `_mark_landed`, and it holds for an
  insert as for a write.
- **Every bot row goes by date**: expenses, fees, ITF, movements and money in. They all pass through
  `book.append_pending`. The mail filing (R-9.16) writes its rows with its own code, by hand, and is not changed.
  Its undo compares a row with what it logged before it writes, so after an insert above that row it skips it as
  edited; the log is empty on live.
- **A folder label belongs to a category, and most have none.** The owner's folders name what was bought in the
  vendor's own short name (`<vendor> - PALLETS`); only a meal needs a word, since a restaurant's name says nothing.
  So a category may have a folder label, and the folder is `<NN>_<label>_<short name>` only then. The label is the
  setting `expenses.folder_labels`, category id to label, as `container_categories` already names categories by
  id. Live gets one: the food category, "Comida".
- **Why not the category's name in every folder.** It was the first idea. It changes the folder and the book concept
  of every expense, 186 assertions in 45 test files, to give the owner names they did not ask for
  (`11_Agencia de carga_<vendor>`).
- **The label is part of the folder name, so the concept carries it**: `(07_Comida_<vendor>) -- F001-123`, as the
  owner writes it. The code that reads a name back (`names.short_name_of`, `book_owner._linked_expense`,
  `month_check`) compares what follows the number on both sides, so it needs no change.
- **A name is fixed when the expense opens.** A later change of category, label or short name renames no folder and
  rewrites no concept, as a vendor's new short name does not today.
- **No migration, no new text, no new dependency.** One setting.

## Left out

- **"Abrir libro" opening the row.** The link needs the tab's numeric id. Gastos would ask Google for it while the
  closing message is written, inside that message's transaction, with a failure of its own to handle. The owner
  said a limit is fine (2026-12-26). The text still says "Fila N del libro".
- **A screen to edit a category's folder label.** One label exists. The operator sets it in the config.
- **Moving the rows the bot wrote before.** Not code: host step 5 puts them in date order once, with the owner's GO.
- **Moving a row whose date is corrected later.** `correct_income` rewrites the date in place (R-G16). The row stays
  where it is.

## Questions for the owner (the plan builds the defaults)

The owner asked on 2026-12-25 for the recommended answer to be taken for a plan's questions. Each default below is
built; the last step records them in the roadmap, and the final message lists them so one can be overruled.

1. **Which folders get a word first.** Only those of a category with a label. Live starts with one, the food
   category as "Comida". Default: yes. Say which other categories want a word.
2. **Folders that exist keep their names.** Default: yes.
3. **Every row the bot writes goes by date**, not only an expense's. Default: yes.
4. **The place**: above the first dated row that comes after the last row dated on or before the new one; a row
   dated before the whole book, or after all of it, goes to the end. Default: yes.
5. **The 15 rows the bot wrote out of order** (838 to 852) are put in date order once, by hand (host step 5).
   Default: yes, and it still waits for a GO, as every host step does.
6. **To tell:** "Abrir libro" still opens the book and not the row.
7. **To tell:** the receipt comes back as number 07.

## Step 1: the rules `[inline: spec wording]`

Files: `specs/erp/mvp4a/spec.md`.

- R-G9: the folder is `<NN>_<short name>`, or `<NN>_<label>_<short name>` when the expense's category has a folder
  label (`expenses.folder_labels`, R-G27). The name is fixed when the expense opens: a later change of category,
  label or short name renames nothing.
- R-G15, in place of "appended after the last non-empty row of columns A to K of the book tab": one row per
  payment, placed where its date belongs: right above the first dated row that comes under the last row of the tab
  whose date in column B is on or before its own, so rows with no date stay with the row above them. When no dated
  row comes under it, when no row is dated on or before it, or when it has no date, it is written after the last
  non-empty row. In place of "The bot never inserts a row,
  deletes a row": the bot inserts only that one row, in one request with its values, so both happen or neither; it
  never deletes a row. "It re-reads the tail before writing" becomes "It re-reads the tab before writing". After an
  insert the stored number of every row of that tab at or under it, except rows gone, goes up by one, with the mark
  that the write landed; an insert found later with no such mark gets both then. The concept sentence gains: the
  folder's name, so a label is part of it.
- R-G27: the key `folder_labels`, category id to label, none by default; a label is at most 20 characters, with no
  parenthesis, slash or line break.
- New decision E-D862, dated 2026-12-26, in a sentence or two each: the five findings of "The inspection" with their
  numbers, and the design notes "Where a row goes", "What counts as a date", "Disorder pushes a row down, never up",
  "One request, both or neither", "The rows under it are renumbered with the landed mark", "An insert whose answer
  was lost is renumbered when it is found", "Known limit, as today", "A folder label
  belongs to a category, and most have none" and "Why not the category's name in every folder". It ends with what
  is left out: the link to the row, and a row whose date is corrected later, each with why.

Test: `npx prettier --check specs/erp/mvp4a/spec.md`

## Step 2: the folder label setting `[worker:low]`

Files: `src/invoicebot/modules/expenses/settings.py`, `tests/unit/test_expenses_settings.py`,
`config/erp.example.yaml`, `docs/manual/erp-modules.md`.

- `ExpenseSettings` gets `folder_labels: dict[int, str] = Field(default_factory=dict)` after `tip_limit_percent`,
  with the comment "The word a category's expense folders carry before the short name; a category with none adds
  nothing (R-G9)."
- A `model_validator(mode="after")` named `_labels_fit_a_folder_name` refuses a label that is not what
  `names.clean_short_name` returns for it, that is longer than 20 characters (a named constant in `settings.py`),
  or that holds "/" or "\\". The error names the category id, never the label's rules in full.
- `config/erp.example.yaml`: `#   folder_labels: {3: "Comida"}` in the expenses block, with a comment line as the
  neighbouring keys have. `docs/manual/erp-modules.md`: its row in the expenses settings table. It is not added to
  `/admin`.

Cases (R-G27):

- a section without the key gives an empty mapping.
- `{3: "Comida"}` is accepted and read back as given.
- refused, each alone: an empty label, `"Comida (local)"`, a label with two spaces together, a label of 21
  characters, `"a/b"`, a label with a line break.

Test: `uv run pytest -q tests/unit/test_expenses_settings.py`

## Step 3: a folder name with a label `[worker:low]`

Files: `src/invoicebot/modules/expenses/names.py`, `tests/unit/test_expenses_names.py`.

- `folder_name(nn: int, short_name: str, label: str = "") -> str`. With a label that is not empty after the same
  cleaning the short name gets, the name is `f"{nn_text(nn)}_{label}_{short_name}"`; otherwise it is today's. The
  docstring shows both forms, `14_Grifo Sur` and `13_Comida_Pan del Sur`, and cites R-G9.
- Nothing else in `names.py` changes.

Cases (R-G9):

- `folder_name(13, "Pan del Sur", "Comida")` is `"13_Comida_Pan del Sur"`.
- `folder_name(14, "Grifo Sur")` and `folder_name(14, "Grifo Sur", "")` are `"14_Grifo Sur"`.
- a label of spaces only adds nothing.
- `short_name_of("13_Comida_Pan del Sur")` is `"Comida_Pan del Sur"` and `nn_prefix` of it is 13.
- `parse_concept(concept(folder_name(13, "Pan del Sur", "Comida"), "filed", "F001-123"))` gives the number 13, the
  name `"Comida_Pan del Sur"` and the document `"F001-123"`.
- the existing folder name tests pass unchanged.

Test: `uv run pytest -q tests/unit/test_expenses_names.py`

## Step 4: an expense's folder takes its category's label `[worker]`

Files: `src/invoicebot/modules/expenses/records.py`, `src/invoicebot/modules/expenses/expenses.py`,
`src/invoicebot/modules/expenses/api.py`, `tests/integration/test_expenses_api.py`.

- `NewExpense` gets `folder_label: str = ""` as its last field; its docstring says the label is the category's,
  from the settings (R-G9).
- `expenses._insert_expense`: `names.folder_name(nn, new.short_name, new.folder_label)`.
- `api.create_expense`: `NewExpense(..., payment, env.settings.folder_labels.get(category_id, ""))`. Its signature
  does not change, so the captured flow, `/gastos`, a supplier payment (R-Q65) and an approved receipt (R-U13) all
  get the label.

Cases (R-G9), in `test_expenses_api.py`, beside the existing `create_expense` tests:

- settings with a label for the expense's category: `folder_name` is `01_<label>_<short name>`, the book row's
  concept is `(01_<label>_<short name>) -- FACTURA PENDIENTE`, and the number is still `G-<year>-<month>-01`.
- settings with a label for another category only: the folder name is `01_<short name>`.
- the existing tests pass unchanged (no label in their settings).

Test: `uv run pytest -q tests/integration/test_expenses_api.py`, then `uv run mypy src`

## Step 5: the sheet port inserts a row `[worker]`

Files: `src/invoicebot/kernel/storage.py`, `src/invoicebot/erp_google/sheets.py`,
`tests/unit/test_erp_google_sheets.py`, `tests/integration/expenses_fakes.py`.

- `SheetValues` gains, after `write`:
  `async def insert_row(self, spreadsheet_id: str, tab: str, row: int, values: Sequence[Cell]) -> None`. Docstring:
  insert one row at `row`, moving that row and every row under it one down, and write `values` raw from column A,
  in one request, so both happen or neither (R-G15). The new row takes the format of the row above it. A call whose
  answer was lost may have been applied: the caller reads the row before it calls again.
- `GoogleSheetRows.insert_row`: `ValueError` when `row < 2` (there is no row above to take the format from). Inside
  `storage_errors()`: the `sheets.properties` GET that `hide_row` makes, `sheet_id_of`, then one POST to
  `:batchUpdate` with two requests, in this order:
  `{"insertDimension": {"range": {"sheetId": id, "dimension": "ROWS", "startIndex": row - 1, "endIndex": row},
"inheritFromBefore": True}}` and
  `{"updateCells": {"start": {"sheetId": id, "rowIndex": row - 1, "columnIndex": 0}, "rows": [{"values": cells}],
"fields": "userEnteredValue"}}`. A cell is `{"userEnteredValue": {"stringValue": text}}` for a `str`,
  `{"userEnteredValue": {"numberValue": float(number)}}` for a `Decimal` and `{}` for `None`, built by a module
  function `_entered(value: Cell) -> dict[str, object]`. Nothing is retried.
- `FakeSheet.insert_row`: `self._failures.check("insert_row")`; every row of that tab numbered `row` or more moves
  one down; `row` holds `list(values)`; the call is recorded in a new list `self.inserts` as
  `(spreadsheet_id, tab, row, tuple(values))`; `after_write` is called when set, as `write` does.

Cases (R-G15), in `test_erp_google_sheets.py`, with `httpx.MockTransport` as the file's other tests:

- one insert: exactly one POST to `:batchUpdate`, whose body holds the two requests in that order, the tab's own
  id, `startIndex` and `rowIndex` one under the row, `inheritFromBefore` true, and the cells of
  `("BCP-S", "29/10/2026", "=1+1", None, Decimal("115.80"))` as two `stringValue`, a `stringValue` `"=1+1"` (text,
  never a formula), an empty cell and a `numberValue` 115.8.
- a 503 on the POST raises `StorageUnavailable`, and the POST was sent once.
- a tab the spreadsheet does not have raises the port's error and no POST is sent.
- `row=1` raises `ValueError` and nothing is sent.

Test: `uv run pytest -q tests/unit/test_erp_google_sheets.py`, then `uv run mypy src`

## Step 6: a bot row goes where its date belongs `[inline: the write order of the owner's real book]`

Files: `src/invoicebot/modules/expenses/book.py`, `tests/integration/test_expenses_book_append.py`.

- A new `_place(sheets, book, row) -> tuple[int, bool]`: the sheet row a pending row goes to, and whether a row is
  inserted there. It makes the one read `next_free_row` makes (A to K from `book.first_row`). The free row is
  computed by a helper both share, so the rule "one past the last row with anything in A to K" stays in one place.
  A row's date is its column B when that cell is a `str` that `names.parse_date_text` reads; any other cell is no
  date (`parse_date_text` takes a `str` only). Let `last` be the last row dated on or before `row.row_date`, and
  `later` the first dated row under `last`. `(free row, False)` when `row.row_date` is None, when there is no
  `last` or when there is no `later`; otherwise `(later's sheet row, True)`.
- `_choose_row` gains `inserted: bool`; the started mark's detail carries `"inserted": true` when it is, and no such
  key otherwise.
- `_pending` orders by `(sheet_row IS NULL), id`, in place of `id`: the rows an earlier attempt placed are settled
  before any new row is placed. `append_pending`'s docstring says so in place of "in id order".
- `_append_one`: `_place` in place of `next_free_row`; `sheets.insert_row(book.spreadsheet_id, book.tab, target,
row_values(chosen_row))` when a row is inserted, else `sheets.write` as today; then `_mark_landed`. If lint's
  complexity cap is reached, the write-or-insert pair moves to a helper; nothing is silenced.
- `settle_earlier_attempt`, only in its first branch (the row is found at its place): when the row's latest started
  mark says `inserted` and the row has no landed mark, `_mark_landed(..., inserted=True)` runs before
  `_mark_present`. One new query function reads both facts from `k_audit`. Its other two branches do not change.
- `_mark_landed` gains `inserted: bool`. With it, in the same transaction as the audit row:
  `UPDATE expenses_book_rows SET sheet_row = sheet_row + 1 WHERE id <> %s AND state <> 'gone' AND sheet_row >= %s
AND spreadsheet_id = %s AND lower(tab) = lower(%s)`, and the audit detail carries `"inserted": true`. The
  `shortcut:` comment above it gains one sentence: after an insert whose answer was lost and whose row was then
  moved or edited, the rows under it keep their old numbers until the owner sync follows them.
- The module docstring and `append_pending`'s say "written once, where its date belongs" and cite R-G15 and E-D862.
  The held path and `old_book_archived` do not change. `AppendResult`'s docstring says a number in `written` is
  the row's place when it was written, and a later insert of the same run may have moved it.
- The `sheet` fixture of the test file checks `fake.inserts` as it checks `fake.writes`: row 7 or lower down, at
  most the bot's columns.

Cases (R-G15, E-D862), in `test_expenses_book_append.py`. "The book" below is a tab seeded with rows in date order
and the same rows stored as present owner rows.

- a row dated between two of the book's rows is inserted right after the last row on or before its date: the rows
  under it are one lower on the sheet, `sheet.inserts` holds that one call, `sheet.writes` holds none, the row is
  `present` with that sheet row, and its started mark has `inserted` true.
- rows with no date between the last row on or before the date and the next dated row (a blank row, a row with
  only a note in K, a row whose B is a `Decimal`) stay above the inserted row.
- a row dated after every dated row, in a book that ends with a row holding only a note in K: written at the free
  row, under the note; `sheet.inserts` is empty.
- a row of the same date as two book rows goes under the second.
- a row dated after every row is written at the free row with `write`; `sheet.inserts` is empty.
- a row dated before every row of the book is written at the free row; `sheet.inserts` is empty.
- a row with no date is written at the free row.
- a book row whose column B is no date ("pendiente") is passed over when the place is looked for.
- a book whose last row carries an old date (disorder): a row dated after it goes to the free row, under it.
- after an insert, the stored rows at or under the place (one bot row, one owner row) have their number plus one;
  a row above it, a `gone` row under it and a row of another tab keep theirs.
- `insert_row` fails once with `StorageUnavailable`: the run ends as a failed `write` ends it today; the next run
  inserts once; the sheet holds the row once.
- the insert lands and the run dies before its mark (the fake's `after_write` raises once): the next run finds the
  row at its place, marks it present and inserts nothing more; the stored rows under it, two equal bot rows among
  them, each have their number plus one, and the landed mark has `inserted` true.
- an insert whose mark was lost, then a row of a lower id becomes pending and belongs under it: after the next run
  both are `present`, each is on the sheet once, and every stored number is its place. The same with the lower id
  belonging above it.
- the insert lands with its mark and the read-back fails with `StorageUnavailable`: the next run marks the row
  present and the rows under it are not renumbered a second time.
- an append (no insert) whose mark was lost is found at its place and marked present; no row is renumbered.
- `insert_row` is refused (`StorageRefused`): the run ends as a refused `write` ends it today, and nothing is
  renumbered.
- two pending rows in one run, the second inserted above the first: the first's stored number goes up by one.
- the inserted row is changed on the sheet before the read-back: the run stops, and the next run holds the row and
  inserts nothing more (`AppendResult.held`).
- two pending rows of different dates in one run each land by their own date, the second read after the first.
- after an insert, `book_owner.sync_owner_rows` adds no row, marks none gone, and every stored row's number is its
  place on the sheet.
- the landed audit row of an insert has `inserted` true; that of an append has no such key.
- an existing test of this file whose seeded rows are dated after its pending row would now insert: its seed dates
  move to on or before the pending row's, nothing else in it changes, and the commit message names each one.

Test: `uv run pytest -q tests/integration/test_expenses_book_append.py`, then once every test file that seeds a
sheet (27 today): `uv run pytest -q $(grep -rlE "\.seed\(" tests/integration)`. A test there that fails because its
seeded rows are dated after its pending row is fixed the same way and named in the commit. A test that seeds
nothing can still insert, when it writes a second row dated before its first: CI's full run is the check for
those, and a failure there is fixed the same way.

## Step 7: the platform map, the manual and the roadmap `[inline: doc wording]`

Files: `docs/platform-map.md`, `docs/manual/erp-modules.md`, `docs/plan-erp-capture-gastos.md`.

- Platform map, where Gastos's book and folders are described: a bot row is placed by its date, by an insert, and
  a folder may carry its category's label.
- Manual: wherever it says the bot adds its row at the end of the book, it says where the row goes now.
- Roadmap: a section "After the first live run, part 2 (2026-12-26)" that names this plan, the two things built,
  what is left out and the defaults taken for "Questions for the owner" (the owner asked for the recommended
  answer).

Test: `npx prettier --check docs/platform-map.md docs/manual/erp-modules.md docs/plan-erp-capture-gastos.md`

## After merge (host steps)

The session operator runs these, each with the owner's GO. Every removal is named to the owner before it is made.

1. `git log <live tag>..origin/main` adds only what is expected; deploy the merge commit from a temporary export
   (`deploy/deploy-live.sh <tag>`); `/health` is 200 and the journal has no warning.
2. A dump of the live database, named `pre-undo-111-<UTC time>.sql.gz`, in the live backups folder.
3. Rehearse the insert away from the book. Copy the book's tab into a scratch spreadsheet, and from the live app
   container call the app's own `GoogleSheetRows.insert_row` on the copy, in the middle of it. Check on the copy:
   one row more, the rows under it one lower with their values, the new row with the format of the row above, the
   totals of rows 2 to 5 changed only by the new amount, and a new row under a hidden row is not hidden. Before it,
   two reads of the live book: the configured tab name is the tab's title (the insert finds the tab by its title
   ignoring case, as the writes do; any other difference stops here), and the rows the owner sync reports as
   `unreadable`, with how
   many rows of the book have no date the bot reads in column B, and which of those sit right above a dated row. If
   one of them is a heading or a separator (a month's title), stop and ask the owner: a new row would go under it.
   Nothing goes on until this passes. The copy is
   trashed.
4. The label: read the food category's id on live, add `folder_labels: {<id>: "Comida"}` to `modules.expenses` of
   the live `erp.yaml`, reload, and check the journal.
5. The 15 rows the bot wrote out of order (838 to 852): save their cells A to K beside the dump, write them back in
   date order (dates as text, amounts as numbers), run the owner sync and check that every stored row's number is
   its place and nothing is `gone`. The sync stores the place of only one of two equal rows (two fees of one day):
   those numbers are set by hand.
6. Undo the run of capture #111, as #110 was undone, each removal listed first: expense G-2026-10-08 with its
   payment, tip, document and book row; the link on its bank line; the vendor in the catalog (so the name is asked
   again); the `expenses_captured` row and capture invoice #111 together (`invoice forget 111 --purge --yes`); the
   row on the book and row 2 of the capture sheet's "Compras" tab; the Drive folder of the expense and the two
   files in `Comprobantes/2026/10`. Then `expenses_months` of October 2026 goes back to 6, so the receipt is 07.
   The learned link of the issuer stays.
7. The owner sends the same photo. Expected: expense G-2026-10-07; its folder is `07_Comida_<the typed name>`; its
   book row is inserted under the last row dated on or before the payment's date, and the rows under it are one
   lower; the concept starts `(07_Comida_`; GA-617 names that row.
8. Still waiting from the first polish: the `gaps` section and the GitHub App of D45, with the owner.
