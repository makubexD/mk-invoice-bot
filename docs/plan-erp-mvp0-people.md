# Plan: ERP phase E1b · erp-mvp0-people

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp0/spec.md` (requirements R-K19–R-K25, data "migration 0024", E1b
texts, decisions E-D009–E-D014). Mock-ups: platform chat page, section "People and permissions, from the bot".

Lane setup:

- Starts after E1a (`docs/plan-erp-mvp0-seam.md`) is merged. Same worktree
  `~/WorkspaceMaku/Development/invoice-bot-wt/mvp0`, a new branch `erp/mvp0-people` from the updated `main`.
- In that shell: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_mvp0_test`.
- Never touch the live bot, its database, its token or a deploy script.

This phase lets the admin add people who are not in `config.yaml` and leave someone in charge while another person is
away. Capture behaves exactly as before (R-K1): a database person's messages never reach it (R-K21).

The capture session may still be changing these files. Read them, never edit them:

- `pipeline/*`
- `queue/outbox.py`
- `rules/*`
- `specs/05-open-questions.md`, `specs/06-business-rules.md`

Shapes several steps share. They are defined in the step named, and later steps use them as written here:

- `DbPerson(profile_id, display_name, telegram_user_id: int | None, whatsapp: str | None)`: frozen dataclass in
  `kernel/store.py`, Step 3.
- `Cover(holder, covered, areas: frozenset[str], ends_at)`: frozen dataclass in `kernel/store.py`, Step 4.
- `DbSenders`: in `kernel/people.py`, Step 5. Methods:
  - `load(people: Iterable[DbPerson])`, `add(person: DbPerson)`
  - `resolve(channel: str, sender_id: str) -> str | None`
  - `is_db(profile_id) -> bool`, `get(profile_id) -> DbPerson | None`
  - `addresses(channel) -> Mapping[str, int | str]`: a live read-only view, profile id to Telegram user id or
    WhatsApp number.
- `InviteStart(external_id, telegram_user_id: int, code: str, received_at)`: frozen dataclass in
  `channels/telegram/parse.py`, Step 6. `ParsedUpdate` gains `invite_starts: list[InviteStart]` (default empty).
- `ModuleContext` gains, in Step 10:
  - `async notify(profile_id, text_id, **values)`: queues a catalog text with its area heading to another person
    (R-K25);
  - `refresh_menu(profile_id)`: records that person for a Menú republish after commit (E-D014).
- `MenuRefresher`: `async __call__(profile_ids: Iterable[str]) -> None`, in `kernel/menu.py`, Step 11.

## Step 1: Constitution P6 and architecture `[inline: spec wording]`

Files: `specs/00-constitution.md`, `docs/architecture.md`.

1. P6, first bullet, becomes: "Accept messages only from allowlisted senders: config profiles (WhatsApp numbers,
   Telegram user ids) and people the admin added in the bot (`specs/erp/mvp0`, R-K19). Unknown senders are ignored
   and logged, except a Telegram `/start inv-<code>`, which is checked against open invites and nothing else of it is
   stored (E-D011)." Add a line to the amendment note: "2026-12 (E1b): P6 accepts database people, config profiles
   stay the floor (E-D004)."
2. `docs/architecture.md`: in the message-flow text, one sentence that a database person's messages stop at the
   front door and never reach capture (R-K21).

Test: `uv run pytest -q tests/unit/test_docs.py`

## Step 2: Migration 0024 `[worker]`

Files: `migrations/versions/0024_people_invites.py` (new), the schema list the repo checks (the file E1a Step 4 edited
for `k_*`), `tests/integration/test_kernel_store.py`.

