# Plan: ERP /admin labels and fragments (A2, part a)

Spec: `specs/erp/admin/spec.md`, phase A2: kernel, admin and Gastos, the new text kinds and the A1 findings.
Part b (`docs/plan-erp-admin-a2b.md`, written when this one is merged) does the catalog module.

Rules for every step: never use `mk-exec`. Do not touch `src/invoicebot/modules/bank/` (another lane is changing it;
its labels move later). ERP code never edits `pipeline/` or `rules/`. Done also means
`uv run ruff check src tests scripts migrations`, `uv run ruff format --check src tests scripts migrations`,
`uv run mypy src` and `uv run lint-imports` pass. Integration tests need Postgres, with this lane's own
`TEST_DATABASE_URL`. Every test docstring starts with its requirement id. Example data only.

How a fixed string becomes a text: the constant in `texts_es.py` keeps its name and now holds a new id; the words
move into the catalog's `entries` under that id; the reader uses `ctx.texts[...]` (or a `texts` argument) instead of
the constant. Each default is trimmed: line breaks and joining spaces move to the code. One id per shared word, so no
two labels of a catalog have the same default. Each new id gets one row in its own spec (E-D170), worded as before.
Ids: `K-112` up and `K-511` up, `AD-115` up and `AD-504` up, `GA-101` up and `GA-501` up (labels, then fragments).

Not texts, and stay in code (spec §1): Drive folder and file-name patterns, statement parsing words, area names,
channel names, values that are stored as data or typed by the person.

## Step 1: the new kinds and the one-line refusal `[inline: owner rule, no worker]`

Files: `specs/erp/admin/spec.md`, `src/invoicebot/kernel/text_check.py`, `src/invoicebot/modules/admin/messages.py`,
`src/invoicebot/modules/admin/texts_es.py`, `tests/unit/test_text_check.py`, `tests/unit/test_text_samples.py`.

- Spec: R-A6 names each kind's limits; add R-A24 (two buttons of one screen never leave with the same title, and a
  title is cut to 20), E-D181 (what is not a text, as above) and E-D182 (bank's labels move after the other lane
  merges). Add `AD-063` "Este texto va en una sola línea. Escríbelo otra vez.".
- Kinds: `ROW_DESCRIPTION` (`BUTTON_DESCRIPTION_MAX`), `LIST_TITLE` (20), `MENU_DESCRIPTION` (as a row description),
  `VALUE_WORD` (40), `SUMMARY_LINE` (200), `EMAIL_SUBJECT` (120), `SHEET_ROW` (120), all one line; `EMAIL_BODY`
  (2000) and `SIGNATURE` (300) with line breaks. `LABEL` and `LIST_TITLE` take their 20 from the channel constant.
