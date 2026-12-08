# Modules from /admin, phase B: the switch and its settings

Decisions: the choices made in chat are rows of `k_settings` (no migration): `switch/<module>` (on or off, over
`enabled` of the file) and `setup/<path>` (over the same key of the file). "Original" removes the row. Ajustes
changes stay on top, as today. A change applies by the existing self-restart.

## Step 1: The effective ERP config `[inline: every reader must agree]`

Files: `kernel/module_setup.py` (new), `kernel/live_settings.py`, `erp_seams.py`, `app.py`, `cli.py`, tests. One
`apply(erp, rows)`; startup, the seams, the Google accounts and scopes and the Menú listing all use it.

Test: `uv run pytest -q tests/unit/test_module_setup.py tests/unit/test_erp_seams_bank.py`

## Step 2: The switch `[inline: restart and safety]`

Files: `kernel/module_control.py` (new, the port), `app.py`, `modules/admin/module_screens.py`, tests, admin spec.
"Encender" and "Apagar" on the card, confirmed. On is refused with the reason while the module would not start; off
is refused while another module needs it. Audited; the bot restarts after the commit. `admin` has no switch.

Test: `uv run pytest -q tests/integration/test_admin_modules.py`

## Step 3: The missing settings `[inline: user-facing copy and checks]`

Files: `modules/admin/module_fields.py` (new), `module_screens.py`, `texts_es.py`, tests, admin spec. "Datos" on a
card lists what the module needs: a Google account (picked from `google.accounts`), a Drive folder, a sheet and tab.
A file is checked as R-A20 says before it is saved.

Test: `uv run pytest -q tests/integration/test_admin_modules.py`

## Step 4: A new bank account `[inline: user-facing flow]`

Files: `modules/admin/module_accounts.py` (new), tests, admin spec (amends E-D252). Asked field by field and checked
by the bank's model. `legacy_pattern` and the password itself stay on the server.

Test: `uv run pytest -q tests/integration/test_admin_modules.py`

## Step 5: turn-on guide and runbook `[inline: user-facing copy]`

Files: `docs/turn-on.md`, `docs/runbook.md`.

Test: `npx prettier --check docs/turn-on.md`