1. Revision `"0024"`, down revision `"0023"`, expand-only (data section of the spec):
   - `ALTER TABLE k_people ADD COLUMN telegram_user_id bigint UNIQUE, ADD COLUMN whatsapp text UNIQUE`;
   - `CREATE SEQUENCE k_person_seq`;
   - `k_invites` with the spec's columns, `areas text[] NOT NULL CHECK (cardinality(areas) > 0 AND areas <@
     ARRAY['ventas','compras','embarques']::text[])`.
   - Downgrade drops `k_invites`, the sequence and the two columns.
2. Add `k_invites` to the schema list.
3. Test cases, appended:
   - inserting `k_invites` with `areas = '{}'` → CHECK violation;
   - with `areas = '{admin}'` → CHECK violation;
   - two `k_people` rows with the same `telegram_user_id` → unique violation;
   - `nextval('k_person_seq')` twice → 1 then 2.

Test: `uv run pytest -q tests/unit/test_migrations_single_head.py tests/integration/test_kernel_store.py`

## Step 3: Store for database people and invites `[worker]`

Files: `src/invoicebot/kernel/store.py`, `tests/integration/test_kernel_store.py`.

Functions (async, take `conn`, never commit):

- `add_db_person(conn, display_name, *, telegram_user_id=None, whatsapp=None, now) -> DbPerson`: id `p-<nextval>`,
  `source='db'`, active.
- `db_people(conn) -> list[DbPerson]`: active `source='db'` rows, ordered by `profile_id`.
- `whatsapp_taken(conn, number) -> bool`: true when an active database person has that number. Config numbers are
  checked by the caller.
- `create_invite(conn, code_hash, display_name, areas, by, now, expires_at)`.
- `take_invite(conn, code_hash, now) -> Invite | None`: `UPDATE … SET used_at=now WHERE code_hash=%s AND used_at IS
  NULL AND expires_at > now RETURNING display_name, areas, created_by`. `Invite` is a frozen dataclass of those three.
- `refuse_invite_once(conn, code_hash, now) -> bool`: `UPDATE … SET refused_at=now WHERE code_hash=%s AND refused_at
  IS NULL AND (used_at IS NOT NULL OR expires_at <= now) RETURNING 1`; true when a row was updated.
- `set_invite_user(conn, code_hash, profile_id)`: sets `used_by`.

Test cases:

- `add_db_person` twice → `p-1`, `p-2`, both in `db_people`, config people absent;
- `whatsapp_taken` → true for a stored number, false for another;
- `take_invite` on a fresh invite → the invite; again → None;
- `take_invite` after `expires_at` → None;
- `refuse_invite_once` on a used invite → True, then False;
- on an expired unused invite → True;
- on an open invite → False; on an unknown hash → False.

Test: `uv run pytest -q tests/integration/test_kernel_store.py`

## Step 4: Store for covers `[worker]`

Files: `src/invoicebot/kernel/store.py`, `tests/integration/test_kernel_store.py`.

Functions:

- `own_areas(conn, profile_id) -> frozenset[str]`: rows with `covers_profile_id = ''`.
- `add_cover(conn, holder, covered, areas, ends_at, by, now)`: one row per area, `covers_profile_id=covered`; an
  existing row for the same key is updated to the new `ends_at`.
- `covers_of(conn, holder, now) -> list[Cover]`: active covers held (`ends_at > now`), one `Cover` per covered
  person, ordered by covered id.
- `end_cover(conn, holder, covered, now)`: sets `ends_at = now` on that pair's active rows.

`granted_areas` is unchanged: it already counts active cover rows.

Test cases, with holder `h` owning `compras` and covering `c` for `ventas` and `embarques` until `T`:

- `own_areas(h)` → `{compras}`;
- `granted_areas(h, before T)` → `{compras, ventas, embarques}`; at `T` → `{compras}`;
- `covers_of(h, before T)` → one `Cover(h, c, {ventas, embarques}, T)`; at `T` → `[]`;
- `revoke(h, "ventas")` → the cover row stays, `granted_areas` still has `ventas`;
- `end_cover(h, c, now)` → `covers_of` empty, `granted_areas` `{compras}`, the rows still exist;
- `add_cover` again with a later `T2` → `covers_of` shows `T2`.

Test: `uv run pytest -q tests/integration/test_kernel_store.py`

## Step 5: People helpers `[worker]`

Files: `src/invoicebot/kernel/people.py` (new), `tests/unit/test_kernel_people.py` (new).

1. `DbSenders` as in the shared shapes. `resolve("telegram", "123")` matches `telegram_user_id` as a string;
   `resolve("whatsapp", n)` matches `whatsapp` exactly; any other channel → None.
2. `normalize_whatsapp(text) -> str | None`: drops spaces, dashes, parentheses and one leading `+`; returns the
   digits when they match `^[1-9][0-9]{7,14}$`, else None.
3. `INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"`, `new_invite_code() -> str` (8 chars, `secrets.choice`),
   `hash_code(code) -> str` (SHA-256 hex), `INVITE_PATTERN = re.compile(r"inv-([A-HJ-NP-Z2-9]{8})")` (E-D012).

Test cases:

- after `load([DbPerson("p-1", "Luis", 123, None)])`, `resolve("telegram", "123")` → `"p-1"`, `resolve("whatsapp",
  "123")` → None;
- `add` of `p-2` with WhatsApp `51987654321` → `resolve("whatsapp", "51987654321")` → `"p-2"`, and
  `addresses("whatsapp")["p-2"]` → `"51987654321"` on a view taken before the `add`;
- `is_db("p-1")` → True, `is_db("ana")` → False;
- `normalize_whatsapp("+51 987-654-321")` → `"51987654321"`; `"0987654321"` → None; `"1234567"` → None;
  `"51 98a"` → None;
- `new_invite_code()` → 8 characters, all in the alphabet, and `INVITE_PATTERN.fullmatch("inv-" + code)` matches;
- `hash_code("ABCDEFGH")` → the SHA-256 hex of that string.

Test: `uv run pytest -q tests/unit/test_kernel_people.py`

## Step 6: Sender check accepts database people `[inline: security-sensitive sender check (P6)]`

Files: `src/invoicebot/channels/profiles.py`, `src/invoicebot/channels/telegram/parse.py`,
`tests/unit/test_profiles.py` (or the existing `ProfileIndex` test file), `tests/unit/test_telegram_parse.py` (the
existing parser test file).

1. `ProfileIndex` takes an optional `fallback: Callable[[str, str], str | None] | None = None`, also through
   `from_config(cfg, fallback=None)`. `resolve` returns the config match first and asks the fallback only on a miss.
   The fallback's id gets `sender_role` `sender` (it is in neither owner nor admins).
2. Telegram `_parse_message`: for an unknown sender whose whole text is `/start inv-<code>` (`@bot` stripped as
   today, `INVITE_PATTERN` from Step 5 passed in as a parameter so `channels` does not import `kernel`), add an
   `InviteStart` to `invite_starts` instead of the digest. Every other unknown message keeps today's path.
3. WhatsApp is unchanged apart from the shared `ProfileIndex`.

Test cases:

- config profile and fallback both claim the same Telegram id → the config profile;
- fallback only → its id, role `sender`;
- no fallback → None, as today;
- unknown sender, `/start inv-ABCDEFGH` → one `InviteStart`, no message, no unknown digest;
- unknown sender, `/start inv-abc` or `/start` or `hola` → no `InviteStart`, one unknown digest;
- known sender, `/start inv-ABCDEFGH` → a normal message with that text.

Test: `uv run pytest -q tests/unit/test_profiles.py tests/unit/test_telegram_parse.py`

## Step 7: Transports reach database people `[worker]`

Files: `src/invoicebot/wiring/telegram.py`, `src/invoicebot/wiring/whatsapp.py`, their unit tests.

1. Each `_transport` takes an optional `extra: Mapping[str, int | str] | None`. The map it passes to `make_transport`
   is `ChainMap(config_map, extra)` when given, so a config profile wins and a person added later is seen without a
   rebuild.
