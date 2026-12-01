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

Invite codes are secrets. No step logs a code, the `/start` text or the link, and no audit row holds them: logs name
only the sender digest and the outcome (`redeemed`, `refused`, `ignored`).

Shapes several steps share. They are defined in the step named, and later steps use them as written here:

- `DbPerson(profile_id, display_name, telegram_user_id: int | None, whatsapp: str | None)`, `Invite(display_name,
  areas, created_by)` and `Cover(holder, covered, areas: frozenset[str], ends_at)`: frozen dataclasses in
  `kernel/store.py`, Step 3.
- `DbSenders`: in `kernel/people.py`, Step 4. Methods:
  - `load(people: Iterable[DbPerson])` (clears and refills its dicts in place, so views stay live),
    `add(person: DbPerson)`, `remove(profile_id)`;
  - `resolve(channel: str, sender_id: str) -> str | None`;
  - `is_db(profile_id) -> bool`, `get(profile_id) -> DbPerson | None`;
  - `telegram_ids: Mapping[str, int]` and `whatsapp_numbers: Mapping[str, str]`: live read-only views, profile id
    to Telegram user id or WhatsApp number.
- `InviteStart(external_id, telegram_user_id: int, code: str, received_at)`: frozen dataclass in
  `channels/telegram/parse.py`, Step 5. `ParsedUpdate` gains a last field
  `invite_starts: list[InviteStart] = field(default_factory=list)`.
- `MenuSlot`: in `kernel/menu.py`, Step 8. A mutable holder whose `refresher` (a `MenuRefresher` or None) the Telegram
  wiring sets late, because the front door is built before the Telegram client exists.
- `KernelServices(db_senders, recipient_channel, address_taken, timezone, menu_slot)`: frozen dataclass in
  `kernel/context.py`, Step 8, built by `erp_wiring` (Step 10) from `cfg`:
  - `recipient_channel(profile_id) -> str`: a database person's only channel; else the config profile's
    `preferred_channel`; else its only channel with an id; else `telegram`;
  - `address_taken(channel, sender_id) -> bool`: true when a config profile or a database person (active or not)
    already uses that Telegram id or WhatsApp number;
  - `timezone`: `cfg.owner.timezone`.
- `ModuleContext` gains, in Step 8: `timezone`, `address_taken(channel, sender_id)`, `async notify(profile_id,
  text_id, **values)`, `refresh_menu(profile_id)`, `person_added(person: DbPerson)`.
- `MenuRefresher`: `async __call__(profile_ids: Iterable[str]) -> None`, protocol in `kernel/menu.py`, Step 8; the
  Telegram implementation is Step 11.
- `ErpWiring(front_door, services)`: frozen dataclass returned by `erp_wiring` instead of a bare `FrontDoor`, Step 10.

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

Files: `migrations/versions/0024_people_invites.py` (new), `tests/integration/test_schema.py`,
`tests/integration/test_kernel_store.py`.

