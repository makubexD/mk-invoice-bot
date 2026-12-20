# "Volver" phase 5: Admin (R-K46)

Roadmap: `docs/plan-erp-back-button.md`. Screens: `docs/mockups-back-button.md`, section "Admin" (approved by the owner
2026-12-20). All new tests have an `R-K46` docstring and go in `tests/integration/test_admin_back.py` (it exists: R-A15
tests; keep them), using `admin_chat.py`. `admin/` below is `src/invoicebot/modules/admin/`. If an existing admin test
fails only because a row was added (a count, a last button, an exact title), the step updates that test and says so in its
commit message. Do not touch `sales/`, `expenses/`, `purchases/` or `catalog/`. `kernel/` only where Step 4 says.

**Screens outside the table.** The typed steps of Buscar (AD-105), the person's e-mail (`person_email`), Ajustes,
Módulos, SUNAT, capture and Google already end in "Cancelar" or "Volver" (checked by grep of `AD-113` and `AD-104` in
`messages.py`, `settings_step.py`, `module_screens.py`, `person_email.py`, `sunat_screen.py`); the mock-up needs no new
row, and this phase does not touch them.

**Design (differs from the other modules).** Admin keeps no `trail`: its flows are short and fixed (invite: name,
areas, channel, number; cover: who, holder, date), and each step's focus state already holds every earlier answer. So
"Volver" is chosen by the step the button was shown at, not by a trail.

- The button id is `ad_prev_<step>` (`PREV_PREFIX = "ad_prev_"`, title `AD-104`, "Volver"; `<step>` is the focus step
  of the question that sent it). `AdminHandler._previous(ctx, step)` acts only when `step == ctx.focus.step`: it then
  re-asks the step before with the focus state it already has. Otherwise the button is stale (an old message, a second
  tap that already moved the flow): with an admin focus it asks the open question again, with none it shows the menu. It
  never goes back twice and saves nothing. The prefix is checked in `self._picks`; no existing prefix in `__call__` or
  `_section` starts with `ad_prev_` or `ad_home` (checked).

  | step in the id                            | "Volver" goes to                                                       |
  | ----------------------------------------- | ---------------------------------------------------------------------- |
  | `PERMISSIONS_STEP` (AD-003, page 1)       | AD-018 (`_permissions`)                                                |
  | `COVERED_STEP` (AD-019, page 1)           | AD-018                                                                 |
  | `HOLDER_STEP` (AD-020, page 1)            | AD-019 page 1 (`_covered_page(ctx, 0)`)                                |
  | `DATE_STEP` (AD-021, AD-022)              | AD-020 page 1 with the state without `holder`, `holder_name`, `date`   |
  | `INVITE_NAME_STEP` (AD-008)               | the Solicitudes list when the state has `request`, else AD-002         |
  | `INVITE_AREAS_STEP` (AD-009, AD-010)      | the Solicitudes list when the state has `request`, else AD-008         |
  | `INVITE_CHANNEL_STEP` (AD-011)            | AD-009 with the state (`_ask_areas`)                                   |
  | `inv_number`, `inv_numbers`, `inv_confirm`| AD-011 with the state without `numbers` (`_ask_channel`, new)          |

  `shortcut:` an invite started from a join request that already had a name goes back to the Solicitudes list from
  AD-009, not to a name question it never asked; say so in the docstring.
- Lists: `_PEOPLE_PAGE` is already `LIST_ROWS - 2`, so page 1 has a free row beside "Más": the "Volver" row is added
  on page 1 only, and the page size does not change (a shorter page 1 would skip a person between pages). Pages 2 and
  later keep their own R-K45 "Volver" to page 1. Test: a full first page sends 10 rows, page 2 starts at the right
  person.
- AD-002 and AD-018 (kind F) get `HOME_BUTTON = "ad_home"` ("Volver", `AD-104`) that opens `_menu`, placed before "Salir".
  AD-169 (Solicitudes list) gets `PEOPLE_BUTTON` titled "Volver" (AD-002 opened it).
- The id of a button another module builds is passed in, never copied: `join.show_list(ctx, back)` and
  `invite_number.NumberStep` get the `Button`s from the handler (`partial(join.show_list, back=...)`), so `join.py` and
  `invite_number.py` do not know the handler's ids.
