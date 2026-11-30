# Plan: ERP phase E1a · erp-mvp0-seam

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp0/spec.md` (requirements R-K1–R-K18, decisions E-D001–E-D008).

Lane setup:

- Worktree `~/WorkspaceMaku/Development/invoice-bot-wt/mvp0`, branch `erp/mvp0`.
- In that shell: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_mvp0_test`.
- Never touch the live bot, its database, its token or a deploy script.

This phase lets the bot host ERP areas next to capture and gives the admin `/admin` with "Personas" and "Permisos".
Capture behaves exactly as before (R-K1). Every module stays off unless `config/erp.yaml` enables it.

The capture session is changing these files on `feat/t3-fixes`. Read them, never edit them:

- `pipeline/{commands,fetch,intake,questions,route,teach}.py`
- `queue/outbox.py`
- `rules/*`
- `specs/05-open-questions.md`, `specs/06-business-rules.md`

Shapes several steps share. They are defined in the step named, and later steps use them as written here:

- `Module(name, area, title, commands, button_prefix, handle, catalog)`: frozen dataclass, defined in Step 5.
  `commands` is a tuple of `MenuEntry(name, description)`, and names have no slash.
- `ModuleContext`: defined in Step 5 and built by the kernel in Step 10. Fields:
  - `conn`
  - `person` (profile id)
  - `role` (`SenderRole`)
  - `areas`
  - `now` (= `msg.received_at`, E-D007)
  - `focus` (`Focus | None`)
  - `async reply(text_id, *, buttons=(), **values)`: queues the catalog text with its area heading and `rule_id=text_id`.
  - `async set_focus(step, state)`
  - `async close_focus()`
  - `async audit(action, subject, detail)`
- `FrontDoor(registry, focus_timeout, texts)` (texts = `merge(registry.catalogs())`; the role comes from
  `msg.sender_role`, and the registry keeps `bot_commands`): built by `_erp_wiring` (Step 13). Its call is
  `await front_door(conn, msg) -> bool`, True when claimed.

## Step 1: Constitution amendment, packages and architecture nodes `[inline: spec wording]`

Files: `specs/00-constitution.md`, `docs/architecture.md`, `src/invoicebot/kernel/__init__.py` (new),
`src/invoicebot/modules/__init__.py` (new).

1. Constitution (E-D004, E1a part):
   - The scope line adds "and the ERP areas hosted beside it (`specs/erp/`)".
   - P9 adds "Each ERP module keeps its own catalog with its own id prefix (`K-`, `AD-`, …); `BR-` stays capture's."
   - P6 is not changed in this phase.
2. Package docstrings:
   - kernel: "Shared services ERP modules build on: registry, texts, people, grants, audit, chat focus
     (specs/erp/mvp0)."
   - modules: "ERP areas; each is a package with one public `api.py` (R-K2)."
3. `docs/architecture.md` flowchart: add nodes `kernel` and `modules`, and the edges `api --> kernel`,
   `modules --> kernel` and `app --> modules`.

Test: `uv run pytest -q tests/unit/test_docs.py`

## Step 2: Import contracts for kernel and modules `[worker]`

Files: `.importlinter`.

Exact edits:

1. `zero-consumer`: add `invoicebot.kernel` and `invoicebot.modules` to `source_modules`.
2. `leaf-packages`: add `invoicebot.kernel` and `invoicebot.modules` to `forbidden_modules`.
3. `heavy-in-helper-only` and `browser-in-helper-only`: add `invoicebot.kernel` and `invoicebot.modules` to
   `source_modules`.
4. `only-app-builds-channels`: add `invoicebot.kernel` and `invoicebot.modules` to `source_modules`, kept in
   alphabetical order.
5. New contract `kernel-imports-no-module`: `type = forbidden`, `source_modules = invoicebot.kernel`,
   `forbidden_modules = invoicebot.modules`.
