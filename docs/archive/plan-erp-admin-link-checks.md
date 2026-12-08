# Plan: ERP admin · check a new folder or sheet before accepting it (R-A20)

Found at the A3 finish (PR #151). Today a pasted folder or sheet only has to be readable, and a new accountants'
copy tab is overwritten whatever it holds. Built on A4 (PR #154): open this PR only after #154 is in `main`.

Decision E-D211: before "Guardar" is offered, the file must belong to the signed-in account (`modules.expenses.account`,
the owner's) and the bot must be able to write in it; the accountants' copy tab must be empty or one the bot wrote
before. Checks only read.

Every step: `export TEST_DATABASE_URL=...erp_expenses_test`, and the ruff, mypy and lint-imports gates.

## Step 1: Spec rows and texts `[inline: spec wording and user-facing copy]`

Files: `specs/erp/admin/spec.md`, `specs/erp/mvp4a/spec.md`.

R-A20 gains the three checks; E-D211 records the decision and its limits (a shared-drive file has no owner, so it is
refused; "Original" and `erp.yaml` values are not checked; nothing re-checks at "Guardar" or at the copy's write; a tab
the bot once wrote counts as its own). New texts AD-093 (not the owner's), AD-094 (cannot write), GA-542 (copy tab
holds data).

Test: `uv run pytest -q tests/unit/test_kernel_texts.py`

## Step 2: Read-only facts from Drive and Sheets `[inline: no worker in this lane]`

Files: `kernel/storage.py`, `erp_google/drive.py`, `erp_google/sheets.py`, `tests/integration/expenses_fakes.py`.

`FileFacts(name, is_folder, owned, writable)`; `Folders.look(file_id) -> FileFacts | None` (None in the bin) replaces
`folder_name` in step 3; `SheetValues.is_empty(spreadsheet_id, tab) -> bool` reads the whole tab, formulas included.

Cases (`tests/unit/test_erp_google_drive.py`, `test_erp_google_sheets.py`): owned folder with `canAddChildren` is
owned and writable; a sheet uses `canEdit`; missing or non-boolean `ownedByMe` or `capabilities` is false; binned is
None; a tab with no `values` is empty; a value or a formula anywhere is not; only GETs are sent.

Test: `uv run pytest -q tests/unit/test_erp_google_drive.py tests/unit/test_erp_google_sheets.py`

## Step 3: Refuse a file that is not the owner's or not writable `[inline: user-facing flow]`

Files: `kernel/live_settings.py`, `modules/admin/settings_change.py`, `modules/admin/texts_es.py`, the two modules
that declare a `FolderKind` or `SheetKind`, `tests/integration/settings_shop.py`, `test_admin_settings_change.py`.

Both kinds take `look`. AD-093 or AD-094 keeps the "paste a link" step and saves nothing. A sheet's confirmation
shows the file's title. `folder_name` is removed.

Cases: folder not owned is AD-093; sheet not owned is AD-093; not writable is AD-094; binned is AD-070 or AD-071;
`-` (keep the file) is checked too; a good sheet confirms with its title.

Test: `uv run pytest -q tests/integration/test_admin_settings_change.py`

## Step 4: Refuse a copy tab that holds someone else's data `[inline: reasoning about overwrite safety]`

Files: `kernel/live_settings.py`, `modules/admin/settings_change.py`, `modules/admin/handler.py`,
`modules/expenses/copy.py`, `modules/expenses/module.py`, `modules/expenses/texts_es.py`.

`SheetKind.tab_refusal` (optional) is asked after the tab is picked, after the commit and after the model's own check.
Only `expenses.accountants_copy` declares it.

Cases (`test_expenses_settings_live.py`): empty tab confirms; tab with data and no `copy_written` row is GA-542 and
saves nothing; tab with data the bot wrote (any case of the name) confirms; the book's tab with data confirms; the same
file as the book still says GA-540; no check writes to any sheet or folder.

Test: `uv run pytest -q tests/integration/test_expenses_settings_live.py tests/integration/test_admin_settings_change.py`

## Step 5: Runbook `[inline: tiny]`

File: `docs/runbook.md`, section "Ajustes": what is checked and what is not.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py`
