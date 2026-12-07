# Plan: ERP /admin A3, Ajustes and Archivos

Spec: `specs/erp/admin/spec.md` (R-A16 to R-A20, R-A1, R-A2; E-D165, E-D172). Roadmap: `docs/plan-erp.md`.
E-D165's precondition holds: E-D092 is decided and its change is merged (migration 0029).

Design: the text seam, once more. A module declares its settings and holds one live section (host file values plus the
stored changes, checked by the module's own model). The kernel stores changes in `k_settings`, loads them at startup
and applies a new one after the commit. Admin reads only the declarations, never a module's model.

PR #146 (another lane) edits `expenses/settings.py`, `module.py`, `screens.py` and `kernel/config.py`. Steps 1 to 6
touch none of them. Before step 8, fetch `origin/main`: if #146 is merged, merge main and reuse its `GoogleId` and
`FolderId`; define no second id type either way.

Tests run with this lane's own `TEST_DATABASE_URL`. Every test docstring starts with its requirement id. Example data
only.

## Step 1: spec texts and decisions `[inline: owner rule, no worker]`

- `specs/erp/admin/spec.md`: §4 gains A3's chat texts `AD-064` to `AD-079` and labels `AD-127` (Ajustes), `AD-128`
  (Archivos). §5 gains:
  - E-D203: a setting key is `<module>.<path>` under `modules`. A sheet setting is the file and the tab together,
    picked from the file's own tabs, so a new file and its new tab change in one step. A stored value that no longer
    passes the model is not used and its key is logged (as R-A7).
  - E-D204: A3's settings apply from now. A message or task keeps the values it started with.
  - E-D205: only the file id is taken from an https Drive or Docs address; the file is checked after the message
    commits.
- `specs/erp/mvp4a/spec.md`: `GA-536` to `GA-541` and `BA-012` (setting labels and refusals).
- Test: `uv run pytest -q tests/unit/test_kernel_texts.py`

## Step 2: the store and the live section `[inline: owner rule, no worker]`

- `migrations/versions/0031_settings.py`: `k_settings` (spec §3).
- `src/invoicebot/kernel/setting_store.py`: `StoredSetting`, lock, list, save, delete, like `text_store.py`.
- `src/invoicebot/kernel/live_settings.py`: the kinds (`FolderKind(name_of)`, `SheetKind(tabs_of)`, `NumberKind`),
  `Setting(key, group, label, kind, refusal)`, `LiveSection(module, section, parse, items)` with `current`, `load`,
  `put`, `value(key)`, `change(key)` and `candidate(stored, key, value)`; `LiveSettings` over every module's section.
- Tests (`tests/unit/test_live_settings.py`, R-A16, R-A17):
  - no stored row: the host value; host key absent: the model's default
  - stored row: the stored value; removed row: the host value again
  - a dict value merges into the host dict (`first_row` stays when book file and tab change)
  - `candidate` raises `ValueError` for a value the model refuses, and changes nothing
  - `load` skips a row that no longer validates, keeps the others and returns the skipped key
  - `load` skips a row whose key no setting declares
- Tests (`tests/integration/test_setting_store.py`, R-A16): save, replace, list, delete (False when absent).

## Step 3: the kernel seam `[inline: owner rule, no worker]`

- `kernel/registry.py`: `Module.settings: LiveSection | None`, `Registry.settings`, `ModuleContext.settings` and
  `setting_changed(key, row)`.
- `kernel/context.py`: apply the change after the commit, as `text_changed`.
- `kernel/wiring.py`: load the stored rows at startup.
- Tests (`tests/integration/test_kernel_settings.py`, R-A18): a stored row is in use after `erp_wiring`; a change is
  used after the message commits; a failed handler drops it.

## Step 4: what a Drive address names, and the two checks `[inline: owner rule, no worker]`

- `kernel/drive_links.py`: `folder_id(text)` and `spreadsheet_id(text)`, standard library, input capped at 500
  characters, id checked with `GOOGLE_ID_PATTERN`.
- `kernel/storage.py`, `erp_google/drive.py`, `erp_google/sheets.py`: `Folders.folder_name(folder_id) -> str | None`
  (None when it is not a folder or is trashed) and `SheetValues.tabs(spreadsheet_id) -> list[str]`.
- Tests (`tests/unit/test_drive_links.py`, R-A20):
  - folder: `https://drive.google.com/drive/folders/<id>`, with `/u/0/` and a query: the id
  - sheet: `https://docs.google.com/spreadsheets/d/<id>/edit#gid=0`: the id
  - `http:`, another host, `drive.google.com.example.com`, userinfo before the host, a folder link for a sheet,
    a bad id, plain text, an over-long input: None
- Tests (the existing google drive and sheets adapter test files, R-A20, `httpx.MockTransport`): folder, file that is
  not a folder, trashed, 404 as `StorageRefused`; tab names in order.

## Step 5: Ajustes screens, find and read `[inline: user-facing copy]`

- `modules/admin/settings_screens.py`: home (groups that have settings), a group (rows with the current value), a card
  (value, link, original or who and when). `modules/admin/handler.py`: the "Ajustes" row after "Mensajes", hidden when
  no module declares a setting, and the `ad_s_` prefix. `modules/admin/texts_es.py`: the new texts, meanings and
  samples.
- Tests (`tests/integration/test_admin_settings.py`, with a fake module's settings): R-A2 row shown and hidden; R-A19
  rows show values; R-A1 a press without `admin` gets `K-002`; a stale button shows the Ajustes home.

## Step 6: Ajustes screens, change and restore `[inline: user-facing copy]`

- `modules/admin/settings_screens.py` and `modules/admin/settings_change.py`: ask by kind, check the file after the
  commit, pick a tab (paged, or typed), confirm, save under the lock with an audit row, restore. `modules/admin/api.py`
  and `handler.py`: the typed steps take free text (R-A23).
- Tests (`tests/integration/test_admin_settings_change.py`):
  - R-A20 folder link: checked, confirmed with the folder name, saved; not a folder, refused file and unavailable each
    say so and save nothing
  - R-A20 sheet: link, tab list, pick, confirm, save; `-` keeps the file; a typed unknown tab is refused
  - R-A17 a value the model refuses says the setting's refusal and saves nothing; number kind: not a number, saved
  - R-A18 the confirmation says "desde ahora"; one audit row with before and after
  - R-A16 "Original" removes the row; refused when the original would clash
  - Cancel and a check that finishes after the person left the step: nothing changes, nothing stray is sent

## Step 7: the bank statements folder `[inline: owner rule, no worker]`

- `modules/bank/api.py`, `handler.py`, `intake.py`, `reminder.py`: declare `bank.statements_folder_id` and read the
  live section when used. `modules/bank/texts_es.py`: `BA-012`.
- Test (`tests/integration/test_bank_settings_live.py`, R-A18): after a change, a statement is filed in the new
  folder and the reminder reads it, with no rebuild.

## Step 8: the Gastos book, copy and Facturas folder `[inline: owner rule, no worker]`

- `modules/expenses/module.py`, `screens.py`, `month_check.py`, `settings.py`: declare `expenses.book`,
  `expenses.book.first_row`, `expenses.accountants_copy` and `expenses.facturas_folder_id`; `Seams.env()` takes the
  live values; the month check reads them from its env. `texts_es.py`: `GA-536` to `GA-541`.
- `tests/integration/expenses_fakes.py`: the two new port methods.
- Test (`tests/integration/test_expenses_settings_live.py`, R-A18, E-D092): after a book tab change the next expense
  is written to the new tab, an older row is still rewritten in its own tab, and the Facturas folder change is used.

## Step 9: both channels and docs `[inline: owner rule, no worker]`

- Test (`tests/integration/test_admin_settings_channels.py`, R-A15): the Ajustes screens stay within R-K16 on
  Telegram and WhatsApp with real module declarations.
- `docs/runbook.md`: yearly tab and folder links are changed in /admin → Ajustes; the account must have access.
  `docs/plan-erp.md`: A3 done. `docs/architecture.md`: only if a diagram names the stores.
- Test: `uv run pytest -q tests/integration/test_admin_settings_channels.py`
