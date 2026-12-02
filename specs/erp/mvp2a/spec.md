# Spec: ERP MVP 2a · Catalog

Roadmap: `docs/plan-erp.md`, phase E3. Platform plan: §4 row "2a Catalog", owner rounds 7–11 and 16. Mock-ups:
"Catalog and SUNAT lookups, screen by screen", part A (owner round 16, 2026-11-30), and the platform chat page,
sections 4b, 13 and 14. Discovery: private note a8 (catalog draft, sanitization rules), a9 (units), ab (branches).

The catalog is the shared record of suppliers, customers, categories, products, units and prices. Quotations (E5),
shipments (E6) and expenses (E4) read it; E3 builds it, its admin screens, its rules and the first load.

## 1. Scope

| Phase | In scope | Waits for |
| --- | --- | --- |
| E3a `erp-catalog` | Module `catalog`: tables, the description normaliser and matcher, suppliers (RUC lookup, branches, contacts), customers, categories, products and units, aliases, merge, hide, append-only prices, doubts and their review, the Admin → Catálogo screens, the `api` E5 will call, the daily recheck of unverified suppliers | E1b merged and E2a's first step (`sunat/port.py`, `sunat/fake.py`) merged; RUC lookup runs on the fake until config picks `mk_sunat` |
| E3b `erp-catalog-load` | The one-time first load: a CLI command that reads the company Drive and mailbox and builds suppliers, products, aliases and prices through E3a's own functions, then reports to the admin | E3a merged; a spike on the Drive sources first (step 1 of its plan) |

Out of scope:

- The Compras and Ventas entry rows "Catálogo" and product creation inside a request: E5 calls `catalog.api` (R-C20).
- Expense-only vendors and the "Gastos" category group: E4.
- Registering a new anexo in SOL (guided checklist): E6, where the loading place is picked.
- The small admin web page: only if the chat review of doubts proves awkward (more than 50 open after E3b).
- Per-customer Incoterm defaults (EXW on quotations, FOB on invoices stay global settings).

## 2. Requirements

