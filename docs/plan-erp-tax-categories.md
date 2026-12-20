# Plan: E10 phase B, the category split

Spec: `specs/erp/tax/spec.md` (R-TX12, E-D782). No new chat text.

## Step 1: migration, test helper and test `[worker]`

Files: `migrations/versions/0077_tax_categories.py` (new), `tests/integration/catalog_db.py`,
`tests/integration/test_tax_categories.py` (new).

Migration (plain SQL via `op.execute`, `revision = "0077"`, `down_revision = "0076"`):

- insert the categories `Impuestos` and `Bancos` into the group `Gastos operativos`,
  `ON CONFLICT (group_id, name) DO NOTHING`;
- set `hidden_at = now()` on the category `Impuestos y bancos` of that group, only where `hidden_at IS NULL`.
- `downgrade()` clears `hidden_at` on `Impuestos y bancos` and keeps the two new categories (an expense may be in one).

`catalog_db.py`: add `Impuestos` and `Bancos` to `SEEDED_EXPENSE_CATEGORIES` (the old name stays, so its row
survives the cleanup) and name migration 0077 in the comment above it.

Test (real Postgres, docstring starts `R-TX12`), one test: `parties.categories(conn, purpose="expenses")` contains
`Impuestos` and `Bancos` and not `Impuestos y bancos`, and the `Impuestos y bancos` row still exists in
`catalog_categories` with `hidden_at` set.

Test command: `uv run pytest -q tests/integration/test_tax_categories.py`
