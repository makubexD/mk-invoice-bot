# Plan: ERP /admin messages (A1)

Spec: `specs/erp/admin/spec.md`, phase A1 only (R-A1 to R-A15 and R-A23). Later phases get their own plans.

Rules for every step: never use `mk-exec`. ERP code never edits `pipeline/` or `rules/`. Done also means
`uv run ruff check src tests scripts migrations`, `uv run ruff format --check src tests scripts migrations`,
`uv run mypy src` and `uv run lint-imports` pass. Integration tests need Postgres, with this lane's own
`TEST_DATABASE_URL`. Every test docstring starts with its requirement id.

## Step 1: the `k_texts` table and its store `[inline: owner rule, no worker]`

Files: `migrations/versions/<next>_texts.py`, `src/invoicebot/kernel/text_store.py`,
`tests/integration/test_kernel_text_store.py`, `tests/integration/test_schema.py`, `tests/integration/conftest.py`.

- The revision number is one after the head when this step runs (`uv run alembic heads`). Table as in spec §3,
  expand-only, plain SQL.
- `text_store`: `StoredText(text_id, body, changed_by, changed_at)` (frozen dataclass); `stored_texts(conn)`,
  `save_text(conn, StoredText)` (upsert; the caller passes the message time as `changed_at`) and `delete_text(conn, text_id) -> bool`. None commits.
- Cases: save then read gives the row; a second save of the same id replaces it; delete returns True then False;
  an empty table reads as empty. Add `k_texts` to the schema list.
- The test database lives for the whole session, so `conftest.py` gets a fixture that empties `k_texts` after a
  test; every test of this plan that writes a stored text uses it.

Test: `uv run pytest -q tests/integration/test_kernel_text_store.py tests/integration/test_schema.py tests/unit/test_migrations_single_head.py`

## Step 2: the edit check `[inline: owner rule, no worker]`

Files: `src/invoicebot/kernel/text_check.py`, `tests/unit/test_text_check.py`.

- `TextKind(max_chars: int, one_line: bool)` (frozen) with `MESSAGE = TextKind(600, False)` and `LABEL = TextKind(20, True)`.
  `check_edit(default: str, new: str, kind: TextKind, taken: Collection[str] = ()) -> Problem | None`, pure;
  `taken` holds the other labels of the catalog (R-A6). `Problem` is a frozen dataclass with
  `kind` (`empty`, `unknown`, `missing`, `repeat`, `braces`, `length`, `lines`, `taken`), `names: tuple[str, ...]`, `limit: int`, `length: int`.
  `fields(text) -> frozenset[str]` uses `string.Formatter().parse`.
- The caller passes `new` already trimmed.
- Cases, with default `Hola {name}: {link}`: same fields in another order → None; `{nombre}` for `{name}` → unknown
  `nombre`; `{link}` left out → missing `link`; unknown wins when both apply; `Hola {name`, `Hola name}`,
  `{name!r}`, `{name:>9}`, `{name.upper}`, `{name[0]}`, `{}`, `{0}`, `{{name}}` (each with `{link}`) → braces;
  empty → empty; 600 chars → None and 601 → length; label of 20 → None, 21 → length, with a line break → lines;
  a field used more often than in the default → repeat; as often as in a default that repeats it → None; a label equal to one in `taken`, ignoring case → taken.

Test: `uv run pytest -q tests/unit/test_text_check.py`

## Step 3: the live mapping `[inline: owner rule, no worker]`

Files: `src/invoicebot/kernel/texts.py`, `tests/unit/test_kernel_texts.py`.

- `Catalog` gains `kinds: Mapping[str, TextKind]` (only ids that are not `MESSAGE`) and
  `samples: Mapping[str, tuple[str, str]]` (meaning and example, keyed `name`, or `<id>.name` where one text uses the
  name for something else), both defaulting to empty, and `title: str`, the area name of R-A10 (set in steps 8 and 9, defaulting to empty).
- `LiveTexts(Mapping[str, str])`, built from the catalogs (through `merge`): `[id]` returns the stored body when in
  use, else the default. Methods: `default(id)`, `change_of(id) -> StoredText | None`, `changed() -> list[str]`,
  `load(rows)` (keeps only rows whose id exists and whose body passes `check_edit`; logs one line with the others' ids, never
  bodies, R-A7). Once those rows are applied, a stored label equal to another label of its catalog is dropped
  the same way (`taken`), `put(row)`, `drop(id)`, `catalogs`, `kind(id)`, `sample(id, name)` (the `<id>.name` key first).