| ID | Requirement |
| --- | --- |
| R-C1 | Module `invoicebot.modules.catalog`, area `catalogo` (title "Catálogo", also the heading of its screens), Menú command `catalogo` ("Catálogo de proveedores, clientes y productos"), button prefix `cat_`, texts `CA-`. `catalogo` joins R-K11's areas as a business area: granted from "Permisos" and passed on by a cover like the others, but invites do not offer it, because an invite link works for whoever opens it. The owner and every `admin: true` profile hold it; any other admin needs it granted too. Tables start with `catalog_`. |
| R-C2 | The import contract deferred by R-K3 lands here: a module imports only `kernel`, `invoicebot.channels.base` (message and button types), other modules' `api`, and the port seam `invoicebot.sunat.port` (Protocol, types and errors; never `mk_adapter` or `fake`). `admin` imports `catalog.api` to open the catalog; nothing imports `catalog` internals. |
| R-C3 | Admin's screen becomes a list: "Personas", "Permisos", "Catálogo", "Salir" (R-K16: more than 3 options is a list). "Catálogo" (offered only to a `catalogo` holder) shows CA-001 with counts and the list "Proveedores", "Clientes", "Productos", "Categorías", "Revisar dudas ({n})", "Volver". The Menú command `catalogo` opens the same screen. Its last row is "Volver" (to Admin) for an `admin` holder; for anyone else it is "Salir", which leaves the catalog and says so. `/admin` stays closed to them. |
| R-C4 | Every list shows at most 9 rows plus "Más". Typing part of a name searches; a search matches short names, legal names, RUCs and product aliases, accent- and case-insensitive; `ã` and `õ` read as `a` and `o` and a comma as a dot, on both sides. |
| R-C5 | New supplier: the person sends a RUC or forwards an email. From a forwarded email the bot takes the 11-digit numbers with a valid check digit; one → used, several → a list, none → CA-004. The RUC is checked (length, check digit) before any lookup (CA-003). |
| R-C6 | Supplier lookup: `SunatPort.lookup_ruc` only (legal name, estado, condición, address), which reads the bot's padrón table (spec `mvp1` R-S16, E-D022). If it raises `SunatUnavailable` or `SunatBlocked`, the person types a short name and the supplier is saved `unverified` (CA-007), and the daily recheck (R-C21) verifies it later. `SunatNotFound` means only that the last weekly padrón lacks the RUC (it may be new), so it is not final: CA-241, the person types a short name and the supplier is saved `unverified`, and the recheck verifies it after a later refresh (E-D060). `SunatInvalid` → CA-005, nothing saved. An empty address from the port is no address: it is saved as none and never replaces a stored one. A RUC already in the catalog opens its card (CA-006). |
| R-C7 | Estado other than ACTIVO, or condición other than HABIDO, shows CA-008 with "Guardar igual" and "No guardar"; saved suppliers carry the mark and every card and supplier list shows "⚠ {condición}". It never blocks. |
| R-C8 | A supplier has: RUC, legal name, short name, SUNAT estado, condición and check time, address, verification state (`verified`, `unverified`), one or more categories, quote email, currency (default PEN), usual terms (text), optional bank account (bank, account, currency), contacts, branches, hidden time. |
| R-C9 | Contact: name, role (Ventas, Despacho, or typed), email, phone; any but the name may be empty. Branch: name, address, services (Carga de contenedor, Paletizado, Almacenaje), anexo code (4 digits) or none. Adding or editing a branch offers the company's own anexos from the setting `modules.catalog.company_anexos` (the anexos of the company's Ficha RUC, each a 4-digit code and its address; real values only in the live config, synthetic ones in `config/erp.example.yaml`), with no SUNAT call (CA-141), plus "Sin anexo aún" to save it without one. An edit of a branch whose code is not in the list also offers "Mantener {code}". The setting holds at most 8 anexos (a longer list is refused at start-up), so the picker, with "Mantener" and "Sin anexo aún", stays within 10 rows (R-C22). When the list is empty, the branch is saved without asking (an edit keeps its code). A contact or a branch can be edited (the right is that of editing the supplier) and removed: removing asks first and only hides it. The chat has no way back, so one removed by mistake is added again. A supplier's own anexos are not recorded (E-D022). |
| R-C10 | Customer: name, country (from a fixed list plus "Otro"), tax id (optional), address, currency (USD, EUR, PEN), one or more emails (`catalog_parties.emails`), and representatives: people from `k_people` linked to the customer. No SUNAT lookup. |
| R-C11 | Category: two levels, group then category. Groups carry a purpose (the migration seeds "Alimentos y bebidas" and "Embalaje y logística"; E4 adds "Gastos operativos"; new groups are a later need): `catalog` (shown when choosing suppliers) or `expenses` (E4). A supplier has one or more categories; a product has exactly one. A `catalogo` or `admin` holder creates, renames, moves and hides categories. Hiding one asks first and says what uses it; "Ocultas" lists the hidden categories and shows one again. A hidden category keeps its name taken. The list is split over several messages when it is too long for one; nothing is cut. |
| R-C12 | Product: name (description with presentation), category, purchase unit, export unit, factor (positive integer, default 1, asked only when the units differ), aliases, hidden time. No code is ever shown; the id stays internal. |
| R-C13 | Normaliser (a8 §3.1 and §6): upper-case, strip accents and punctuation variants, unify units (`LT`, `LTS` → `L`; `GR`, `GRS` → `G`; a quantity below 20 with unit `ML` is read as liters, `1.5ML` → `1.5 L`), separate pack (`X6`, `CJ X 6`) and size, drop filler words from a dictionary (`GASEOSA`, `UN`). Output: a merge key and its parts (brand-item tokens, size, pack). The dictionary is a YAML file named by the `catalog.dictionary` setting (a default ships with the module), edited on the server; chat answers record merged or distinct pairs, never filler words. |
| R-C14 | Matcher, run on every new description (typed, from the first load, later from invoices and quotes): exact key → alias, no question; same brand-item, size and pack with similarity ≥ 0.9 (token-sort ratio of the two merge keys, 0–1; token-set was rejected because it scores 1.0 when one word set holds the other) → alias, logged; size or pack differs → never merged, new product plus a doubt; when one key's brand-item words are a strict subset of the other's → never an alias, whatever the score (a doubt when it reaches the doubt band); when each key has a brand-item word the other lacks (they differ by a word, as `ACEITE` and `AGUA`) → never an alias either, whatever the score (a doubt when it reaches the doubt band; E-D058). A word counts as lacking only when no word of the other key's own words is close to it: character ratio (rapidfuzz `ratio`, 0–1) at least `word_threshold` (a setting, default 0.9), so a misspelling such as `INGLES` and `INGLESA` (0.92) or `MENTA` and `MENTAS` (0.91) can still be an alias, while `PRIMOR` and `PRIMER` (0.83) make a doubt; similarity 0.7–0.9 → a doubt; below 0.7 → new product. A doubt never blocks: until answered the two stay separate. In the first load (R-C23) only an exact key joins: a score of 0.7 or more makes a new product and a doubt, so similar products stay apart until a person merges them. Typed text follows the rules above. |
| R-C15 | Doubt review (CA-020): one doubt at a time, surest first, as a list (R-K16: more than 3 options) with "Sí, unir", "Son distintos", "Saltar", "Más tarde". "Sí, unir" merges; "Son distintos" records the pair so it never asks again; "Saltar" leaves it open. "Más tarde" ends the review with CA-022. A "Más tarde" button always stops the review, whichever doubt it was shown with; pressed with no review on, it opens the home. |
| R-C16 | Merge: the kept product takes the other's aliases; prices stay on their rows (append-only, R-C17) and are read through `merged_into`; the other gets `merged_into` and disappears from lists; history stays readable through it. Rename keeps the old name as an alias. Hide removes from lists and searches, keeps history; "Ocultos" lists hidden records with "Mostrar" (categories: "Ocultas", R-C11). Hiding a category asks first. A merge can be undone from the kept product ("Otros nombres"): the separated product comes back with its own names and its own price rows, the name copies the merge added are removed, and the pair is recorded as distinct. Prices added and doubts moved after the merge stay with the kept product. A name that is neither the product's own nor a merge copy can be removed, or made into its own product, which is recorded as distinct from the one it came from. Removing a name alone does not stop the matcher joining it again. |
| R-C17 | Prices are append-only: product, supplier, amount, currency, unit (the purchase unit), date, IGV included (default false), source (`quotation`, `invoice`, `typed`, `first_load`) with its reference, who and when. A correction is a new row pointing at the one it corrects; the old row shows struck through. UPDATE, DELETE and TRUNCATE on the prices table are refused by triggers (the bot connects as a Postgres superuser, which skips every privilege check, so a revoked grant alone would not hold); the grant is revoked as well, and binds once the bot runs as a non-superuser role. |
| R-C18 | Rights (owner, round 16; changed 2026-12-01): `catalogo` and `admin` hold every action, except that only `admin` edits a supplier's bank account (the card still shows its last digits). Compras: add suppliers, contacts, branches, products and prices; edit suppliers and products, but not the bank account. Ventas: add and edit customers; add products. Only `catalogo` and `admin` merge, hide, manage categories and answer doubts. `catalog.api` checks rights from the caller's areas, so E5 inherits them, and every screen declares the right it needs. |
| R-C19 | Every change writes an audit row (R-K13) with the record and the fields changed. An audit row never holds a full bank account number (only its last 4 digits), an email or a phone: it names the field. The bank account is asked bank, currency, number, so the number is saved as soon as it is typed. |
| R-C20 | `catalog.api` (for E5 and E6), only what E3's own screens also use: `search`, `get_supplier`, `get_customer`, `get_product`, `suppliers_for_product`, `latest_prices`, `create_product`, `add_price`, `open_catalog`. Each takes the caller's areas for R-C18. `suppliers_for_product` leaves hidden suppliers out and `latest_prices` keeps them, as history (R-C16). `create_product` adds a product only in a visible `catalog` category. |
| R-C21 | A daily task rechecks `unverified` suppliers through the port; a success fills the SUNAT fields (an empty address never replaces a stored one) and sends CA-009 to the admin. A RUC still missing from the padrón (`SunatNotFound`) leaves the supplier as it is, unverified, and adds only to one daily INFO count, never a line per supplier. This adds the kernel's module daily-task hook (deferred from MVP 0), with this task as its first caller. |
| R-C22 | Channel parity (R-K16): every flow above runs in tests on Telegram and WhatsApp payloads; titles at most 20 characters, lists at most 10 rows. A choice button answers only the question it was shown in. A press of the same question's button from an earlier flow shows the current question again; a button of any other earlier question, of this flow or another, opens the list and writes nothing (an unsaved new supplier is abandoned). The one exception is "Más tarde" of the doubt review (R-C15). |
| R-C23 | First load (E3b): `invoicebot catalog-load --drive <root id> [--dry-run]` reads the sources the E3b spike confirms (traceability row 52: supplier invoice XMLs under Facturas, the Gastos sheet, proforma spreadsheets under Exportaciones, supplier emails, the last packing lists, and the company mailbox (the E3b spike says how it is read and names the option); a supplier it cannot verify is kept `unverified`; a source the spike finds unusable is recorded as a decision, not dropped silently). Every supplier goes through R-C6, every description through R-C13–R-C14, every price is stored with source `first_load` and its file. `--dry-run` writes nothing and prints the counts. A source it cannot read is counted and named in the report, never fatal. Running it twice adds nothing new. |
| R-C24 | After the load, the admin gets CA-030 with the counts and "Revisar dudas", "Ver resumen", "Más tarde". |

