# Plan: ERP phase E1b fixes · PR #93 review findings

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp0/spec.md`. Phase plan: `docs/plan-erp-mvp0-people.md` (finished).
Written by the coordinator from the independent review of PR #93 at `005ad8d` (`py-code-reviewer` and
`py-security-auditor`); each step names the finding it fixes. PR #93 merged (`7c838e5`) before the findings reached
it, so they go in a new pull request. E1b is not deployed; these fixes land before any invite is used for real.

Lane setup: the `mvp0` lane (worktree `~/WorkspaceMaku/Development/invoice-bot-wt/mvp0`,
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_mvp0_test`), now on branch
`erp/mvp0-people-fixes` from `main` at `7c838e5` (created by the coordinator, no upstream until the first push).

Finish: the usual finish (review, full suite, `Plan-Done` commit, push, pull request "ERP E1b fixes: PR #93 review
findings", merge on `pr-ready` 0). No roadmap edit: the coordinator records E1b there and reviews the merged PR.

Deferred by the coordinator (not in this plan): grants judged at the message's time instead of now, a "cancel invite"
action, keeping a known sender's `/start inv-…` text out of inbound rows, and moving the Menú refresh off the request's
pool connection.

## Step 1: Texts for people whose areas have no commands yet `[inline: user-facing copy]`

Finding (code review, important): only the `admin` module exists and invites grant only business areas, so an invited
person gets "Ya puedes usar el bot: ." and then K-006 "Aún no tienes áreas" on every message, though they hold areas.

Files: `specs/erp/mvp0/spec.md`, `src/invoicebot/kernel/texts_es.py`, `src/invoicebot/kernel/registry.py`,
`src/invoicebot/modules/admin/handler.py`, `src/invoicebot/kernel/invites.py`, `src/invoicebot/kernel/front_door.py`,
`tests/integration/test_kernel_invites.py`, `tests/integration/test_kernel_front_door_run.py`.

1. Spec texts table, after K-007, and the same two rows in `texts_es.py`:
   - `K-008 | Hola, {name}. Ya estás en el bot, con {areas}. Aún no hay comandos para esas áreas.`
   - `K-009 | Aún no hay comandos para {areas}.`
     R-K21 gains: a database person whose granted areas have no commands gets K-009 (K-006 stays for no areas at all);
     the welcome is K-008 when the invited areas have no commands.
2. Move `area_list` from `modules/admin/handler.py` to `kernel/registry.py` (next to `AREA_TITLES`; the kernel may not
   import modules) and import it in the handler. No behaviour change.
3. `invites.py` welcome: no entries → K-008 with `areas=area_list(invite.areas)`; else K-007 as now.
4. `front_door.py` `_answer_db_person`: entries → K-005; else granted areas without `admin` non-empty → K-009 with
   `area_list` of them; else K-006.
5. Test cases (use the production registry, built from `modules.AVAILABLE`, where named):
   - redeem, production registry, invite areas `{ventas}` → the queued welcome is exactly
     `Hola, Ana. Ya estás en el bot, con Ventas. Aún no hay comandos para esas áreas.`;
   - redeem, the existing fake registry with `/ventas` → K-007 as before;
   - database person granted `ventas` and `compras`, production registry, sends text → exactly
     `Aún no hay comandos para Ventas y Compras.` (or the separator `area_list` already uses);
   - database person with no grants → K-006 as before; fake registry with `/ventas` → K-005 as before.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py tests/unit/test_docs.py tests/unit/test_admin_handler.py
tests/integration/test_kernel_invites.py tests/integration/test_kernel_front_door_run.py`

## Step 2: The CLI publishes a chat Menú for every database person `[worker]`

Finding (code review): `set_commands` skips database people with no entries, so Telegram shows them capture's default
menu.

Files: `src/invoicebot/channels/telegram/setup.py`, `tests/unit/test_telegram_setup.py`.

1. In the `extra_people` loop, always call `set_commands(client, extras.get(profile_id) or [], chat_id=telegram_id)` and
   append `profile_id` to `names`.
2. Test cases:
   - a database person with no entries → `set_commands` called with `[]` and their `chat_id`, and their id is in the
     returned names;
   - a database person with entries → called with those entries (as now).

Test: `uv run pytest -q tests/unit/test_telegram_setup.py`

## Step 3: The front door keeps database ids out of capture by identity `[worker]`

Finding (security, low): the check is only the in-memory `DbSenders` set, which an undone add can empty while a message
from that person is in flight, so a `p-<n>` message could reach capture (K-005, R-K21).

Files: `src/invoicebot/kernel/front_door.py`, `tests/integration/test_erp_db_people_capture.py`.

1. In `_capture_or_db_person`: `is_db_person = self.services.db_senders.is_db(msg.profile_id) or
DB_PERSON_ID_PATTERN.fullmatch(msg.profile_id) is not None` (`DB_PERSON_ID_PATTERN` from `invoicebot.config.models`).
2. Test cases:
   - a message with `profile_id="p-7"` that `db_senders` does not hold → answered as a database person (K-006 queued),
     capture's handler is not called;
   - a config profile id (`"owner"`) not in `db_senders` → goes to capture as now.

Test: `uv run pytest -q tests/integration/test_erp_db_people_capture.py`

## Step 4: A WhatsApp number without the country code is refused `[worker]`

Finding (security, low): `[1-9][0-9]{7,14}` accepts `987654321`, a Peruvian mobile typed without `51`, which binds the
person to a number that is never theirs.

Files: `src/invoicebot/kernel/people.py`, `specs/erp/mvp0/spec.md`, `tests/unit/test_kernel_people.py`.

1. `normalize_whatsapp` returns `None` when the cleaned digits fully match `9[0-9]{8}`.
2. Spec R-K22 gains one sentence: "A 9-digit number that starts with 9 is a Peruvian mobile without `51` and is refused
   with AD-014."
3. Test cases:
   - `"987654321"` → `None`;
   - `"51987654321"` → `"51987654321"`; `"+51 987 654 321"` → `"51987654321"`;
   - `"12345678"` → `"12345678"` (8 digits not starting with 9 still pass).
     If an existing test treats a `9XXXXXXXX` number as valid, change it to the `51`-prefixed form.

Test: `uv run pytest -q tests/unit/test_kernel_people.py tests/unit/test_docs.py`

## Step 5: A cover confirmed after its end date is refused `[worker]`

Finding (code review): the date is checked only when typed; confirming after local midnight stores a cover that has
already ended, announces it (AD-025–AD-027) and ends the earlier cover of that pair.

Files: `src/invoicebot/modules/admin/handler.py`, `tests/integration/test_erp_covers_channels.py`.

1. In `_start_cover`, before ending or creating any cover: if `cover_end(chosen, tz) <= ctx.now`, reply AD-022, put the
   focus back on the date step (as `_take_date` does for a bad date) and return.
2. Test cases:
   - date typed at 23:50 local for that same day, "Confirmar" pressed at 00:05 the next day → AD-022, no cover row
     created, the earlier cover of that pair still active, focus on the date step;
   - "Confirmar" pressed at 23:55 the same day → the cover is created as now.

Test: `uv run pytest -q tests/integration/test_erp_covers_channels.py`

## Step 6: Two admins adding one number get AD-015, not K-001 `[worker]`

Finding (code review): the number check and the insert are not serialized between admins, so the loser's UNIQUE
violation fails the handler with K-001.

Files: `src/invoicebot/modules/admin/handler.py`, `tests/integration/test_erp_invites_channels.py`.

1. In `_take_number`, run `add_db_person` and the grants inside `async with ctx.conn.transaction():` (a savepoint);
   on `psycopg.errors.UniqueViolation` reply AD-015 and return (the focus stays on the number step).
2. Test case: a `k_people` row already holds `51944444444` while `store.whatsapp_taken` is patched to return `False`;
   the admin types that number → AD-015 queued, no new `k_people` row, no grant, no `person_added` audit row, and the
   front door's commit succeeds (the admin's focus row is still there afterwards).

Test: `uv run pytest -q tests/integration/test_erp_invites_channels.py`

## Step 7: Tests for the redeem undo and refresh failure `[worker]`

Finding (code review): `_redeem_start`'s undo on a failed commit and `_refresh_after_commit`'s logged failure have no
tests.

Files: `tests/unit/test_wiring_telegram.py`.

1. Test cases, with a fake pool whose transaction raises on exit and a fake refresher:
   - commit raises after `redeem` returned `Redeemed` → the exception propagates, the person is no longer in
     `db_senders`, the refresher is not called;
   - commit succeeds, the refresher raises → one error log `invite Menú refresh failed` with `error_type`, the person
     stays in `db_senders`, `_redeem_start` returns the `Redeemed` outcome.

Test: `uv run pytest -q tests/unit/test_wiring_telegram.py`

## Step 8: Startup logs a config address that a database person already holds `[worker]`

Finding (security, low): if `config.yaml` later gains a `whatsapp` or `telegram_user_id` that an active database person
holds, `ProfileIndex.resolve` silently prefers the config profile and the two drift apart.

Files: `src/invoicebot/kernel/wiring.py`, `tests/integration/test_kernel_wiring.py`.

1. In `erp_wiring`, after `db_people()`: for each database person whose `telegram_user_id` or `whatsapp` equals a config
   profile's on the same channel, `logger.error("erp database person shadowed by config", extra={"profile_id": ...,
"config_profile_id": ..., "channel": ...})`. No number or Telegram id in the log. The bot keeps starting.
2. Test cases:
   - config profile with `whatsapp: "51944444444"` and a database person with the same number → exactly one error
     record naming both ids and `whatsapp`, and `51944444444` appears in no log record;
   - no shared address → no error record.

Test: `uv run pytest -q tests/integration/test_kernel_wiring.py`

## Open after the finish

**Empty chat menu, not proven (review: High, conditional).** `publish_menus` (step 2) and the runtime Menú refresher both
send `setMyCommands` with an empty list for a database person with no commands. The Bot API does not say whether Telegram
shows an empty menu or falls back to the default menu (capture's commands). `getMyCommands` cannot tell them apart, so it
needs a look at the `/` menu in a real chat. If it falls back, publish a one-entry chat menu from both paths. Database
people still never reach capture either way (R-K21).

Left as they are (low): the cover end date is judged at the message's time (the coordinator's deferred item); an 8-digit
local number without a country code still passes; step 8 logs one error per shadowed person, as the plan asks.
