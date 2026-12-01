# Plan: ERP phase E3a · erp-catalog (part 1 of 2)

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp2a/spec.md` (requirements R-C1–R-C22, data "migration
`0025_catalog`", texts CA-001–CA-022, decisions E-D021–E-D026; R-C23, R-C24 and CA-030 are E3b). Mock-ups: "Catalog
and SUNAT lookups, screen by screen", part A (A1–A9). Part 2 (`docs/plan-erp-catalog-2.md`, the chat screens, the
admin row and the app wiring) starts after this part merges.

Lane setup:

- Starts when E1b (`docs/plan-erp-mvp0-people.md`) and E2a's port-and-fake steps (`docs/plan-erp-sunat-port.md`
  Steps 1–2: `invoicebot.sunat.port`, `invoicebot.sunat.fake.FakeSunat`) are merged.
- Worktree `~/WorkspaceMaku/Development/invoice-bot-wt/catalog`, branch `erp/catalog` from the updated `main`.
- In that shell: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_catalog_test`.
- Never touch the live bot, its database, its secrets or a deploy script. No test reaches the network: RUC lookups
  run on `FakeSunat` (spec scope row E3a).

This part builds the catalog's data, its rules and the `api` E5 will call, plus the two kernel seams it is the first
caller of: a record in the heading (R-K10) and the module daily task (R-C21). Nothing reaches the chat yet; part 2
adds the screens and turns the module on.

The capture session may still be changing these files. Read them, never edit them:

- `pipeline/*`, `rules/*`, `queue/outbox.py`
- `specs/05-open-questions.md`, `specs/06-business-rules.md`

Fixtures use synthetic RUCs only (`tests/synthetic_rucs.txt`, checked by `scripts/check_fixtures.py`). The mock-up's
`20000000002`–`20000000005` are not used: tests take these allowlisted values, whose check digit is valid:

| RUC | Role in the tests |
| --- | --- |
| `20000000001` | a supplier SUNAT knows: `CAJAS EJEMPLO S.A.C.`, ACTIVO, HABIDO, `AV. EJEMPLO 120, LIMA` |
| `20000000010` | a supplier already in the catalog (`Bebidas Ejemplo`) |
| `20000000028` | port unavailable, padrón row `PALLETS EJEMPLO E.I.R.L.`, ACTIVO, HABIDO |
| `20000000036` | port unavailable, no padrón row |
| `20000000044` | `DISTRIBUIDORA EJEMPLO ESTE S.R.L.`, ACTIVO, NO HABIDO |
| `20000000079` | unknown to SUNAT (`SunatNotFound`), with a padrón row the port overrides |
| `20999999990` | the company (`cfg.owner.ruc` in tests), establishments `0001` (domicilio fiscal) and `0003` (Norte) |

`20000000002` (wrong check digit) is the invalid RUC. These tests build `FakeSunat` in code with
`catalog_fake_sunat()` (Step 2), so no new YAML fixture is needed.

Shapes several steps share. They are defined in the step named, and later steps use them as written here:

- `ctx.reply(text_id, *, buttons=(), record: str | None = None, **values)`: Step 3. With a record the heading is
  `"<Area> · <record>"` (R-K10, mock-up "Admin · Catálogo"); E1b's `ctx.notify` gains the same keyword.
- `ModuleDeps(sunat: SunatPort, company_ruc: str)`: frozen dataclass in `kernel/wiring.py`, Step 4.
  `ModuleFactory` becomes `Callable[[ErpConfig, Roles, ModuleDeps | None], Module]`; `erp_registry` and `erp_wiring`
  take a keyword `deps: ModuleDeps | None = None` and pass it to every factory.
- In `kernel/registry.py`, Step 5: `ModuleTask(key: str, at: time, run: Callable[[TaskContext], Awaitable[None]])`;
  `TaskContext` protocol: `owner: str`, `def transaction() -> AbstractAsyncContextManager[AsyncConnection[Any]]`,
  `def now() -> datetime`, `async notify(conn, profile_id, text_id, *, record=None, **values)`. `Module` gains a last
  field `daily: tuple[ModuleTask, ...] = ()`. `ErpWiring` (E1b Step 10) gains `daily_tasks: tuple[DailyTask, ...]`.
- `CatalogSettings`: in `modules/catalog/settings.py`, Step 6: `alias_threshold: float = 0.9`, `doubt_threshold:
  float = 0.7`, `dictionary: Path | None = None`, `recheck_at: time = time(7, 0)`; `CatalogSettings.from_erp(erp)`.
- In `modules/catalog/ruc.py`, Step 6: `ruc_problem(text) -> str | None`, `is_valid_ruc(ruc) -> bool`,
  `rucs_in_text(text, *, exclude: str) -> list[str]`.
- In `modules/catalog/rights.py`, Step 7: `Action` (a `Literal` of the action names), `allowed(areas, action) -> bool`,
  `require(areas, action)` raising `CatalogDenied(action)`. In `modules/catalog/audit.py`, Step 7:
  `async audit_change(conn, now, actor, action, subject, detail)` and `subject_of(kind, record_id) -> str`
  (`"supplier:12"`, `"product:7"`).
- In `modules/catalog/normalize.py`, Step 8: `Dictionary(units: Mapping[str, str], pack_words: frozenset[str], filler:
  frozenset[str])`, `load_dictionary(path: Path | None) -> Dictionary`, `MergeKey(key: str, tokens: tuple[str, ...],
  size: str | None, pack: int | None)`, `normalize(raw, dictionary) -> MergeKey`, `fold(text) -> str`.
- In `modules/catalog/match.py`, Step 9: `Candidate(product_id: int, key: MergeKey)`, `DoubtCandidate(product_id: int,
  score: float, reason: Literal["size", "pack", "similar"])`, `Match(kind: Literal["exact", "alias", "new"],
  product_id: int | None, score: float, doubts: tuple[DoubtCandidate, ...])`, `similarity(a, b) -> float`,
  `match(key, candidates, settings) -> Match`.
- Frozen dataclasses in `modules/catalog/parties.py`, Step 10: `Bank(bank, account, currency)`, `Party` (every
  `catalog_parties` column, `bank: Bank | None`, `emails: tuple[str, ...]`), `Contact`, `Branch`, `Group`,
  `Category(id, group_id, group_name, name, purpose, hidden_at)`.
- In `modules/catalog/products.py`, Step 11: `Product` (every `catalog_products` column), `Alias`, and
  `family_ids(conn, product_id) -> list[int]` (the product and every product merged into it, at any depth).
- In `modules/catalog/prices.py`, Step 12: `Price` (every `catalog_prices` column plus `corrected_by: int | None`); in
  `modules/catalog/doubts.py`, Step 12: `Doubt(id, product_a, product_b, score, reason, state)`.
- In `modules/catalog/suppliers.py`, Step 14: `SupplierFacts(ruc, legal_name, estado, condicion, address: str | None,
  source: Literal["port", "padron"])` and the lookup outcomes `Invalid(reason)`, `Existing(party)`, `Unknown()`,
  `Found(facts)`, `NoAnswer()`.
- In `modules/catalog/search.py`, Step 15 (re-exported by `api.py`, which imports it):
  `Hit(kind: Literal["supplier", "customer", "product", "category"], id: int, title: str, detail: str)`.
