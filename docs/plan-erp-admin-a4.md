# Plan: ERP admin A4, the value kinds E5 needs and an e-mail per person

Spec: `specs/erp/admin/spec.md` (§1 A4, R-A16 to R-A22, R-A1; E-D171 to E-D173). Roadmap: `docs/plan-erp.md`.
Consumers: `docs/plan-erp-quotations-a.md` (time and choice kinds, `k_people.email`), `-b` (percent, text, account
choice, groups), `-c-2` step 10 (the pairs list).

Design: A3's seam. A new kind is a dataclass in `kernel/live_settings.py` that carries what admin must ask the owning
module (options, search, names), registered in admin's per-kind mappings; admin imports no module. No module declares
a setting of these kinds yet: E5 does, so Horarios, Ventas and Compras stay hidden until then, and the tests declare
their own in `tests/integration/settings_shop.py`.

Tests run with this lane's own `TEST_DATABASE_URL`. Every test docstring starts with its requirement id. Example data
only.

## Step 1: spec texts and decisions `[inline: owner rule, no worker]`

- `specs/erp/admin/spec.md` §4, A4 chat texts: `AD-080` percent, `AD-081` short text (`{max}`), `AD-082` time,
  `AD-083` choose, `AD-084` and `AD-085` a time saved and restored, `AD-086` search (`{side}`), `AD-087` pick
  (`{side}`), `AD-088` pair refused, `AD-089` which to remove, `AD-090` confirm removal (`{row}`), `AD-091` added,
  `AD-092` removed. Labels `AD-129` to `AD-132` (Horarios, Ventas, Compras, Gastos), `AD-133` Agregar, `AD-134`
  Quitar, `AD-135` Sí, quitar. Value word `AD-509` ninguno.
- §5 decisions (check `origin/main` and the sibling worktrees for the next free id):
  - E-D206: an account choice is the choice kind, its options given by the declaring module. A choice with no value
    shows "ninguno".
  - E-D207: a percent takes up to two decimals, with `.` or `,` and an optional `%`; the module's model sets the
    range.
  - E-D208: a time is said to apply "desde mañana" when today's run already happened, as the confirmation words it;
    every other A4 kind applies from now.
  - E-D209: a pairs list is stored whole, as `[[first id, second id], ...]`, in the setting's one row.
- Test: `uv run pytest -q tests/unit/test_kernel_texts.py`

## Step 2: percent, short text and time, and the new groups `[inline: owner rule, no worker]`

- `kernel/live_settings.py`: `PercentKind`, `TextKind`, `TimeKind`; groups `SCHEDULES`, `SALES`, `PURCHASES`,
  `EXPENSES`.
- `modules/admin/settings_change.py`, `settings_screens.py`, `texts_es.py`.
- Tests (`tests/integration/test_admin_settings_kinds.py`, R-A17 to R-A19):
  - percent `12`, `12,5`, `12.50%` saved as 12, 12.5, 12.50; `-1`, `abc`, `1.234` and one the model refuses save
    nothing and keep the step
  - text saved trimmed; two lines and 41 characters refused
  - time `8:00` and `08:00` saved as 08:00 and shown `08:00`; `24:00`, `8`, `08:60` refused
  - a saved and a restored time say `AD-084`, `AD-085`
  - Ajustes lists only the groups that hold a setting, in the order Archivos, Horarios, Ventas, Compras, Gastos
- Test: `uv run pytest -q tests/integration/test_admin_settings_kinds.py tests/integration/test_admin_settings_change.py`

## Step 3: the choice kind `[inline: owner rule, no worker]`

- `kernel/live_settings.py`: `ChoiceKind(options)`, `options(texts) -> [(value, title)]`.
- `modules/admin/settings_change.py`, `settings_screens.py`: "Cambiar" lists the options, 8 to a page with "Más";
  typing a title picks it too; the tab list and this one share the pager. A refused value is told apart from a value
  that is None.
- Tests (`test_admin_settings_kinds.py`, R-A17, R-A19):
  - pick by button and by typed title, saved and audited; an unknown title keeps the step
  - 10 options page with "Más"; an old option button after cancel only shows the card
  - a value no longer among the options shows as itself; no value shows "ninguno" and can be restored
- Test: `uv run pytest -q tests/integration/test_admin_settings_kinds.py tests/integration/test_admin_settings_change.py`

## Step 4: the pairs list, shown, added and removed `[inline: owner rule, no worker]`

- `kernel/live_settings.py`: `PairsKind(first, second, search, names)`: two text ids naming the sides,
  `search(conn, side, words) -> [(id, title)]`, `names(conn, ids) -> {id: title}`.
- `modules/admin/settings_pairs.py` (new), wired from `settings_change.py`; `settings_screens.py`.
- The card lists the rows, 8 to a page with "Más", with "Agregar", "Quitar" (when there are rows), "Original" (when
  changed) and "Volver". "Agregar" searches each side and takes only a button, never a typed id. Add and remove lock
  the settings, rebuild the list from what is stored then, and write one audit row for that pair.
- Tests (`tests/integration/test_admin_settings_pairs.py`, R-A21):
  - empty list shows "ninguno" and no "Quitar"; 10 rows page
  - add: search, pick, search, pick, confirm, saved, one audit row; a search with no result says `AD-042`
  - a repeated pair, one the model refuses and a product no longer known save nothing
  - remove: pick, confirm, saved, one audit row; a row already gone only shows the card
  - an old confirm button after cancel changes nothing; "Original" restores the host list
- Test: `uv run pytest -q tests/integration/test_admin_settings_pairs.py`

## Step 5: the e-mail column `[inline: owner rule, no worker]`

- `migrations/versions/0032_people_email.py`: `ALTER TABLE k_people ADD COLUMN IF NOT EXISTS email text`.
- `kernel/store.py`: `set_email(conn, profile_id, email | None)`, `email_of(conn, profile_id)`.
- Tests (`tests/integration/test_kernel_store.py`, or the file that tests `kernel/store.py`; R-A22): saved, read,
  removed; the config-people sync keeps it.
- Test: that file.

Done differently: `email_of` was left out, as nothing reads the address before E5a, which adds the read.

## Step 6: "Correo" on a person's screen `[inline: owner rule, no worker]`

- `modules/admin/person_email.py` (new), `handler.py`, `texts_es.py` (`AD-036` to `AD-038`, `AD-060`, `AD-103`).
- Input is trimmed, at most 254 characters, one address of the form `x@y.z` with no space or `, ; < > ( ) " \`: it
  becomes a mail header later.
- Tests (`tests/integration/test_admin_person_email.py`, R-A22, R-A1, R-K13):
  - the row asks `AD-036`; a valid address saved (`AD-038`); `-` removes it (`AD-060`)
  - `x@y`, two addresses, an address with a newline and 255 characters get `AD-037`, the echoed text cut to 40
  - the audit row names the field `email` and never holds the address
  - a person without `admin` is refused and nothing changes; "admin" typed at the question is not saved
- Test: `uv run pytest -q tests/integration/test_admin_person_email.py tests/unit/test_admin_handler.py`

## Step 7: both channels and the docs `[inline: owner rule, no worker]`

- `tests/integration/test_admin_settings_channels.py` (R-A15): each new screen's payload is valid on Telegram and
  WhatsApp with long product names.
- `docs/runbook.md`: the e-mail per person and the new kinds. `docs/plan-erp.md`: A4 done.
- Test: `uv run pytest -q tests/integration/test_admin_settings_channels.py`
