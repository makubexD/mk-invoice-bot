# Plan: one configurable file name for bank statements

Owner, 2026-12-20. Default `YYYY-MM_<bank>_<SOL|DOL>_<last4>.pdf`, `<bank>` = the account's `sheet_code`; one
pattern for all accounts, editable in /admin > Ajustes > Archivos.

Decisions:

- Placeholders `{año} {mes} {banco} {moneda} {cuenta}`; `.pdf` is added. `{año}`, `{mes}`, `{moneda}` and at least
  one of `{banco}`, `{cuenta}` are required: `(last4, currency)` and `(sheet_code, currency)` are unique among active
  accounts, `last4` alone is not.
- Reading back: the current pattern; the built-in shape `YYYY-MM_<code or sheet_code>_<PEN|USD|SOL|DOL>_<last4>.pdf`
  (today's default and the old names); `legacy_pattern`. No history of patterns: a month the bot filed counts by its
  `bank_statements` row, whatever its name.

## Step 1: names and the pattern in the model `[worker]`

Files: `modules/bank/settings.py`, `modules/bank/names.py`, `tests/unit/test_bank_names.py`.
Model field `file_name` with validation; `names` builds and reads names from it.
Test: `uv run pytest -q tests/unit/test_bank_names.py tests/unit/test_bank_edge_5.py`

## Step 2: callers, the /admin setting and docs `[worker]`

Files: `modules/bank/coverage.py`, `modules/bank/intake.py`, `modules/bank/api.py`, `modules/bank/texts_es.py`.
Also `specs/erp/mvp4a/spec.md`, `docs/manual/turn-on.md` and the bank integration tests that expect old names.
Test: `uv run pytest -q tests/integration/test_bank_*.py tests/integration/test_live_run_bank.py tests/integration/test_turn_on_from_chat.py`