## 3. Data (migration `0025_catalog`, after E1b's 0024, expand-only)

| Table | Columns |
| --- | --- |
| `catalog_parties` | `id`, `kind` (`supplier`, `customer`), `short_name`, `legal_name`, `ruc` (unique when not null), `country`, `tax_id`, `address`, `currency`, `terms`, `quote_email`, `emails` (text array, customers), `bank` (jsonb, nullable), `sunat_estado`, `sunat_condicion`, `sunat_checked_at`, `verification` (`verified`, `unverified`), `created_by`, `created_at`, `hidden_at` |
| `catalog_groups` | `id`, `name` (unique), `purpose` (`catalog`, `expenses`), `hidden_at` |
| `catalog_categories` | `id`, `group_id`, `name` (unique within the group), `hidden_at` |
| `catalog_party_categories` | `party_id`, `category_id` (primary key both) |
| `catalog_contacts` | `id`, `party_id`, `name`, `role`, `email`, `phone`, `hidden_at` |
| `catalog_branches` | `id`, `party_id`, `name`, `address`, `anexo_code` (4 digits, nullable), `services` (text array), `hidden_at` |
| `catalog_customer_reps` | `party_id`, `profile_id` (primary key both) |
| `catalog_products` | `id`, `name`, `category_id`, `purchase_unit`, `export_unit`, `factor`, `merged_into` (nullable), `created_by`, `created_at`, `hidden_at` |
| `catalog_aliases` | `id`, `product_id`, `raw`, `merge_key`, `source`, `party_id` (nullable), `created_at`; unique (`merge_key`, `product_id`) |
| `catalog_prices` | `id`, `product_id`, `party_id`, `amount` (numeric 12,4), `currency`, `unit`, `priced_on`, `includes_igv`, `source`, `source_ref`, `corrects_id` (nullable), `created_by`, `created_at` |
| `catalog_doubts` | `id`, `product_a`, `product_b`, `score`, `reason`, `state` (`open`, `merged`, `distinct`), `answered_by`, `answered_at`; unique pair |

