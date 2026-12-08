# Plan: ERP admin A6 · Empresa, Cuentas, mail and sheet texts

Spec: `specs/erp/admin/spec.md` (R-A19, A6 of §1). Lane `sunat`, branch `erp/admin-a6`. Zero cost, nothing hard
coded, no deploy, no migration (every change is a `k_settings` row).

What each A6 entry holds, from what the code reads today:

| Entry                     | Holds                                                            | Why                                                                                                             |
| ------------------------- | ---------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| Ajustes → Empresa         | `catalog.company_anexos`                                         | the only company data an ERP module reads from the host file                                                    |
| Ajustes → Cuentas         | name, book code and on/off of each `modules.bank.accounts` entry | `last4`, folders, format, old file names and the password's secret name stay on the host (§1)                   |
| Ajustes → Correos         | nothing yet                                                      | no ERP mail setting exists: the mailbox is a host account, signatures are texts, copy addresses are in Personas |
| Mensajes → Correos, Hojas | texts of the mail and sheet-row kinds                            | E5b's VE-2xx and VE-3xx appear there by their kind                                                              |

Rules for every step: never use `mk-exec`. Every shown text is a catalog id and in the spec tables. Integration tests
use this lane's own `TEST_DATABASE_URL`.

## Step 1: spec `[inline: spec and user-facing copy]`

Files: `specs/erp/admin/spec.md`.

- R-A26 (Empresa), R-A27 (Cuentas), R-A28 (Mensajes → Correos and Hojas); R-A25 amended for the monthly day.
- The A6 text table; further chat texts of this spec are `AD-601` up (039 to 099 is nearly full).
- Decisions E-D250 up: Correos holds nothing yet; Cuentas appears with `bank` on; what of an account is editable;
  accounts changes are stored per account code and Gastos reads them too.

Test: `npx prettier --check specs/erp/admin/spec.md`

## Step 2: the monthly day says the month `[inline: user-facing copy]`

Files: `src/invoicebot/kernel/live_settings.py`, `modules/admin/settings_change.py`, `modules/admin/texts_es.py`,
`modules/expenses/module.py`, `tests/integration/test_admin_schedules.py` (or the file holding A5's cases).

- `DayKind(monthly=True)` for `expenses.month_check_day`: saving says `AD-601`, restoring `AD-602`. A day whose task
  repeats daily (`bank.reminder_day`) keeps `AD-084`/`AD-085`.
- Cases: save and restore of each kind of day.

Test: `uv run pytest -q tests/integration/test_admin_schedules.py`

## Step 3: Mensajes → Correos and Hojas `[inline: user-facing screens]`

Files: `modules/admin/messages.py`, `modules/admin/texts_es.py`, `tests/integration/test_admin_messages.py`.

- Mensajes' home gains "Correos" (e-mail subject, body, signature) and "Hojas" (sheet row), each only when an enabled
  catalog has such a text. Lists page and go back as "Por área" does; headed by `AD-046`.
- Cases (fixture catalog): no such text, no button; each list holds only its kinds; a 2,000-character mail body is
  saved and previewed on WhatsApp within its limits.

Test: `uv run pytest -q tests/integration/test_admin_messages.py`

## Step 4: settings of one item of a list, read by two modules `[inline: design]`

Files: `src/invoicebot/kernel/live_settings.py`, `modules/admin/settings_change.py`, `tests/unit/test_live_settings.py`.

- A path part names the item of a list by its `code`.
- `LiveSection(..., follows=prefix)`: also applies another module's rows under `prefix`; `LiveSettings` loads and
  puts them, and a change must pass the owner and every follower (`LiveSettings.candidate`).
- Cases: an item is changed and restored; an unknown code is skipped; a follower sees the change and can refuse it.

Test: `uv run pytest -q tests/unit/test_live_settings.py`

## Step 5: the accounts are live in Bancos and Gastos `[inline: money records]`

Files: `modules/bank/api.py`, `modules/bank/settings.py`, `modules/expenses/module.py`, `modules/bank/texts_es.py`,
tests of both.

- `RecordKind` (name, book code, active); bank declares one `bank.accounts.<code>` setting per account.
- Gastos follows `bank.accounts.`; `bank.api.month_lines` applies the stored rows of its own connection.
- Cases: payment accounts and the month check use a stored change; the cash code and a repeated book code refuse.

Test: `uv run pytest -q tests/integration/test_bank_accounts_settings.py`

## Step 6: Ajustes → Cuentas `[inline: user-facing screens]`

Files: `modules/admin/settings_screens.py`, `modules/admin/settings_records.py`, `modules/admin/handler.py`,
`modules/admin/texts_es.py`, `tests/integration/test_admin_accounts.py`.

- One row per account; its card has "Nombre", "Código del libro", "Activar"/"Desactivar", "Original", "Volver". Each
  change is previewed, saved and audited as the other settings are.
- Cases: each change, restore, a refused value, an old button, no `admin` area.

Test: `uv run pytest -q tests/integration/test_admin_accounts.py`

## Step 7: Ajustes → Empresa `[inline: user-facing screens]`

Files: `kernel/live_settings.py`, `modules/catalog/api.py`, `modules/catalog/texts_es.py`, the admin files of step 6,
`tests/integration/test_admin_anexos.py`.

- A rows kind for `catalog.company_anexos`: list, "Agregar" (code, then address), "Quitar", "Original"; stored whole.
- The catalog's branch screen reads the live list.
- Cases: add, remove, repeated or bad code, ninth anexo, the branch screen offers the new one.

Test: `uv run pytest -q tests/integration/test_admin_anexos.py`

## Step 8: docs `[inline: docs]`

Files: `config/erp.example.yaml`, `docs/runbook.md`, `docs/plan-erp.md`.

- Say that /admin changes the anexos and the accounts' three fields; A6 done in the roadmap.

Test: `uv run pytest -q tests/unit/test_erp_config.py`
