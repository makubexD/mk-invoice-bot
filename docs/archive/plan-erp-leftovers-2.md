# Plan: ERP leftovers 2 (from #150 to #164)

Review findings left open in #150 to #164 that are worth doing now, and two blockers for turning on modules that
are already built. Stay out of `modules/sales`, `modules/expenses`, `kernel/storage.py`, `erp_google/`,
`erp_seams.py`, `kernel/mail_send.py`, `specs/erp/mvp2b` and `migrations/` (the sales and bank sheet lanes). No
migration. Enable and deploy nothing. Example data only. Each step is test first.
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_expenses_test`.

## Step 1: held messages only for a person who still holds the area `[inline: owner bars mk-exec]`

From #158 ("held messages are released without checking the person still holds the area").

Files: `src/invoicebot/queue/held.py`, `src/invoicebot/kernel/held.py`, `src/invoicebot/kernel/front_door.py`,
`tests/integration/test_kernel_held.py`.

`queue/held.py` gets `give_up(conn, recipient, prefixes, reason)`, shaped like `_OVERFLOW_SQL`: the person's
unreleased `k_held_messages` rows whose `rule_id` starts with one of `prefixes` are marked released, and their
outbox rows go `dead` with `last_error = reason` (`"area no longer held"`, a constant beside `OVERFLOWED`).
`kernel/held.release` takes the refused prefixes and calls `give_up` before `held.release`, in the same
transaction. `FrontDoor.__call__` works them out: the areas are `areas_for(msg.sender_role,
granted_areas(conn, msg.profile_id, msg.received_at))`, as `context_for` does; a refused prefix is the catalog
prefix of each registry module whose area is a business area the person does not hold. `admin` and kernel texts
are never refused: AD-026, AD-027, AD-033 and the welcome go to people without `admin`.

Test: `uv run pytest -q tests/integration/test_kernel_held.py tests/integration/test_outbox_held.py`

- A `GA-` message held for a person whose `gastos` grant was revoked: their next WhatsApp message queues
  nothing, the held row is released and its outbox row is `dead` with "area no longer held".
- The same person also has a held `AD-033`: it is queued as before.
- A person who still holds `gastos`: both held rows are queued, oldest first (the existing order test still
  passes).
- A person covering `gastos` for someone else (a cover grant): the `GA-` row is queued.
- The owner, with no own grants: every held row is queued.

## Step 2: an invite or link code works only while its maker holds `admin` `[inline: security]`

From #157 ("a code is not re-checked against its creator or the target's role when redeemed") and #159 ("failed
codes are counted without a lock").

Files: `src/invoicebot/kernel/invites.py`, `src/invoicebot/wiring/telegram.py`, `specs/erp/mvp0/spec.md`,
`tests/integration/test_kernel_invites.py`, `tests/integration/test_whatsapp_invites.py`.

`redeem` takes `roles` like `redeem_whatsapp` (the one caller in `wiring/telegram.py` passes the front door's).
After `take_invite` or `take_link_code`, a helper `_maker_may(conn, roles, created_by, now)` checks that
`"admin"` is in `areas_for(roles.of(created_by), granted_areas(...))`. A link code for a person whose role is not
`sender` also needs the maker to be that person or the owner (E-D215, as `_may_link` in the admin handler). When
the check fails the code stays spent and nothing is created or bound: on Telegram the sender gets the refusal of
a used code (`_refuse_or_ignore`), on WhatsApp it is ignored like an unknown code. Both redeem paths take
`pg_advisory_xact_lock(hashtext('k_code_failures:' || <sender key>))` before `code_failures`. One sentence in
R-K19 and R-K26: a code works only while its maker holds `admin`.

Test: `uv run pytest -q tests/integration/test_kernel_invites.py tests/integration/test_whatsapp_invites.py`

- Telegram invite made by an admin whose `admin` grant is revoked before the start: no person, no grant, the
  sender gets the refusal once, the invite counts as used.
- The same on WhatsApp: no person, no binding, no reply.
- An invite made by the owner, and one by a config admin with no own grants: both admit as before.
- A link code for a sender made by an admin who lost `admin`: no binding, no audit row, no welcome.
- A link code for the owner made by the owner: binds as before.
- Two wrong codes from one sender in two connections: the second waits for the first's commit (it does not
  finish within 0.5 s while the first transaction is open), and the count is 2.

## Step 3: the bot writes the receipts header on an empty tab `[inline: owner bars mk-exec]`

From #164: turning receipts on needs a header typed by hand, and a typo makes capture's sheet sink refuse every
row (`SheetHeaderMismatch`).

Files: `src/invoicebot/modules/receipts/api.py`, `src/invoicebot/modules/receipts/settings.py`,
`tests/unit/test_receipts_module.py`, `tests/unit/test_wiring_receipts.py`, `specs/erp/receipts/spec.md`,
`docs/runbook.md` (the Recibos section only).

`modules/receipts/settings.py` holds `HEADER`: `Clave`, then the 12 column names of `wiring/receipts._flow` in
order. The module gets one `PeriodicTask("header", timedelta(minutes=1), ...)`. It reads the live target
(spreadsheet and tab); when it differs from the last one it settled, it calls `receipt_sheets.is_empty` and, on
an empty tab, `write(spreadsheet_id, tab, 1, "A", HEADER)`. A tab with data is left as it is. `StorageUnavailable`
or `StorageRefused` logs one warning without ids and leaves the target unsettled, so the next tick tries again.
R-U2 says the bot writes the header on an empty tab. The runbook's turn-on step 1 drops the typed header; "Later
changes" says the same for a new tab.

Test: `uv run pytest -q tests/unit/test_receipts_module.py tests/unit/test_wiring_receipts.py`

- `HEADER == [SHEETS_KEY_COLUMN, *columns of the sheet sink in wiring/receipts._flow(...)]`, so the two can
  never drift.
- Empty tab: one write of `HEADER` to row 1 from column A.
- Tab with data: no write.
- Two ticks with the same target: `is_empty` is read once.
- The target moves to another tab: the new tab is checked and written.
- `StorageUnavailable` on the first tick: no write, one warning; the second tick writes.

## Step 4: waiting requests to join are listed in /admin `[inline: user-facing screen]`

From #159 ("if the owner's WhatsApp window is closed, the request notice does not arrive and no `/admin` screen
lists waiting requests: settle this before turning it on") and #161 ("admins can decide it but get no notice").

Files: `src/invoicebot/kernel/join_requests.py`, `src/invoicebot/modules/admin/handler.py`,
`src/invoicebot/modules/admin/texts_es.py`, `specs/erp/mvp0/spec.md`,
`tests/integration/test_erp_join_requests.py`.

`join_requests.waiting(conn, limit)` returns the open requests, oldest first, with their contact. `_tell_owner`'s
body and buttons move into `card(texts, request)`, used by the notice and the new screen. Personas (AD-002) shows
a "Solicitudes ({n})" button (AD-168) only while `n > 0`. It lists up to 9 requests as rows, the name or else the
contact, cut to the row limit, with AD-169 ("Solicitudes para entrar. Toca una para decidir:") and "y {n} más"
when there are more. A row (`ad_jreq_<id>`) sends the request's card with the existing "Aprobar" and "Rechazar"
buttons, so letting in and rejecting stay as they are. A request that expired or was decided meanwhile answers
AD-142. R-K33 names the screen.

Test: `uv run pytest -q tests/integration/test_erp_join_requests.py`

- No open request: Personas has no "Solicitudes" button.
- Two open requests: the button says 2, and the list shows the oldest first.
- A row opens the card; "Aprobar" then lets the person in as from the notice.
- A request rejected after the list was shown: its row answers AD-142.
- 12 open requests: 9 rows and "y 3 más".
- An admin who is not the owner sees and decides them; a person without `admin` cannot open the screen.

## Step 5: an old "Guardar" or "Confirmar" acts only on its own preview `[inline: judgment]`

From #155 ("the Mensajes 'Guardar' and the cover 'Confirmar' still have the old-button pattern"; "nothing checks
that a setting key leaves a marked button id within Telegram's 64 bytes").

Files: `src/invoicebot/modules/admin/messages.py`, `src/invoicebot/modules/admin/handler.py`,
`tests/integration/test_erp_admin_messages.py`, `tests/integration/test_erp_covers_channels.py`,
`tests/unit/test_admin_setting_ids.py`.

The Mensajes "Guardar" and the cover "Confirmar" carry `settings_step.marked(...)` of the state they were shown
with, and `_save` and `_start_cover` check `settings_step.is_open`. An older press shows the text's card, or the
admin menu for a cover, and stores nothing. A new unit test builds every marked button id from the registry's
setting keys and checks each is at most 64 bytes.

Test:
`uv run pytest -q tests/integration/test_erp_admin_messages.py tests/integration/test_erp_covers_channels.py tests/unit/test_admin_setting_ids.py`

- Mensajes: preview "Hola A", then type "Hola B", then press the first "Guardar": nothing stored, the card is
  shown; the second "Guardar" stores "Hola B".
- Cover: confirm card for a person A, then a new one for a person B, then press A's "Confirmar": no cover, no
  AD-026; B's "Confirmar" starts B's cover.
- A "Guardar" or "Confirmar" sent before this change (no mark) acts as an old one.
- Every marked id fits in 64 bytes; the test fails for a made-up 60-character key.