1. Revision `"0024"`, down revision `"0023"`, expand-only (data section of the spec):
   - `ALTER TABLE k_people ADD COLUMN telegram_user_id bigint UNIQUE, ADD COLUMN whatsapp text UNIQUE`;
   - `CREATE SEQUENCE k_person_seq`;
   - `k_invites` with the spec's columns, `areas text[] NOT NULL CHECK (cardinality(areas) > 0 AND areas <@
     ARRAY['ventas','compras','embarques']::text[])`.
   - Downgrade drops `k_invites`, the sequence and the two columns.
2. Add `k_invites` to `EXPECTED_TABLES` in `tests/integration/test_schema.py`.
3. Test cases, appended to `test_kernel_store.py`:
   - inserting `k_invites` with `areas = '{}'` → CHECK violation;
   - with `areas = '{admin}'` → CHECK violation;
   - two `k_people` rows with the same `telegram_user_id` → unique violation;
   - `nextval('k_person_seq')` twice → 1 then 2.

Test: `uv run pytest -q tests/unit/test_migrations_single_head.py tests/integration/test_schema.py
tests/integration/test_kernel_store.py`

## Step 3: Store for database people, invites and covers `[worker]`

Files: `src/invoicebot/kernel/store.py`, `tests/integration/test_kernel_store.py`.

Functions (async, take `conn`, never commit):

- `add_db_person(conn, display_name, *, telegram_user_id=None, whatsapp=None, now) -> DbPerson`: id `p-<nextval>`,
  `source='db'`, active.
- `db_people(conn) -> list[DbPerson]`: active `source='db'` rows, ordered by `profile_id`.
- `person_by_telegram(conn, telegram_user_id) -> str | None`: any row, active or not.
- `whatsapp_taken(conn, number) -> bool`: any row, active or not (the UNIQUE constraint covers both).
- `create_invite(conn, code_hash, invite: Invite, now, expires_at)` (`invite.created_by` is the admin).
- `take_invite(conn, code_hash, now) -> Invite | None`: `UPDATE k_invites SET used_at = %(now)s WHERE code_hash = …
  AND used_at IS NULL AND expires_at > %(now)s RETURNING display_name, areas, created_by`.
- `invite_used_by(conn, code_hash) -> str | None`: the invite's `used_by`.
- `set_invite_user(conn, code_hash, profile_id)`: sets `used_by`.
- `refuse_invite_once(conn, code_hash, now) -> bool`: `UPDATE … SET refused_at = now WHERE code_hash = … AND
  refused_at IS NULL AND (used_at IS NOT NULL OR expires_at <= now) RETURNING 1`; true when a row was updated.
- `own_areas(conn, profile_id) -> frozenset[str]`: rows with `covers_profile_id = ''`.
- `add_cover(conn, cover: Cover, by, now)`: one row per area with `covers_profile_id = covered`; an
  existing row for the same key gets the new `ends_at`.
- `covers_of(conn, holder, now) -> list[Cover]`: active covers held (`ends_at > now`), one per covered person,
  ordered by covered id.
- `end_cover(conn, holder, covered, now)`: sets `ends_at = now` on that pair's active rows.

`granted_areas` is unchanged: it already counts active cover rows.

Test cases:

- `add_db_person` twice → `p-1`, `p-2`, both in `db_people`, config people absent;
- `person_by_telegram` → the id for a stored Telegram id, also after the row is set inactive; None for another;
- `whatsapp_taken` → true for a stored number (also inactive), false for another;
- `take_invite` on a fresh invite → the `Invite`; again → None; after `expires_at` → None;
- `invite_used_by` after `set_invite_user(h, "p-1")` → `"p-1"`;
- `refuse_invite_once` on a used invite → True, then False; on an expired unused one → True; on an open one → False;
  on an unknown hash → False;
- holder `h` owning `compras` and covering `c` for `ventas` and `embarques` until `T`:
  - `own_areas(h)` → `{compras}`;
  - `granted_areas(h, before T)` → `{compras, ventas, embarques}`; at `T` → `{compras}`;
  - `covers_of(h, before T)` → `[Cover(h, c, {ventas, embarques}, T)]`; at `T` → `[]`;
  - `revoke(h, "ventas")` → the cover row stays and `granted_areas` still has `ventas`;
  - `end_cover(h, c, now)` → `covers_of` empty, `granted_areas` `{compras}`, the rows still exist;
  - `add_cover` again with a later `T2` → `covers_of` shows `T2`.

Test: `uv run pytest -q tests/integration/test_kernel_store.py`

## Step 4: People helpers `[worker]`

Files: `src/invoicebot/kernel/people.py` (new), `tests/unit/test_kernel_people.py` (new).

1. `DbSenders` as in the shared shapes. `resolve("telegram", "123")` matches `telegram_user_id` as a string;
   `resolve("whatsapp", n)` matches `whatsapp` exactly; any other channel → None.
2. `normalize_whatsapp(text) -> str | None`: drops spaces, dashes, parentheses and one leading `+`; returns the
   digits when they match `^[1-9][0-9]{7,14}$`, else None.
3. `INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"`, `new_invite_code() -> str` (8 chars, `secrets.choice`),
   `hash_code(code) -> str` (SHA-256 hex of the UTF-8 code),
   `INVITE_PATTERN = re.compile(rf"/start inv-([{INVITE_ALPHABET}]{{8}})")` (E-D012, built from the alphabet so `L`
   stays out), used with `fullmatch`.

Test cases:

- after `load([DbPerson("p-1", "Luis", 123, None)])`, `resolve("telegram", "123")` → `"p-1"`, `resolve("whatsapp",
  "123")` → None;
- `add` of `p-2` with WhatsApp `51987654321` → `resolve("whatsapp", "51987654321")` → `"p-2"`, and
  `whatsapp_numbers["p-2"]` → `"51987654321"` on a view taken before the `add`;