6. New contract `only-composition-imports-modules`. Its name is "Only app and cli import ERP modules (R-K3)" and
   `type = forbidden`. `source_modules` is every module listed in `only-app-builds-channels` except
   `invoicebot.cli` and `invoicebot.modules`, plus `invoicebot.wiring`. `forbidden_modules = invoicebot.modules`.

Test: `uv run lint-imports`

## Step 3: One migration head `[worker]`

Files: `tests/unit/test_migrations_single_head.py` (new).

The test uses Alembic itself: `Config("alembic.ini")`, then `ScriptDirectory.from_config(cfg).get_heads()`.

Test cases:

- docstring `R-K4`: the repo's migrations have exactly one head, and the failure message lists the heads;
- a temporary script directory holding two revisions that both point to `None` → `get_heads()` returns 2 (proves
  the check can fail).

Test: `uv run pytest -q tests/unit/test_migrations_single_head.py`

## Step 4: Per-module text catalogs `[worker]`

Files: `src/invoicebot/kernel/texts.py` (new), `src/invoicebot/kernel/texts_es.py` (new),
`tests/unit/test_kernel_texts.py` (new).

1. `texts.py`:
   - frozen dataclass `Catalog(prefix: str, entries: Mapping[str, str])`;
   - `Catalog.text(text_id, **values) -> str`, formatted with `str.format`;
   - `merge(catalogs: Iterable[Catalog]) -> dict[str, str]`, which raises `ValueError` on a duplicate id, on an id
     that does not start with its catalog's prefix, or on the prefix `BR-`;
   - `spec_rows(path: Path, prefix: str) -> dict[str, str]`, which reads the markdown table rows starting with
     `| <prefix>` from a spec file (id → text, both stripped).
2. `texts_es.py`: `KERNEL = Catalog("K-", {...})` with K-001–K-004 worded exactly as in `specs/erp/mvp0/spec.md` §4.

Test cases:

- `KERNEL.text("K-002", area="Ventas")` → `No tienes acceso a Ventas.`;
- merging two catalogs with distinct ids → every id is present;
- the same id in two catalogs → `ValueError` naming the id;
- an entry `AD-001` inside a `K-` catalog → `ValueError`;
- a catalog with prefix `BR-` → `ValueError`;
- `spec_rows(Path("specs/erp/mvp0/spec.md"), "K-") == dict(KERNEL.entries)`.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py`

## Step 5: The module registry `[worker]`

Files: `src/invoicebot/kernel/registry.py` (new), `tests/unit/test_kernel_registry.py` (new).

1. `AREAS = ("admin", "ventas", "compras", "embarques")` and `AREA_TITLES` (`Admin`, `Ventas`, `Compras`,
   `Embarques`).
2. Frozen dataclasses:
   - `MenuEntry(name: str, description: str)`;
   - `Focus(module: str, step: str, state: dict[str, Any], last_activity_at: datetime)`;
   - `Module(name: str, area: str, title: str, commands: tuple[MenuEntry, ...], button_prefix: str, handle: Handler,
catalog: Catalog)`.

   `Handler` is a `Protocol`: `async __call__(ctx: ModuleContext, msg: InboundMessage) -> None`. `ModuleContext` is a
   `Protocol` with the members listed at the top of this plan.

3. `Registry.build(modules, bot_commands: frozenset[str]) -> Registry` validates the modules and indexes them by name,
   command and prefix:
   - `by_command(text) -> Module | None`: takes the first word, lower-cases it, strips a leading `/` and an
     `@suffix`, and looks it up;
   - `by_button(button_id) -> Module | None`: the module whose prefix starts the id;
   - `by_name(name) -> Module`;
   - `modules` (a tuple, in build order);
   - `catalogs()` (the kernel catalog plus each module's).
4. Validation, E-D008: a prefix must fully match `[a-z]{2,10}_`; `k_` is reserved; no prefix starts another; names
   are unique; areas must be in `AREAS`; command names are unique and absent from `bot_commands`.

Test cases. Each invalid case raises `ValueError` whose message names the culprit:

- two modules named `admin` → error;
- area `finanzas` → error;
- each of the prefixes `` (empty), `/x_`, `1x_`, `p`, `t1`, `x_` (one letter), `k_` → error;
- prefixes `ad_` and `ad_x_` → error;
- command `admin` in two modules → error;
- command `pendientes` when `bot_commands` contains `pendientes` → error;
- a valid registry:
  - `by_command("/Admin@EjemploBot extra")` → the admin module;
  - `by_button("ad_people")` → admin;
  - `by_button("12:confirm")` → `None`;
  - `by_button("p12")` → `None`;
  - `by_command("hola")` → `None`.

Test: `uv run pytest -q tests/unit/test_kernel_registry.py`

## Step 6: Migration 0023, kernel tables `[worker]`

Files: `migrations/versions/0023_kernel.py` (new), `tests/integration/test_schema.py`.

1. Revision `0023`, down revision `0022`, written in the same style as `0022_files_indexes.py` (annotated
   `revision: str`, plain `op.execute`).
   - `upgrade()` runs `CREATE TABLE IF NOT EXISTS` for `k_people`, `k_grants`, `k_audit` and `k_focus`, exactly as
     in spec §3. `k_grants.covers_profile_id` is `text NOT NULL DEFAULT ''`, and `k_grants.area` has a CHECK limiting
     it to the four areas.
   - Indexes, with `IF NOT EXISTS`: `k_audit (at)` and `k_audit (actor_profile_id, at)`.
   - `downgrade()` runs `DROP TABLE IF EXISTS` on the four tables.
2. `test_schema.py`: add the four tables to `EXPECTED_TABLES`.

Test: `uv run pytest -q tests/integration/test_schema.py tests/unit/test_migrations_single_head.py`

## Step 7: Kernel stores `[worker]`

Files: `src/invoicebot/kernel/store.py` (new), `tests/integration/test_kernel_store.py` (new).

Repo store pattern: plain SQL on the caller's `AsyncConnection[Any]`, never committing, with time passed in.

Functions:

- `sync_config_people(conn, people: Mapping[str, str], now)` (profile id → display name);
- `list_people(conn) -> list[Person]` (active only, ordered by name; `Person(profile_id, display_name)`);
- `grant(conn, profile_id, area, by, now)` (an upsert on the primary key with `covers_profile_id = ''`);
- `revoke(conn, profile_id, area)` (own grant only);
- `granted_areas(conn, profile_id, now) -> frozenset[str]` (skips rows whose `ends_at` is not null and is at or
  before `now`);
- `audit(conn, now, entry: AuditEntry)`, where `AuditEntry(actor, module, action, subject, detail: dict)` is a frozen
  dataclass (keeps the function under the 6-argument lint cap);
- `get_focus(conn, profile_id) -> Focus | None`;
- `set_focus(conn, profile_id, module, step, state, now)`;
- `close_focus(conn, profile_id)`.

Test cases:

- syncing `{"a": "Ana", "b": "Beto"}` → two active rows; syncing `{"a": "Ana"}` → `b` is inactive and still there;
  syncing both again → `b` is active;
- granting `ventas` twice → one row; revoking → no row; revoking when there is no grant → no error;
- a row inserted by hand with `ends_at` one day before `now` → not in `granted_areas`;
- an audit row round-trips `detail={"area": "ventas"}`;
- `set_focus` twice → one row, holding the second step; `close_focus` → `get_focus` is `None`.

Test: `uv run pytest -q tests/integration/test_kernel_store.py`

## Step 8: Who has which area `[worker]`

Files: `src/invoicebot/kernel/access.py` (new), `tests/unit/test_kernel_access.py` (new).

`role` is capture's `SenderRole` (`"owner" | "admin" | "sender"`, `channels/base.py`), the value
`channels.profiles.sender_role()` returns.

Functions:

- `areas_for(role, granted: frozenset[str]) -> frozenset[str]`: `owner` and `admin` get every area in `AREAS`;
  `sender` gets `granted`;
- `may_revoke(target_role, area) -> bool`: false only when `area == "admin"` and the target is `owner` or `admin`.

Test cases:

- `owner` with no grants → all four areas; `admin` with no grants → all four;
- `sender` with `{"ventas"}` → `{"ventas"}`; `sender` with no grants → empty;
- `may_revoke("owner", "admin")` → False; `may_revoke("admin", "admin")` → False;
- `may_revoke("admin", "ventas")` → True; `may_revoke("sender", "admin")` → True.

Test: `uv run pytest -q tests/unit/test_kernel_access.py`

## Step 9: The claim decision `[worker]`

Files: `src/invoicebot/kernel/front_door.py` (new), `tests/unit/test_kernel_front_door.py` (new).

A pure function, `decide(msg: InboundMessage, registry, focus: Focus | None, timeout: timedelta, bot_commands:
frozenset[str]) -> Decision`, with "now" taken as `msg.received_at`. `Decision` is one of:

- `Pass()`;
- `PassAndCloseFocus()`;
- `Claim(module: Module, reason: Literal["command", "button", "focus"])`.

Rules, applied in this order (R-K6, R-K8):

1. A button press: `Claim(module, "button")` when `registry.by_button` finds a module, else `Pass()`. A focus never
   claims a press.
2. The first word of the text is a module command → `Claim(module, "command")`.
3. The first word is a bot command (in `bot_commands`, with the same `/`, `@suffix` and lower-case rules) →
   `PassAndCloseFocus()` if a focus is open, else `Pass()`.
4. A focus is open and `msg.received_at - focus.last_activity_at <= timeout`:
   - the message has attachments → `PassAndCloseFocus()` (E1a: no step asks for a file);
   - otherwise → `Claim(module, "focus")`.
5. Anything else → `Pass()`.

Test cases (timeout 120 minutes, admin module with prefix `ad_` and command `admin`):

- `/admin`, no focus → `Claim(admin, "command")`;
- button `ad_people` → `Claim(admin, "button")`;
- button `12:confirm` with focus open → `Pass`;
- photo, no focus → `Pass`;
- text `hola`, focus 10 minutes old → `Claim(admin, "focus")`;
- text `hola`, focus 121 minutes old → `Pass`;
- photo, focus open → `PassAndCloseFocus`;
- `/pendientes` with focus open → `PassAndCloseFocus`;
- `/pendientes` without focus → `Pass`;
- `/ventas` (no module registers it) → `Pass`.

Test: `uv run pytest -q tests/unit/test_kernel_front_door.py`

## Step 10: Running a claimed message `[inline: the lock, deduplication, savepoint and focus semantics of R-K7, R-K8, R-K12, R-K14]`

Files: `src/invoicebot/kernel/front_door.py`, `src/invoicebot/kernel/context.py` (new),
`tests/integration/test_kernel_front_door_run.py` (new).

1. `FrontDoor.__call__(conn, msg) -> bool`:
   - Read the focus inside `async with conn.transaction():`, then decide (E-D001).
   - `Pass` → return False. `PassAndCloseFocus` → close the focus in its own transaction, then return False.
   - On a claim, run one transaction:
     1. take `pg_advisory_xact_lock(hashtext(LOCK_PREFIX + profile))`, with `LOCK_PREFIX` imported from
        `pipeline.intake`;
     2. `store_inbound`; a duplicate returns True and does nothing else;
     3. `touch_window`;
     4. check the area: if the person lacks it, queue `K-002` and stop (R-K12);
     5. a command from another module than the focused one replaces the focus (R-K8);
     6. run the handler inside a savepoint. If it raises, the savepoint rolls back, `K-001` is queued, and the error
        is logged with `module` and `step` (R-K14);
     7. touch the focus's `last_activity_at`.
2. `context.py`: the concrete `ModuleContext`. `reply` builds the text from the merged catalogs, prefixes the area
   heading (R-K10) and calls `pipeline.outgoing.queue_message(conn, Addressee(msg.channel, person), text,
rule_id=text_id, buttons=…)`.

Test cases. Each uses a fake module whose handler is a list-recording callable:

- the same external id claimed twice → the handler ran once;
- a `sender` without the area → `K-002`, handler not called;
- a handler that raises → `K-001` queued, the inbound row stored, no handler write kept, and a log record with the
  module and step (`caplog`);
- a reply → outbox payload `rule_id` is the text id, and the text starts with `Admin`;
- focus on module A, then module B's command → the focus belongs to B;
- the pass path leaves `conn.info.transaction_status` idle.

Test: `uv run pytest -q tests/integration/test_kernel_front_door_run.py`

## Step 11: The seam in `persist` `[inline: the one edit to capture's intake route]`

Files: `src/invoicebot/api/intake_route.py`, `tests/integration/test_intake_route.py`.

1. Add `IntakeDeps.front_door: Callable[[AsyncConnection[Any], InboundMessage], Awaitable[bool]] | None = None`
   (E-D001).
2. In `persist`, inside the per-message loop and before `handle_inbound`: when `front_door` is set and returns True,
   go on to the next message.

Test cases:

- no front door → the existing tests run unchanged and pass;
- a front door that claims → `handle_inbound` is not called for that message;
- a front door that passes → `handle_inbound` is called once.

Test: `uv run pytest -q tests/integration/test_intake_route.py`

## Step 12: Module config file `[worker]`

Files: `src/invoicebot/kernel/config.py` (new), `config/erp.example.yaml` (new), `scripts/check_erp_config.py` (new),
`tests/unit/test_kernel_config.py` (new).

1. `ErpConfig` is a pydantic model with `extra="forbid"` and `frozen=True`. Fields:
   - `enabled: tuple[str, ...] = ()`;
   - `focus_timeout_minutes: int = Field(120, ge=1, le=1440)`;
   - `modules: dict[str, dict[str, Any]] = {}`.
2. `load_erp_config(config_dir: Path) -> ErpConfig`: a missing `erp.yaml` gives the defaults. Read it with
   `yaml.safe_load`; a validation error propagates.
3. The example file enables `admin`.
4. The script takes a path (default `config/erp.example.yaml`). It prints `ok` and exits 0, or prints the pydantic
   message and exits 1.

Test cases:

- missing file → `enabled == ()` and timeout 120;
- the example → `("admin",)`;
- `focus_timeout_minutes: 0` → `ValidationError`;
- an unknown key → `ValidationError`;
- the script on the example → exit 0;
- the script on a file with `focus_timeout_minutes: -5` → exit 1.

Test: `uv run pytest -q tests/unit/test_kernel_config.py`

## Step 13: `app.py` builds the enabled modules `[inline: composition root and the R-K17 failure mode]`

Files: `src/invoicebot/app.py`, `src/invoicebot/kernel/wiring.py` (new), `src/invoicebot/modules/__init__.py`,
`tests/integration/test_kernel_wiring.py` (new).

1. `modules/__init__.py`: `AVAILABLE: Mapping[str, Callable[[ErpConfig, Roles], Module]]` (`Roles` in `kernel/access.py`: the owner
   and config admins, so a module can tell anyone's role), left empty here; Step 14 fills
   it.
2. `kernel/wiring.py`: `async def erp_wiring(pool, config_dir, cfg, available) -> FrontDoor | None`.
   - It loads `ErpConfig`. An invalid file, or an unknown module name, logs an error and returns `None` (R-K17).
   - With nothing enabled it returns `None` and touches no database.
   - Otherwise it builds the `Registry`, taking `bot_commands` from the keys of `pipeline.commands.COMMANDS`, and
     calls `merge(registry.catalogs())`.
   - It mirrors the config profiles into `k_people` (profile id → `profile.name`) and returns the `FrontDoor`.
3. `app.py`: call `erp_wiring` in `_runtime` and pass its result to `_intake_deps`, which forwards it into
   `IntakeDeps.front_door`.

Test cases:

- no `erp.yaml` → `None`, and `k_people` is empty;
- `enabled: [nope]` → `None`, with an error log naming `nope`;
- an invalid YAML value → `None`, with an error log;
- `enabled: [demo]`, using a fake module in `available` → a `FrontDoor`, and `k_people` holds the config profiles.

Test: `uv run pytest -q tests/integration/test_kernel_wiring.py tests/unit/test_app_console.py`

## Step 14: The admin module, "Personas" `[inline: user-facing copy]`

Files: `src/invoicebot/modules/admin/{__init__,api,texts_es,handler}.py` (new), `src/invoicebot/modules/__init__.py`.

1. The module: `admin`, area `admin`, title `Admin`, command `admin` ("Personas y permisos"), prefix `ad_`, and
   catalog `AD-` with AD-001–AD-007 as in spec §4. Register it in `AVAILABLE`.
2. `/admin` → AD-001 with the buttons "Personas", "Permisos" and "Salir".
3. "Personas" → AD-002, one line per active person: the name and the areas (`areas_for` on their role and grants),
   or "sin áreas".
4. "Salir" → `K-004` and the focus is closed.
5. Extend `tests/unit/test_kernel_texts.py` with `spec_rows(..., "AD-") == dict(ADMIN_CATALOG.entries)`.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py`

## Step 15: The admin module, "Permisos" `[inline: user-facing copy]`

Files: `src/invoicebot/modules/admin/handler.py`, `src/invoicebot/modules/admin/texts_es.py`.

1. "Permisos" → AD-003, with people as list rows: at most 9, plus "Más" when there are more (R-K16, R-K18).
2. Picking a person → AD-004, with one row per area: "Dar <área>" for an area they lack, "Quitar <área>" for one
   they hold.
3. A change → AD-005 or AD-006, plus one audit row: `action` is `grant` or `revoke`, `subject` the profile id,
   `detail` `{"area": …}`.
4. Removing `admin` from someone `may_revoke` refuses → AD-007, and nothing changes.
5. The focus holds the selected person and the page.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py`

## Step 16: Module entries for the Menú `[worker]`

Files: `src/invoicebot/kernel/menu.py` (new), `tests/integration/test_kernel_menu.py` (new).

Functions:

- `module_entries(registry, areas: frozenset[str]) -> list[tuple[str, str]]`: the `(name, description)` of every
  command whose module's area is in `areas`, in registry order;
- `async def menu_extras(conn, registry, roles: Mapping[str, SenderRole], now) -> dict[str, list[tuple[str, str]]]`:
  for each profile id, `module_entries(registry, areas_for(role, granted_areas(conn, profile_id, now)))`. Profiles
  with no entries are left out.

Test cases, using a registry with a fake module in area `ventas` (command `ventas`) and the admin module:

- `module_entries(registry, {"admin"})` → `[("admin", "Personas y permisos")]`;
- `module_entries(registry, frozenset())` → `[]`;
- `menu_extras` with owner `o` and sender `s`, where `s` was granted `ventas` → `o` has both entries and `s` only
  `ventas`;
- a sender with no grants is absent.

Test: `uv run pytest -q tests/integration/test_kernel_menu.py`

## Step 17: The CLI publishes module entries `[worker]`

Files: `src/invoicebot/channels/telegram/setup.py`, `src/invoicebot/cli.py`, `tests/unit/test_telegram_setup.py`.

1. `publish_menus(client, profiles, user_entries, admin_entries, extra: Mapping[str, Sequence[tuple[str, str]]] =
{})` (use `MappingProxyType({})` or `None` to avoid a mutable default). A profile with a `telegram_user_id`
   gets a chat menu when it is an admin or has `extra` entries. Its entries are, in order, its base entries
   (`admin_entries` for an admin, otherwise `user_entries`) followed by `extra.get(profile_id, [])`. The return
   value lists `"default"`, then each profile that got a chat menu.
2. `cli.py` `_telegram_commands`:
   - When `settings.database_url` is set and `config/erp.yaml` enables modules, open a pool with `create_pool`
     (the same pattern as the `forget` command), build the registry the way `erp_wiring` does, and compute
     `menu_extras` with each profile's `sender_role`.
   - Otherwise `extra` is empty and the output is identical to today.

Test cases, in `test_telegram_setup.py`:

- no `extra` → the same calls as the existing tests;
- a non-admin with `extra` entries and a Telegram id → a chat menu of `user_entries + extra`;
- an admin with `extra` → `admin_entries + extra`;
- a non-admin with `extra` but no Telegram id → no chat menu.

Test: `uv run pytest -q tests/unit/test_telegram_setup.py tests/unit/test_command_menu.py`

## Step 18: Admin flows on both channels `[worker]`

Files: `tests/integration/test_erp_admin_channels.py` (new).

Recipe. Copy the helpers in `tests/integration/test_conversation_channels.py`, lines 109–245: real Telegram updates
through `parse_update` and WhatsApp payloads through `parse_webhook`, intake through `persist` with
`IntakeDeps(..., front_door=...)`, then `OutboxSender(pool, {name: fake.transport()})`. Build the front door with
`await erp_wiring(pool, tmp_config_dir, cfg, AVAILABLE)` after writing `erp.yaml` with `enabled: [admin]`. Profiles:
the owner, plus `luis` as a sender. Each message's time comes from its payload date (E-D007). Read the reply ids
from the outbox payload's `rule_id`.

Test cases, parametrized over Telegram and WhatsApp:

- owner sends `/admin` → `AD-001`, three buttons, text starting `Admin`;
- owner taps Personas → `AD-002`, listing both people;
- owner taps Permisos → `luis` → "Dar ventas" → `AD-005`; `k_grants` holds (`luis`, `ventas`, `''`); one audit
  row;
- then "Quitar ventas" → `AD-006`, and no grant is left;
- owner picks themself and taps "Quitar admin" → `AD-007`, and grants are unchanged;
- `luis` sends `/admin` → `K-002`;
- across all replies, button titles are at most 20 characters, and a reply has at most 3 buttons or at most 10 list
  rows.

Test: `uv run pytest -q tests/integration/test_erp_admin_channels.py`

## Step 19: Capture unchanged around the front door `[worker]`

Files: `tests/integration/test_erp_front_door_webhook.py` (new).

Recipe: the Telegram webhook router as in `tests/integration/test_telegram_webhook.py`, lines 101–186
(`make_router` plus `httpx.ASGITransport`, `_text_update`, `_callback_update`), with the front door from
`erp_wiring` as in Step 18 and the admin module enabled. Times come from each update's `date`.

Test cases:

- the same `/admin` update posted twice → one `AD-001` in the outbox;
- a photo with no focus → an invoice row is created, as today;
- `/admin`, then a photo → an invoice row is created and the focus is closed;
- `/admin`, then a capture button press (`<invoice_id>:<action>` for an existing invoice) → capture handles it;
- `/admin`, then `/pendientes` → capture's normal `/pendientes` reply, and the focus is closed;
- `/admin`, then a text 121 minutes later → capture handles it, and no `AD-` reply;
- the admin handler patched to raise → `K-001`, and HTTP 200.

Test: `uv run pytest -q tests/integration/test_erp_front_door_webhook.py`

## Step 20: Runbook and roadmap `[inline: docs for the owner]`

Files: `docs/runbook.md`, `docs/plan-erp.md`.

1. Runbook section "ERP modules":
   - turn a module on: put `erp.yaml` in the config directory, check it with `scripts/check_erp_config.py`, and
     restart (it is read at startup only);
   - publish the Menú with the existing CLI command;
   - give someone an area from `/admin` → Permisos;
   - read the audit with `SELECT … FROM k_audit`.
2. Roadmap: mark E1a done, with the date, and E1b as next.

Test: `uv run pytest -q tests/unit/test_docs.py`
