# docs/live-run.md as end-to-end tests on fakes (E9)

Owner brief 2026-12-09: the live run becomes a short checklist, not a blocker. Each script in `docs/live-run.md` (about
200 numbered steps in 13 sections) gets one integration test that plays it from the first message to the last, edge
steps included, on the fake channel, Drive, sheets, Gmail and SUNAT the module tests already use. The harnesses
(`tests/integration/*_chat.py`) exist for every module; no new fake is planned.

## Rules for every step

- One test file per section, named `tests/integration/test_live_run_<section>.py`, one test per numbered script step
  group; each assertion cites the script's text ids and the step number in its docstring (`live-run #12`).
- The test plays the script, so it does not duplicate a module test: where a module test already proves the same
  answer, the walk still goes through it because the point is the chain, not the unit.
- A step that needs the real thing (a real WhatsApp phone, Meta's webhook, a real Google or Microsoft sign-in, a real
  bank PDF, a real mail to a third party) is not faked. The test skips that step with a comment and the doc line gets
  the marker **[manual]**. At the end, `docs/live-run.md` opens with the list of the manual steps only.
- Where the script and the code disagree, the code is right: fix the doc (and its "Differences found" list) in the
  same step. A real bug found gets its own fix and test in that step.
- Each test uses its own database (`TEST_DATABASE_URL`); nothing sends to a real third party.

## Step 1: walk "/admin: personas, permisos, invitaciones, solicitudes (20 steps)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_admin_people.py`, `docs/live-run.md`, `tests/integration/admin_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (admin_chat.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_admin_people.py`

## Step 2: walk "/admin: Módulos y Datos, SUNAT (14)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_admin_modules.py`, `docs/live-run.md`, `tests/integration/admin_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (admin_chat.py, turn_on_chat.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_admin_modules.py`

## Step 3: walk "/admin: Ajustes, Mensajes, Avisos, WhatsApp (17)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_admin_settings.py`, `docs/live-run.md`, `tests/integration/admin_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (admin_chat.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_admin_settings.py`

## Step 4: walk "Recibos (19)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_receipts.py`, `docs/live-run.md`, `tests/integration/catalog_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (catalog_chat.py, expenses_fakes.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_receipts.py`

## Step 5: walk "Catálogo (19)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_catalog.py`, `docs/live-run.md`, `tests/integration/catalog_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (catalog_chat.py, catalog_db.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_catalog.py`

## Step 6: walk "Gastos (17)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_expenses.py`, `docs/live-run.md`, `tests/integration/catalog_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (catalog_chat.py, expenses_fakes.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_expenses.py`

## Step 7: walk "Estados de cuenta (11)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_bank.py`, `docs/live-run.md`, `tests/integration/purchases_chat.py (BANK)` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (purchases_chat.py (BANK), expenses_fakes.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_bank.py`

## Step 8: walk "Correo sin atender (10)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_inbox.py`, `docs/live-run.md`, `tests/integration/inbox_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (inbox_chat.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_inbox.py`

## Step 9: walk "Ventas (24)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_sales.py`, `docs/live-run.md`, `tests/integration/sales_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (sales_chat.py, sales_pay_chat.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_sales.py`

## Step 10: walk "Resultados (12)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_results.py`, `docs/live-run.md`, `tests/integration/results_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (results_chat.py, results_db.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_results.py`

## Step 11: walk "Compras (17)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_purchases.py`, `docs/live-run.md`, `tests/integration/purchases_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (purchases_chat.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_purchases.py`

## Step 12: walk "Embarques (14)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_exports.py`, `docs/live-run.md`, `tests/integration/exports_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (exports_chat.py); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_exports.py`

## Step 13: walk "Captura (11)" `[inline: judgment: each step reads the screens and finds the script's errors]`

Files: `tests/integration/test_live_run_capture.py`, `docs/live-run.md`, `tests/integration/catalog_chat.py` (only when the walk needs a helper).

Change: play the section's numbered steps in order on the fake channel, with the harness listed (catalog_chat.py, pipeline fakes); mark each
real-channel step **[manual]** in the doc; correct the doc where the code differs.

Cases: every numbered step of the section, in order, with the text id the script expects; its "Edge" steps (wrong turn,
repeat, cancel, a person without the area, the module off) as separate tests; a failing walk is a bug to fix or a doc
line to correct, never a skipped assertion.

Test: `uv run pytest -q tests/integration/test_live_run_capture.py`

## Step 14: the short checklist `[inline: docs]`

Files: `docs/live-run.md`, `docs/turn-on.md`.

Change: put at the top of `docs/live-run.md` one list of the **[manual]** steps with the section and number of each,
and a line saying every other step is run by `tests/integration/test_live_run_*.py` on each CI run. Link it from
`docs/turn-on.md`.

Cases: none by hand; every **[manual]** marker in the sections appears once in the list (a grep in the step's check).

Test: `grep -c "\[manual\]" docs/live-run.md`