- `load([])` after that → the earlier view is empty (same dict, refilled);
- `remove("p-2")` → `resolve("whatsapp", "51987654321")` → None;
- `is_db("p-1")` → True, `is_db("ana")` → False;
- `normalize_whatsapp("+51 987-654-321")` → `"51987654321"`; `"0987654321"` → None; `"1234567"` → None;
  `"51 98a"` → None;
- `new_invite_code()` → 8 characters, all in the alphabet; `INVITE_PATTERN.fullmatch("/start inv-" + code)` matches;
  `"/start inv-abcdefgh"`, `"/start inv-ABCDEFG"`, `"/start inv-ABCDEFGHJ"` and `"/start inv-ABCDEFGL"` do not;
- `hash_code("ABCDEFGH")` → the SHA-256 hex of that string.

Test: `uv run pytest -q tests/unit/test_kernel_people.py`

## Step 5: Sender check accepts database people `[inline: security-sensitive sender check (P6)]`

Files: `src/invoicebot/channels/profiles.py`, `src/invoicebot/channels/telegram/parse.py`,
`src/invoicebot/config/models.py`, `tests/unit/test_channels_base.py`, `tests/unit/test_telegram_parse.py`.

1. `ProfileIndex` takes an optional `fallback: Callable[[str, str], str | None] | None = None`, also through
   `from_config(cfg, fallback=None)`. `resolve` returns the config match first and asks the fallback only on a miss.
   A fallback id gets `sender_role` `sender`.
2. `ProfileIndex` also takes an optional keyword `invite_pattern: re.Pattern[str] | None = None` (and through
   `from_config`), read by `_parse_message`; `parse_update` is already at the six-argument cap. `channels` cannot
   import `kernel` (kernel already imports channels), so the builder passes `INVITE_PATTERN`. For an unknown
   sender whose whole text, `@bot` stripped as today, fullmatches it, append an `InviteStart` to `invite_starts`
   instead of the digest. Every other unknown message keeps today's path. With no pattern, nothing changes.
3. Config validation refuses a profile id matching `^p-[0-9]+$` (reserved for database people); its test goes in the
   existing config model tests.
4. WhatsApp is unchanged apart from the shared `ProfileIndex`.

Test cases:

- config profile and fallback both claim the same Telegram id → the config profile;
- fallback only → its id, role `sender`;
- no fallback → None, as today;
- unknown sender, `/start inv-ABCDEFGH`, with the pattern → one `InviteStart`, no message, no unknown digest;
- the same without the pattern → one unknown digest;
- unknown sender, `/start inv-abc`, `/start` or `hola` → no `InviteStart`, one unknown digest;
- known sender, `/start inv-ABCDEFGH` → a normal message with that text;
- a config with profile id `p-3` → validation error.

Test: `uv run pytest -q tests/unit/test_channels_base.py tests/unit/test_telegram_parse.py` plus the config model test
file

## Step 6: Channel builders take database senders `[worker]`

Files: `src/invoicebot/wiring/telegram.py`, `src/invoicebot/wiring/whatsapp.py`, `tests/unit/test_wiring_telegram.py`,
`tests/unit/test_wiring_whatsapp.py`.

`wiring` does not import `kernel`; the builders take plain callables.

