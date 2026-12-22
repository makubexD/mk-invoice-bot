# Plan: offer book rows after "Cobro de cliente" (brief 1222-1700, option A of decision-recon-sale-line-link.md)

Owner decision (2026-12-22, final): after the owner taps **Cobro de cliente** the bot offers unlinked book rows with the
same amount, currency and direction within 7 days of the line; the owner picks one or **Ninguna** (the line stays open).
The only write is the link in the database (the R-G43 link, `bank_lines.book_row_id`); no sheet write. The link can be
removed with a **Deshacer** button on the confirmation. Automatic linking keeps its 3-day window (E-D740, `_MAX_DAYS`).
The 7 days is one setting, `sale_offer_days` in the expenses settings (default 7). No migration. No deploy.

Decision id E-D824 (highest on main and in sibling worktrees: E-D833 is taken by another page, E-D824 is free).
Copy: GA-605 to GA-610 (highest taken: GA-604).

## Step 1: spec, E-D824 and E-D738 `[worker]`

Files: `specs/erp/mvp4a/spec.md`, `docs/platform-map.md`. Add row E-D824 after the last E-D82x/E-D8xx in the decision
table: "2026-12-22 (owner, option A of docs/decision-recon-sale-line-link.md): after "Cobro de cliente" the bot offers
the unlinked plain book rows of the same account, direction and amount dated at most `sale_offer_days` (default 7) from
the line; a tap links the line to the row in the database only (no sheet write), **Ninguna** leaves the line open, and
**Deshacer** removes the link. Automatic linking keeps 3 days (E-D740)." Append to E-D738 "Amended by E-D824: "Cobro de
cliente" writes no row; it may end in a link the owner picks." Add a line to R-G45's row: "After "Cobro de cliente" the
matching rows within 7 days are offered (E-D824)." In `docs/platform-map.md` mention the offer where the unknown-line
flow is described. Test: `uv run pytest -q tests/unit/test_docs.py`.

## Step 2: setting `sale_offer_days` `[worker]`

Files: `src/invoicebot/modules/expenses/settings.py`, `tests/unit/test_expenses_settings.py` (or the existing unit test
file that builds `ExpenseSettings`; find it with grep). Add to `ExpenseSettings` after `itf_start`:
`sale_offer_days: int = Field(7, ge=1, le=31)` with a one-line comment. Tests (docstring starts with `E-D824`): default
is 7; 14 is accepted; 0 and 32 are refused. If an existing test enumerates the settings fields or a JSON schema,
update it. Test: the touched test file.

## Step 3: pure offer function `[worker]`

Files: `src/invoicebot/modules/expenses/matching.py`, `tests/unit/test_expenses_matching.py`. Add
`def offer(line: Line, rows: Sequence[Row], days: int) -> list[Row]`: the rows with the line's direction and amount,
`not row.itf` and `row.plain`, `abs((line.day - row.day).days) <= days`, sorted by (distance, row.day, row.id). Docstring
starts `E-D824`. `_MAX_DAYS` stays 3 and `match` is unchanged. Tests: same amount at 4 days is offered with days=7 and
not matched by `match`; 8 days is not offered; other amount, other direction, ITF row and non-plain row are not
offered; order is nearest first then id.

## Step 4: remove a link `[worker]`

Files: `src/invoicebot/modules/bank/store.py`, `src/invoicebot/modules/bank/api.py`,
`tests/integration/test_bank_store.py` (use the existing bank store integration test file; grep for `link_line`).
Add `store.unlink_line(conn, key, row_id) -> bool`: `UPDATE bank_lines SET book_row_id = NULL WHERE <key> AND
book_row_id = %s AND answer = 'sale'`; True when one row changed; never commits. Add it to `api.py` with a docstring
and to `__all__` (alphabetical). Tests (docstring starts `E-D824`): a linked sale line is unlinked and open again
(`open_line` returns it); a wrong row id changes nothing; a line answered `exchange` is not touched.

## Step 5: copy `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/texts_es.py`. New texts: GA-605 offer ("Encontré filas del libro con el mismo
monto:"), GA-606 "Ninguna", GA-607 "Listo: unida a \"{concept}\" ({date}).", GA-608 "Deshacer", GA-609 "Queda pendiente.
Cuando registres el cobro lo uno solo." , GA-610 "Quité la unión. La línea sigue pendiente." and the button row title
format GA-611 "{date} · {concept}". Pieces: `offer_none`, `offer_undo`. Test: `uv run pytest -q
tests/unit/test_expenses_texts.py` (or the catalog tests that check every GA id is used and cited).

## Step 6: offer, pick, none, undo in the unknown-line flow `[worker:high: reasoning: ties several modules and the button id grammar]`

Files: `src/invoicebot/modules/expenses/reconcile.py` (`rows_of` gets `days: int = _DAYS`),
`src/invoicebot/modules/expenses/unknown.py`, `src/invoicebot/modules/expenses/screens_unknown.py`,
`tests/integration/test_expenses_unknown_answers.py`.

- `unknown.py`: `async def offered(conn, account, open_line, days) -> list[tuple[matching.Row, BookRow]]` using
  `reconcile.rows_of(conn, account, line.year, line.month, taken, days)` (taken = `bank_api.linked_rows`) and
  `matching.offer`; `offer_buttons(texts, key, rows)` (one button per row, at most 8, id
  `gas_lin_pick:CODE:YYYY-MM:NN:ROWID`, plus `none` and no more) and `parse_pick(arg)` for that id.
- `screens_unknown.py`: after the `sale` answer is stored (in `_record`), when the offer is non-empty send GA-605 with
  the buttons (the GA-596 notice stays first). `pick` links via `bank_api.link_line` inside the job transaction, checks
  the row is still unlinked and the line still open (else GA-571), replies GA-607 with a **Deshacer** button
  (`gas_lin_undo:...:ROWID`). `none` replies GA-609. `undo` calls `bank_api.unlink_line` and replies GA-610. The offer
  uses `env.settings.sale_offer_days`. A line answered anything else gets no offer.
- Tests (docstring starts `E-D824`, invented values only): offer lists a row 4 days away with the same amount; a row
  8 days away, another amount and an already linked row are not listed; pick links and the line leaves the pending
  list; Ninguna leaves the line open and links nothing; **no sheet write** (the fake sheet has no new calls);
  undo makes the line open again; a pick for a row linked meanwhile replies GA-571; `sale_offer_days=3` offers the
  3-day row only. Test: `uv run pytest -q tests/integration/test_expenses_unknown_answers.py`.