## 4. Texts

| Id | Text |
| --- | --- |
| CA-001 | Proveedores: {suppliers} · Clientes: {customers} · Productos: {products} · Dudas por revisar: {doubts} |
| CA-002 | Envíame su RUC, o reenvíame un correo suyo (saco el RUC de la firma o de su factura). |
| CA-003 | Ese RUC no es válido ({reason}). Envíamelo de nuevo. |
| CA-004 | No encontré un RUC en ese correo. Envíamelo escrito. |
| CA-005 | SUNAT no tiene el RUC {ruc}. Revísalo y envíamelo de nuevo. |
| CA-006 | Ese RUC ya es {short_name} (desde {since}). Te muestro su ficha. |
| CA-007 | ⏳ SUNAT no responde ahora. ¿Cómo se llama? Lo guardo como "sin verificar" y reviso el RUC solo cuando SUNAT vuelva. |
| CA-008 | ⚠ {legal_name}\nSUNAT: {estado}, {condicion}. Sus facturas pueden no dar crédito fiscal. |
| CA-009 | ✅ Verificado más tarde: {legal_name}, {estado}, {condicion}. |
| CA-010 | {legal_name}\nSUNAT: {estado}, {condicion} · {address}\n¿Con qué nombre corto lo llamamos? |
| CA-011 | Guardado en {categories}. Falta: {missing}. |
| CA-012 | Deja de salir en las listas. Su historial ({history}) se queda. ¿Oculto? |
| CA-013 | No tengo "{text}". ¿Lo creo? |
| CA-014 | Creado en {category}. Compra: {purchase_unit} · Exporta: {export_unit}. |
| CA-015 | Queda "{kept}". El otro nombre pasa a alias y sus {prices} precios se suman al historial. ¿Unir? |
| CA-016 | Guardado: {supplier} · {amount} · {month} · {source}. |
| CA-020 | ¿Son el mismo producto?\nA · "{a}" ({a_source})\nB · "{b}" ({b_source}) |
| CA-021 | Unidos como "{kept}". Los dos nombres quedan como alias; la próxima vez lo reconozco solo. |
| CA-022 | Respondiste {done} de {total}. Las otras {left} siguen como productos aparte y están en Catálogo → Revisar dudas. |
| CA-030 | Terminé de leer tu Drive ({period}):\n· {suppliers} proveedores, {verified} verificados en SUNAT\n· {descriptions} descripciones → {products} productos\n· {prices} precios con su origen\n· {doubts} dudas: ¿son el mismo producto?\n· {skipped} archivos que no pude leer |
| CA-141 | ¿Qué anexo de tu Ficha RUC es?\n{lines} |
| CA-241 | No encuentro el RUC {ruc} en el padrón de SUNAT de esta semana; puede ser nuevo. ¿Cómo se llama? Lo guardo como "sin verificar" y lo reviso cuando llegue el padrón nuevo. |
| CA-242 | Ahora: {value} |