1. `TelegramBuilder` and `WhatsAppBuilder` take two optional constructor arguments (default None: today's behavior):
   - `sender_fallback: Callable[[str, str], str | None]`: `_webhook_deps` builds
     `ProfileIndex.from_config(cfg, fallback=sender_fallback)`;
   - `extra_addresses: Mapping[str, int]` (Telegram) or `Mapping[str, str]` (WhatsApp), a live view: `_transport`
     passes `make_transport` `ConfigFirst(config_map, extra_addresses)` (`wiring/channels.py`, read-only), so a
     config profile wins and a person added later is seen without a rebuild.
2. `TelegramBuilder` also takes optional `invite_pattern` and passes it to `ProfileIndex.from_config` in
   `_webhook_deps` (Step 5 put it on the index).

Test cases:

- no new arguments → the same index and maps as today;
- `extra_addresses` `{"p-1": 123}` → the transport resolves `p-1` to 123;
- a key in both → the config value;
- an entry added to the returned mapping after the transport was built → resolved;
- `sender_fallback` returning `"p-1"` for Telegram id 7 → the webhook index resolves 7 to `p-1`.

Test: `uv run pytest -q tests/unit/test_wiring_telegram.py tests/unit/test_wiring_whatsapp.py`

## Step 7: The front door keeps database people out of capture `[worker]`

Files: `src/invoicebot/kernel/front_door.py`, `src/invoicebot/kernel/texts_es.py`,
`tests/integration/test_kernel_front_door_run.py`.

1. `FrontDoor` takes optional `db_senders`. When `decide` returns a pass (or pass-and-close) for a message whose
   `profile_id` is a database person, a new path `_answer_db_person(conn, msg)` runs instead of returning False: in one
   transaction, the advisory lock `intake:<profile>`, `store_inbound` (a redelivery stops here), `touch_window`, then
   `queue_message` of `K-005` or `K-006` with `rule_id` = the text id and no area heading, the same way `K-002` is
   sent. It returns True (R-K21).
2. `K-005`'s `{commands}` is `", ".join("/" + name for name, _ in module_entries(registry, areas_for("sender",
   granted_areas(conn, profile, now))))`; empty → `K-006`.
3. `K-005`, `K-006`, `K-007` in the kernel catalog, exactly as the spec writes them.

Test cases:

- database person `p-1` with `ventas`, text "hola" → claimed, one `K-005` row naming `/ventas`;
- `p-1` with no grants → `K-006`;
- `p-1` sends `/ayuda` → claimed, `K-005`;
- `p-1` sends `/start inv-ABCDEFGH` → claimed, `K-005`;
- `p-1` presses an `ad_` button without `admin` → `K-002`, as for anyone;
- a config sender's "hola" → not claimed, as today;
- the same external id twice from `p-1` → one reply.

Test: `uv run pytest -q tests/integration/test_kernel_front_door_run.py tests/unit/test_kernel_texts.py`

## Step 8: Kernel services on the context `[worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/context.py`, `src/invoicebot/kernel/menu.py`,
`tests/unit/test_kernel_context.py` (new).

1. `MenuSlot` (`refresher: MenuRefresher | None = None`) and the `MenuRefresher` protocol in `kernel/menu.py`.
2. `KernelServices` in `kernel/context.py` (shared shapes).
3. `ModuleContext` (protocol, `registry.py`) and `KernelContext` gain the shared-shape members. `KernelContext` takes
   `services` and keeps two per-message lists: ids to refresh and people added.
   - `notify` queues the text with the module's area heading through `queue_message`, `rule_id` = the text id, to
     `profile_id` on `services.recipient_channel(profile_id)`.
   - `refresh_menu` appends the id. `person_added` calls `services.db_senders.add(person)` at once, so an outbox row
     to the new person can be delivered as soon as it commits, and remembers it.
   - `timezone` and `address_taken` delegate to `services`.

Test cases, with a fake connection that records `queue_message` calls:

- `recipient_channel` built from a config where `ana` prefers `whatsapp` → `notify("ana", …)` row on `whatsapp`, text
  starting with the heading;
- a profile with no `preferred_channel` and only a Telegram id → `telegram`;
- a database person with only WhatsApp → `whatsapp`;
- `person_added(p)` → `services.db_senders.resolve` finds `p` at once;
- `address_taken("whatsapp", <ana's number>)` → True; an unused number → False.

Test: `uv run pytest -q tests/unit/test_kernel_context.py`

## Step 9: The front door applies the context's after-commit work `[worker]`

Files: `src/invoicebot/kernel/front_door.py`, `tests/integration/test_kernel_front_door_run.py`.

1. `FrontDoor` takes `services: KernelServices` instead of Step 7's `db_senders`, and reads `services.db_senders`.
2. After the transaction commits, it calls `services.menu_slot.refresher(ids)` when a refresher is set and the list is
   not empty. An error is logged with module and step and swallowed (R-K24).
3. When the handler raises (savepoint rollback, R-K14), every `person_added` is undone with `db_senders.remove`, and
   nothing is refreshed.

Test cases, with a fake module whose handler calls these:

- `refresh_menu("ana")` → the refresher called once with `["ana"]`, after commit;
- no refresher in the slot → nothing, no error;
- the handler raises after `refresh_menu` and `person_added(p)` → no refresher call, `p` no longer resolves, `K-001`;
- the refresher raises → the claimed message's work stays committed.

Test: `uv run pytest -q tests/integration/test_kernel_front_door_run.py`

## Step 10: `erp_wiring` builds the services `[inline: wiring across app, kernel and channels]`

Files: `src/invoicebot/kernel/wiring.py`, `src/invoicebot/app.py`, `tests/integration/test_kernel_wiring.py`,
`tests/unit/test_deploy_files.py`, and every test that awaits `erp_wiring` (E1a Steps 18 and 19:
`tests/integration/test_erp_admin_channels.py`, `tests/integration/test_erp_front_door_webhook.py`).

1. `erp_wiring` returns `ErpWiring(front_door, services) | None`. It loads `db_people` into one `DbSenders`, builds
   `recipient_channel` and `address_taken` with `recipient_channel_for` / `address_taken_for` (`kernel/context.py`,
   Step 8) from `cfg` and the `DbSenders`, and an empty `MenuSlot`.
2. `app.py` passes `services.db_senders.resolve` as `sender_fallback`, `services.db_senders.telegram_ids` /
   `whatsapp_numbers` as `extra_addresses` and `INVITE_PATTERN` as `invite_pattern` to the channel builders, and the front door to
   `_intake_deps` as today. With ERP off, the builders get None and nothing changes.
3. A test in `test_deploy_files.py` pins `--workers 1` in `deploy/Dockerfile`, naming E-D009 in its message.
4. Update the callers that expected a bare `FrontDoor`.

Test cases:

- ERP on with `p-1` stored → `services.db_senders.resolve("telegram", <p-1's id>)` → `p-1`;
- ERP off → None;
- the Dockerfile has `--workers 1`.

Test: `uv run pytest -q tests/integration/test_kernel_wiring.py tests/unit/test_deploy_files.py
tests/integration/test_erp_admin_channels.py tests/integration/test_erp_front_door_webhook.py`

## Step 11: Menú republish for one person `[worker]`

Files: `src/invoicebot/kernel/menu.py`, `tests/integration/test_kernel_menu.py`.

`TelegramMenuRefresher(pool, registry, roles, services, telegram_ids: Mapping[str, int], base_entries, publish)`
implements `MenuRefresher`:

- `base_entries(profile_id) -> list[tuple[str, str]]`: capture's `menu_entries(is_admin)` for a config profile, `[]`
  for a database person. Injected, so the kernel does not import `pipeline`.
- `publish(chat_id, entries)`: the Telegram `set_commands` call, injected so the kernel does not import the client.
- For each id with a Telegram id (`telegram_ids` for config people, `services.db_senders` for database people), it
  computes `base + module_entries(registry, areas)` in a fresh read-only transaction and publishes it. A person
  without a Telegram id is skipped.

Test cases, with a fake `publish`:

- sender `s` granted `ventas` → one call `(s's id, user entries + [("ventas", …)])`;
- database person `p-1` with `compras` → `[("compras", …)]` only;
- a person with no Telegram id → no call;
- `publish` raising for one id → the next id is still published.

Test: `uv run pytest -q tests/integration/test_kernel_menu.py`

## Step 12: Invite redemption `[worker:high: reasoning: redelivery and double-tap races across the row lock, the in-memory senders and the outbox]`

Files: `src/invoicebot/kernel/invites.py` (new), `tests/integration/test_kernel_invites.py` (new).

`async redeem(conn, start: InviteStart, *, services, registry) -> Redeemed | Refused | None`, inside the caller's
transaction:

1. `services.address_taken("telegram", str(start.telegram_user_id))` or `person_by_telegram` → None. The database is
   checked, not only the snapshot.
2. `take_invite(hash_code(start.code), start.received_at)`. On success:
   - `add_db_person` with the Telegram id; `services.db_senders.add` at once;
   - `grant` each area with `granted_by` = the invite's creator; `set_invite_user`;
   - `store_inbound` of the `/start` as the new person's inbound row with `start.external_id`, so a Telegram
     redelivery after success is deduplicated by the front door;
   - one audit row: actor = the new id, module `admin`, action `invite_used`, subject the new id, detail `{"areas":
     […]}`;
   - `K-007` to the new person, with `{commands}` as in Step 7, and `AD-017` to the creator on
     `services.recipient_channel(creator)`, both through `queue_message`;
   - return `Redeemed(person)`.
3. Otherwise, when `invite_used_by` names a person whose Telegram id is this sender → None (a double tap or a
   redelivery during the first redeem).
4. Otherwise `refuse_invite_once` → `Refused` when it returns True, else None.

The caller removes the person from `db_senders` when the transaction rolls back.

Test cases:

- fresh invite → person `p-1` with the Telegram id and the invite's areas, one audit row, one `K-007` row to `p-1` and
  one `AD-017` row to the creator, the `/start` stored as `p-1`'s inbound, `Redeemed`;
- the same `InviteStart` again (redelivery) → None, no `K-003`, no new rows;
- the same code from another Telegram id → `Refused`; a third time → None;
- two concurrent redeems of one code by the same id, each in its own connection → one `Redeemed`, one None, no
  `K-003`;
- an expired code → `Refused`, then None;
- an unknown code → None, nothing written;
- a Telegram id that is a config profile → None, the invite still open;
- a Telegram id of an inactive database person → None.

Test: `uv run pytest -q tests/integration/test_kernel_invites.py`

## Step 13: Telegram wiring for invites and the Menú `[inline: the P6 exception and late-bound wiring]`

Files: `src/invoicebot/api/telegram_webhook.py`, `src/invoicebot/wiring/telegram.py`, `src/invoicebot/app.py`,
`tests/integration/test_telegram_webhook.py`.

1. `TelegramWebhookDeps` gains optional `on_invite_start: Callable[[InviteStart],
   Awaitable[Redeemed | Refused | None]]`. The route parses (the index carries the pattern), persists the messages as today, and
   only when intake succeeded runs `on_invite_start` for each start. A database error maps to 503, as intake does.
2. On `Refused`, it sends `K-003` with the client straight to that Telegram id (E-D011), under the same deadline
   pattern as `_answer_callback_query`, logging and swallowing `TelegramError` and `TimeoutError`.
3. `TelegramBuilder` takes an optional ERP hook from `app.py`. With it, the builder builds `TelegramMenuRefresher`
   with its client and sets it in `services.menu_slot`, and builds `on_invite_start`: a pool transaction around
   `redeem`, then the refresher for the new person on `Redeemed`; on rollback, `db_senders.remove`.
4. Logs: sender digest and outcome only.

Test cases:

- an update with a valid start → 200, `p-1` exists, one `K-007` outbox row, the refresher called with `["p-1"]`;
- a refused start → 200, one `sendMessage` with `K-003` to that id;
- `sendMessage` raising `TelegramError` → still 200;
- the database down → 503;
- ERP off → the start is dropped like an unknown sender, 200;
- no log record contains the code.

Test: `uv run pytest -q tests/integration/test_telegram_webhook.py`

## Step 14: Admin "Personas" with "Invitar" `[inline: user-facing copy]`

Files: `src/invoicebot/modules/admin/handler.py`, `src/invoicebot/modules/admin/texts_es.py`,
`src/invoicebot/kernel/config.py`.

1. `ErpConfig` gains optional `telegram_bot_username` (`^[A-Za-z0-9_]{5,32}$`).
2. "Personas" → `AD-002` as today, with buttons "Invitar" and "Salir".
3. "Invitar" → `AD-008` (focus step `inv_name`); the typed name (1 to 40 characters, trimmed) → `AD-009` with one
   toggle row per business area and "Listo"; "Listo" with none chosen → `AD-010` and the same rows.
4. → `AD-011` with "Telegram" (only when `telegram_bot_username` is set) and "WhatsApp".
5. "Telegram" → `create_invite` (expires 24 h after `ctx.now`), `AD-012` with
   `https://t.me/<bot>?start=inv-<code>`, audit `invite_created` (detail: areas and channel, never the code), close
   focus.
6. "WhatsApp" → `AD-013`; the reply goes through `normalize_whatsapp`: None → `AD-014`; `ctx.address_taken` →
   `AD-015`; else `add_db_person`, grants, `ctx.person_added`, audit `person_added`, `AD-016`, close focus.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py tests/unit/test_kernel_config.py`

## Step 15: Admin "Permisos" with covers `[inline: user-facing copy]`

Files: `src/invoicebot/modules/admin/handler.py`, `src/invoicebot/modules/admin/texts_es.py`.

1. "Permisos" → `AD-018` with "Ver permisos", "Dejar a cargo", "Salir". "Ver permisos" → E1a's `AD-003` flow.
2. "Dejar a cargo" → `AD-019`, the active people as rows (9 plus "Más"). The covered areas are
   `areas_for(role, own_areas(person)) - {"admin"}`: the owner's work covers Ventas, Compras and Embarques, and covers
   never chain (a cover held is not passed on). Empty → `AD-024`.
3. → `AD-020`, the active people except the chosen one, the owner and admins.
4. → `AD-021`. The typed date is `dd/mm` or `dd/mm/aaaa`; without a year, the next such date on or after today in
   `ctx.timezone`. Today or later and at most 183 days ahead, else `AD-022`.
5. → `AD-023` with "Confirmar" and "Cambiar"; "Cambiar" goes back to step 2.
6. "Confirmar" → `add_cover` ending at 00:00 in `ctx.timezone` the day after the date (E-D013); audit
   `cover_started` (detail: covered, areas, date); `AD-025` to the admin, `AD-026` to the holder, `AD-027` to the
   covered person unless they are the acting admin; `refresh_menu(holder)`; close focus.
7. `AD-004` takes `{covers}`: one line per `covers_of(person)`. Its `{areas}` are `own_areas`, so "Dar" and "Quitar"
   act only on own grants (R-K23). Grants and removals call `refresh_menu(person)`.
8. When the person holds a cover, the rows add "Terminar encargo"; with several covers, a second list picks which.
   Ending → `end_cover`, audit `cover_ended`, `AD-028` to the admin, `AD-029` to the holder, `refresh_menu(holder)`.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py`

## Step 16: The CLI menu includes database people `[worker]`

Files: `src/invoicebot/cli.py`, `src/invoicebot/channels/telegram/setup.py`, `tests/unit/test_telegram_setup.py`.

1. `publish_menus` takes optional `extra_people: Mapping[str, int]` (database profile id to Telegram id). Each gets a
   chat menu of only its `extra` entries, when it has some.
2. `_telegram_commands` loads `db_people` with the pool it opens for `menu_extras`, adds each database person to the
   `roles` map with role `sender` (otherwise `menu_extras` leaves them out), and passes those with a Telegram id as
   `extra_people`.

Test cases:

- no `extra_people` → the same calls as the existing tests;
- `p-1` with Telegram id 7 and `extra` `[("ventas", …)]` → a chat menu for 7 of exactly that entry;
- `p-1` with no `extra` entries → no chat menu.

Test: `uv run pytest -q tests/unit/test_telegram_setup.py`

## Step 17: Invite flows on both channels `[worker]`

Files: `tests/integration/test_erp_invites_channels.py` (new).

Uses the payload helpers of `tests/integration/test_conversation_channels.py` and the admin module enabled, with
`telegram_bot_username: EjemploBot`. Admin cases run on Telegram and WhatsApp admin payloads:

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

People: owner `o`, Ana (`ventas`), Luis (`compras`), a fake module `ventas`. Owner timezone `America/Lima`. Payload
times are UTC and set the clock (E-D007); the flow runs at 2026-12-01T15:00Z. Cases, on both channels:

- `/admin` → "Permisos" → "Dejar a cargo" → Ana → Luis → "15/12" → `AD-023` naming Ventas → "Confirmar" → `AD-025` to
  the admin, `AD-026` to Luis, `AD-027` to Ana, one `cover_started` audit row;
- Luis sends `/ventas` at 2026-12-16T04:59Z → claimed by the fake module; at 2026-12-16T05:00Z → `K-002`;
- the date "30/11" → `AD-022`; "40/12" → `AD-022`;
- Ana with no areas → `AD-024`;
- the owner's own work → Luis → `AD-023` naming Ventas, Compras y Embarques;
- "Ver permisos" → Luis → `AD-004` with "A cargo de Ana hasta el 15/12." and a "Terminar encargo" row; tapping it →
  `AD-028`, `AD-029` to Luis, and Luis's `/ventas` → `K-002`;
- "Quitar Compras" on Luis during the cover → his `ventas` cover stays;
- a WhatsApp-only database holder who never wrote to the bot → the `AD-026` row ends failed (no template outside the
  24-hour window, R-K25) and the cover is still active.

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

ERP section: setting `telegram_bot_username`; inviting by Telegram link or WhatsApp number (the admin tells a WhatsApp
person to write first, E-D010); leaving someone in charge and ending it early; that a cover's Menú entry stays until
the next publish (R-K24) and `invoicebot telegram commands` republishes every Menú. The roadmap is the coordinator's.

Test: `uv run pytest -q tests/unit/test_docs.py`