2. The builders pass `extra` through from a new optional constructor argument (default None: today's behavior).

Test cases:

- no `extra` → the same map as today;
- `extra={"p-1": 123}` → the transport resolves `p-1` to 123;
- a key in both → the config value;
- an entry added to the `extra` mapping after the transport was built → resolved.

Test: `uv run pytest -q tests/unit/test_wiring_telegram.py tests/unit/test_wiring_whatsapp.py` (or the existing files
that test these builders)

## Step 8: Wiring `DbSenders` `[inline: wiring across app, kernel and channels]`

Files: `src/invoicebot/kernel/wiring.py`, `src/invoicebot/app.py`, `tests/integration/test_kernel_wiring.py`,
`tests/unit/test_deploy.py` (or the existing Dockerfile test).

1. `erp_wiring` loads `db_people` into one `DbSenders` and returns it with the front door. With ERP off there is no
   `DbSenders` and nothing changes.
2. `app.py` passes `db_senders.resolve` as the `ProfileIndex` fallback, and `db_senders.addresses(channel)` as each
   transport's `extra`.
3. A test pins `--workers 1` in `deploy/Dockerfile`, naming E-D009 in its message.

Test cases:

- ERP on with `p-1` stored → the webhook's index resolves `p-1`'s Telegram id;
- ERP off → no fallback, no `extra`;
- the Dockerfile test passes, and fails on a copy with `--workers 2`.

Test: `uv run pytest -q tests/integration/test_kernel_wiring.py tests/unit/test_deploy.py`

## Step 9: The front door keeps database people out of capture `[worker]`

Files: `src/invoicebot/kernel/front_door.py`, `src/invoicebot/kernel/texts_es.py`,
`tests/integration/test_kernel_front_door_run.py`.

1. `FrontDoor` takes optional `db_senders`. When `decide` returns a pass (or pass-and-close) for a message whose
   `profile_id` is a database person, the front door claims it anyway, with the same lock, dedupe and window update.
   It replies `K-005` with their commands (`/ventas, /compras`, from `module_entries` and their areas), or `K-006`
   when they have none (R-K21). This covers capture commands, files and `/start inv-…` from a known person.
2. `K-005`, `K-006`, `K-007` in the kernel catalog, exactly as the spec writes them.

Test cases:

- database person `p-1` with `ventas`, text "hola" → claimed, one `K-005` row naming `/ventas`;
- `p-1` with no grants → `K-006`;
- `p-1` sends `/ayuda` → claimed, `K-005`;
- `p-1` presses an `ad_` button without `admin` → `K-002`, as for anyone;
- a config sender's "hola" → not claimed, as today;
- the same external id twice from `p-1` → one reply.

Test: `uv run pytest -q tests/integration/test_kernel_front_door_run.py tests/unit/test_kernel_texts.py`

## Step 10: Telling another person, and asking for a Menú refresh `[worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/context.py`, `src/invoicebot/kernel/front_door.py`,
`tests/integration/test_kernel_front_door_run.py`.

1. `ModuleContext` (protocol) and `KernelContext` gain `notify` and `refresh_menu` (shared shapes).
2. `notify` queues the text with the module's area heading through `queue_message`, `rule_id` = the text id, on the
   recipient's channel: a database person's only channel, else the config profile's preferred channel.
3. `refresh_menu` collects ids. `FrontDoor` takes optional `menu_refresher` and calls it with the collected ids after
   the transaction commits. An error is logged with module and step and swallowed (R-K24). After a rollback
   (R-K14), nothing is refreshed.

Test cases, with a fake module whose handler calls these:

- `notify("ana", "AD-005", …)` → one outbox row to `ana` on her preferred channel, text starting with the heading;
- `notify("p-1", …)` for a WhatsApp-only database person → the row's channel is `whatsapp`;
- `refresh_menu("ana")` → the refresher is called once with `["ana"]`, after commit;
- the handler raises after `refresh_menu` → no refresher call, `K-001` sent;
- the refresher raises → the claimed message's work stays committed.

Test: `uv run pytest -q tests/integration/test_kernel_front_door_run.py`

## Step 11: Menú republish for one person `[worker]`

Files: `src/invoicebot/kernel/menu.py`, `tests/integration/test_kernel_menu.py`.

`MenuRefresher(pool, registry, roles, db_senders, telegram_ids: Mapping[str, int], base_entries, publish)`:

- `base_entries(profile_id) -> list[tuple[str, str]]`: capture's `menu_entries(is_admin)` for a config profile, `[]`
  for a database person;
- `publish(chat_id, entries)`: the Telegram `set_commands` call, injected so the kernel does not import `channels`;
- for each id with a Telegram id (config or database), computes `base + module_entries(registry, areas)` in a fresh
  read-only transaction and publishes it. A person without a Telegram id is skipped.

Test cases, with a fake `publish`:

- sender `s` granted `ventas` → one call `(s's id, user entries + [("ventas", …)])`;
- database person `p-1` with `compras` → `[("compras", …)]` only;
- a person with no Telegram id → no call;
- `publish` raising for one id → the next id is still published.

Test: `uv run pytest -q tests/integration/test_kernel_menu.py`

## Step 12: Invite redemption `[worker]`

Files: `src/invoicebot/kernel/invites.py` (new), `src/invoicebot/api/telegram_webhook.py`,
`tests/integration/test_kernel_invites.py` (new).

1. `async redeem(conn, start: InviteStart, *, db_senders, texts, registry) -> Redeemed | Refused | None` in one
   transaction:
   - a Telegram id that already resolves (config or database) → None;
   - `take_invite(hash_code(code), start.received_at)`. On success: `add_db_person` with the Telegram id, `grant` each
     area (`granted_by` = the invite's creator), `set_invite_user`, an audit row (`actor` = the new id, module
     `admin`, action `invite_used`, subject the new id), `K-007` to the new person and `AD-017` to the creator through
     the outbox. Return `Redeemed(person)`; the caller adds it to `db_senders` and refreshes its Menú after commit.
   - otherwise `refuse_invite_once` → `Refused` when it returns True, else None.
2. `TelegramWebhookDeps` gains optional `on_invite_start`. The webhook calls it for each `InviteStart` after the
   messages are persisted; on `Refused` it sends `K-003` with the Telegram client straight to that user id (E-D011).
   With ERP off, `on_invite_start` is None and invite starts are dropped as unknown senders were.

Test cases:

- fresh invite → person `p-1` with the Telegram id and the invite's areas, one audit row, one `K-007` row to `p-1`
  and one `AD-017` row to the creator, `Redeemed`;
- the same code again from another id → `Refused`; a third time → None;
- an expired code → `Refused`, then None;
- an unknown code → None, nothing written;
- a Telegram id that is already a config profile → None, the invite still open.

Test: `uv run pytest -q tests/integration/test_kernel_invites.py`

## Step 13: Admin "Personas" with "Invitar" `[inline: user-facing copy]`

Files: `src/invoicebot/modules/admin/handler.py`, `src/invoicebot/modules/admin/texts_es.py`,
`src/invoicebot/kernel/config.py`.

1. `ErpConfig` gains optional `telegram_bot_username` (`^[A-Za-z0-9_]{5,32}$`).
2. "Personas" → `AD-002` as today, with buttons "Invitar" and "Salir".
3. "Invitar" → `AD-008` (focus step `inv_name`); the typed name (1 to 40 characters, trimmed) → `AD-009` with one
   toggle row per business area and "Listo"; "Listo" with none chosen → `AD-010` and the same rows.
4. → `AD-011` with "Telegram" (only when `telegram_bot_username` is set) and "WhatsApp".
5. "Telegram" → `create_invite` (expires in 24 h), `AD-012` with `https://t.me/<bot>?start=inv-<code>`, audit
   `invite_created` (detail: areas, channel; never the code), close focus.
6. "WhatsApp" → `AD-013`; the reply goes through `normalize_whatsapp`: None → `AD-014`; a config profile's or
   `whatsapp_taken` number → `AD-015`; else `add_db_person`, grants, audit `person_added`, `db_senders.add` after
   commit, `AD-016`, close focus.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py tests/unit/test_kernel_config.py`

## Step 14: Admin "Permisos" with "Dejar a cargo" `[inline: user-facing copy]`

Files: `src/invoicebot/modules/admin/handler.py`, `src/invoicebot/modules/admin/texts_es.py`.

1. "Permisos" → `AD-018` with "Ver permisos", "Dejar a cargo", "Salir". "Ver permisos" → E1a's `AD-003` flow.
2. "Dejar a cargo" → `AD-019`, the active people as rows (9 plus "Más"). Picking one whose areas without `admin` are
   empty → `AD-024`.
3. → `AD-020`, the active people except the chosen one, the owner and admins.
4. → `AD-021`. The typed date is `dd/mm` or `dd/mm/aaaa`; without a year, the next date on or after today. Today or
   later and at most 183 days ahead, else `AD-022`.
5. → `AD-023` with "Confirmar" and "Cambiar"; "Cambiar" goes back to step 2.
6. "Confirmar" → `add_cover` with the covered person's areas minus `admin`, ending at 00:00 local the day after the
   date (E-D013); audit `cover_started` (detail: covered, areas, date); `AD-025` to the admin, `AD-026` to the
   holder, `AD-027` to the covered person (skipped when the covered person is the admin who is acting);
   `refresh_menu(holder)`; close focus.
7. Grants and removals from E1a's flow also call `refresh_menu(person)`.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py`

## Step 15: A person's covers on their "Permisos" screen `[inline: user-facing copy]`

Files: `src/invoicebot/modules/admin/handler.py`, `src/invoicebot/modules/admin/texts_es.py`.

1. `AD-004` takes `{covers}`: one line per `covers_of(person)`. Its `{areas}` are `own_areas`, so "Dar" and "Quitar"
   act only on own grants (R-K23).
2. When the person holds a cover, the rows add "Terminar encargo"; with several covers, a second list picks which.
3. Ending → `end_cover`, audit `cover_ended`, `AD-028` to the admin, `AD-029` to the holder, `refresh_menu(holder)`.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py`

## Step 16: The CLI menu includes database people `[worker]`

Files: `src/invoicebot/cli.py`, `src/invoicebot/channels/telegram/setup.py`, `tests/unit/test_telegram_setup.py`.

1. `publish_menus` takes optional `extra_people: Mapping[str, int]` (database profile id to Telegram id). Each gets a
   chat menu of only its `extra` entries, when it has some.
2. `_telegram_commands` loads `db_people` with the same pool it opens for `menu_extras` and passes those with a
   Telegram id.

Test cases:

- no `extra_people` → the same calls as the existing tests;
- `p-1` with Telegram id 7 and `extra` `[("ventas", …)]` → a chat menu for 7 of exactly that entry;
- `p-1` with no `extra` entries → no chat menu.

Test: `uv run pytest -q tests/unit/test_telegram_setup.py`

## Step 17: Invite flows on both channels `[worker]`

Files: `tests/integration/test_erp_invites_channels.py` (new).

Uses the payload helpers of `tests/integration/test_conversation_channels.py` and the admin module enabled, with
`telegram_bot_username: EjemploBot`. Cases, each on Telegram and WhatsApp admin payloads unless noted:

- `/admin` → "Personas" → "Invitar" → "Luis Ejemplo" → toggle "Ventas" and "Compras" → "Listo" → "Telegram" → one
  `AD-012` row whose text holds `https://t.me/EjemploBot?start=inv-` and 8 code characters;
- an unknown Telegram user sends that `/start inv-<code>` → `K-007` to `p-1`, `AD-017` to the admin, and the next
  message from that user reaches the front door as `p-1`;
- the same link from another unknown user → one `K-003` through the client; a second try → nothing;
- "Listo" with no area → `AD-010`;
- "WhatsApp" → `AD-013`; "abc" → `AD-014`; the owner's number → `AD-015`; `+51 987 654 321` → `AD-016`, and a
  WhatsApp message from `51987654321` then reaches the front door as `p-1`;
- without `telegram_bot_username`, `AD-011` offers only "WhatsApp".

Test: `uv run pytest -q tests/integration/test_erp_invites_channels.py`

## Step 18: Cover flows on both channels `[worker]`

Files: `tests/integration/test_erp_covers_channels.py` (new).

People: owner `o`, Ana (`ventas`), Luis (`compras`). Clock from the payload time (E-D007), today 01/12. Cases, on both
channels:

- `/admin` → "Permisos" → "Dejar a cargo" → Ana → Luis → "15/12" → `AD-023` naming Ventas → "Confirmar" →
  `AD-025` to the admin, `AD-026` to Luis, `AD-027` to Ana, one `cover_started` audit row;
- Luis sends `/ventas` on 15/12 → claimed by the fake `ventas` module; on 16/12 → `K-002`;
- the date "30/11" → `AD-022`; "40/12" → `AD-022`;
- Ana with no areas → `AD-024`;
- "Ver permisos" → Luis → `AD-004` with "A cargo de Ana hasta el 15/12." and a "Terminar encargo" row; tapping it →
  `AD-028`, `AD-029` to Luis, and Luis's `/ventas` → `K-002`;
- "Quitar Compras" on Luis during the cover → his `ventas` cover stays.

Test: `uv run pytest -q tests/integration/test_erp_covers_channels.py`

## Step 19: Database people never reach capture `[worker]`

Files: `tests/integration/test_erp_db_people_capture.py` (new).

Cases, through the webhook routes with ERP on and `p-1` (Telegram 7, `ventas`) stored:

- `p-1` sends "hola" → `K-005` naming `/ventas`; no invoice row, no capture outbox row;
- `p-1` sends a photo → `K-005`; no invoice row;
- `p-1` sends `/pendientes` → `K-005`; no capture reply;
- `p-1` with no grants sends "hola" → `K-006`;
- a config profile sends "hola" and a photo → capture behaves as before (an invoice row, the usual reply);
- with ERP off, a message from Telegram id 7 → ignored as an unknown sender, nothing stored.

Test: `uv run pytest -q tests/integration/test_erp_db_people_capture.py`

## Step 20: Runbook `[inline: docs for the owner]`

Files: `docs/runbook.md`.

1. Runbook, ERP section: setting `telegram_bot_username`; inviting by Telegram link or WhatsApp number; leaving
   someone in charge and ending it early; that a cover's Menú entry stays until the next publish (R-K24) and
   `invoicebot telegram commands` refreshes every Menú. The roadmap is the coordinator's.

Test: `uv run pytest -q tests/unit/test_docs.py`