- Cases: no rows → defaults; a valid row → its body; a row with an unknown id → ignored and logged; a row missing a
  placeholder → default and logged, `changed()` omits it; `put` then `drop` returns to the default; two catalogs'
  ids both resolve; a duplicate id still raises; a stored label equal to another label's default → default, logged.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py`

## Step 4: one live mapping in the wiring `[inline: owner rule, no worker]`

Files: `src/invoicebot/kernel/wiring.py`, `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/context.py`,
`src/invoicebot/kernel/daily.py`, `src/invoicebot/kernel/after.py`, `src/invoicebot/kernel/front_door.py`,
`tests/integration/test_kernel_wiring.py`, `tests/integration/test_kernel_front_door_run.py`.

- `Registry.texts` is a `cached_property` returning the one `LiveTexts` of its catalogs (a duplicate id still raises
  there, caught by `erp_wiring` as today). `erp_wiring` loads `stored_texts` into it in its startup connection and
  passes that object where the merged dict goes today (front door, after-commit, daily, periodic).
- `ModuleContext` and `TaskContext` declare `texts` as a read-only property of type `LiveTexts`; the kernel's
  annotations (`context_for`, `FrontDoor`, `AfterCommit`, the task builders) follow, and the stale docstring in
  `front_door.py` about `merge` is fixed.
- `ModuleContext.text_changed(text_id, row: StoredText | None)` records a change; `FrontDoor` applies it to
  `ctx.texts` right after the commit and drops it when the transaction fails, like `person_added` (E-D167). A handler failure only rolls back to a savepoint and still commits `K-001`, so
  `_undo_after_commit_work` clears the recorded changes with `added_people`. The context built by
  `TaskContext.message_context` ignores `text_changed`, and its docstring says so.
- Cases: a row stored before `erp_wiring` is used by the first reply; the front door and the daily context read the
  same object; an invalid stored row leaves the default, stays in the table, and the wiring still starts; a recorded
  change is visible to the next message with no `settle()`; a handler that raises leaves the mapping unchanged.

Test: `uv run pytest -q tests/integration/test_kernel_wiring.py tests/unit/test_kernel_context.py tests/integration/test_kernel_front_door_run.py`

## Step 5: invite welcome and refusal use it `[inline: owner rule, no worker]`

Files: `src/invoicebot/kernel/invites.py`, `src/invoicebot/api/telegram_webhook.py`,
`tests/integration/test_kernel_invites.py`, `tests/integration/test_telegram_webhook.py`.

- `_queue_notices` reads `registry.texts` instead of merging again, so no signature grows (`_admit` is at the
  argument limit). `Refused` carries `text` (K-003 from `registry.texts`, passed into `_refuse_or_ignore`), and the
  webhook sends `outcome.text` instead of `KERNEL.text`.
- Update the tests that build or compare `Refused()`.
- Cases: a stored K-007 is the welcome; a stored AD-017 reaches the creator; a stored K-003 is what the refused
  sender gets.

Test: `uv run pytest -q tests/integration/test_kernel_invites.py tests/integration/test_erp_invites_channels.py tests/integration/test_telegram_webhook.py`

## Step 6: month check and load report use it `[inline: owner rule, no worker]`

Files: `src/invoicebot/modules/expenses/month_message.py`, `src/invoicebot/modules/catalog/api.py`,
`src/invoicebot/catalog_load/command.py`, `tests/integration/test_expenses_month_message.py`,
`tests/integration/test_catalog_load_report_channels.py`.

- `text_values` takes the effective GA-023 template (`task.texts` or `ctx.texts`), so the room left is measured on
  what is sent.
- `report_message(report, stored)` takes the stored rows, applies only the CA-030 one through a `LiveTexts` of the
  catalog module's texts (so other ids are not logged as unknown), and `_queue_report` passes `stored_texts` read in
  its transaction (E-D167).
- Cases: a stored GA-023 200 characters longer is sent and the message stays at most 1,024; a stored CA-030 is the
  report the command queues; with no stored row both are unchanged.

Test: `uv run pytest -q tests/integration/test_expenses_month_message.py tests/integration/test_catalog_load_report_channels.py tests/unit/test_catalog_load_command.py`

## Step 7: no module message is too long to send `[inline: owner rule, no worker]`