- In `modules/catalog/api.py`, Step 15: `PriceLine(party_id, supplier, amount: Decimal, currency, unit, priced_on,
  source, source_ref)` and, for lint's 6-argument cap, `ProductRequest(name, category_id, purchase_unit, export_unit,
  factor, source, party_id)`, `Matching(settings: CatalogSettings, dictionary: Dictionary)` and
  `PriceRequest(product_id, party_id, amount: Decimal, currency, priced_on, source, source_ref, includes_igv=False,
  corrects_id=None)`.

Every store function is async, takes `conn` and never commits. Every write takes `actor` and `now` and writes its
audit row through `audit_change` in the same transaction (R-C19), so the screens and `catalog.api` cannot forget it.

## Step 1: The rapidfuzz dependency `[inline: dependency vetting with the py-add-package skill]`

Files: `pyproject.toml`, `uv.lock`.

The matcher's metric is the token-sort ratio (R-C14). Token-set was rejected: it scores 1.0 whenever one word set holds
the other, so "Chocolate Sublime" and "Chocolate Sublime Blanco" would merge silently. The repo has no fuzzy-matching
package, and `difflib` computes a different ratio, so the thresholds would not mean what the spec says.

1. Run the repo's `py-add-package` skill with `rapidfuzz 3.14.6` (MIT, wheels for CPython 3.13, `py.typed`, current
   release). It adds `"rapidfuzz==3.14.6"` to `[project] dependencies` the way the repo pins exact versions.
2. Cases: `uv run python -c "from rapidfuzz import fuzz; assert fuzz.token_sort_ratio('INCA KOLA 500 ML X12', 'KOLA
   INCA 500 ML X12', processor=None) == 100.0"` succeeds; `uv run lint-imports` and `uv run mypy src` pass.

Test: `uv run python -c "from rapidfuzz import fuzz; assert fuzz.token_sort_ratio('INCA KOLA 500 ML X12', 'KOLA INCA
500 ML X12', processor=None) == 100.0" && uv run mypy src`

## Step 2: Migration 0025 `[worker]`

Files: `migrations/versions/0025_catalog.py` (new), `tests/integration/test_schema.py`,
`tests/integration/catalog_db.py` (new), `tests/integration/test_catalog_schema.py` (new).

