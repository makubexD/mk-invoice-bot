# Modules from /admin, phase A: isolate, show, publish

## Step 1: One bad value turns off only its module `[inline: kernel design]`

Files: `src/invoicebot/kernel/module_health.py` (new), `kernel/wiring.py`, `kernel/config.py`, `kernel/registry.py`,
`tests/unit/test_module_health.py`, both specs.

- A `ModuleProblem(kind, names)` never holds a value: kinds `missing`, `unknown_key`, `invalid`, `needs`, `server`,
  `unknown`.
- `erp_registry` builds each module on its own; a failing one is left out of `enabled` and the rest are built again,
  so a module that needs it says so. The registry keeps `off: Mapping[str, ModuleProblem]`.
- A bad `mail`, `operations_folder_id`, `notices`, bot name or module section drops only that key. A bad `enabled`,
  unknown top-level key or unreadable file still turns every module off.

Test: `uv run pytest -q tests/unit/test_module_health.py tests/unit/test_erp_wiring.py`

## Step 2: The check script checks every module `[inline: shares step 1's build]`

Files: `scripts/check_erp_config.py`, `erp_seams.py` (the dry build the Menú listing already does moves here),
`cli.py`, its tests. Every module that is enabled or has a section is checked; every problem is printed.

Test: `uv run pytest -q tests/unit/test_check_erp_config.py`

## Step 3: The "Módulos" screen `[inline: user-facing copy]`

Files: `modules/admin/module_screens.py` (new), `modules/admin/handler.py`, `modules/admin/texts_es.py`,
`kernel/registry.py`, `kernel/context.py`, tests, admin spec (R-A30). A list of every module with on, off or
"con error"; a card says why. Admin only, both channels, texts editable.

Test: `uv run pytest -q tests/integration/test_admin_modules.py`

## Step 4: The Menú is published at start `[inline: small, wiring]`

Files: `app.py`, `cli.py` (share the code of `telegram commands`), tests, admin spec (R-A31). A supervised task that
publishes once per start.

Test: `uv run pytest -q tests/unit/test_app_menus.py`
