# "Volver" phase 6: Exports (R-K46)

Roadmap and mechanism: `docs/plan-erp-back-button.md`. Screens: `docs/mockups-back-button.md`, section Exports
(approved by the owner 2026-12-20). `exports/` below is `src/invoicebot/modules/exports/`; tests are in
`tests/integration/`. Every new test has an `R-K46` docstring. The text is `EM-117` ("Volver"): no new wording.

**The rule for every step.** The table lists screens by EM id. For each id a step names, find the `ctx.reply` (or
`ctx.notify`) that sends it. An ask (S) or a result (W) gets one `back_button(ctx.texts, operation.id)` as its last
button, unless its buttons already hold `button("open", ctx.texts["EM-117"], ...)` (leave those alone). Questions and
notices (Q/N) keep their buttons. A button list holds at most 10 rows (a WhatsApp list): when a list is already full,
the data rows give way ("Ver más" is not added). A screen sent with no operation (EM-006, EM-007, EM-008 to the
admin) has none to go back to: `back_button` is not used, see step 2.

## Step 1: the "Volver" button and its screen `[inline: shared seam, a few lines]`

Files: `exports/screens.py`, `exports/screens_card.py`, `tests/integration/test_exports_load.py`.

- `screens.py`: `back_button(texts: Mapping[str, str], operation_id: int) -> Button` = `button("back", texts["EM-117"],
operation_id)`.
- `screens_card.py`: `@screen("back")`: a non-decimal arg opens the home; else `await ctx.close_focus()`, then the
  card of that operation (what `open` does). Closing the focus is the point: a question left behind must not take
  what is typed next.

Tests: a question waiting at the focus, "Volver" → the card, and a typed text afterwards opens the home, not the
answer; a bad arg → the home.

Test: `uv run pytest -q tests/integration/test_exports_load.py`

## Step 2: "Volver" on the place and load questions `[worker]`

Files: `exports/screens_load.py`, `exports/screens_place.py`, `tests/integration/test_exports_place.py`,
`tests/integration/test_exports_load.py`.

- EM-013..016 and EM-035 (`screens_load._ask`, `_TYPE`/hour answers): `back_button`; the ask's focus is closed by it.
- EM-008 (`show_places`): `back_button` last (the rows are already capped by `_ROWS_MAX`: take one more room from the
  list, as the later page's "Volver" does, never exceed 10). EM-008 sent from `screens_gate.tell_confirmed` (to the
  admin, no card yet) is not touched.
- EM-009: unchanged (it has "Elegir otra"). EM-010 (`load_at`): a last button `button("places", ctx.texts["EM-117"],
f"{operation.id}_0")` goes to the step before, EM-008 (the contacts list is also capped by `_ROWS_MAX`: leave room).
- EM-066 in `screens_load.py:144`: `back_button` if it is a result of an operation.

Tests: EM-008 from `places`, last button is "Volver" and opens the card; EM-010 has "Volver" and it shows EM-008; a
type ask shows "Volver" and it opens the card; a list of ten places never goes over ten rows.

Test: `uv run pytest -q tests/integration/test_exports_place.py tests/integration/test_exports_load.py`

## Step 3: "Volver" on the guide, unit and file questions `[worker]`

Files: `exports/screens_guide.py`, `exports/screens_unit.py`, `exports/screens_files.py`,
`tests/integration/test_exports_guide.py`, `tests/integration/test_exports_unit_chat.py`,
`tests/integration/test_exports_files.py`.

EM ids: guide 021, 022, 023, 036, 065, 066 (asks and results); unit 020, 066 and the EM-019 result; files 017 (the
file wait: its "Volver" is the button that already ends the wait if there is one, else `back_button`), 064, 066.

Tests: for each of EM-017, EM-020, EM-021, EM-022, EM-036: the screen's buttons end with "Volver" and it opens the card
with the focus closed.

Test: the three test files above.

## Step 4: "Volver" on the ticket, send and version questions `[worker]`

Files: `exports/screens_ticket.py`, `exports/screens_send.py`, `exports/screens_version.py`,
`tests/integration/test_exports_ticket_chat.py`, `tests/integration/test_exports_sent.py`,
`tests/integration/test_exports_version.py`.

EM ids: ticket 040, 041, 042, 022, 066; send 053, 066, 080; version 030, 034 (EM-031/032 already have "Volver").

Tests: EM-040, EM-030, EM-053, EM-080: last button "Volver", opens the card with the focus closed.

Test: the three test files above.

## Step 5: "Volver" on the close, issue and packing questions `[worker]`

Files: `exports/screens_close.py`, `exports/screens_issue.py`, `exports/screens_packing.py`,
`tests/integration/test_exports_close.py`, `tests/integration/test_exports_issue_chat.py`,
`tests/integration/test_exports_packing_file.py`.

EM ids: close 060, 062, 063; issue 090; packing 040, 043, 045, 064, 083, 085 (EM-044 is a notice: untouched).

Tests: EM-060, EM-062, EM-090, EM-043, EM-083: last button "Volver", opens the card with the focus closed.

Test: the three test files above.

## Step 6: "Volver" on the invoice, B/L and mail questions `[worker]`

Files: `exports/screens_invoice.py`, `exports/screens_bl.py`, `exports/screens_mail.py`,
`tests/integration/test_exports_invoice_chat.py`, `tests/integration/test_exports_bl_chat.py`,
`tests/integration/test_exports_mail_screens.py`.

EM ids: invoice 047, 049, 050, 051, 065, 066, 067; B/L 055, 056, 053 (EM-057/058 already have "Volver" if so, leave);
mail 019, 064.

Tests: EM-047, EM-049, EM-055, EM-019: last button "Volver", opens the card with the focus closed.

Test: the three test files above.

## Step 7: record it `[inline: docs]`

Files: `docs/plan-erp-back-button.md` (phase 6: done, plan name), `docs/mockups-back-button.md` (a line under Exports
saying EM-006 has no card, so it stays without "Volver").