Field prompts, button labels and card layouts are the mock-up page's, part A; the plan's inline copy steps take them
from there. CA-141's `{lines}` are the setting's anexos, one `{code} · {address}` per line (R-C9).

## 5. Decisions

| Id | Decision |
| --- | --- |
| E-D021 | One parties table for suppliers and customers (the platform plan's "shared parties"); expense-only vendors join it in E4 with their own kind. |
| E-D022 | Supplier lookup goes through the port only (amended 2026-12-01; it was "port first, then the bot's padrón table, no new table"). Since `mk-sunat-api` `v0.2.0` the port's `lookup_ruc` reads the bot's own padrón, which gains the address columns (spec `mvp1` R-S16, E-D056). A second lookup in that padrón when the port fails would read the same rows, so the fallback is gone: a supplier the port can't check, or that the padrón doesn't hold yet, is saved `unverified` and the daily recheck (R-C21) verifies it. Supplier anexos are left out (owner, 2026-12-01): a supplier has no anexo field, and the company's own anexos come from the config (R-C9, E-D059). |
| E-D023 | Compras and Ventas reach the catalog in E5, through `catalog.api`, inside their own menus. E3 ships the admin screens and the api with its rights, so E5 adds rows, not rules. |
| E-D024 | The first load is a CLI command run on the server, not a chat flow: it reads many files once and must be repeatable and dry-runnable. Only its doubts come to the chat. |
| E-D025 | The matcher thresholds (0.9 and 0.7) and the dictionary are settings, so the admin's answers and later tuning need no code change. |
| E-D026 | Prices are append-only by database triggers and grant, not by convention, so history cannot be lost by a bug. |
| E-D051 | 2026-12-01 (owner): the first load joins only exact keys and keeps similar products apart; a person merges later. A wrong split is cheaper to find and fix than a wrong join. |
| E-D052 | 2026-12-01: cleanup rights exist before E3b, and the person who cleans up is never an admin. One area, `catalogo`, replaces the Ver / Registrar / Limpiar ladder first proposed (approved with the part 3 plan): no named person needs view only, and registering stays with `compras` and `ventas`, whose different sets one ladder cannot express (R-C1, R-C18). |
| E-D053 | 2026-12-01 (owner): hiding a category asks first, and a hidden one can be shown again (R-C11). |
| E-D054 | 2026-12-01 (owner): the first load reads the company mailbox as well as the company Drive, and keeps suppliers it cannot verify (R-C23). |
| E-D058 | 2026-12-01 (owner): two descriptions in which each has a brand-item word the other lacks (they differ by a word: oil and water) are never an alias, whatever the score; they make a doubt when the score reaches the doubt band (R-C14). A wrong join costs more than a doubt. A word close to one on the other side (character ratio ≥ `word_threshold`, 0.9) is not lacking, so misspellings and plurals still join; 0.9 is the lowest value that keeps `INGLES`/`INGLESA` and `MENTA`/`MENTAS` together, and it is a setting like the other thresholds (E-D025). A word pair above it with another meaning (`FRESA`/`FRESCA`, 0.91) can still join; "Separar" (part 3) is the way back. The code change is `docs/plan-erp-catalog-oneword.md`. |
| E-D059 | 2026-12-01 (owner): a branch's anexo is picked from the company's own list in the live config, `modules.catalog.company_anexos` (real codes only there; synthetic ones in `config/erp.example.yaml`), with "Sin anexo aún" and "Mantener {code}" kept and no SUNAT call; supplier anexos are not saved (R-C9, E-D022). This supersedes the earlier E-D059 of the same day (the picker listed the padrón's anexo addresses and took a typed code). Nothing else needs per-RUC anexo rows (E6's loading places use the codes stored on branches), so the padrón's anexo file is not loaded and the adapter's `lookup_ruc` returns no establishments (spec `mvp1` R-S16). |
| E-D060 | 2026-12-01: since the port's lookup reads a weekly copy of the padrón, `SunatNotFound` is not proof that a RUC does not exist: a new supplier's RUC may be days newer. It is saved `unverified` (CA-241), as when SUNAT does not answer, instead of being refused (CA-005); the recheck verifies it once a refresh holds it, and never changes or deletes it meanwhile. The RUC's check digit was already checked (R-C5), so a typo is unlikely to pass; one that does stays unverified and is visible as such. |
| E-D061 | 2026-12-01: part 4 (`docs/plan-erp-catalog-4.md`): an edit question that "no" would clear (contact email and phone, branch address, supplier terms, customer tax id) shows the stored value first, CA-242 (D3); the bank account is asked bank, currency, number, so the number is saved as soon as it is typed and the audit row never holds it (D4); `suppliers_for_product` leaves hidden suppliers out while `latest_prices` keeps them as history (D5). |
