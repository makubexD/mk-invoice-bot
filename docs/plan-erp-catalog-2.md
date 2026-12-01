# Plan: ERP phase E3a · erp-catalog (part 2 of 2)

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp2a/spec.md` (R-C1, R-C3–R-C12, R-C15–R-C18, R-C21, R-C22; texts
CA-001–CA-022). Mock-ups: "Catalog and SUNAT lookups, screen by screen", part A (A1–A9); every prompt, button label,
list row and card line below is the mock-up's unless marked *(derived)*, and where the spec changed the mock-up the
spec wins. Part 1: `docs/plan-erp-catalog.md`, merged before this part starts.

Lane setup:

- Same worktree `~/WorkspaceMaku/Development/invoice-bot-wt/catalog`, branch `erp/catalog-2` from the `main` that
  holds part 1.
- In that shell: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_catalog_test`.
- Never touch the live bot, its database, its secrets or a deploy script. No test reaches the network.
- Steps 15 and 16 also need E2a's Step 7 (`invoicebot.sunat.factory.build_port`) on `main`; if it is not there when
  Step 14 is done, stop and tell the coordinator.

This part turns the catalog on: Admin gains "Catálogo", and the admin can keep suppliers, customers, products,
prices and categories and answer doubts from the chat on Telegram and WhatsApp (R-C22). The Compras and Ventas rows
"Catálogo" are E5 (E-D023), so the mock-up's Daniel and Ana screens are shown here to the admin, under the heading
`Admin`. The customer card's "Cotizaciones" and "Operaciones" lines are E5 and E6.

The capture session may still be changing these files. Read them, never edit them:

- `pipeline/*`, `rules/*`, `queue/outbox.py`
- `specs/05-open-questions.md`, `specs/06-business-rules.md`

Fixtures: the synthetic RUCs of part 1's table and `catalog_fake_sunat()` from `tests/integration/catalog_db.py`.

As part 1 shipped: `api.create_product(conn, areas, ProductRequest(...), matching=Matching(...), actor, now)` and
`api.add_price(conn, areas, PriceRequest(...), actor, now)`; both raise `ValueError` for a party that is not a
supplier. `doubts.answer` returns False, writing nothing, for a doubt already closed. `search` folds in SQL
(`catalog_fold`) and looks for the first 8 different words.

Channel limits (R-K16, R-C4, R-C22), for every screen below: up to 3 options are buttons, more are a list of at most
10 rows; a button or row title is at most 20 characters, cut by `row_title` with "…"; a text with buttons is at most
1024 characters. A list of records shows at most 9 rows plus "Más"; when the screen also has action rows, the records
take what is left of the 10 (for example 6 suppliers, "Más", "Nuevo proveedor", "Ocultos", "Volver"). Where a full
record name does not fit a row, the message above the list carries it.

Shapes several steps share. They are defined in the step named, and later steps use them as written here:

- `CatalogChat` in `tests/integration/catalog_chat.py`, Step 1: `CatalogChat(pool, tmp_path, channel, *, factories,
  deps, sender)`; `await chat.send(text)` and `await chat.press(button_id)` return the outbox rows that message
  queued as `Sent(text, buttons: tuple[Button, ...], rule_id)`; `chat.at(when)` sets the next payload's time. People:
  owner `o`, display name `Dueño` (Telegram 7, WhatsApp `51900000000`), and `daniel`, display name `Daniel` (sender,
  `compras` granted), with `marta` (display name `Marta`) in `k_people` for Step 8. `sent.texts_with(rule_id)`
  filters. Every flow test runs with `@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])`.
