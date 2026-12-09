# Plan: Módulos for the owner only, and "Original"

Spec: `specs/erp/admin/spec.md` R-A35, R-A36, E-D525 to E-D527. Follow-up of PR #196. No migration, no deploy.
Do not edit `app.py`, `cli.py` or `erp_seams.py` (PR #198 is being merged elsewhere); no step needs them.

New texts get their kind and samples in `modules/admin/texts_es.py` (R-A14). Tests go in
`tests/integration/test_admin_modules.py`, on both channels.

## Step 1: changes are the owner's alone `[inline: DeepSeek worker not used]`

Files: `modules/admin/module_screens.py`, `modules/admin/module_fields.py`, the test file.

`module_screens.press` and `typed` answer AD-156 to a non-owner for anything but the list, a card and a "Datos" list.
A card has no switch and the bank's list no "Nueva cuenta" for them.

Cases: another admin sees list, card, "Datos" and no change buttons; each change button (switch ask and confirm, field,
option, save, new account, account option and save) stores no row, audits nothing, restarts nothing; typed text in an
open question does the same.

Test: `uv run pytest -q tests/integration/test_admin_modules.py`

## Step 2: "Original" of a switch `[inline: DeepSeek worker not used]`

Files: `modules/admin/module_screens.py`, `modules/admin/texts_es.py`, the test file.

A card with a `switch/<module>` row has "Original". When it changes whether the module is enabled it is asked as
"Encender"/"Apagar" is and refused the same way; otherwise AD-078. Confirm deletes the row, audits, restarts only on a
change.

Cases: back to the file's value with a restart; same value, no restart; refused when it would not start or a running
module needs it; no button without a row; an old confirm changes nothing; non-owner refused.

Test: `uv run pytest -q tests/integration/test_admin_modules.py tests/unit/test_text_samples.py`

## Step 3: "Original" of a "Datos" value `[inline: DeepSeek worker not used]`

Files: `modules/admin/module_original.py` (new), `modules/admin/module_fields.py`, `modules/admin/texts_es.py`, the
test file.

The question of a field with a `setup/` row offers "Original": AD-078, then both rows of a sheet and the Ajustes change
go. Refused when a running module would stop. Restart as a save does.

Cases: account and sheet removed and audited; running reader restarts; refusal stores nothing; no button without a row;
old confirm; non-owner refused.

Test: `uv run pytest -q tests/integration/test_admin_modules.py tests/unit/test_text_samples.py`

## Step 4: "Original" of an added bank account `[inline: DeepSeek worker not used]`

Files: `modules/admin/module_original.py`, `modules/admin/module_fields.py`, `modules/admin/texts_es.py`, the test
file, `docs/runbook.md`.

The bank's list has "Original" while an account added here exists: pick its code, confirm, delete the row and its
Ajustes change. Refused when a running module would stop. The runbook points to "Original" instead of the server
command.

Cases: removed and audited; restart only with a running reader; refused; no row without an added account; old buttons;
non-owner refused.

Test: `uv run pytest -q tests/integration/test_admin_modules.py tests/unit/test_text_samples.py`