1. Revision `"0025"`, down revision `"0024"`, expand-only. Ids are `bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY`;
   times are `timestamptz`; `created_by`, `answered_by` are profile ids (`text`). The spec's tables, with:
   - `catalog_parties`: `kind text NOT NULL CHECK (kind IN ('supplier','customer'))`, `short_name text NOT NULL`,
     `ruc text UNIQUE CHECK (ruc ~ '^[0-9]{11}$')`, `CHECK (kind <> 'supplier' OR ruc IS NOT NULL)`, `currency text
     NOT NULL DEFAULT 'PEN' CHECK (currency IN ('PEN','USD','EUR'))`, `bank jsonb`, `verification text CHECK
     (verification IN ('verified','unverified'))`, `CHECK (kind <> 'supplier' OR verification IS NOT NULL)`, and one
     column of spec §3: `emails text[] NOT NULL DEFAULT '{}'` (a customer's "one or more emails",
     R-C10; see the note at the end of the step).
   - `catalog_groups`: `purpose text NOT NULL CHECK (purpose IN ('catalog','expenses'))`, `name` unique. Seeded with
     `('Alimentos y bebidas','catalog')` and `('Embalaje y logística','catalog')` (mock-up A7; the "Gastos" group is
     E4's).
   - `catalog_categories`: `group_id` references `catalog_groups`, `UNIQUE (group_id, name)`.
   - `catalog_party_categories`, `catalog_customer_reps`: composite primary keys; `catalog_customer_reps.profile_id`
     references `k_people (profile_id) ON DELETE CASCADE`.
   - `catalog_contacts`: `name text NOT NULL`. `catalog_branches`: `anexo_code text CHECK (anexo_code ~
     '^[0-9]{4}$')`, `services text[] NOT NULL DEFAULT '{}' CHECK (services <@ ARRAY['Carga de contenedor',
     'Paletizado','Almacenaje']::text[])`.
   - `catalog_products`: `category_id NOT NULL`, `factor integer NOT NULL DEFAULT 1 CHECK (factor > 0)`,
     `merged_into bigint REFERENCES catalog_products CHECK (merged_into <> id)`.
   - `catalog_aliases`: `source text NOT NULL CHECK (source IN ('typed','rename','merge','first_load','invoice',
     'quotation'))`, `UNIQUE (merge_key, product_id)`, an index on `merge_key`.
   - `catalog_prices`: `amount numeric(12,4) NOT NULL CHECK (amount > 0)`, `currency` as on parties, `priced_on
     date NOT NULL`, `includes_igv boolean NOT NULL DEFAULT false`, `source text NOT NULL CHECK (source IN
     ('quotation','invoice','typed','first_load'))`, `corrects_id bigint REFERENCES catalog_prices`, an index on
     `(product_id, party_id, priced_on)`.
   - `catalog_doubts`: `score real NOT NULL CHECK (score BETWEEN 0 AND 1)`, `reason text NOT NULL CHECK (reason IN
     ('size','pack','similar','first_load'))`, `state text NOT NULL DEFAULT 'open' CHECK (state IN
     ('open','merged','distinct'))`, `CHECK (product_a < product_b)`, `UNIQUE (product_a, product_b)`.
   - `catalog_fold(text) RETURNS text LANGUAGE sql IMMUTABLE`: `translate(lower($1), 'áàäâéèëêíìïîóòöôúùüûñç',
     'aaaaeeeeiiiioooouuuunc')`, the SQL twin of `normalize.fold` used by search (R-C4).
2. Append-only prices (R-C17, E-D026). The bot and its migrations connect as `invoicebot`, the `POSTGRES_USER` of
   `deploy/docker-compose.yml`, which is a superuser, and a superuser skips every privilege check. So the migration
   does both:
   - `REVOKE UPDATE, DELETE, TRUNCATE ON catalog_prices FROM PUBLIC, CURRENT_USER` (the grant E-D026 names; it binds
     as soon as the bot runs as a non-superuser role);
   - function `catalog_prices_append_only()` that raises `'catalog_prices is append-only'` with `ERRCODE =
     'insufficient_privilege'`, and triggers `catalog_prices_no_update_delete` (`BEFORE UPDATE OR DELETE ... FOR EACH
     ROW`) and `catalog_prices_no_truncate` (`BEFORE TRUNCATE ... FOR EACH STATEMENT`) calling it. Triggers bind a
     superuser too.
   - Downgrade drops the triggers, both functions and every table, children first.
3. `tests/integration/catalog_db.py` (helpers, no tests):
   - `async clear_catalog(conn)`: in one transaction, `SET LOCAL session_replication_role = replica` (ordinary
     triggers do not fire; the test user is a superuser), then `DELETE` from every catalog table, children first, and
     from `catalog_groups` except the two seeded names.
   - `catalog_fake_sunat() -> FakeSunat` with the taxpayers of the table above (`20000000028` and `20000000036` are
     present and set to fail with `SunatUnavailable(None)`; `20000000079` is absent).
   - `async add_padron(conn, ruc, razon_social, estado, condicion)`: one `padron` row (`ruc` is `int(ruc)`), written
     with `INSERT ... ON CONFLICT (ruc) DO UPDATE` of the other columns, so a test may set a RUC's row twice.
4. `EXPECTED_TABLES` in `test_schema.py` gains the eleven `catalog_` tables.
5. Test cases in `test_catalog_schema.py` (an autouse fixture calls `clear_catalog`):
   - a supplier without `ruc` → CHECK violation; a customer without `ruc` → inserted;
   - two parties with `ruc` `20000000001` → unique violation; `ruc` `'123'` → CHECK violation;
   - a product with `factor` 0 → CHECK violation; `merged_into` = its own id → CHECK violation;
   - a branch with `anexo_code` `'12a4'` → CHECK violation; `services` `{Otro}` → CHECK violation;
   - a doubt with `product_a` > `product_b` → CHECK violation; the same pair twice → unique violation;
   - a price row inserts; `UPDATE catalog_prices SET amount = 1` → `psycopg.errors.InsufficientPrivilege` whose
     message holds `append-only`; `DELETE FROM catalog_prices` → the same; `TRUNCATE catalog_prices` → the same;
   - `SELECT DISTINCT a.privilege_type FROM pg_class c, aclexplode(c.relacl) a WHERE c.relname = 'catalog_prices'`
     holds neither `UPDATE`, `DELETE` nor `TRUNCATE`, and holds `INSERT` and `SELECT`;
   - in one transaction that is rolled back: `CREATE ROLE catalog_probe NOLOGIN`, `GRANT <current_user> TO
     catalog_probe`, `SET LOCAL ROLE catalog_probe` (a non-superuser with the owner's privileges, like a future app
     role): an `INSERT` of a price succeeds; `UPDATE` → `InsufficientPrivilege` whose message holds `permission
     denied for table catalog_prices` (the grant, checked before the trigger);
   - `catalog_groups` holds the two seeded names with purpose `catalog`;
   - `SELECT catalog_fold('Panetón ÑANDÚ')` → `'paneton nandu'`;
   - `clear_catalog` after a price was inserted → `catalog_prices` is empty.


Test: `uv run pytest -q tests/unit/test_migrations_single_head.py tests/integration/test_schema.py
tests/integration/test_catalog_schema.py`

## Step 3: A record in the heading `[worker]`

Files: `src/invoicebot/kernel/context.py`, `src/invoicebot/kernel/registry.py`, `tests/unit/test_kernel_context.py`.

R-K10 says the heading becomes `Admin · Personas` once a record is shown; the kernel only writes the area today.

1. `KernelContext.reply` and the `ModuleContext` protocol take a keyword `record: str | None = None` before
   `**values`. The heading is `AREA_TITLES[area]`, or `f"{AREA_TITLES[area]} · {record}"` when `record` is given.
   `notify` (E1b Step 8) takes the same keyword with the same rule. A public `heading(area, record=None) -> str` in
   `context.py` builds both (Step 5's daily tasks call it from `daily.py`).
2. Test cases, with the fake connection E1b's `test_kernel_context.py` uses:
   - `reply("AD-001")` → text `"Admin\n¿Qué quieres ver?"`;
   - `reply("AD-001", record="Catálogo")` → `"Admin · Catálogo\n¿Qué quieres ver?"`;
   - `notify("ana", "AD-001", record="Bebidas Ejemplo")` → text starting `"Admin · Bebidas Ejemplo\n"`;
   - a text that has a `{record}` placeholder is not needed: `reply` never passes `record` into `format`
     (`reply("AD-004", record="X", name="Ana", areas="Ventas")` → `"Admin · X\nAna tiene: Ventas."`);
   - `heading("ventas")` → `"Ventas"`; `heading("admin", "Catálogo")` → `"Admin · Catálogo"`.

Test: `uv run pytest -q tests/unit/test_kernel_context.py`

## Step 4: Module dependencies for factories `[worker]`

Files: `src/invoicebot/kernel/wiring.py`, `src/invoicebot/modules/admin/api.py`,
`tests/integration/test_kernel_wiring.py`, `tests/integration/test_erp_front_door_webhook.py`.

The catalog needs the SUNAT port and the company RUC when it is built. `kernel` may import `invoicebot.sunat.port`
(it imports only the standard library).

1. `ModuleDeps` and the new `ModuleFactory` as in the shared shapes. `erp_registry(config_dir, cfg, available, *,
   deps=None)` calls `available[name](erp, roles, deps)`; `erp_wiring(pool, config_dir, cfg, available, *,
   deps=None)` passes it on. A factory's `ValueError` already turns ERP off with the "ERP modules rejected" log.
2. `admin.build(_erp, roles, _deps)`: the third argument is unused.
3. The test factories in both test files take the third argument.
4. Test cases in `test_kernel_wiring.py`:
   - a factory that records its `deps` → `erp_wiring(..., deps=ModuleDeps(FakeSunat({}, {}), "20999999990"))` hands
     it that object;
   - no `deps` → the factory gets None;
   - a factory raising `ValueError("needs deps")` when `deps is None` → `erp_wiring` returns None and logs "ERP
     modules rejected".

Test: `uv run pytest -q tests/integration/test_kernel_wiring.py tests/integration/test_erp_front_door_webhook.py`

## Step 5: The module daily-task hook `[worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/daily.py` (new), `src/invoicebot/kernel/wiring.py`,
`tests/integration/test_kernel_daily.py` (new).

Deferred by the mvp0 spec (§1 "Module daily tasks: E3a") to its first caller, the supplier recheck (R-C21).

1. `registry.py`: `ModuleTask`, `TaskContext` and `Module.daily` as in the shared shapes. `Registry.build` refuses
   (ValueError naming the module) a task key not matching `[a-z_]{1,30}` and a key used twice in one module.
2. `daily.py`: `KernelTaskContext(pool, module, services, texts, owner, clock)` implements `TaskContext`:
   `transaction()` opens a pool connection and a transaction around the `with` body; `now()` returns `clock()`;
   `notify` builds the heading with the module's area and `record` (`kernel.context.heading`, Step 3) and queues through
   `queue_message` to `Addressee(services.recipient_channel(profile_id), profile_id)` with `rule_id` = the text id.
   `module_daily_tasks(registry, pool, services, texts, owner, clock) -> tuple[DailyTask, ...]`: one
   `ops.daily.DailyTask(key=f"erp_{module.name}_{task.key}", at=task.at, run=...)` per module task, the run awaiting
   `task.run(ctx)`. Errors propagate: `ops.daily.run_due` logs them and keeps its claim.
3. `wiring.py`: `ErpWiring` gains `daily_tasks: tuple[DailyTask, ...] = ()`; `erp_wiring` fills it with
   `owner=cfg.owner.profile`, `clock=lambda: datetime.now(UTC)`.
4. Test cases, with a fake module `demo` (area `ventas`, catalog `DM-` with `DM-001: "Hola {name}"`) whose task
   `check` at 07:00 notifies the owner inside `ctx.transaction()`:
   - `module_daily_tasks` → one task, key `erp_demo_check`, `at` 07:00;
   - running it → one outbox row to the owner, on the owner's `recipient_channel`, text `"Ventas · Demo\nHola Ana"`
     for `record="Demo"`, `rule_id` `DM-001`;
   - a task that writes in one `ctx.transaction()` and raises in a second → the error propagates and the first
     transaction's row stays;
   - `ops.daily.run_due` with the ERP task twice on the same local date → started once;
   - a module with two tasks named `check` → `Registry.build` raises; key `Bad-Key` → raises;
   - `erp_wiring` with `demo` enabled → `ErpWiring.daily_tasks` holds `erp_demo_check`; ERP off → None as before.

Test: `uv run pytest -q tests/integration/test_kernel_daily.py tests/integration/test_kernel_wiring.py`

## Step 6: The catalog package, settings and RUC checks `[worker]`

Files: `src/invoicebot/modules/catalog/__init__.py` (new, docstring only), `src/invoicebot/modules/catalog/settings.py`
(new), `src/invoicebot/modules/catalog/ruc.py` (new), `tests/unit/test_catalog_settings_ruc.py` (new).

1. `CatalogSettings` (pydantic, `extra="forbid"`, frozen) as in the shared shapes, with a model validator: `0 <
   doubt_threshold < alias_threshold <= 1`. `from_erp(erp: ErpConfig)` validates `erp.modules.get("catalog", {})`
   (E-D025: thresholds and dictionary are settings in `erp.yaml`).
2. `ruc.py` (the catalog cannot import `invoicebot.extract`, R-C2, so it has its own check):
   - `is_valid_ruc(ruc)`: 11 ASCII digits and the SUNAT check digit (weights `5 4 3 2 7 6 5 4 3 2`, `11 - sum % 11`,
     10 → 0, 11 → 1);
   - `ruc_problem(text)`: strips spaces and dashes; not all digits → `"solo debe tener números"`; length `n != 11` →
     `f"tiene {n} dígitos; debe tener 11"`; bad check digit → `"el dígito verificador no cuadra"`; else None. The
     reason fills CA-003's `{reason}`;
   - `rucs_in_text(text, *, exclude)`: every standalone 11-digit run with a valid check digit, in order of first
     appearance, without repeats and without `exclude` (the company's own RUC, which a supplier's email carries as the
     buyer; R-C5).
3. Test cases:
   - defaults → 0.9, 0.7, None, 07:00; `{"alias_threshold": 0.95, "doubt_threshold": 0.6}` → those;
     `{"doubt_threshold": 0.9}` → validation error; `{"alias_threshold": 1.1}` → error; `{"other": 1}` → error;
   - `is_valid_ruc` agrees with `invoicebot.extract.validate.is_valid_ruc` on every value of
     `tests/synthetic_rucs.txt` and on `20000000002` (the test may import `extract`; the module may not);
   - `ruc_problem("2000000001")` → `"tiene 10 dígitos; debe tener 11"`; `"20000000002"` → `"el dígito verificador no
     cuadra"`; `"2000000000A"` → `"solo debe tener números"`; `"20000000001"` → None; `"200-0000-0001"` → None;
   - `rucs_in_text("RUC 20000000001 ... cliente 20999999990 ... RUC 20000000001", exclude="20999999990")` →
     `["20000000001"]`; two suppliers' RUCs → both, in order; `"20000000002"` only → `[]`; a 12-digit run → `[]`.

Test: `uv run pytest -q tests/unit/test_catalog_settings_ruc.py`

## Step 7: Rights and audit helpers `[worker]`

Files: `src/invoicebot/modules/catalog/rights.py` (new), `src/invoicebot/modules/catalog/audit.py` (new),
`tests/integration/test_catalog_rights_audit.py` (new).

1. `rights.py` (R-C18, mock-up A9): `allowed(areas, action)`:
   - `admin` in areas → every action;
   - `compras` → `view_suppliers`, `view_products`, `view_prices`, `add_supplier`, `edit_supplier`, `add_contact`,
     `add_branch`, `add_product`, `edit_product`, `add_price`;
   - `ventas` → `view_products`, `view_customers`, `add_customer`, `edit_customer`, `add_product`;
   - `merge`, `hide`, `categories` and `doubts` only with `admin`.
   An area set allows the union of its areas. `require` raises `CatalogDenied(action)` (an `Exception` with the
   action as attribute) when not allowed.
2. `audit.py`: `audit_change` writes `kernel.store.audit(conn, now, AuditEntry(actor, "catalog", action, subject,
   detail))`; `detail` holds `{"fields": {<field>: <new value>, ...}}` for edits (R-C19), the module name is always
   `catalog` whoever calls (E5's screens included).
3. Test cases:
   - `allowed({"compras"}, "add_supplier")` → True; `allowed({"compras"}, "add_customer")` → False;
   - `allowed({"ventas"}, "add_product")` → True; `allowed({"ventas"}, "add_price")` → False;
     `allowed({"ventas"}, "view_prices")` → False;
   - `allowed({"compras", "ventas"}, "add_customer")` → True; `allowed({"compras"}, "merge")` → False;
   - `allowed({"admin"}, a)` → True for every `Action`; `allowed(frozenset(), "view_products")` → False;
   - `require({"ventas"}, "hide")` → `CatalogDenied` with `action == "hide"`;
   - `audit_change(conn, now, "ana", "supplier_edited", subject_of("supplier", 3), {"fields": {"terms": "30 días"}})`
     → one `k_audit` row with module `catalog`, subject `supplier:3` and that detail.

Test: `uv run pytest -q tests/integration/test_catalog_rights_audit.py`

## Step 8: The description normaliser `[worker]`

Files: `src/invoicebot/modules/catalog/normalize.py` (new), `src/invoicebot/modules/catalog/dictionary.yaml` (new),
`tests/unit/test_catalog_normalize.py` (new).

1. `dictionary.yaml` (R-C13; the default data file, `CatalogSettings.dictionary` replaces it):

   ```yaml
   units: {L: [L, LT, LTS, LITRO, LITROS], ML: [ML], G: [G, GR, GRS, GRAMO, GRAMOS], KG: [KG, KGS, KILO, KILOS]}
   pack_words: [CJ, CAJA, CAJAS, PQ, PAQ, PAQUETE, FARDO, PACK, DISPLAY, BOLSA]
   filler: [GASEOSA, UN, UND, UNID, UNIDAD, UNIDADES, DE, X]
   ```

   `load_dictionary(None)` reads it with `importlib.resources`; a path reads that file; a missing key or a non-list
   value raises `ValueError` naming the file.
2. `fold(text)`: NFKD, drop combining marks, `casefold()` (the Python twin of SQL `catalog_fold`).
3. `normalize(raw, dictionary)`, in this order:
   1. NFKD, drop combining marks, upper-case;
   2. a comma between digits becomes a point (`2,25` → `2.25`); apostrophes are deleted (`D'ONOFRIO` → `DONOFRIO`);
      a point not between digits and every other character outside `A-Z 0-9 .` become a space;
   3. a digit run touching letters is split from them (`450GR` → `450 GR`, `X6` → `X 6`);
   4. walking the tokens: a number followed by a unit alias is the size, the first one only (`ML` with a quantity
      below 20 becomes `L`; the quantity is written without trailing zeros: `2.250` → `2.25`); `X` followed by an
      integer that is not followed by a unit is the pack, the first one only; pack words and filler words are
      dropped; every other token is a brand-item token;
   5. tokens: sorted and without repeats. `key` = tokens, then the size, then `X<pack>`, joined by single spaces.
4. Test cases (`raw` → `key`, `size`, `pack`):
   - `"PANETON D'ONOFRIO 900GR CJ X 6"` → `"DONOFRIO PANETON 900 G X6"`, `"900 G"`, 6;
   - `"Panetón 900 g caja x6"` → `"PANETON 900 G X6"`;
   - `"INCA KOLA 500ML PQ X 12"` and `"Inca Kola 500 ml paquete x12"` → both `"INCA KOLA 500 ML X12"`;
   - `"Inca Kola 500 ml caja x24"` → `"INCA KOLA 500 ML X24"`;
   - `"FANTA KOLA INGLESA X 2.25 LT X 6 UN"` → `"FANTA INGLESA KOLA 2.25 L X6"`, `"2.25 L"`, 6;
   - `"Kola inglesa 2,25 L x6"` and `"Kola Inglesa 2.25 L · caja x6"` → both `"INGLESA KOLA 2.25 L X6"`;
   - `"Agua San Luis 1.5ML"` → `"AGUA LUIS SAN 1.5 L"`, `"1.5 L"`, None;
   - `"GASEOSA COCA COLA 3LTS"` → `"COCA COLA 3 L"`;
   - `"Turrón 450 g"` → `"TURRON 450 G"`; `"turron 450"` → `"450 TURRON"`, size None;
   - `"X 6"` → `"X6"`, tokens `()`, pack 6;
   - a dictionary file with `filler: [GASEOSA, UN, UND, UNID, UNIDAD, UNIDADES, DE, X, AGUA]` → `"Agua San Luis
     1.5ML"` → `"LUIS SAN 1.5 L"`;
   - `fold("Panetón ÑANDÚ")` → `"paneton nandu"`;
   - a dictionary file without `units` → `ValueError` naming the file.

Test: `uv run pytest -q tests/unit/test_catalog_normalize.py`

## Step 9: The matcher `[worker:high: reasoning: the rule order (exact, subset guard, alias, size or pack guard, doubt band) and per-product deduplication across many aliases are where a plausible implementation silently merges two different products]`

Files: `src/invoicebot/modules/catalog/match.py` (new), `tests/unit/test_catalog_match.py` (new).

1. `similarity(a, b)`: `fuzz.token_sort_ratio(a.key, b.key, processor=None) / 100`, rounded to 4 places (R-C14).
2. `match(key, candidates, settings)`, pure, in this order (R-C14):
   1. `key.tokens` empty → `Match("new", None, 0.0, ())`: a description with no brand-item words never matches;
   2. a candidate whose `key.key` equals `key.key` → `Match("exact", <its product, lowest id on a tie>, 1.0, ())`;
   3. per product, the best score over its candidates (a product has one candidate per alias);
   4. when one key's tokens are a strict subset of the other's (`key.tokens` against any candidate's of the product),
      that product is never an alias, whatever the score: it skips rule 5 and goes to rule 6 like any other product
      (a doubt only when its score is `>= doubt_threshold`, with the usual reason);
   5. a product with the same `size` and `pack` and a score `>= alias_threshold` → `Match("alias", <highest score,
      lowest id on a tie>, score, ())`;
   6. otherwise `Match("new", None, <best score or 0.0>, doubts)`: every product (rule 4's included)
      whose score is `>= doubt_threshold`, reason `"size"` when the sizes differ, else `"pack"` when the packs
      differ, else `"similar"`; sorted by score (high first) then product id, at most 3. A size or pack difference
      never yields an alias, whatever the score.
3. Test cases, candidates: P1 `"INCA KOLA 500ML PQ X 12"`, P2 `"Kola Inglesa 2.25 L · caja x6"`, P3 `"Galleta Casino
   Menta 43 g x6"`, P4 `"Aceite Primor 1 L x12"`, P5 `"Panetón 900 g caja x6"`, P6 `"Chocolate Sublime 30 g x24"`, P7
   `"Azúcar rubia 1 kg"`, each normalised with the default dictionary and default settings. Every score below was
   computed with `rapidfuzz 3.14.6`, `fuzz.token_sort_ratio(a, b, processor=None) / 100` on the Step 8 keys, and the
   test asserts it exactly (rounded to 4 places):
   - `"Inca Kola 500 ml paquete x12"` → `exact`, P1, 1.0;
   - `"Kola Inglés 2.25 L x6"` (key `INGLES KOLA 2.25 L X6`) → `alias`, P2, 0.9767;
   - `"FANTA KOLA INGLESA X 2.25 LT X 6 UN"` → `new`, doubts `[(P2, 0.88, "similar")]` (its tokens hold all of P2's:
     the brand word `FANTA` is not a filler, so the admin confirms it once; the alias is then exact);
   - `"Inca Kola 500 ml caja x24"` → `new`, doubts `[(P1, 0.95, "pack")]` (P2 scores 0.6667, below 0.7);
   - `"Panetón 1 kg caja x6"` → `new`, doubts `[(P5, 0.8387, "size")]`;
   - `"Galleta Casino Fresa 43 g x6"` → `new`, doubts `[(P3, 0.7857, "similar")]`;
   - `"Aceite Primor Clásico 1 L x12"` → `new`, doubts `[(P4, 0.84, "similar")]`;
   - `"Aceite Primor Oro 1 L x12"` → `new`, doubts `[(P4, 0.913, "similar")]`: same size and pack and above 0.9, but
     its tokens hold all of P4's, so rule 4 keeps it a doubt;
   - `"Arroz Costeño 1 kg"` → `new`, no doubts;
   - `"Chocolate Sublime Blanco 30 g x24"` → `new`, doubts `[(P6, 0.8814, "similar")]`, and
     `"PANETON D'ONOFRIO 900GR CJ X 6"` → `new`, doubts `[(P5, 0.7805, "similar")]` (the mock-up shows this pair as a
     doubt; a word added to one side never merges silently);
   - `"X 6"` → `Match("new", None, 0.0, ())`, compared whole: no brand-item words, so rule 1 applies and nothing
     is scored (P1–P7 score at most 0.2222 on `X6`);
   - settings `alias_threshold=0.95, doubt_threshold=0.9` (Step 6 refuses a doubt threshold equal to the alias
     one) → `"Galleta Casino Fresa 43 g x6"` → `new`, no doubts; the same settings →
     `"Chocolate Sublime Blanco 30 g x24"` → `new`, no doubts (0.8814 is below the doubt band, rule 4);
   - settings `alias_threshold=0.99, doubt_threshold=0.7` → `"Aceite Primor Clásico 1 L x12"` still a doubt at 0.84;
   - P3 with a second alias `"GALLETA CASINO FRESA 43GR X6"` → `"Galleta Casino Fresa 43 g x6"` → `exact`, P3;
   - P8 a copy of P4's text as a second product → `"Aceite Primor Clásico 1 L x12"` → doubts `[(P4, 0.84, …), (P8,
     0.84, …)]` in id order;
   - five products above 0.7 → three doubts, the highest scores.

Test: `uv run pytest -q tests/unit/test_catalog_match.py`

## Step 10: Parties, categories, contacts and branches store `[worker]`

Files: `src/invoicebot/modules/catalog/parties.py` (new), `tests/integration/test_catalog_parties.py` (new).

Functions (each write audits through `audit_change`, action in brackets, subject `supplier:<id>`, `customer:<id>` or
`category:<id>`):

- The four `add_*` writes take their record fields as a frozen dataclass, to stay within lint's six arguments:
  `NewSupplier(ruc, short_name, legal_name, estado, condicion, address, verification, checked_at, category_ids)`,
  `NewCustomer(short_name, country, tax_id, address, currency)`, `NewContact(name, role=None, email=None,
  phone=None)`, `NewBranch(name, address, services, anexo_code)`.
- `add_supplier(conn, supplier: NewSupplier, *, actor, now) -> Party` [`supplier_added`]; currency `PEN`.
- `add_customer(conn, customer: NewCustomer, *, actor, now) -> Party` [`customer_added`].
- `party_by_ruc(conn, ruc) -> Party | None` (hidden ones too); `get_party(conn, party_id) -> Party | None`.
- `update_party(conn, party_id, fields: Mapping[str, object], *, actor, now)` [`supplier_edited` or
  `customer_edited`, detail `{"fields": fields}`]: only `short_name`, `legal_name`, `country`, `tax_id`, `address`,
  `currency`, `terms`, `quote_email`, `bank`, `emails`, `sunat_estado`, `sunat_condicion`, `sunat_checked_at`,
  `verification`; any other key raises `ValueError` before any SQL.
- `set_party_categories(conn, party_id, category_ids, *, actor, now)` [`supplier_categories`]: replaces the set; an
  empty set raises `ValueError` (R-C8: one or more).
- `list_parties(conn, kind, *, hidden: bool = False, offset=0, limit=9) -> list[Party]`: ordered by `short_name`
  folded; `count_parties(conn, kind) -> int` (visible).
- `unverified_suppliers(conn) -> list[Party]`: visible or not, ordered by id.
- `hide_party(conn, party_id, hidden: bool, *, actor, now)` [`hidden` or `shown`]: sets or clears `hidden_at`.
- `add_contact(conn, party_id, contact: NewContact, *, actor, now) -> Contact` [`contact_added`];
  `contacts(conn, party_id) -> list[Contact]` (visible, by id).
- `add_branch(conn, party_id, branch: NewBranch, *, actor, now) -> Branch` [`branch_added`];
  `branches(conn, party_id)`.
- `set_reps(conn, party_id, profile_ids, *, actor, now)` [`reps_set`]; `reps(conn, party_id) -> list[str]`.
- `groups(conn, purpose=None) -> list[Group]` (visible, by name); `categories(conn, *, purpose="catalog") ->
  list[Category]` (visible, group name then name); `add_category(conn, group_id, name, *, actor, now)`
  [`category_added`]; `rename_category`, `move_category(conn, category_id, group_id, ...)` [`category_renamed`,
  `category_moved`]; `hide_category(conn, category_id, hidden, *, actor, now)` [`hidden` or `shown`];
  `party_categories(conn, party_id)`; `product_counts(conn) -> dict[int, int]` (visible, unmerged products per
  category, for the categories screen).
- `history_counts(conn, party_id) -> dict[str, int]`: `{"prices": n}` now (CA-012's `{history}`; E4 and E5 add
  their own counts later).

Test cases:

- `add_supplier` → `get_party` returns it with `verification`, `currency == "PEN"`, its categories; one audit row;
- `add_supplier` with an existing `ruc` → `psycopg.errors.UniqueViolation`; `party_by_ruc` finds a hidden supplier;
- `update_party(..., {"terms": "30 días"})` → stored, audit detail `{"fields": {"terms": "30 días"}}`;
  `{"kind": "customer"}` → `ValueError`, no audit row;
- `set_party_categories(..., [])` → `ValueError`;
- 12 suppliers → `list_parties(offset=0)` 9 rows by folded name (`"Ávila"` sorts with `"a"`), `offset=9` → 3;
  hidden ones only with `hidden=True`; `count_parties` counts visible;
- `add_contact` with only a name → stored with the other fields None;
- `add_branch` with `anexo_code=None`, services `["Paletizado"]` → stored;
- `ana` and `luis` first put in `k_people` with the kernel store's `sync_config_people(conn, {"ana": "Ana", "luis":
  "Luis"}, now)` (the reps' foreign key); `set_reps(c, ["ana"])` then `["luis"]` → `reps` → `["luis"]`;
  `set_reps(c, ["nadie"])` (not in `k_people`) → `psycopg.errors.ForeignKeyViolation`;
- `categories()` excludes an `expenses` group's categories and hidden ones; `add_category` with an existing name in
  the group → `UniqueViolation`;
- `unverified_suppliers` → only `unverified`, hidden ones included;
- `hide_category` → gone from `categories()`; `product_counts` counts a category's visible, unmerged products only.

Test: `uv run pytest -q tests/integration/test_catalog_parties.py`

## Step 11: Products, aliases, rename, hide and merge store `[worker]`

Files: `src/invoicebot/modules/catalog/products.py` (new), `tests/integration/test_catalog_products.py` (new).

Functions (subject `product:<id>`):

- `add_product(conn, product: NewProduct, *, actor, now) -> Product` [`product_added`], with `NewProduct(name,
  category_id, purchase_unit, export_unit, factor, merge_key, source, party_id)`: also adds the alias `(raw=name,
  merge_key, source)`.
- `add_alias(conn, product_id, alias: NewAlias, *, actor, now) -> bool` [`alias_added`], with `NewAlias(raw,
  merge_key, source, party_id=None)`: `ON CONFLICT (merge_key, product_id) DO NOTHING`; False when it existed (no
  audit then).
- `get_product(conn, product_id) -> Product | None`; `live_product(conn, product_id) -> Product | None`: follows
  `merged_into` to the end.
- `candidates(conn) -> list[Candidate]`: one per alias of a visible, unmerged product, its `MergeKey` rebuilt with
  `normalize(alias.raw, dictionary)` (the dictionary is a parameter), so a dictionary change applies to old aliases.
- `aliases(conn, product_id) -> list[Alias]`: of the whole family, oldest first. A merge copies texts, so a screen
  that lists them (CA-170) drops repeats by `raw`.
- `rename_product(conn, product_id, name, merge_key, *, actor, now)` [`product_renamed`, detail old and new]: the old
  name stays an alias (`source "rename"`), the new name is added as an alias (R-C16).
- `update_product(conn, product_id, fields, *, actor, now)` [`product_edited`]: only `category_id`, `purchase_unit`,
  `export_unit`, `factor`.
- `hide_product(conn, product_id, hidden: bool, *, actor, now)` [`hidden` or `shown`].
- `merge_products(conn, kept, other, *, actor, now)` [`product_merged`, subject the kept product, detail `{"other":
  id}`]: both live and different, else `ValueError`; `other.merged_into = kept`; `other`'s aliases are copied to
  `kept` (`source "merge"`, keeping their `raw`); open doubts between the two become `merged` with `answered_by =
  actor`. Prices stay on their rows: the table is append-only, so `kept` reads them through `family_ids` (R-C16,
  R-C17).
- `family_ids(conn, product_id)`: a recursive CTE over `merged_into`.
- `list_products(conn, *, hidden=False, offset=0, limit=9)`, `count_products(conn)`: visible and unmerged (or hidden
  and unmerged), by folded name.

Test cases:

- `add_product` → the product and one alias with its key; one audit row;
- `add_alias` twice with the same key → True then False, one alias, one `alias_added` audit row;
- `rename_product` → the name changes; `aliases` holds the old and the new name;
- `merge_products(a, b)` → `b.merged_into == a`; `live_product(b) == a`; `aliases(a)` holds `b`'s; `list_products`
  omits `b`; `family_ids(a)` → `[a, b]`;
- chain: merge `b` into `a`, then `a` into `c` → `family_ids(c)` → `{a, b, c}`; `live_product(b) == c`;
- `merge_products(a, a)` → `ValueError`; merging into a merged product → `ValueError`;
- an open doubt `(a, b)` → `merged` after the merge;
- `candidates` excludes hidden and merged products; with a dictionary whose filler adds `AGUA`, an alias `"Agua San
  Luis 1.5ML"` comes back with key `"LUIS SAN 1.5 L"`;
- `update_product(..., {"name": "x"})` → `ValueError`.

Test: `uv run pytest -q tests/integration/test_catalog_products.py`

## Step 12: Prices and doubts store `[worker]`

Files: `src/invoicebot/modules/catalog/prices.py` (new), `src/invoicebot/modules/catalog/doubts.py` (new),
`tests/integration/test_catalog_prices_doubts.py` (new).

`prices.py` (R-C17; inserts only):

- `add_price(conn, price: NewPrice, *, actor, now) -> Price` [`price_added` or `price_corrected`, subject
  `product:<id>`], with `NewPrice(product_id, party_id, amount: Decimal, currency, unit, priced_on, source,
  source_ref, includes_igv=False, corrects_id=None)`: a correction must name a price of the same product family and
  supplier that no other row corrects, else `ValueError`.
- `prices_for(conn, product_id) -> list[Price]`: the family's rows, by supplier short name, newest `priced_on` then
  `id` first, each with `corrected_by` (the id of the row correcting it, or None).
- `latest_prices(conn, product_id) -> list[Price]`: per supplier, the newest row not corrected.
- `suppliers_for(conn, product_id) -> list[int]`: party ids with a live price for the family, newest price first.
- `count_prices(conn, product_id) -> int`: the family's rows (CA-015's `{prices}`).

`doubts.py` (R-C14, R-C15):

- `add_doubts(conn, product_id, found: Sequence[DoubtCandidate]) -> int` (the table stores no time): one row per candidate, the pair
  ordered `(min, max)`, `ON CONFLICT (product_a, product_b) DO NOTHING`, so a pair answered `distinct` is never asked
  again; returns the rows added. No audit: the matcher's doubt is not a person's change.
- `next_doubt(conn, *, skip: Collection[int]) -> Doubt | None`: the open doubt with the highest score, then lowest
  id, not in `skip`, whose two products are both live and visible. An open doubt whose two products now resolve to
  the same live product is closed as `merged` on the way.
- `answer(conn, doubt_id, state: Literal["merged", "distinct"], *, actor, now)` [`doubt_answered`, subject
  `doubt:<id>`]; `count_open(conn) -> int`.

Test cases:

- a typed price → `prices_for` returns it with `corrected_by` None; one `price_added` audit row;
- a correction of it → `prices_for` shows both, the old one with `corrected_by` = the new id; `latest_prices` → the
  new one only; a second correction of the same old row → `ValueError`;
- a correction naming another supplier's price → `ValueError`;
- two suppliers' prices → `latest_prices` → one row each; `suppliers_for` → newest first;
- after `merge_products(a, b)`, `b`'s prices appear in `prices_for(a)` and `count_prices(a)`;
- `add_doubts(p2, [(p1, 0.95, "pack")])` → one row `(p1, p2)`; again → 0 added; after `answer(..., "distinct")`,
  `add_doubts` again → 0 added and `next_doubt` → None;
- three open doubts scored 0.8, 0.95, 0.8 → `next_doubt` order 0.95 then the two 0.8 by id; `skip` the first →
  the second;
- a doubt whose product was hidden → skipped by `next_doubt` and still `open`;
- an open doubt `(b, c)`, then `merge_products(a, b)` and `merge_products(c, a)` (b into a, then a into c; neither
  merge is between `b` and `c`, so neither closes the doubt) → `next_doubt` closes it as `merged`, since both resolve to `c`, and
  returns the next one;
- `count_open` counts only `open`.

Test: `uv run pytest -q tests/integration/test_catalog_prices_doubts.py`

## Step 13: The catalog's spec texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/texts_es.py` (new), `tests/unit/test_catalog_texts.py` (new).

1. `CATALOG = Catalog("CA-", {...})` with CA-001 to CA-022 exactly as spec §4 words them, `\n` as a real newline.
   CA-030 is E3b's. Part 2's copy steps add the mock-up's prompts and card lines as `CA-1xx` ids and the button
   labels as constants here.
2. Test cases:
   - every spec row `CA-0xx` except `CA-030` equals the catalog entry with each newline written as `\n` (`spec_rows`
     reads the spec text literally);
   - every catalog id is a spec row or `CA-1` followed by two digits;
   - every button-label constant is at most 20 characters (R-K16);
   - `merge([KERNEL, ADMIN_CATALOG, CATALOG])` raises nothing.

Test: `uv run pytest -q tests/unit/test_catalog_texts.py`

## Step 14: Supplier lookup and the daily recheck `[worker]`

Files: `src/invoicebot/modules/catalog/suppliers.py` (new), `tests/integration/test_catalog_suppliers.py` (new).

1. `async lookup_supplier(conn, port: SunatPort, text) -> Invalid | Existing | Unknown | Found | NoAnswer` (R-C5,
   R-C6, E-D022): `ruc_problem(text)` → `Invalid(reason)` before any lookup; `party_by_ruc` → `Existing(party)`; then
   `port.lookup_ruc`: a `Taxpayer` → `Found(SupplierFacts(..., address=direccion_fiscal, source="port"))`;
   `SunatNotFound` or `SunatInvalid` → `Unknown()` whatever the padrón holds (the port is authoritative);
   `SunatUnavailable` or `SunatBlocked` → `store.padron.lookup`: a row → `Found(SupplierFacts(..., address=None,
   source="padron"))`, none → `NoAnswer()`. The port call runs inside the caller's transaction (the message's); the
   fake answers at once and the adapter's timeout bounds it (E2a Step 4).
2. `flagged(estado, condicion) -> str | None`: None for `ACTIVO`/`HABIDO` (case-insensitive), else the first that
   differs, lower-cased (`"no habido"`, `"baja de oficio"`) (R-C7: the "⚠ {condición}" mark).
3. `verification_for(facts) -> str`: `verified` for `port`, `unverified` for `padron` (E-D022), and `unverified` for a
   supplier saved after `NoAnswer`.
4. `recheck_task(port: SunatPort, settings: CatalogSettings) -> ModuleTask` (R-C21), key `recheck`, `at` =
   `settings.recheck_at`. Its
   run: read `unverified_suppliers` in one `ctx.transaction()`; for each, outside any transaction,
   `port.lookup_ruc(ruc)`; on a `Taxpayer`, in a new `ctx.transaction()`: `update_party` with legal name, estado,
   condición, address, `sunat_checked_at = ctx.now()`, `verification "verified"` (actor `"bot"`, so the audit row
   reads `bot`), then `ctx.notify(conn, ctx.owner, "CA-009", record=<short name>, legal_name=…, estado=…,
   condicion=…)` with estado and condición lower-cased. `SunatNotFound` or `SunatInvalid` → left as is, logged with the
   party id only. `SunatUnavailable` or `SunatBlocked` → the run stops (SUNAT is down; tomorrow retries).
5. Test cases, with `catalog_fake_sunat()` and padrón rows from `catalog_db.add_padron` (an upsert, so the fixture
   may run before each case):
   - `"2000000001"` → `Invalid("tiene 10 dígitos; debe tener 11")`, `fake.calls == []`;
   - `"20000000010"` already stored → `Existing`, the port not called;
   - `"20000000001"` → `Found`, legal name `CAJAS EJEMPLO S.A.C.`, address `AV. EJEMPLO 120, LIMA`, source `port`;
   - `"20000000028"` (port unavailable, padrón row) → `Found`, source `padron`, address None;
   - `"20000000036"` (port unavailable, no padrón) → `NoAnswer`;
   - `"20000000079"` (unknown to the port, padrón row present) → `Unknown`;
   - `flagged("ACTIVO", "NO HABIDO")` → `"no habido"`; `flagged("BAJA DE OFICIO", "HABIDO")` → `"baja de oficio"`;
     `flagged("activo", "habido")` → None;
   - recheck: suppliers `20000000028` and `20000000036` unverified; the fake then clears `20000000028`'s failure →
     the run verifies `20000000028` (fields filled, `verification "verified"`, an audit row by `bot`) and queues one
     `CA-009` to the owner with heading `"Admin · <short name>"`; `20000000036` stays unverified;
   - recheck with the port failing `SunatUnavailable` for the first supplier → nothing changes, the second is not
     looked up (`fake.calls` has one lookup);
   - recheck with no unverified suppliers → no port call, no outbox row.

Test: `uv run pytest -q tests/integration/test_catalog_suppliers.py`

## Step 15: Search and `catalog.api` `[worker]`

Files: `src/invoicebot/modules/catalog/search.py` (new), `src/invoicebot/modules/catalog/api.py` (new),
`tests/integration/test_catalog_api.py` (new).

1. `search.py`: `async search(conn, text, *, kinds, offset=0, limit=9) -> list[Hit]` (R-C4): the folded text split
   into words, and a record matches when every word is in one of its columns, `catalog_fold(column) LIKE '%' || word
   || '%'` (with `%`, `_` and `\` in a word escaped), over supplier and customer `short_name`,
   `legal_name` and `ruc`, product `name` and alias `raw` (the hit is the live product), and category `name`. Hidden
   and merged records never match. Order: kind (`supplier`, `customer`, `product`, `category`), then folded title.
   `Hit.detail` is the legal name for parties, the category for products, `"{n} productos"` for categories. A text
   shorter than 2 characters after folding → `[]`.
2. `api.py` (R-C20; the only module E5 and E6 import). Each function takes `areas` first after `conn` and calls
   `require` (R-C18):
   - `search(conn, areas, text, *, offset=0, limit=9)`: `kinds` = the ones the areas may view (`view_suppliers`,
     `view_customers`, `view_products`; categories with `view_products`);
   - `get_supplier(conn, areas, party_id) -> Party | None` [`view_suppliers`], `get_customer` [`view_customers`],
     `get_product(conn, areas, product_id) -> Product | None` [`view_products`, returns the live product];
   - `suppliers_for_product(conn, areas, product_id) -> list[Party]` and `latest_prices(conn, areas, product_id) ->
     list[PriceLine]` [`view_prices`];
   - `create_product(conn, areas, request: ProductRequest, *, matching: Matching, actor, now) ->
     tuple[Product, Match]` [`add_product`]: normalises `request.name`, runs `match` on
     `candidates`; `exact` → the existing product, no write; `alias` → `add_alias` on it and that product (R-C14,
     logged by its audit row); `new` → `add_product`, then `add_doubts` (it takes no `now`);
   - `add_price(conn, areas, request: PriceRequest, *, actor, now) -> Price` [`add_price`]: `unit` is the product's
     `purchase_unit` (R-C17);
   - `OPEN_BUTTON_ID = "cat_open"` and `open_catalog(areas) -> Button | None`: `Button(id=OPEN_BUTTON_ID,
     title="Catálogo")` when `admin` is in the areas, else None (E3a's catalog screens are the admin's, E-D023).
   - `CatalogDenied` is re-exported.
3. Test cases:
   - `search(conn, {"admin"}, "bebidas")` with supplier `Bebidas Ejemplo SAC` and category `Bebidas` → a supplier hit
     then a category hit; `"BEBÍDAS"` → the same;
   - `search(..., "20000000010")` → the supplier; `"kola 2,25"` and `"inglesa kola"` → the product, found through its
     alias `"Kola inglesa 2,25 L x6"` (every word, any order); `"kola 3,00"` → no hit;
   - a hidden supplier and a merged product → not found; `"%"` → `[]`; `"a"` → `[]`;
   - 11 matching suppliers → `offset=0` gives 9, `offset=9` gives 2;
   - `search(conn, {"ventas"}, "bebidas")` → only the category hit (no supplier for Ventas);
   - `get_supplier(conn, {"ventas"}, id)` → `CatalogDenied`; `get_customer(conn, {"compras"}, id)` → `CatalogDenied`;
   - `latest_prices(conn, {"ventas"}, id)` → `CatalogDenied`; with `{"compras"}` → one line per supplier;
   - `create_product` of `"Inca Kola 500 ml paquete x12"` over P1 → `(P1, exact)`, no new row, no audit row;
   - `create_product` of `"Kola Inglés 2.25 L x6"` (key `INGLES KOLA 2.25 L X6`, 0.9767 against P2, same size and
     pack) over P2 → `(P2, alias)` and a new alias with that `raw`, one `alias_added` audit row;
   - `create_product` of `"FANTA KOLA INGLESA X 2.25 LT X 6 UN"` over P2 → a new product and one open doubt with P2,
     reason `similar` (its words hold all of P2's);
   - `create_product` of `"Inca Kola 500 ml caja x24"` → a new product and one open doubt with P1, reason `pack`;
   - `create_product(conn, {"ventas"}, ...)` → allowed; `add_price(conn, {"ventas"}, ...)` → `CatalogDenied`;
   - `add_price` → the row's `unit` is the product's `purchase_unit`;
   - `open_catalog({"admin"})` → the button; `open_catalog({"compras"})` → None.

Test: `uv run pytest -q tests/integration/test_catalog_api.py`

## Step 16: The catalog's import contract `[worker]`

Files: `.importlinter`.

R-C2 lands the contract R-K3 deferred. Import-linter checks only `invoicebot` modules, so third-party imports
(`psycopg`, `rapidfuzz`, `pydantic`, `yaml`) stay free.

1. Contract `modules-import-seams-only`, type `forbidden`, `allow_indirect_imports = True` (a module reaches
   `pipeline` only through `kernel`, which is allowed):
   - `source_modules = invoicebot.modules`;
   - `forbidden_modules`: every top-level `invoicebot` package of the R-K3 contract's list except `kernel`, and
     `invoicebot.sunat`, `invoicebot.store`, `invoicebot.channels`;
   - `ignore_imports`: `invoicebot.modules.** -> invoicebot.sunat.port`, `invoicebot.modules.** ->
     invoicebot.store.padron`, `invoicebot.modules.** -> invoicebot.channels.base` (the `Button` and
     `InboundMessage` a handler receives; R-C2 does not list it, but `ModuleContext.reply` takes `Button`s).
2. Contract `catalog-internals-private`, type `forbidden`, `allow_indirect_imports = True`: `source_modules =
   invoicebot.modules.admin`, `forbidden_modules = invoicebot.modules.catalog`. Part 2 Step 4 adds the ignore for
   `catalog.api` when admin first imports it.
3. Cases: `uv run lint-imports` passes with both contracts listed; a scratch line `from invoicebot.sunat.fake import
   FakeSunat` in `modules/catalog/suppliers.py` makes it fail naming `modules-import-seams-only` (checked by hand,
   not committed); `from invoicebot.extract.validate import is_valid_ruc` there fails the same way.

Test: `uv run lint-imports`

## Step 17: Merge part 1 `[inline: lane gate for part 2]`

Files: none.

Push `erp/catalog`, open the PR "feat: catalog data, rules and api (E3a, part 1)", run the repo's `py-code-reviewer`
on it, fix, and merge when `pr-ready` exits 0. Then `git switch -c erp/catalog-2 origin/main` in the same worktree
and start `docs/plan-erp-catalog-2.md`. Tell the coordinator the merge sha.

Test: `gh pr list --head erp/catalog --state merged --json number -q length` prints `1`.