- `modules/catalog/ids.py`, Step 2: every button id the catalog sends, built as `cat_<screen>[_<action>][_<id>]`
  (record ids are integers, so an id stays far below Telegram's 64 bytes). Admin's "Volver" target is the literal
  `ad_menu`: admin answers any unknown `ad_` id with its menu, and the catalog may not import admin.
- `modules/catalog/format.py`, Step 2: `row_title(text) -> str`, `money(amount, currency) -> str` (`S/ 31.20`,
  `US$ 1,234.50`, `€ 10.00`), `currency_word(code)` (`soles`, `dólares`, `euros`), `month(d) -> "09/2026"`,
  `day(d) -> "28/11"`, `strike(text) -> str` (U+0336 after every character: outbound text is plain on both channels,
  D180, so the mock-up's struck-through price is drawn with combining marks), `numbered(lines) -> str`.
- `CatalogHandler(deps, settings, dictionary, roles)` in `modules/catalog/handler.py`, Step 2: routes a press by
  `ids.py` screen to a screen function `async (ctx, msg, arg) -> None`, and typed text by the focus `step`. The focus
  state is `{"screen": str, "page": int, "record": int | None, "draft": dict}`; each step below names the `step`
  values it adds. Screen functions live in `screens_<area>.py` files next to the handler.
- `api.build(erp, roles, deps) -> Module`: Step 3.

## Step 1: The catalog chat harness `[worker]`

Files: `tests/integration/catalog_chat.py` (new), `tests/integration/test_catalog_chat.py` (new).

1. `CatalogChat` as in the shared shapes, built like `tests/integration/test_erp_admin_channels.py` builds its door:
   `erp_wiring(pool, tmp_path, cfg, factories, deps=deps)` over an `erp.yaml` written to `tmp_path`, payloads built
   like that file's `_payload_telegram` and `_payload_whatsapp` (copied, not imported: test modules do not import
   each other), `persist` through the webhook intake, and the outbox read back after each message. The
   config is the example config with `owner.ruc = "20999999990"` and the two people above. An autouse fixture in the
   harness calls part 1's `clear_catalog` and clears `k_focus`.
2. Test cases, with a fake module `demo` (prefix `dm_`, area `admin`, command `demo`, handler replying `DM-001` with
   buttons `dm_a`, `dm_b`):
   - Telegram and WhatsApp: `send("/demo")` → one `Sent` with `rule_id` `DM-001` and the two buttons;
   - `press("dm_a")` → the handler sees `button_id == "dm_a"`;
   - `at(t)` → the inbound row's `received_at == t`;
   - the `deps` passed reach the factory.

Test: `uv run pytest -q tests/integration/test_catalog_chat.py`

## Step 2: Formats, button ids and the handler skeleton `[inline: user-facing formats and the handler's routing shape]`

Files: `src/invoicebot/modules/catalog/ids.py` (new), `src/invoicebot/modules/catalog/format.py` (new),
`src/invoicebot/modules/catalog/handler.py` (new), `tests/unit/test_catalog_format.py` (new).

1. `ids.py` and `format.py` as in the shared shapes.
2. `CatalogHandler` as in the shared shapes. Its screen table and focus-step table are module-level dicts in
   `handler.py`, filled by the decorators `@screen("<screen>")` and `@step("<step>")` that the `screens_<area>.py`
   modules apply; `api.py` imports each screens module so they register (Step 3 adds the first). A press whose screen
   is not in the table, and typed text with a focus step not in the table, open the `home` screen.
3. Test cases:
   - `row_title("Distribuidora Ejemplo Este")` → 20 characters ending in `…`; a 20-character text → unchanged;
   - `money(Decimal("31.2"), "PEN")` → `S/ 31.20`; `money(Decimal("1234.5"), "USD")` → `US$ 1,234.50`;
     `money(Decimal("10"), "EUR")` → `€ 10.00`;
   - `currency_word("PEN")` → `soles`, `"USD"` → `dólares`, `"EUR"` → `euros`;
   - `month(date(2026, 9, 3))` → `09/2026`; `day(date(2026, 11, 28))` → `28/11`;
   - `strike("S/ 1")` → each of the 4 characters followed by U+0336 (8 code points);
   - `numbered(["a", "b"])` → `"1. a\n2. b"`;
   - every id `ids.py` builds for a record id of 10^12 is at most 64 bytes and starts with `cat_`;
   - two functions decorated `@screen("x")` → `ValueError` naming `x` at import (a screen registered twice).

Test: `uv run pytest -q tests/unit/test_catalog_format.py`

## Step 3: The catalog module, its home and search `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/api.py`, `src/invoicebot/modules/catalog/screens_home.py` (new),
`src/invoicebot/modules/catalog/texts_es.py`, `tests/integration/test_catalog_home_channels.py` (new).

1. `api.build(erp, roles, deps)` (R-C1): `deps is None` → `ValueError("catalog needs the SUNAT port")`; settings from
   `CatalogSettings.from_erp(erp)` (a `ValidationError` is a `ValueError`, so bad settings turn ERP off with the
   existing log); `Module(name="catalog", area="admin", title="Catálogo", commands=(), button_prefix="cat_",
   handle=CatalogHandler(...), catalog=CATALOG, daily=(recheck_task(deps.sunat, settings),))`. `AVAILABLE` gains
   `"catalog"` in Step 15, together with the app's `deps`; until then the tests pass
   `factories={**AVAILABLE, "catalog": catalog.api.build}` to `CatalogChat` and `erp_wiring`.
2. Home, pressed through `cat_open` (A1, R-C3), heading `Admin · Catálogo` (`record="Catálogo"`), focus step `home`:
   CA-001 with the counts (`count_parties` per kind, `count_products`, `count_open`) and the list "Proveedores",
   "Clientes", "Productos", "Categorías", "Revisar dudas ({n})", "Volver". "Volver" is `ad_menu`.
3. Text typed on the home (R-C4), step `home`:
   - fewer than 2 characters → CA-104 "Escribe parte del nombre de un proveedor o producto.";
   - hits → CA-101 "Encontré:\n{lines}", lines `numbered` as "Proveedor · {short_name}", "Cliente · {short_name}",
     "Producto · {name}", "Categoría · {name} ({n} productos)"; rows: up to 7 hits (`row_title` of the name), "Más"
     when more, "Nuevo proveedor", "Volver"; "Más" pages by 7 within the same text;
   - no hit and the text is a valid RUC → the new-supplier lookup of Step 5 with that RUC;
   - no hit otherwise → CA-013 with "Crear producto" and "Buscar parecido" (A5);
   - "Buscar parecido" → products whose `similarity` to the text's `MergeKey` is at least 0.5, best first, up to 7:
     CA-102 *(derived)* `Parecidos a "{text}":\n{lines}` with those rows and "Volver"; none → CA-103 *(derived)* "No
     encontré nada parecido." with "Crear producto" and "Volver".
   A hit row opens that record's card (Steps 6, 8, 10, 12). "Crear producto" starts Step 9 with the typed text as the
   name proposal.
4. The three list screens (steps `suppliers`, `customers`, `products`): CA-105 *(derived)* "{title}: {count}. Escribe
   parte de un nombre para buscar." with the records' rows, "Más", "Nuevo proveedor" / "Nuevo cliente" / "Nuevo
   producto", "Ocultos", "Volver" (to the home). Text typed there searches that kind only. A supplier row whose
   supplier is flagged (R-C7) starts with "⚠ ".
5. `texts_es.py` gains CA-101–CA-105 and the labels above.
6. Test cases, on both channels, as the owner:
   - `press("cat_open")` → CA-001 with `Proveedores: 2 · Clientes: 1 · Productos: 3 · Dudas por revisar: 1` and the
     six rows in order, heading `Admin · Catálogo`, last row id `ad_menu`;
   - `press("ad_menu")` → `AD-001`;
   - type "bebidas" → CA-101 with "1. Proveedor · Bebidas Ejemplo" and "2. Categoría · Bebidas (2 productos)", rows
     the two names, "Nuevo proveedor", "Volver";
   - type "zzz" → CA-013 `No tengo "zzz". ¿Lo creo?` with "Crear producto" and "Buscar parecido";
   - products `INCA KOLA 500ML PQ X 12`, `Kola Inglesa 2.25 L · caja x6`, `Panetón 900 g caja x6`: type "kola inca
     600 ml" (key `INCA KOLA 600 ML`; no product holds `600`, so search finds nothing) → CA-013 → "Buscar parecido" →
     CA-102 listing the Inca Kola product (0.8333) then Kola Inglesa (0.5789), not the Panetón (0.375);
   - type "x" → CA-104;
   - 12 suppliers → "Proveedores" shows 6 rows, "Más", "Nuevo proveedor", "Ocultos", "Volver" (10 rows); "Más" → the
     next 6;
   - every row title of every reply in this file is at most 20 characters and no reply has more than 10 rows;
   - `daniel` (compras, not admin) presses `cat_open` → `K-002`;
   - `api.build(erp, roles, None)` → `ValueError`; `erp.yaml` with `modules: {catalog: {alias_threshold: 2}}` →
     `erp_wiring` returns None.

Test: `uv run pytest -q tests/integration/test_catalog_home_channels.py tests/unit/test_catalog_texts.py`

## Step 4: Admin's "Catálogo" row `[worker]`

Files: `src/invoicebot/modules/admin/handler.py`, `src/invoicebot/modules/admin/api.py`,
`tests/integration/test_erp_admin_channels.py`, `.importlinter`.

1. `admin.build(erp, roles, deps)` passes `AdminHandler(roles, catalog_enabled="catalog" in erp.enabled)`.
   In `test_erp_admin_channels.py`, every `erp_wiring(db_pool, tmp_path, cfg, AVAILABLE)` call passes
   `deps=ModuleDeps(catalog_fake_sunat(), "20999999990")` (`20999999990` is allowlisted in
   `tests/synthetic_rucs.txt` and its check digit is valid); the catalog-enabled cases pass
   `{**AVAILABLE, "catalog": catalog.api.build}` as the factories (the catalog joins `AVAILABLE` in Step 15).
2. Admin's menu (AD-001, R-C3) becomes "Personas", "Permisos", "Catálogo", "Salir" when the catalog is enabled: four
   options, so a list (R-K16). The "Catálogo" row is `catalog.api.open_catalog(ctx.areas)` (id `cat_open`, title
   "Catálogo"); the front door routes its press to the catalog by prefix. Without the catalog the menu stays the three
   buttons of E1a/E1b. Add `MENU_BUTTON = f"{PREFIX}menu"` as the documented id of the menu (it already falls through
   to `_menu`).
3. `.importlinter`, contract `catalog-internals-private`: `ignore_imports = invoicebot.modules.admin.** ->
   invoicebot.modules.catalog.api`.
4. Test cases, on both channels:
   - catalog enabled: `/admin` → `AD-001` with the four rows in that order, the third id `cat_open`;
   - catalog not enabled → the three buttons as before;
   - pressing "Catálogo" → CA-001;
   - `uv run lint-imports` passes; a scratch `from invoicebot.modules.catalog.handler import CatalogHandler` in
     `admin/handler.py` fails it (checked by hand, not committed).

Test: `uv run pytest -q tests/integration/test_erp_admin_channels.py && uv run lint-imports`

## Step 5: A new supplier `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/screens_suppliers.py` (new), `src/invoicebot/modules/catalog/handler.py`,
`src/invoicebot/modules/catalog/texts_es.py`, `tests/integration/test_catalog_supplier_new_channels.py` (new).

A2, R-C5–R-C8. Steps `sup_ruc`, `sup_pick_ruc`, `sup_flagged`, `sup_name`, `sup_categories`. Heading `Admin ·
Catálogo` until the supplier has a short name, then `Admin · {short_name}`.

1. "Nuevo proveedor" → CA-002 "Envíame su RUC, o reenvíame un correo suyo (saco el RUC de la firma o de su factura)."
2. The reply: text of at most 15 characters made of digits, spaces and dashes is a typed RUC; anything longer is a
   forwarded email, read with `rucs_in_text(text, exclude=company_ruc)`: none → CA-004; one → used; several → CA-110
   *(derived)* "Encontré varios RUC. ¿Cuál es el del proveedor?" with one row per RUC and "Volver". A forward that
   carries a file is capture's (R-K8 sends every attachment there); only its text reaches the catalog.
3. `lookup_supplier`:
   - `Invalid(reason)` → CA-003 (`Ese RUC no es válido (tiene 10 dígitos; debe tener 11). Envíamelo de nuevo.`; the
     mock-up's wording is replaced by the spec's), step stays `sup_ruc`;
   - `Existing(party)` → CA-006 `Ese RUC ya es {short_name} (desde {since}).` with `since` = `month(created_at)`, then
     the supplier card (Step 6) in the same reply. The spec opens the card; the mock-up's "Ver ficha" / "Otro RUC"
     buttons are dropped;
   - `Unknown` → CA-005, step stays `sup_ruc`;
   - `Found(facts)` with `flagged(...)` → CA-008 with "Guardar igual" and "No guardar" (step `sup_flagged`); "No
     guardar" → CA-111 *(derived)* "No lo guardé." and the supplier list; "Guardar igual" → as unflagged;
   - `Found(facts)` → CA-010 `{legal_name}\nSUNAT: {estado}, {condicion} · {address}\n¿Con qué nombre corto lo
     llamamos?` (estado and condición lower-case; a padrón answer has no address and shows `dirección pendiente`
     *(derived)*), buttons: `suggest_short_name(legal_name)` and "Escribir otro" (step `sup_name`);
   - `NoAnswer` → CA-007, step `sup_name`, the typed reply is the short name.
4. `suggest_short_name(legal_name)` (in `screens_suppliers.py`): drops `S.A.C.`, `SAC`, `S.A.`, `SA`, `S.R.L.`,
   `SRL`, `E.I.R.L.`, `EIRL`, `S.A.A.`, title-cases the rest and cuts to 20 characters on a word boundary:
   `CAJAS EJEMPLO S.A.C.` → `Cajas Ejemplo`. "Escribir otro" → CA-112 *(derived)* "¿Con qué nombre corto lo
   llamamos?"; a typed name is trimmed, 1 to 40 characters, else CA-112 again.
5. Categories (step `sup_categories`): CA-113 "Categorías:" with a toggle row per catalog category (`✓ Embalaje` when
   marked), up to 8 per page, "Más", "Listo". "Listo" with none marked → CA-114 *(derived)* "Marca al menos una
   categoría." and the same rows. No category exists at all → CA-115 *(derived)* "Aún no hay categorías. Créalas en
   Catálogo → Categorías." and nothing is saved.
6. "Listo" → `add_supplier` with the facts (`verification_for`, `checked_at = ctx.now` for a port answer, None
   otherwise) → CA-011 `Guardado en {categories}. Falta: {missing}.` with "Agregar contacto", "Ver ficha", "Listo";
   `missing` joins, in this order, "verificación en SUNAT" (unverified), "correo de cotizaciones", "contactos". A
   flagged supplier then gets CA-116 "Guardado con la marca ⚠ {condicion}. Se verá al pedirle cotización." in the
   same reply. "Agregar contacto" → Step 7; "Ver ficha" → Step 6; "Listo" → the supplier list.
7. Test cases, on both channels (owner):
   - `20000000001` → CA-010 with `CAJAS EJEMPLO S.A.C.`, `SUNAT: activo, habido · AV. EJEMPLO 120, LIMA`, buttons
     "Cajas Ejemplo" and "Escribir otro" → "Cajas Ejemplo" → CA-113 → toggle "Embalaje" → "Listo" → CA-011 `Guardado
     en Embalaje. Falta: correo de cotizaciones, contactos.`, heading `Admin · Cajas Ejemplo`; the stored supplier is
     `verified` with `sunat_checked_at` = the message time; one `supplier_added` audit row by `o`;
   - `20000000010` (stored) → CA-006 `Ese RUC ya es Bebidas Ejemplo (desde 03/2025).` and the card;
   - `2000000001` → CA-003 with `tiene 10 dígitos; debe tener 11`; then `20000000002` → CA-003 with `el dígito
     verificador no cuadra`; the port is never called;
   - `20000000079` → CA-005, nothing saved;
   - `20000000028` → CA-010 with `PALLETS EJEMPLO E.I.R.L.` and `dirección pendiente` → saved `unverified`, CA-011's
     `Falta` starts with `verificación en SUNAT`;
   - `20000000036` → CA-007 → "Pallets Ejemplo" → categories → saved `unverified` with no legal name;
   - `20000000044` → CA-008 → "Guardar igual" → CA-010 → … → CA-011 then CA-116 `Guardado con la marca ⚠ no habido.
     Se verá al pedirle cotización.`; "No guardar" instead → CA-111, nothing saved;
   - a forwarded email text holding `20000000001` and the company's `20999999990` → CA-010 for `20000000001`; one
     holding `20000000001` and `20000000044` → CA-110 with both rows; one with none → CA-004;
   - "Listo" with nothing marked → CA-114;
   - the daily recheck (part 1) after the `20000000036` case, with the fake answering → CA-009 to the owner.

Test: `uv run pytest -q tests/integration/test_catalog_supplier_new_channels.py`

## Step 6: The supplier card and its fields `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/screens_suppliers.py`, `src/invoicebot/modules/catalog/texts_es.py`,
`tests/integration/test_catalog_supplier_card_channels.py` (new).

A3, R-C7, R-C8. Steps `sup_card`, `sup_edit_name`, `sup_email`, `sup_currency`, `sup_terms`, `sup_bank_name`,
`sup_bank_account`, `sup_bank_currency`, `sup_categories`. Heading `Admin · {short_name}`.

1. CA-120 the card, one line each:
   `{flag}{legal_name} · RUC {ruc}` / `SUNAT: {estado}, {condicion} (revisado {checked})` / `Categorías:
   {categories}` / `Cotizaciones: {quote_email}` / `Moneda: {currency_word} · Condiciones: {terms}` / `Cuenta
   bancaria: {bank}` / `Contactos: {contacts}` / `Sedes: {branches}` / `Productos: {products} · último precio
   {last_price}`. `flag` is `"⚠ {condición}\n"` for a flagged supplier (R-C7), else empty. An unverified supplier's
   SUNAT line reads `SUNAT: sin verificar` *(derived)*, with the padrón's estado and condición after it when it has
   them. An empty field is `—`; no bank is `— (opcional)`; a bank is `{bank} ···{last 4 of the account}`; contacts
   are `Eva (ventas)` joined by `, `; branches `Norte (anexo 0003)` or `Norte (sin anexo)`; `{products}` counts the
   products with a live price from this supplier and `{last_price}` is the `month` of the newest, the clause dropped
   when there is none. No legal name (saved after `NoAnswer`) → the first line is `RUC {ruc}`.
2. Rows (10): "Editar", "Contactos", "Sedes", "Categorías", "Productos y precios", "Correo cotizaciones", "Moneda y
   términos", "Cuenta bancaria", "Ocultar proveedor", "Volver" (to the supplier list).
3. "Editar" → CA-112 → `update_party(short_name)` → CA-121 *(derived)* "Guardado." and the card.
   "Categorías" → Step 5's toggle list, pre-marked → `set_party_categories` → CA-121 and the card.
   "Correo cotizaciones" → CA-122 *(derived)* "Correo de cotizaciones:"; a reply not matching
   `^[^@\s]+@[^@\s]+\.[^@\s]+$` → CA-123 *(derived)* "Ese correo no parece válido. Envíamelo de nuevo."; else saved
   lower-cased → CA-121 and the card.
   "Moneda y términos" → CA-124 "Moneda:" with "Soles", "Dólares", "Euros" → CA-125 *(derived)* `Condiciones (por
   ejemplo "50 % adelanto, saldo a la entrega"), o "no":` → saved (`"no"` clears) → CA-121 and the card.
   "Cuenta bancaria" → CA-126 *(derived)* "Banco:" → CA-127 *(derived)* "Número de cuenta:" → CA-128 *(derived)*
   "Moneda de la cuenta:" with "Soles", "Dólares", "Euros" → `bank` saved → CA-121 and the card.
   "Productos y precios" → the products with a live price from this supplier as rows (up to 8, "Más", "Volver"); a
   row opens the product card (Step 10).
   "Ocultar proveedor" → Step 13.
4. Each save writes one `supplier_edited` audit row with the changed fields (R-C19).
5. Test cases, on both channels (owner), supplier `Bebidas Ejemplo` (`20000000010`, verified 28/11, category
   Bebidas, contact Eva (Ventas), branch Norte anexo 0003, one price 09/2026):
   - its card → CA-120 with `BEBIDAS EJEMPLO S.A.C. · RUC 20000000010`, `SUNAT: activo, habido (revisado 28/11)`,
     `Contactos: Eva (ventas)`, `Sedes: Norte (anexo 0003)`, `Productos: 1 · último precio 09/2026`, `Cuenta
     bancaria: — (opcional)`, and the ten rows;
   - a no-habido supplier's card starts `⚠ no habido`; its row in "Proveedores" starts `⚠ `;
   - "Correo cotizaciones" → "ventas@bebidas-ejemplo.example" → CA-121, card line `Cotizaciones:
     ventas@bebidas-ejemplo.example`, one audit row with `{"fields": {"quote_email": …}}`; "no-es-correo" → CA-123;
   - "Moneda y términos" → "Dólares" → "50 % adelanto, saldo a la entrega" → card `Moneda: dólares · Condiciones: 50 %
     adelanto, saldo a la entrega`;
   - "Cuenta bancaria" → "Banco A" → "0011001234" → "Soles" → card `Cuenta bancaria: Banco A ···1234`;
   - "Editar" → "Bebidas Norte" → heading `Admin · Bebidas Norte`;
   - "Productos y precios" → one row, which opens the product card.

Test: `uv run pytest -q tests/integration/test_catalog_supplier_card_channels.py`

## Step 7: Contacts and branches `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/screens_suppliers.py`, `src/invoicebot/modules/catalog/texts_es.py`,
`tests/integration/test_catalog_contacts_branches_channels.py` (new).

A3, R-C9. Steps `con_name`, `con_role`, `con_role_typed`, `con_reach`, `br_name`, `br_address`, `br_services`,
`br_anexo`. Heading `Admin · {short_name}`.

1. "Contactos" → CA-130 *(derived)* "Contactos:\n{lines}" (`Eva (ventas) · ventas@… · 999 000 001`, or "Aún no hay
   contactos." *(derived)*) with "Agregar contacto" and "Volver" (to the card).
2. "Agregar contacto" → CA-131 "Nombre:" → CA-132 "Cargo:" with "Ventas", "Despacho", "Otro" ("Otro" → CA-133
   *(derived)* "¿Qué cargo?", typed) → CA-134 `Correo y celular (uno por línea, o "no"):` → each line holding `@` is
   the email, a line of 6 to 15 digits once spaces, dashes and one leading `+` are dropped is the phone, `no` is
   neither; another line → CA-135 *(derived)* `No entendí esa línea. Envíame el correo y el celular, uno por línea, o
   "no".` → `add_contact` → CA-136 "Contacto {name} ({role}) guardado." (role lower-case) and the contacts screen.
3. "Sedes" → CA-137 *(derived)* "Sedes:\n{lines}" (`Norte (anexo 0003) · Paletizado`, or "Aún no hay sedes."
   *(derived)*) with "Agregar sede" and "Volver".
4. "Agregar sede" → CA-138 *(derived)* "Nombre de la sede:" → CA-139 *(derived)* `Dirección, o "no":` → CA-140
   *(derived)* "Servicios:" with toggle rows "Carga de contenedor", "Paletizado", "Almacenaje" and "Listo" (four
   options, a list; none marked is allowed) → anexo (R-C9): `deps.sunat.lookup_ruc(company_ruc)`; its establishments
   → CA-141 *(derived)* "¿Qué anexo de tu Ficha RUC es?\n{lines}" (lines `0003 · {direccion}` in full) with one row
   per establishment (`row_title`, up to 8) and "Sin anexo aún"; any `SunatPortError` → CA-142 *(derived)* "No pude
   leer tus anexos ahora; la guardo sin anexo." and no question. → `add_branch` → CA-143 *(derived)* "Sede {name}
   guardada." and the branches screen. (A new anexo registered in SOL is E6.)
5. Test cases, on both channels (owner), supplier `Bebidas Ejemplo`:
   - "Contactos" → "Agregar contacto" → "Jorge" → "Despacho" → "jorge@bebidas-ejemplo.example\n999 000 002" →
     CA-136 `Contacto Jorge (despacho) guardado.`; the contact has that email and phone `999000002`; one
     `contact_added` audit row;
   - "Otro" → "Gerente" → "no" → stored with role `Gerente`, no email, no phone;
   - "hola" as the reach line → CA-135;
   - "Agregar sede" → "Norte" → "Av. Norte 1, Lima" → toggle "Paletizado" → "Listo" → CA-141 with `0001` and `0003`
     → `0003` row → CA-143; the branch has anexo `0003` and services `["Paletizado"]`;
   - the same with "Sin anexo aún" → anexo None;
   - the company lookup failing `SunatUnavailable` → CA-142 after "Listo", branch saved without anexo;
   - the card's `Sedes:` line shows the new branch.

Test: `uv run pytest -q tests/integration/test_catalog_contacts_branches_channels.py`

## Step 8: Customers `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/screens_customers.py` (new), `src/invoicebot/modules/catalog/handler.py`,
`src/invoicebot/modules/catalog/texts_es.py`, `tests/integration/test_catalog_customers_channels.py` (new).

A4, R-C10 (no SUNAT lookup). Steps `cus_name`, `cus_country`, `cus_country_typed`, `cus_tax`, `cus_address`,
`cus_currency`, `cus_email`, `cus_reps`, `cus_edit`.

1. "Nuevo cliente" → CA-150 "Nombre de la empresa:" (heading `Admin · Catálogo`) → CA-151 "País:" with "España",
   "Estados Unidos", "Otro" ("Otro" → CA-152 *(derived)* "¿Qué país?", typed; the fixed list is these two, R-C10) →
   CA-153 `Número fiscal (NIF/VAT), o "no":` → CA-154 "Dirección (sale en el packing list como consignatario):" →
   CA-155 "Moneda:" with "USD", "EUR", "PEN" → `add_customer` → CA-156 "Guardado. Falta: {missing}." (heading `Admin
   · {name}`; `missing` is "correos" and "representante" joined with " y ", each only while absent) with "Agregar
   correo", "Representante", "Listo".
2. CA-157 the card: `{NAME} · {country} · {tax_label} {tax_id}` (`NIF` for España, `VAT` otherwise; the clause
   dropped without a tax id) / `{address}` / `Moneda: {currency} · Incoterm en cotizaciones: EXW` / `Correos:
   {emails}` / `Representante: {reps}` (display names joined by `, `; empty `—`). Rows: "Editar", "Correos",
   "Representante", "Ocultar cliente", "Volver".
3. "Correos" → CA-158 *(derived)* "Correos:\n{lines}" with "Agregar correo" and "Volver"; "Agregar correo" → CA-159
   *(derived)* "Correo:" → Step 6's check (CA-123) → added to `emails` → CA-121 and the card.
4. "Representante" → CA-160 *(derived)* "¿Quién lo representa?" with a toggle row per active person (`✓ Marta` when
   linked), up to 8, "Más", "Listo" → `set_reps` → CA-121 and the card. The representative is invited as a person
   through Admin → Personas first (A4).
5. "Editar" → rows "Nombre", "País", "Número fiscal", "Dirección", "Moneda", "Volver", each re-asking its prompt
   above → CA-121 and the card; one `customer_edited` audit row per change.
6. Test cases, on both channels (owner, active person `marta` in `k_people`):
   - "Clientes" → "Nuevo cliente" → "Hostelería Ejemplo SL" → "España" → "B00000000" → "Calle Ejemplo 10, Madrid" →
     "USD" → CA-156 `Guardado. Falta: correos y representante.` with the three buttons; heading `Admin · Hostelería
     Ejemplo SL`;
   - "Agregar correo" → "compras@hosteleria-ejemplo.example" → card line `Correos:
     compras@hosteleria-ejemplo.example`;
   - "Representante" → toggle Marta → "Listo" → card line `Representante: Marta`;
   - the card's first line `HOSTELERÍA EJEMPLO SL · España · NIF B00000000` and `Moneda: USD · Incoterm en
     cotizaciones: EXW`;
   - "Otro" → "Chile" → "no" → card first line `… · Chile` with no tax clause;
   - "Editar" → "Moneda" → "EUR" → `Moneda: EUR`, one `customer_edited` row.

Test: `uv run pytest -q tests/integration/test_catalog_customers_channels.py`

## Step 9: A new product and its units `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/screens_products.py` (new), `src/invoicebot/modules/catalog/handler.py`,
`src/invoicebot/modules/catalog/texts_es.py`, `tests/integration/test_catalog_product_new_channels.py` (new).

A5, R-C12, R-C14. Steps `prod_name`, `prod_category`, `prod_buy`, `prod_export`, `prod_export_typed`, `prod_factor`.

1. "Nuevo producto" or "Crear producto" → CA-161 "Nombre completo:" (from CA-013, the searched text is offered as a
   button `row_title(text)` beside the question *(derived)*).
2. The name (2 to 80 characters) is normalised and matched against `candidates` before anything is asked:
   - `exact` → CA-162 *(derived)* `Ya lo tengo: "{name}".` and that product's card (Step 10);
   - `alias` → `add_alias` (`source "typed"`), CA-162 and the card;
   - `new` → CA-163 *(derived)* "¿En qué categoría?" with category rows (up to 8, "Más"); the mock-up's flow does
     not show this question, but a product has exactly one category (R-C11, R-C12).
3. → CA-164 "¿Cómo lo compras?" with "Caja", "Paquete", "Unidad" → CA-165 "¿Cómo lo exportas?" with "Igual", "Caja
   master", "Otro" ("Otro" → CA-166 *(derived)* "¿Cuál es la unidad de exportación?", typed, lower-cased). "Igual" →
   factor 1, nothing more asked. A different unit → CA-167 "¿Cuántas {purchase_plural} por {export}?"
   (`unidad`→`unidades`, `caja`→`cajas`, `paquete`→`paquetes`): an integer 1 to 10000, else CA-168 *(derived)*
   "Escribe un número entero, por ejemplo 30.".
4. → `api.create_product(ctx.conn, ctx.areas, …, source="typed")` → CA-014 `Creado en {category}. Compra:
   {purchase_unit} · Exporta: {export}.` with heading `Admin · {name}`; `export` is `caja master x30` when the factor
   is above 1, else the export unit. When doubts were added, CA-169 *(derived)* `Se parece a "{other}"; quedó como
   duda en Catálogo → Revisar dudas.` follows for the first one.
5. Units are stored lower-case: `unidad`, `caja`, `paquete`, `caja master`.
6. Test cases, on both channels (owner), products P1 `INCA KOLA 500ML PQ X 12` and P2 `Kola Inglesa 2.25 L · caja x6`
   existing, category `Panetones y dulces` existing:
   - type "turron 450" on the home → CA-013 → "Crear producto" → CA-161 → "Turrón 450 g" → CA-163 → "Panetones y
     dulces" → "Unidad" → "Caja master" → CA-167 `¿Cuántas unidades por caja master?` → "30" → CA-014 `Creado en
     Panetones y dulces. Compra: unidad · Exporta: caja master x30.`; the product has factor 30;
   - "Igual" → no factor question, factor 1, CA-014 `… Exporta: unidad.`;
   - "Otro" → "pallet" → CA-167 `¿Cuántas unidades por pallet?`;
   - "treinta" → CA-168;
   - "Inca Kola 500 ml paquete x12" → CA-162 and P1's card, no new product;
   - "Kola Inglés 2.25 L x6" (alias of P2 at 0.9767) → CA-162 and P2's card; P2 gains that alias;
   - "FANTA KOLA INGLESA X 2.25 LT X 6 UN" → CA-163 (a new product, never an alias of P2: its words hold all of P2's)
     → … → CA-014 then CA-169 naming P2's name;
   - "Inca Kola 500 ml caja x24" → … → CA-014 then CA-169 naming P1's name; one open doubt.

Test: `uv run pytest -q tests/integration/test_catalog_product_new_channels.py`

## Step 10: The product card, rename, units, category and merge `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/screens_products.py`, `src/invoicebot/modules/catalog/texts_es.py`,
`tests/integration/test_catalog_product_card_channels.py` (new).

A5, R-C16. Steps `prod_card`, `prod_rename`, `prod_merge_search`, `prod_merge_confirm`, and Step 9's unit steps.
Heading `Admin · {name}`.

1. CA-170 the card: `Categoría: {category}` / `Compra: {purchase} · Exporta: {export} · factor {factor}` /
   `También escrito como: {aliases}` (the family's alias `raw` texts other than the name, quoted, joined by `, `, at
   most 5; the line dropped when none) / one line per `latest_prices` row `{supplier} · {money} ({month})`, or
   "Sin precios aún." *(derived)*. Rows: "Precios", "Cambiar nombre", "Unidades", "Categoría", "Unir con otro",
   "Ocultar", "Volver".
2. "Cambiar nombre" → CA-171 *(derived)* "Nuevo nombre:" → `rename_product` → CA-172 *(derived)* `Ahora se llama
   "{name}". El nombre anterior queda como alias.` and the card.
   "Unidades" → CA-164, CA-165, CA-167 as in Step 9 → `update_product` → CA-121 and the card.
   "Categoría" → CA-163 → `update_product` → CA-121 and the card.
3. "Unir con otro" → CA-173 "¿Con cuál? Escribe parte del nombre." → a product search without this product → CA-174
   *(derived)* "Productos:\n{lines}" with their rows (up to 8, "Más", "Volver"); none → CA-103 → a row → CA-015
   `Queda "{kept}". El otro nombre pasa a alias y sus {prices} precios se suman al historial. ¿Unir?` (`kept` = the
   card's product, `prices` = `count_prices` of the other) with "Unir" and "Cancelar" → "Unir" → `merge_products`
   → CA-021 `Unidos como "{kept}". Los dos nombres quedan como alias; la próxima vez lo reconozco solo.` and the card;
   "Cancelar" → the card.
4. Test cases, on both channels (owner):
   - P2 with aliases `Kola Inglés 2.25 L x6` and `Kola inglesa 2,25 L`, prices from Bebidas Ejemplo S/ 31.20
     (09/2026) and Distribuidora Norte S/ 32.00 (06/2026) → CA-170 with `También escrito como: "Kola Inglés 2.25 L
     x6", "Kola inglesa 2,25 L"`, `Bebidas Ejemplo · S/ 31.20 (09/2026)` and `Distribuidora Norte · S/ 32.00
     (06/2026)`;
   - a second product `Kola Inglesa 2,25 L paquete` with 2 prices of its own, from Comercial Ejemplo S/ 29.90
     (10/2026) and S/ 30.40 (07/2026): "Unir con otro" → "kola 2,25" → CA-174 with `Kola Inglesa 2,25 L paquete` →
     that row → CA-015 `Queda "Kola Inglesa 2.25 L · caja x6". El otro nombre pasa a alias y sus 2 precios se suman al
     historial. ¿Unir?` → "Unir" → CA-021; the other product no longer lists; P2's card adds `Comercial Ejemplo · S/
     29.90 (10/2026)` and `count_prices(P2)` is 4;
   - "Cancelar" → the card, nothing merged;
   - "Cambiar nombre" → "Kola Inglesa 2.25 L x6" → CA-172; searching the old name still finds the product;
   - "Unidades" → "Paquete" → "Igual" → card `Compra: paquete · Exporta: paquete · factor 1`.

Test: `uv run pytest -q tests/integration/test_catalog_product_card_channels.py`

## Step 11: Prices `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/screens_prices.py` (new), `src/invoicebot/modules/catalog/handler.py`,
`src/invoicebot/modules/catalog/texts_es.py`, `tests/integration/test_catalog_prices_channels.py` (new).

A6, R-C17. Steps `price_supplier`, `price_supplier_search`, `price_amount`, `price_fix_pick`, `price_fix_amount`.
Heading `Admin · {name} · precios`.

1. "Precios" → CA-180 "{lines}": per supplier (short name on its own line), its rows from `prices_for`, each `·
   {money} · {month} · {source}`; `source` is `respuesta a {ref}` (quotation), `factura {ref}` (invoice), `escrito por
   {name}` (typed), `carga inicial` (first load); a corrected row is `· {strike(money)} · {month} · corregido por
   {name} el {day}` (the correcting row's creator and creation day). At most 20 lines, and fewer when the sent text
   (heading included, each U+0336 counted as a character) would pass 1024 characters, the channel limit above: lines
   are added while the text plus the closing `…y {n} más.` *(derived)* still fits, then that closing line. Buttons "Agregar precio", "Corregir", "Volver" (to the card). No price → CA-181 *(derived)* "Sin
   precios aún." with "Agregar precio" and "Volver".
2. "Agregar precio" → CA-182 "¿Proveedor?" with `suppliers_for` rows (up to 7), "Otro proveedor", "Volver"; "Otro
   proveedor" → CA-183 *(derived)* "Escribe parte del nombre del proveedor." → supplier search rows → a supplier →
   CA-184 "Precio por {unit}, sin IGV, en {currency_word}:" (`unit` the purchase unit, currency the supplier's) → the
   reply without `S/`, `US$`, `€` and spaces, a comma read as the decimal point, a `Decimal` above 0 and below 10^8
   with at most 4 decimals, else CA-185 *(derived)* "Escribe solo el precio, por ejemplo 119.90." → `api.add_price`
   (`source "typed"`, `priced_on` = the message's date in `ctx.timezone`, `includes_igv` False) → CA-016 `Guardado:
   {supplier} · {money} · {month} · escrito por {name}.` and the prices screen.
3. "Corregir" → CA-186 *(derived)* "¿Qué precio corriges?" with one row per uncorrected row (`{supplier}
   {money}` cut by `row_title`, newest first, up to 8, "Más") → CA-187 *(derived)* "Precio correcto por {unit}, sin
   IGV, en {currency_word}:" → `add_price(corrects_id=…)` → CA-188 *(derived)* "Corregido: {supplier} · {money} ·
   {month}. El anterior queda tachado." and the prices screen.
4. Test cases, on both channels (owner), product `Panetón 900 g · caja x6` (purchase unit `caja`), Dulces Ejemplo S/
   118.00 (09/2026, quotation `RK-2026-009`), S/ 112.50 (10/2025, invoice `E001-31`), Panificadora Ejemplo S/ 121.50
   (10/2025, typed by `daniel`) and S/ 12.15 corrected by `daniel` on 03/11:
   - "Precios" → CA-180 with `Dulces Ejemplo`, `· S/ 118.00 · 09/2026 · respuesta a RK-2026-009`, `· S/ 112.50 ·
     10/2025 · factura E001-31`, `Panificadora Ejemplo`, `· S/ 121.50 · 10/2025 · escrito por Daniel` and `· {strike("S/
     12.15")} · 10/2025 · corregido por Daniel el 03/11`;
   - "Agregar precio" → "Dulces Ejemplo" → CA-184 `Precio por caja, sin IGV, en soles:` → "119,90" → CA-016
     `Guardado: Dulces Ejemplo · S/ 119.90 · 11/2026 · escrito por Dueño.` at a message time in 11/2026; the stored amount is `119.9000`, `includes_igv` False;
   - "abc" → CA-185; "0" → CA-185;
   - "Corregir" → the S/ 119.90 row → "118.90" → CA-188; the prices screen strikes S/ 119.90;
   - no prices → CA-181;
   - 20 prices of one supplier, each corrected (20 struck rows and their 20 corrections, `corregido por Daniel`) →
     CA-180's sent text, heading included, is at most 1024 characters and ends with `…y {n} más.` for the rows left
     out;
   - the database still refuses `UPDATE` on `catalog_prices` after these flows (part 1's trigger).

Test: `uv run pytest -q tests/integration/test_catalog_prices_channels.py`

## Step 12: Categories `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/screens_categories.py` (new), `src/invoicebot/modules/catalog/handler.py`,
`src/invoicebot/modules/catalog/texts_es.py`, `tests/integration/test_catalog_categories_channels.py` (new).

A7, R-C11. Admin only (R-C18 `categories`). Steps `cat_group`, `cat_name`, `cat_pick`, `cat_rename`, `cat_move`.
Heading `Admin · Categorías`.

1. "Categorías" → CA-190 "{lines}": per `catalog` group, `{group}: {category} ({n}), …`; per `expenses` group (E4's),
   `{group} (solo Gastos): {category}, …`. Rows: "Nueva categoría", "Cambiar nombre", "Mover a otro grupo",
   "Ocultar", "Volver".
2. "Nueva categoría" → CA-191 "¿En qué grupo?" with one option per visible group (buttons up to 3, else a list) →
   CA-131 "Nombre:" → `add_category` → CA-192 "{name} creada en {group}."; a name the group has → CA-193 *(derived)*
   "Ya existe {name} en {group}.". The spec has no flow to create a group; the migration seeds two.
3. "Cambiar nombre", "Mover a otro grupo", "Ocultar" → CA-194 *(derived)* "¿Cuál?" with the category rows (up to 8,
   "Más", "Volver") → "Nuevo nombre:" (CA-171) / CA-191 / nothing more → `rename_category` / `move_category` /
   `hide_category` → CA-121 and the categories screen.
4. Test cases, on both channels (owner), categories Bebidas (2 products) and Panetones y dulces in "Alimentos y
   bebidas", Embalaje in "Embalaje y logística":
   - "Categorías" → CA-190 with `Alimentos y bebidas: Bebidas (2), Panetones y dulces (0)` and `Embalaje y logística:
     Embalaje (0)`;
   - "Nueva categoría" → CA-191 with the two groups as buttons → "Alimentos y bebidas" → "Snacks" → CA-192 `Snacks
     creada en Alimentos y bebidas.`; again "Snacks" → CA-193;
   - "Cambiar nombre" → "Snacks" → "Piqueos" → listed as Piqueos; one `category_renamed` row;
   - "Mover a otro grupo" → "Piqueos" → "Embalaje y logística" → listed there;
   - "Ocultar" → "Piqueos" → gone from the screen and from Step 5's category toggles;
   - an `expenses` group inserted by the test → its line ends `(solo Gastos)` and it is not offered in Step 5.

Test: `uv run pytest -q tests/integration/test_catalog_categories_channels.py`

## Step 13: Hiding and showing `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/screens_hidden.py` (new), `src/invoicebot/modules/catalog/handler.py`,
`src/invoicebot/modules/catalog/texts_es.py`, `tests/integration/test_catalog_hidden_channels.py` (new).

A3, R-C16. Admin only (R-C18 `hide`). Step `hide_confirm`.

1. "Ocultar proveedor", "Ocultar cliente", product "Ocultar" → CA-012 `Deja de salir en las listas. Su historial
   ({history}) se queda. ¿Oculto?` with "Ocultar" and "Cancelar"; `history` is `{n} precios` from `history_counts`
   (or the product's `count_prices`), `sin movimientos` *(derived)* when 0 (quotations and expenses join it in E4,
   E5). "Ocultar" → `hide_party` / `hide_product` → CA-195 "Oculto. Lo puedes mostrar de nuevo desde {list} →
   Ocultos." (`Proveedores`, `Clientes`, `Productos`) and that list; "Cancelar" → the card.
2. Each list's "Ocultos" → the hidden records as rows (up to 8, "Más", "Volver"), a row → the card with "Mostrar"
   *(derived)* in place of its "Ocultar" row → CA-196 *(derived)* "Visible de nuevo en {list}." and the list.
3. Test cases, on both channels (owner):
   - supplier Distribuidora Este with one price → "Ocultar proveedor" → CA-012 `… Su historial (1 precios) se queda.
     ¿Oculto?` → "Ocultar" → CA-195 `Oculto. Lo puedes mostrar de nuevo desde Proveedores → Ocultos.`; it is gone from
     "Proveedores" and from search; one `hidden` audit row;
   - "Ocultos" → its row → "Mostrar" → CA-196; listed again;
   - a product → hidden → gone from search and from `candidates` (a new identical description is a new product);
   - a customer with no history → `sin movimientos`;
   - "Cancelar" → the card, nothing hidden.

Test: `uv run pytest -q tests/integration/test_catalog_hidden_channels.py`

## Step 14: Reviewing doubts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/screens_doubts.py` (new), `src/invoicebot/modules/catalog/handler.py`,
`src/invoicebot/modules/catalog/texts_es.py`, `tests/integration/test_catalog_doubts_channels.py` (new).

A8 steps 2–3 (the review only; the load's report CA-030 is E3b), R-C15. Admin only (R-C18 `doubts`). Step
`doubts`, state `{"total", "done", "skipped": [ids], "doubt": id}`.

1. "Revisar dudas ({n})" → `total = count_open`, then `next_doubt(skip=skipped)` → CA-020 `¿Son el mismo
   producto?\nA · "{a}" ({a_source})\nB · "{b}" ({b_source})` with heading `Admin · Duda {i} de {total}` and the list
   "Sí, unir", "Son distintos", "Saltar", "Más tarde" (four options: a list, R-K16). `{a}` and `{b}` are each live
   product's oldest alias `raw`; `{a_source}` is `{label}, {month(alias.created_at)}` with `label` `escrito`, `carga
   inicial`, `factura`, `cotización` or `nombre anterior` *(derived: aliases carry no reference, so the mock-up's
   "factura E001-31" cannot be shown)*.
2. "Sí, unir" → the product with more prices is kept (the lower id on a tie) → `answer(merged)` first, then
   `merge_products` (the merge closes the pair, and a closed doubt's `answer` returns False with no audit row)
   → CA-021 and the next doubt in the same reply. "Son distintos" → `answer(distinct)` → the next doubt. "Saltar" →
   added to `skipped` → the next doubt. "Más tarde" → CA-022 `Respondiste {done} de {total}. Las otras {left} siguen
   como productos aparte y están en Catálogo → Revisar dudas.` and the home. When none is left: `left > 0` (skipped
   ones) → CA-022; else CA-197 *(derived)* "No quedan dudas por revisar." and the home. With no open doubt at the
   start → CA-197.
3. Test cases, on both channels (owner), three open doubts: (Panetón D'Onofrio, Panetón 900 g) 0.7805, (Inca Kola x12,
   Inca Kola x24) 0.95, (Galleta Menta, Galleta Fresa) 0.7857 (the part 1 matcher's scores):
   - "Revisar dudas (3)" → CA-020 for the Inca Kola pair first, heading `Admin · Duda 1 de 3`, the four rows;
   - "Son distintos" → CA-020 `Duda 2 de 3`, the Galleta pair; that pair state `distinct`, the Inca Kola pair never
     shown again in a new review;
   - "Sí, unir" → CA-021 then the Panetón pair; the Galleta products merged; one `doubt_answered` and one
     `product_merged` audit row;
   - "Más tarde" → CA-022 `Respondiste 2 de 3. Las otras 1 siguen como productos aparte y están en Catálogo →
     Revisar dudas.`; the home's row reads "Revisar dudas (1)";
   - "Saltar" on the last one → CA-022 with `left` 1;
   - no open doubt → CA-197;
   - `daniel` cannot reach any of this (`K-002` on `cat_open`).

Test: `uv run pytest -q tests/integration/test_catalog_doubts_channels.py`

## Step 15: App wiring `[worker]`

Files: `src/invoicebot/app.py`, `src/invoicebot/modules/__init__.py`, `tests/unit/test_app_wiring.py`,
`tests/integration/test_kernel_wiring.py`.

Prerequisite: E2a Step 7 (`build_port`) is on `main` (lane setup).

1. `AVAILABLE` gains `"catalog": catalog.api.build` (Step 3 left it out until the app passes `deps`); the tests of
   Steps 3 and 4 that passed `{**AVAILABLE, "catalog": ...}` keep working unchanged.

2. In `_runtime`, build the port once, before `erp_wiring`: `port = build_port(cfg, store, pool, lambda:
   datetime.now(UTC))`; pass `deps=ModuleDeps(port, cfg.owner.ruc)` to `erp_wiring`, and the same `port` to
   `_fetch_registries` (E2a Step 7 built it later; this moves the call, it does not add a second one).
3. `_with_erp_tasks(tasks: list[DailyTask], erp: ErpWiring | None) -> list[DailyTask]`: `tasks + list(erp.daily_tasks)`
   when ERP is on, else `tasks`; `_runtime` uses it for the `daily` background task.
4. Test cases in `test_app_wiring.py`:
   - `_with_erp_tasks(base, None)` → `base`;
   - with an `ErpWiring` holding `erp_catalog_recheck` → `base` plus it, last.
5. Test cases in `tests/integration/test_kernel_wiring.py` (they need `db_pool`, which `erp_wiring` takes):
   - the catalog enabled in a test `erp.yaml` and `erp_wiring(db_pool, tmp_path, cfg, AVAILABLE,
     deps=ModuleDeps(FakeSunat({}, {}), "20999999990"))` → `daily_tasks` keys `["erp_catalog_recheck"]`, `at` 07:00;
   - `erp.yaml` with `modules: {catalog: {recheck_at: "06:30"}}` → `at` 06:30;
   - the catalog enabled and no `deps` → `erp_wiring` returns None (the catalog's `ValueError`).

Test: `uv run pytest -q tests/unit/test_app_wiring.py tests/integration/test_kernel_wiring.py`

## Step 16: The Telegram menu command builds the catalog too `[worker]`

Files: `src/invoicebot/cli.py`, `tests/integration/test_cli_menu_extras.py` (new).

`_module_menu_extras` (`cli.py`, the `telegram menu` command) calls `erp_registry(settings.config_path.parent, cfg,
AVAILABLE_MODULES)` without `deps`; with the catalog enabled its factory raises, `erp_registry` returns None and every
person loses the ERP module entries in their menu.

1. In `_module_menu_extras`: return `{}` first when `settings.database_url is None` (as today); then create and open
   the pool, load the secret store the way the other `cli.py` commands do (`SecretStore.load(settings.secrets_path,
   settings.age_identity_path)`), and call `erp_registry(..., deps=ModuleDeps(build_port(cfg, store, pool, lambda:
   datetime.now(UTC)), cfg.owner.ruc))`; `built is None` → `{}`. The pool is closed in the existing `finally`. The
   port is only built, never called: the menus need the module list, not a lookup.
2. Test cases (an `erp.yaml` in `tmp_path` enabling `admin` and `catalog`, `settings.database_url` =
   `TEST_DATABASE_URL`; `cli.SecretStore.load` and `cli.build_port` monkeypatched, the latter returning
   `FakeSunat({}, {})`):
   - the owner's entries are not empty and are the ones `menu_extras` gives for the admin module (before this step:
     `{}`);
   - `build_port` was called once, with `cfg`;
   - `settings.database_url = None` → `{}` and `build_port` not called.

Test: `uv run pytest -q tests/integration/test_cli_menu_extras.py`

## Step 17: The catalog's settings in `erp.yaml` `[worker]`

Files: `config/erp.example.yaml`, `scripts/check_erp_config.py`, `tests/unit/test_kernel_config.py` (E1a's tests of
the ERP config file and `check_erp_config.py`; the cases below are added to it).

1. `config/erp.example.yaml`: `catalog` in a commented-out `enabled` line, and under `modules:` a commented
   `catalog:` block with `alias_threshold: 0.9`, `doubt_threshold: 0.7`, `dictionary: null  # a YAML file like
   src/invoicebot/modules/catalog/dictionary.yaml; null = the built-in one`, `recheck_at: "07:00"`, each with a one-line
   comment naming E-D025 or R-C21.
2. `scripts/check_erp_config.py`: after `read_erp_config`, when `catalog` is enabled, validate
   `CatalogSettings.from_erp(erp)` and, when `dictionary` is set, `load_dictionary(path)`; an error prints one line
   naming `modules.catalog` and exits 1.
3. Test cases:
   - the example file passes;
   - `catalog` enabled with `doubt_threshold: 0.95` → exit 1 naming `modules.catalog`;
   - `dictionary` pointing at a missing file → exit 1;
   - `catalog` not enabled with a bad section → exit 0 (an off module is not checked).

Test: `uv run pytest -q tests/unit/test_kernel_config.py`

## Step 18: Runbook `[inline: docs for the owner]`

Files: `docs/runbook.md`.

ERP section, "Catálogo": turning it on (`enabled: [admin, catalog]`, the check script, restart); that RUC lookups use
the fake until `sunat.port: mk_sunat` (E2a) and that a supplier saved during an outage is rechecked every morning at
`recheck_at`; where the thresholds and the dictionary live (E-D025) and that a changed dictionary applies to old
aliases at the next match; that prices are append-only, enforced today by the `catalog_prices` triggers because the
bot connects as the Postgres superuser `invoicebot`, and by the revoked grant once it runs as a non-superuser role
(E-D026), with the query that shows the table's privileges; that the first load is E3b. The roadmap is the
coordinator's.

Test: `uv run pytest -q tests/unit/test_docs.py`