- Typed steps (AD-008, AD-014/015 retries, AD-021, AD-022, AD-767) send the one "Volver" button; typed text still
  answers them.
- Confirms and asks with "Cancelar" (AD-023, AD-048..063, 07x, 08x, 62x, 64x, 66x) stay as they are. AD-801 (pushed
  notice) stays without "Volver" (owner, decision 1).
- AD-140 is kind **Q** (the card the kernel pushes when someone asks to join, and the list's copy): both are built by
  `kernel/join_requests.card`, so Step 4 changes it there: that is a deliberate change in the kernel, named in the PR.
  "Después" does not go anywhere: it answers "Queda esperando en Solicitudes." and leaves the request waiting.
- Owner-only screens (Módulos, Ajustes) are not touched: `_previous` only opens the screens in the table above, each
  through its own existing function.

## Step 1: "Volver" on the permissions and cover screens `[worker]`

Files: `admin/handler.py`, `tests/integration/test_admin_back.py`, plus any existing admin test that counts these
buttons (`test_live_run_admin_people.py`, `test_erp_covers_channels.py`, `test_admin_remove.py`: update only a changed
count or last button).

- Add `PREV_PREFIX`, `HOME_BUTTON` and `AdminHandler._previous(ctx, step)` as in the Design, only the rows of
  `PERMISSIONS_STEP`, `COVERED_STEP`, `HOLDER_STEP` and `DATE_STEP`; register `HOME_BUTTON` in `self._screens` (opens
  `_menu`) and `PREV_PREFIX` in `self._picks`. A helper `_back_button(ctx, step)` builds the button.
- `_list_page`: on page 0 only, add the "Volver" button for `kind.step` as the last row, after "Más". Later pages do not
  change. The `DATE_STEP` questions (AD-021 after `_pick_holder`, AD-022 in `_take_date` and in `_start_cover`) send
  the button with `DATE_STEP`.
- `_people` (AD-002) and `_permissions` (AD-018): add `HOME_BUTTON` titled `AD-104` before "Salir".
- Tests: from the menu, AD-002 and AD-018 show "Volver" and it opens AD-001; AD-003, AD-019 and AD-020 page 1 show it
  and pressing it opens AD-018, AD-018, AD-019; a full first page sends 10 rows and page 2 holds the next person and
  has one "Volver" only; at the date question "Volver" opens AD-020, a date typed afterwards is not taken as the old
  holder's, and **tapping the same "Volver" of AD-021 twice lands on AD-020 both times, not on AD-019**; an old AD-003
  "Volver" pressed in the middle of a cover does not leave the cover flow (it asks the open question again); "Volver"
  with no focus (after "Salir") opens the menu and saves nothing.

Test: `uv run pytest -q tests/integration/test_admin_back.py tests/integration/test_live_run_admin_people.py tests/integration/test_erp_covers_channels.py tests/integration/test_admin_remove.py`

## Step 2: "Volver" on the invite name, areas and channel questions `[worker]`

Files: `admin/handler.py`, `tests/integration/test_admin_back.py`, plus existing invite tests that count buttons
(`test_erp_invites_channels.py`, `test_erp_join_requests.py`, `test_whatsapp_invites.py`: update only a changed count or
last button).

- Extend `_previous` with `INVITE_NAME_STEP`, `INVITE_AREAS_STEP` and `INVITE_CHANNEL_STEP` (Design table). Factor
  `_ask_channel(ctx, state)` out of `_areas_done` (it sets `INVITE_CHANNEL_STEP` and sends AD-011) so Step 3 reuses it.
- `_ask_name`, `_take_name`'s retry and `_approve`'s AD-008 send the "Volver" button; `_ask_areas` and the AD-010 retry
  send it after "Listo" (check that the areas list stays within 10 rows: `INVITE_AREAS` plus "Listo" plus "Volver");
  AD-011 sends it after the channel buttons.
- Tests: from AD-002 "Invitar" then "Volver" opens AD-002; at AD-009 "Volver" asks AD-008 and the name typed again gives
  AD-009 with no areas chosen; at AD-011 "Volver" shows AD-009 with the earlier areas still marked, and a second tap of
  the same AD-011 "Volver" shows AD-009 again (not AD-008); an invite started from a join request goes back to the
  Solicitudes list and the request stays waiting; a name typed at AD-009 (not a text step) shows the menu as before;
  an old AD-011 "Volver" pressed after the invite was saved shows the menu and creates no second invite.

Test: `uv run pytest -q tests/integration/test_admin_back.py tests/integration/test_erp_invites_channels.py tests/integration/test_erp_join_requests.py tests/integration/test_whatsapp_invites.py`

## Step 3: "Volver" on the number questions and the saved screen `[worker]`

Files: `admin/invite_number.py`, `admin/handler.py`, `tests/integration/test_admin_back.py`, plus existing tests that
count buttons (`test_admin_whatsapp_link.py`, `test_erp_invites_channels.py`).

- `NumberStep` gets `back: Callable[[str], Button]` (the step in, the "Volver" out) and `people: Button` (the saved
  screen's "Volver" to AD-002); the handler fills them from its own ids.
- `_previous` for `inv_number`, `inv_numbers` and `inv_confirm` calls `_ask_channel` with the state without `numbers`
  (`invite_number._asked`).
- AD-013 (in `_ask_number`), AD-014, AD-015, AD-758, AD-764 and AD-767 send `back(<their step>)` last. The "no number"
  button of AD-013 stays first.
- AD-016 (saved, kind W): `step.people` is the last button, after the Telegram link button when there is one. Nothing
  is undone.
- Tests: at AD-013 "Volver" opens AD-011 and "No tengo el número" there still gives AD-095's code; at AD-764 and AD-758
  "Volver" opens AD-011; a number typed after "Volver" to AD-011 is not taken (the focus is the channel step); at AD-016
  "Volver" opens AD-002 with the new person listed; an old AD-013 "Volver" pressed after the person was saved shows the
  menu and adds no second person.

Test: `uv run pytest -q tests/integration/test_admin_back.py tests/integration/test_admin_whatsapp_link.py tests/integration/test_erp_invites_channels.py`

## Step 4: Solicitudes list and the join request card `[worker]`

Files: `admin/join.py`, `admin/handler.py`, `kernel/join_requests.py`, `admin/texts_es.py`,
`tests/integration/test_admin_back.py`, plus `tests/integration/test_erp_join_requests.py` and
`tests/integration/test_receipts_join_flow.py` for a changed count or last button.

- `join.show_list(ctx, back)`: the "Volver" `Button` (the handler's `PEOPLE_BUTTON` with title `AD-104`) is the last
  row; the handler registers it with `partial(join.show_list, back=...)`. Rows stay at most `PAGE_ROWS`, so the list
  holds 10 at most.
- `join_requests.card` adds a third button "Después" (`join.LATER_BUTTON = "ad_jlater"`; the id lives in `join_requests`
  next to `APPROVE_PREFIX`, which is already an admin id there). Title: a new text, the next free `AD-` id (grep
  `texts_es.py` first), `"Después"`; the answer to it a second new text `"Queda esperando en Solicitudes."`.
  `join.later(ctx)` closes nothing and replies with it; the handler registers `ad_jlater` in `self._screens`. Both the
  pushed card and the list's copy get it. "Aprobar" and "Rechazar" stay the first two buttons.
- Tests: the list shows "Volver" and it opens AD-002; the card, pushed and opened from the list, ends in "Después" and
  pressing it answers the new text with the request still waiting (it shows in the list); "Aprobar" and "Rechazar" are
  still the first two buttons; with 10 requests the list sends 10 rows or fewer.

Test: `uv run pytest -q tests/integration/test_admin_back.py tests/integration/test_erp_join_requests.py tests/integration/test_receipts_join_flow.py`

## Step 5: record it `[inline: two doc lines]`

Files: `docs/plan-erp-back-button.md`, `docs/mockups-back-button.md`.

- Phase table row 5: `plan-erp-back-button-admin.md`, done 2026-12-20.
- Under "Admin" in the mock-up: one "Built (2026-12-20)" line saying "Volver" is chosen by the step in the button id (no
  trail), `ad_prev_<step>` and `ad_home`, "Después" on the join card, and that AD-801 and the confirms stay as they are.

Test: `uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src && uv run lint-imports`