Files: `src/invoicebot/kernel/context.py`, `src/invoicebot/kernel/daily.py`, `src/invoicebot/kernel/file_question.py`,
`src/invoicebot/catalog_load/command.py`, `src/invoicebot/kernel/invites.py`, `src/invoicebot/kernel/front_door.py`,
`tests/unit/test_kernel_context.py`.

- One helper in `context.py`, `fit(body, buttons)`, cuts to 1,024 characters with buttons and 4,096 without, ending
  in "…" (R-A8). Every place that queues an ERP text uses it: `reply`, both `notify`, the file question, the invite
  notices, the front door's database-person answers and the load report.
- Cases: 1,024 with a button → unchanged; 1,025 → 1,024 ending "…"; 4,096 without → unchanged; 4,097 → 4,096; a
  stored K-010 of 600 characters with a long record is sent within 1,024.

Test: `uv run pytest -q tests/unit/test_kernel_context.py tests/integration/test_kernel_daily.py tests/integration/test_kernel_invites.py`

## Step 8: examples for kernel, admin, bank and expenses `[inline: user-facing copy]`

Files: `src/invoicebot/kernel/texts_es.py`, `src/invoicebot/modules/admin/texts_es.py`,
`src/invoicebot/modules/bank/texts_es.py`, `src/invoicebot/modules/expenses/texts_es.py`,
`tests/unit/test_text_samples.py`.

- Each catalog gets its `title` and `samples`. The titles are imported, not retyped: `AREA_TITLES` of
  `kernel/registry.py` for Admin and Gastos, `STATEMENTS` of the bank texts, and the literal "General" for the kernel
  (which cannot import `registry`). For `samples`: for every placeholder, a short Spanish meaning and a made-up example, with an
  `<id>.name` entry wherever one text uses the name differently (a file, a supplier, a product). No real names,
  numbers or companies.
- The test is parametrized over these four catalogs: each catalog has a non-empty title, every field of every entry has a sample, and the entry formats
  with the examples.

Test: `uv run pytest -q tests/unit/test_text_samples.py`

## Step 9: examples for the catalog module `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/texts_es.py`, `tests/unit/test_text_samples.py`.

- Same as step 8 for `CA-` (title from `AREA_TITLES`); add it to the parametrized list.

Test: `uv run pytest -q tests/unit/test_text_samples.py tests/unit/test_catalog_texts.py`

## Step 10: the Mensajes texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/admin/texts_es.py`, `tests/unit/test_kernel_texts.py`.

- Add every A1 row of admin spec §4 (not the A4 ids `AD-036` to `AD-038`, `AD-060`, `AD-103`) and `AD-104` of `specs/erp/mvp2b/spec.md` §5 to `ADMIN_CATALOG`,
  word for word, with AD-104 to AD-114 (there is no AD-108) marked `LABEL` in `kinds` and samples for the new
  placeholders. AD-104 is the "Volver" of every Mensajes screen.
