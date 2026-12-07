# Plan: ERP /admin labels and words (A2, part b)

Spec: `specs/erp/admin/spec.md`, phase A2, for the catalog module. The text kinds of E5 shipped in part a. Bank's
labels stay for later (E-D202): A3 (PR #151) is changing that module.

Rules for every step: never use `mk-exec`. Until PR #151 is merged and `origin/main` is merged here, touch only
`src/invoicebot/modules/catalog/`, its tests, `specs/erp/mvp2a/spec.md` and this plan. ERP code never edits
`pipeline/` or `rules/`. Done also means `uv run ruff check src tests scripts migrations`,
`uv run ruff format --check src tests scripts migrations`, `uv run mypy src` and `uv run lint-imports` pass. Every
test docstring starts with its requirement id. Example data only. The `*_channels.py` tests already assert the words,
so they must pass unchanged: no default is reworded.

How a fixed string becomes a text (as in part a): the constant in `texts_es.py` keeps its name and now holds an id;
the words move into the catalog's `entries`; the reader uses `ctx.texts[...]`. A step that turns a constant into an id
changes all its readers. Defaults are trimmed: line breaks and joining spaces move to the code. One id per shared
word. Each new id gets one row in `specs/erp/mvp2a/spec.md` (E-D170). Ids: labels `CA-301` up, fragments and value
words `CA-502` up.

Not texts, and stay in code (E-D201): countries, currency codes, contact roles, branch services, purchase units and
"Caja master" (all stored as data), "no" (typed by the person), the default categories, the load command's errors, and
formats with no Spanish word (separators, quotes, "—", "✓ {name}", "RUC {ruc}", price rows).

## Step 1: the catalog's buttons and rows `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/texts_es.py`, `view.py`, `api.py`, `handler.py`, `row_edit.py`, the
`screens_*.py`, `specs/erp/mvp2a/spec.md`, `tests/unit/test_catalog_texts.py`, and catalog tests that read the
constants.

- Every button, row and list title gets an id with kind `LABEL`, the rows of "Editar" for a customer and
  `review_doubts` ("Revisar dudas ({count})") included. "Ocultar", "Cambiar nombre" and "Categorías" get one id each.
- The load report built by the command line takes the stored button labels too (R-A3).
- `test_catalog_texts.py`: the label limit is checked on the catalog's entries, and the new ranges are spec rows.
- Cases: a stored "Proveedores" is the home row; a stored "Volver" and "Ocultar" show on a card; a stored "Revisar
  dudas ({count})" keeps its number; a stored "Revisar dudas" is on the load report's button.

Test: `uv run pytest -q tests/unit/test_catalog_texts.py tests/unit/test_text_samples.py tests/integration/test_catalog_*.py`

## Step 2: the catalog's fragments and value words `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/texts_es.py`, `format.py`, `ruc.py`, `view.py`, the `screens_*.py`,
`specs/erp/mvp2a/spec.md`, and their tests.

- `PIECES` maps each name with Spanish words to an id; the wordless formats move to `FORMATS`, literal.
- `HIT_LINES`, `PRICE_SOURCES`, `HOW_MANY` and the RUC reasons are `MESSAGE`; `MISSING`, `ALIAS_SOURCES`, the address
  placeholder, the default unit word and the currency words are `VALUE_WORD`.
- `ruc_problem` returns which problem it found, and the screen fills CA-003 with that text (R-A3).
- Every new placeholder has its meaning and example (R-A14).
- Cases: a stored "sin verificar" shows on a supplier card; a stored "dólares" is asked in a price prompt; a stored
  RUC reason is in CA-003; a stored "factura {ref}" shows in a price line.

Test: `uv run pytest -q tests/unit/test_catalog_texts.py tests/unit/test_catalog_format.py tests/unit/test_catalog_settings_ruc.py tests/unit/test_text_samples.py tests/integration/test_catalog_*.py`

## Step 3: Mensajes and docs `[inline: owner rule, no worker]`

After PR #151 is merged: merge `origin/main` first.

Files: `specs/erp/admin/spec.md`, `tests/integration/test_erp_admin_messages.py`, `docs/plan-erp.md`.

- Decision: formats with no Spanish word are not texts (next free `E-D` id).
- Cases: a catalog label found in Mensajes, changed and restored, on Telegram and WhatsApp payloads.
- `docs/plan-erp.md`: A2 done except bank's labels (E-D202).

Test: `uv run pytest -q tests/integration/test_erp_admin_messages.py`