- A one-line refusal of a kind other than `LABEL` answers `AD-063`, a label's `AD-059`.
- `test_text_samples.py` finds the catalogs itself (the kernel's and every `invoicebot.modules.*.texts_es`), and adds:
  every default is trimmed and passes `check_edit` for its own kind; no two labels of a catalog share a default,
  ignoring case.

Test: `uv run pytest -q tests/unit/test_text_check.py tests/unit/test_text_samples.py tests/unit/test_kernel_texts.py`

## Step 2: no screen leaves with two equal buttons `[inline: owner rule, no worker]`

Files: `src/invoicebot/kernel/context.py`, `src/invoicebot/kernel/daily.py`, `src/invoicebot/kernel/file_question.py`,
`src/invoicebot/kernel/invites.py`, `tests/unit/test_kernel_context.py`.

- `fit_buttons(buttons) -> tuple[Button, ...]`: cut each title to 20 ("…"), then a title equal (ignoring case) to an
  earlier one gets " 2", " 3"…, still within 20. Every place that queues ERP buttons uses it (A1 finding).
- The 1024 and 4096 limits come from the channel constants (A1 finding).
- Cases: distinct titles unchanged; "Volver" twice → "Volver", "Volver 2"; "volver" and "Volver" count as equal; two
  equal 20-letter titles stay within 20; a 25-letter title is cut to 20; ids and descriptions are kept; a stored
  label equal to a button of another catalog is sent with distinct titles.

Test: `uv run pytest -q tests/unit/test_kernel_context.py`

## Step 3: the kernel's labels and words `[inline: user-facing copy]`

Files: `src/invoicebot/kernel/texts_es.py`, `src/invoicebot/kernel/file_question.py`,
`src/invoicebot/kernel/context.py`, `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/menu.py`,
`specs/erp/mvp0/spec.md`, and the tests that read the old constants.

- The file question's buttons and file words, "Es una factura", "sin áreas", " y " and the `ayuda` Menú description
  get `K-` ids with their kinds and samples.
- Cases: a stored text for "Es una factura" and for "Descartar" is what the button says.

Test: `uv run pytest -q tests/unit/test_kernel_context.py tests/unit/test_kernel_texts.py tests/unit/test_kernel_registry.py tests/integration/test_kernel_files.py`

## Step 4: Menú descriptions are texts `[inline: owner rule, no worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/menu.py`, `src/invoicebot/cli.py`,
`src/invoicebot/modules/admin/api.py`, `src/invoicebot/modules/expenses/module.py`,
`src/invoicebot/modules/catalog/api.py`, their `texts_es.py` and specs, and the Menú tests.

- A command's description is a text id, resolved from `registry.texts` when a Menú is built. The command line reads
  the stored texts first (E-D167).
- Cases: a stored description is in the Menú built by the refresher and by the command line; with none, the default.

Test: `uv run pytest -q tests/unit/test_kernel_menu.py tests/unit/test_kernel_registry.py tests/unit/test_cli.py`

## Step 5: the admin's labels and words `[inline: user-facing copy]`

Files: `src/invoicebot/modules/admin/texts_es.py`, `src/invoicebot/modules/admin/handler.py`,
`specs/erp/admin/spec.md`, and the admin tests that read the old constants.

- Every button, row, title and line of `/admin` gets an `AD-` id. "Más", "Cambiar", "Volver" and "Cancelar" reuse
  `AD-109`, `AD-110`, `AD-104` and `AD-113`. "Telegram" and "WhatsApp" stay.
- Cases: a stored "Personas" and "Salir" show on the `/admin` list; changing "Cambiar" to "Salir" → `AD-062`.

Test: `uv run pytest -q tests/unit/test_admin_handler.py tests/integration/test_erp_admin_messages.py tests/integration/test_erp_admin_channels.py`

## Step 6: saving a label or a Menú description `[inline: owner rule, no worker]`

Files: `src/invoicebot/modules/admin/messages.py`, `src/invoicebot/modules/admin/api.py`,
`tests/integration/test_erp_admin_messages.py`.

- A save or restore takes one advisory lock for texts and checks `taken` against the rows in the database, so two
  admins cannot both pass (A1 finding).
- Saving or restoring a Menú description asks for a Menú republish of everyone who may see it, after the commit.
- Cases: a row committed after the in-memory mapping was read still refuses an equal label (`AD-062`); saving the
  Gastos description asks to refresh the people with Gastos; saving a message asks for none.

Test: `uv run pytest -q tests/integration/test_erp_admin_messages.py`

## Step 7: Gastos buttons and rows `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/texts_es.py`, the expenses screens and handler that read `TITLES`,
`specs/erp/mvp4a/spec.md`, and their tests.

- `TITLES` maps each name to a `GA-` id with kind `LABEL`.
- Cases: a stored "Nuevo gasto" is the button; a stored "Pendientes ({n})" keeps its number.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/integration/test_expenses_screens.py tests/integration/test_expenses_card.py`

## Step 8: Gastos fragments and value words `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/texts_es.py`, `format.py`, `month_message.py`, `daily.py` and the other
readers of `PIECES`, `specs/erp/mvp4a/spec.md`, and their tests.

- `PIECES` maps each name to an id; fragments are `MESSAGE`, single state words `VALUE_WORD`.
- Cases: a stored "falta" shows on a card; a stored month-check line shows in the month message with its line break.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/integration/test_expenses_month_message.py tests/integration/test_expenses_card.py`

## Step 9: both channels and docs `[inline: owner rule, no worker]`

Files: `tests/integration/test_erp_admin_messages.py`, `docs/plan-erp.md`, `docs/runbook.md`.

- Cases: a label found in Mensajes, changed and restored, on Telegram and WhatsApp payloads.
- `docs/plan-erp.md`: A2 part a done. `docs/runbook.md`: labels and Menú descriptions are changed in /admin too.

Test: `uv run pytest -q tests/integration/test_erp_admin_messages.py`