- The AD parity test is per id: every `AD-` id the code holds has exactly one row among all `specs/erp/*/spec.md`,
  with the same text; no id is defined twice; and every A1 row (admin spec §4, first table, and AD-104) is in the
  code. Rows not yet built (the A4 table, E5's other `AD-` rows) are ignored.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py tests/unit/test_text_samples.py`

## Step 11: typed text stays in a free-text step `[inline: routing, judgment]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/front_door.py`,
`tests/unit/test_kernel_front_door.py`.

- `Module.text_steps: frozenset[str]` (default empty). In `decide`, a text with no leading `/` and no file, while a
  live focus is at one of its module's text steps, is claimed by that module before the command checks (R-A23).
  Keep `decide` within the complexity limit with a helper.
- Cases, focus at a text step: "gastos" → claimed by the focus module; "pendientes de pago" → the same; "/gastos" →
  Gastos; "/estado" → capture, focus closed; a timed-out focus → as today. At any other step "gastos" opens Gastos.

Test: `uv run pytest -q tests/unit/test_kernel_front_door.py tests/unit/test_kernel_registry.py`

## Step 12: search `[inline: owner rule, no worker]`

Files: `src/invoicebot/modules/admin/message_search.py`, `tests/unit/test_admin_message_search.py`.

- `search(texts, query) -> list[str]`: ids, in catalog order then id, whose id or effective text contains the query,
  ignoring case and accents (NFKD, drop combining marks, casefold). An exact id returns only that id.
- Cases: `ENLACE` finds a text with "enlace"; `mas` finds "más"; `ad-012` → `["AD-012"]`; `AD-01` → every id that
  contains it; a word only in a stored body is found and the replaced default word is not; no match → `[]`; a blank
  query → `[]`.

Test: `uv run pytest -q tests/unit/test_admin_message_search.py`

## Step 13: Mensajes, finding and reading `[inline: screens, judgment]`

Files: `src/invoicebot/modules/admin/messages.py`, `src/invoicebot/modules/admin/handler.py`, `src/invoicebot/modules/admin/api.py`,
`tests/integration/test_erp_admin_messages.py`, `tests/integration/test_erp_admin_channels.py`.

- `/admin` lists "Mensajes" after "Permisos" (R-A2). `handler.py` only routes: every `ad_m_` button and every typed
  text of a message step goes to `messages.py`. Every title on these screens comes from the catalog (`ctx.texts`).
- The module names the search, edit and confirm steps in `text_steps` (set in `admin/api.py`).
- Home (AD-039), search results (AD-040, AD-042, the query cut to 40), preview message (AD-041), Cambiados (AD-043, AD-044), Por área (AD-045, AD-046), card
  (AD-047, AD-501 to AD-503), as R-A9 to R-A11. Eight ids per page, then "Más" and "Volver". A button for an id that
  no longer exists shows the home. The card has no heading record beyond the area.
- Cases: menu titles are Personas, Permisos, Mensajes, [Catálogo], [Estados de cuenta], Salir; a query with 2 hits →
  2 rows and "Volver"; with 9 or more → 8, "Más", "Volver", and "Más" shows the next 8; no hit → AD-042 and the
  next typed word searches again; an exact id → its card; "Cambiados" with none → AD-043; the card of a changed text
  names who and `dd/mm` and offers "Original"; an unchanged one does not; the card of a stored 600-character text and
  its preview message are both sendable; every row title is at most 20; "Por área" lists the enabled catalogs and a
  disabled module's ids are never found; "Cambiados" lists a changed id and leaves out an invalid stored row; the
  card names each placeholder's meaning and the preview holds the examples; typing "gastos" at the search searches.

Test: `uv run pytest -q tests/integration/test_erp_admin_messages.py tests/integration/test_erp_admin_channels.py tests/unit/test_admin_handler.py`

## Step 14: Mensajes, changing and restoring `[inline: screens, judgment]`

Files: `src/invoicebot/modules/admin/messages.py`, `tests/integration/test_erp_admin_messages.py`.

- "Cambiar" (AD-048, AD-049), answer checked with `check_edit` on the trimmed text (AD-054 to AD-059, `repeat` AD-061, `taken` AD-062; empty asks AD-049 again; `taken` is the effective text of
  the other labels of the catalog, and "Sí, volver" checks the default the same way before restoring), preview
  (AD-050), "Guardar" (AD-051), "Original" (AD-052, AD-053), "Cancelar" back to the card (R-A12).
- Save and restore write through `text_store` and `ctx.audit` (`text_changed`, `text_restored`; detail `before`,
  `after`) in the message's transaction, and report it with `ctx.text_changed` (E-D167). Saving the default
  deletes the row (R-A4). "Guardar" carries the id: if the focus is not confirming that id, it only shows the card.
- Cases: change AD-039 then open Mensajes → the new text is used; nothing stored before "Guardar"; each refusal of
  step 2 gives its AD text, stores nothing and the next answer is taken; restore → default, row gone; saving the
  default → no row; a new text starting "Pendientes" is taken as the text; audit holds before and after; a failed handler leaves `ctx.texts` unchanged; a stale "Guardar"
  button stores nothing; AD-111 changed to "volver" → AD-062; restoring a label whose default another label now
  holds → AD-062 and the stored text stays.

Test: `uv run pytest -q tests/integration/test_erp_admin_messages.py`

## Step 15: both channels, access and docs `[inline: owner rule, no worker]`

Files: `tests/integration/test_erp_admin_messages.py`, `docs/plan-erp.md`, `docs/runbook.md`.

- The whole flow (find, change, save, restore) runs on Telegram and on WhatsApp payloads and every queued message
  builds that channel's payload (R-A15, R-K16).
- Cases: a person without `admin` typing `/admin` or pressing an `ad_m_` button gets K-002 and nothing changes
  (R-A1); a person covering the admin's work cannot either.
- `docs/plan-erp.md`: mark A1 done in the /admin row. `docs/runbook.md`: texts are changed in /admin; after a deploy that changes a default's placeholders the stored text is no longer used (the row stays) and its
  id is logged.

Test: `uv run pytest -q tests/integration/test_erp_admin_messages.py`
