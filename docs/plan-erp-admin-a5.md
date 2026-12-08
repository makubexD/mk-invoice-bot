# Plan: ERP admin A5 · Horarios and the ERP limits

Spec: `specs/erp/admin/spec.md` (§1 A5, R-A16 to R-A19, R-A25; E-D230 to E-D232). Roadmap: `docs/plan-erp.md`.
No migration: `k_settings` (0031) holds the changes. Every step runs inline (owner: no mk-exec).

The settings of A5, each with the value it has today as default:

| Key                            | Default | Ajustes group |
| ------------------------------ | ------- | ------------- |
| `expenses.daily_at`            | 08:00   | Horarios      |
| `expenses.month_check_day`     | 3       | Horarios      |
| `bank.reminder_at`             | 09:00   | Horarios      |
| `bank.reminder_day`            | 1       | Horarios      |
| `catalog.recheck_at`           | 07:00   | Horarios      |
| `expenses.invoice_days_before` | 15      | Gastos        |

## Step 1: A daily task reads its time at each sweep `[inline: owner rule, no mk-exec]`

- `src/invoicebot/ops/daily.py`: `DailyTime = time | Callable[[], time]`; `DailyTask.at` is one; `run_due` resolves
  it before each claim. Capture's tasks keep passing a `time`.
- `src/invoicebot/kernel/registry.py`: `ModuleTask.at` is a `DailyTime`.
- `tests/integration/test_daily.py` (or the file that tests `run_due`): a getter that moves from a later time to a
  passed one makes the task run; once claimed, moving it again does not run it twice that day.

Test: `uv run pytest -q tests/integration/test_kernel_daily.py` and the `run_due` test file.

## Step 2: The day-of-month kind `[inline: owner rule, no mk-exec]`

- `src/invoicebot/kernel/live_settings.py`: `DayKind`.
- `modules/admin/settings_change.py` and `settings_screens.py`: it asks `AD-097`, takes and shows a number.
- `modules/admin/texts_es.py` and the spec §4 row: `AD-097` "Escribe el día del mes, del 1 al 28.".

Test: `uv run pytest -q tests/unit/test_admin_texts.py` and the admin settings tests.

## Step 3: Bank reminder day and time `[inline: owner rule, no mk-exec]`

- `modules/bank/settings.py`: `reminder_at: time = time(9, 0)`; `reminder.py` drops `REMINDER_AT` and passes a getter.
- `modules/bank/api.py`: declare `bank.reminder_day` (`DayKind`) and `bank.reminder_at` (`TimeKind`), group Horarios.
- Texts `BA-013` "Día aviso estados", `BA-014` "Hora aviso estados" (labels), with their rows in mvp4a §4; R-G30 and
  R-G32 name `reminder_at`.

Test: `uv run pytest -q tests/unit/test_bank_settings.py tests/unit/test_bank_texts.py` and the bank reminder tests.

## Step 4: Catalog recheck time `[inline: owner rule, no mk-exec]`

- `modules/catalog/api.py`: a `LiveSection` over `modules.catalog` with `catalog.recheck_at` (`TimeKind`, Horarios).
- `modules/catalog/suppliers.py`: `recheck_task` takes a `DailyTime`.
- Text `CA-551` "Revisión SUNAT" (label), with its row in mvp2a §4.

Test: `uv run pytest -q tests/integration/test_catalog_suppliers.py tests/integration/test_kernel_wiring.py
tests/unit/test_catalog_texts.py`.

## Step 5: Expenses times and the invoice window `[inline: owner rule, no mk-exec]`

- `modules/expenses/settings.py`: `invoice_days_before: int = Field(15, ge=0, le=90)`; `invoices.py` uses it.
- `modules/expenses/module.py`: declare `expenses.daily_at`, `expenses.month_check_day` and
  `expenses.invoice_days_before`; the daily task gets a getter.
- Labels `GA-545` "Revisión de gastos", `GA-546` "Día revisión mensual", `GA-547` "Días buscar factura"; refusal
  `GA-548` "Escribe los días, de 0 a 90."; mvp4a §4 rows; R-G20 names the setting.

Test: `uv run pytest -q tests/unit/test_expenses_settings.py tests/unit/test_expenses_texts.py` and the expenses
daily, invoice and settings tests.

## Step 6: Spec, example config, runbook and one end-to-end change `[inline: owner rule, no mk-exec]`

- `specs/erp/admin/spec.md`: R-A25 and E-D230 to E-D232.
- `config/erp.example.yaml`, `docs/runbook.md`: these keys are defaults; `/admin` → Ajustes changes them.
- `docs/plan-erp.md`: A5 done.
- Tests: a changed time is the one each module's task reads, a time stored before startup is used from the first
  look, and the chat change of a time and a day is covered by the kinds tests on a made-up module.

Test: `uv run pytest -q tests/integration/test_erp_schedules.py tests/integration/test_kernel_wiring.py`.
